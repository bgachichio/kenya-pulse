#!/usr/bin/env bash
# install.sh install|rollback|uninstall|status - run on the VM as root.
#
# Moves Kenya Pulse's CODE and SCHEDULE into /opt/kenya-pulse and systemd. The readings, subscribers, typed figures and
# secrets stay exactly where they are, so Caddy, the public URLs and port 8100 do not change.
# Any failure or interruption after the switch begins, a dropped connection included, puts the old unit and crontab back.
set -euo pipefail
trap '' PIPE   # a dropped connection closes our output; the undo below must outlive it
umask 022
HERE=$(cd "$(dirname "$0")" && pwd)
cd /   # root must not run anything from a folder another account can write to
OPT=/opt/kenya-pulse LIB=/usr/local/lib/kenya-pulse UNITS=/etc/systemd/system
DATA=/home/bgkaranja/kenya-pulse SECRETS=/home/bgkaranja/secrets
KEEP=/var/backups/kenya-pulse
OURS='kenya_pulse\.py|push_server\.py'   # our lines in the kpulse crontab
TIMERS="kenya-pulse-send.timer kenya-pulse-collect@fast.timer kenya-pulse-collect@full.timer kenya-pulse-collect@compact.timer kenya-pulse-update.timer"

# Never fatal: after a dropped connection there is nobody to print to, and the undo must still finish.
say() { printf '%s\n' "$*" 2>/dev/null || true; }
die() { say "STOP: $*" >&2; exit 1; }
health() { curl -fsS -m 5 http://127.0.0.1:8100/health; }
field() { python3 -I -c 'import json,sys; print(json.load(sys.stdin).get(sys.argv[1], ""))' "$1"; }
wait_health() { for _ in $(seq 40); do health >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }

preflight() {
  [ "$(id -u)" = 0 ] || die "run with sudo"
  [ "$(uname -m)" = x86_64 ] || die "the package is built for x86_64"
  python3 -I -c 'import sys; sys.exit(sys.version_info[:2] != (3, 11))' || die "the package is built for Python 3.11, this is $(python3 -V)"
  id kpulse >/dev/null 2>&1 || die "no kpulse user"
  local f; for f in "$DATA/public" "$DATA/push-subscriptions.json" "$SECRETS/kenya-pulse.env" "$SECRETS/kenya-pulse-push.env" "$UNITS/kenya-pulse-push.service"; do
    [ -e "$f" ] || die "$f is missing"; done
  [ ! -e "$OPT/current" ] || die "already installed: see '$0 status'"
  health >/dev/null || die "the push service is not healthy now; fix that first"
  local mem; mem=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
  [ "$mem" -ge 500 ] || die "only $mem MB of memory available, want 500"
  install -d -m 755 "${OPT%/*}"   # a minimal Debian image has no /opt
  local disk; disk=$(df -Pm "${OPT%/*}" | awk 'NR==2 {print $4}')
  [ "${disk:-0}" -ge 1500 ] || die "only ${disk:-unknown} MB of disk free, want 1500"
  local n; n=$(crontab -u kpulse -l 2>/dev/null | grep -v '^#' | grep -cE "$OURS") || true
  [ "$n" = 4 ] || die "expected 4 Kenya Pulse cron lines for kpulse, found $n: check 'crontab -u kpulse -l' first"
  say "preflight ok: $mem MB available, 4 cron lines, push service healthy"
}

backup() {
  local b; b="$KEEP/$(date -u +%Y%m%dT%H%M%SZ)"
  install -d -m 700 "$KEEP" "$b"
  crontab -u kpulse -l > "$b/crontab"
  cp -p "$UNITS/kenya-pulse-push.service" "$b/"
  tar -C "$DATA" --exclude='.venv*' --exclude='__pycache__' -czf "$b/data.tar.gz" .
  ln -sfn "$b" "$KEEP/before-install"
  say "backup: $b"
}

restore() {
  local b="$KEEP/before-install"
  [ -s "$b/crontab" ] && [ -s "$b/kenya-pulse-push.service" ] || die "no backup in $b"
  trap '' HUP INT TERM   # once begun, this finishes
  # shellcheck disable=SC2086
  systemctl disable --now $TIMERS >/dev/null 2>&1 || true
  systemctl stop kenya-pulse-update.service >/dev/null 2>&1 || true
  # The schedule first: it must come back even if the service does not. Lines added since the install are kept.
  if crontab -u kpulse -l > "$b/crontab.now"; then
    { grep -vE "$OURS" "$b/crontab.now" || true; grep -E "$OURS" "$b/crontab"; } > "$b/crontab.restored"
  else
    cp "$b/crontab" "$b/crontab.restored"
  fi
  crontab -u kpulse "$b/crontab.restored"
  install -m 644 "$b/kenya-pulse-push.service" "$UNITS/kenya-pulse-push.service"
  systemctl daemon-reload || true
  systemctl restart kenya-pulse-push || true
  wait_health || die "the old push service did not come back: journalctl -u kenya-pulse-push -n 50"
  rm -f "$OPT/current" "$OPT/pending"
  say "back on the old unit and crontab: $(health)"
}

switched=0
undo_if_unfinished() {
  [ "$switched" = 1 ] || return 0
  trap '' HUP INT TERM
  say "NOT FINISHED, undoing"
  restore
  exit 1
}

do_install() {
  preflight
  local before; before=$(health | field subscriptions)
  backup
  id kpulse-deploy >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin kpulse-deploy
  # Start from an empty folder, and let its owner fill it: root follows no path another account could have planted.
  rm -rf "$OPT"
  install -d -m 755 -o kpulse-deploy -g kpulse-deploy "$OPT"
  runuser -u kpulse-deploy -- mkdir "$OPT/releases"
  install -d -m 755 "$LIB"
  install -m 755 "$HERE/update.py" "$HERE/install.sh" "$LIB/"   # rollback must not depend on a folder in /tmp or ~
  runuser -u kpulse-deploy -- env ${KP_RELEASES:+KP_RELEASES="$KP_RELEASES"} python3 -I "$LIB/update.py" bootstrap
  local label; label=$(cat "$OPT/current/RELEASE")

  trap undo_if_unfinished EXIT
  trap 'exit 1' HUP INT TERM
  switched=1
  install -m 644 "$HERE"/units/* "$UNITS/"
  systemctl daemon-reload
  grep -vE "$OURS" "$KEEP/before-install/crontab" > "$KEEP/before-install/crontab.others" || true
  crontab -u kpulse "$KEEP/before-install/crontab.others"
  [ "$(crontab -u kpulse -l | grep -cE "$OURS")" = 0 ]
  systemctl restart kenya-pulse-push
  wait_health
  [ "$(health | field release)" = "$label" ]
  [ "$(health | field subscriptions)" = "$before" ]
  systemctl start kenya-pulse-send.service
  local stamp; stamp=$(stat -c %Y "$DATA/public/data.json" 2>/dev/null || echo 0)
  say "collecting once, about a minute"
  systemctl start kenya-pulse-collect@fast.service
  [ "$(stat -c %Y "$DATA/public/data.json")" -gt "$stamp" ]
  [ "$(stat -c %a "$DATA/public/data.json")" = 644 ]
  # shellcheck disable=SC2086
  systemctl enable --now $TIMERS
  switched=0
  say "installed $label with $before subscriber(s)"
  status
}

status() {
  say "release   $(cat "$OPT/current/RELEASE" 2>/dev/null || echo 'not installed')"
  say "health    $(health 2>/dev/null || echo 'not answering')"
  say "feed      $(python3 -I -c 'import json; print(json.load(open("'"$DATA"'/public/data.json"))["generated"])' 2>/dev/null || echo unreadable)"
  say "disk      $(du -sh "$OPT" 2>/dev/null | cut -f1)"
  systemctl list-timers --no-pager 'kenya-pulse-*' || true
}

uninstall() {
  if [ -L "$OPT/current" ]; then restore; fi
  rm -f "$UNITS"/kenya-pulse-{send,update}.{service,timer} "$UNITS"/kenya-pulse-collect@*
  systemctl daemon-reload
  rm -rf "$OPT" "$LIB"
  userdel kpulse-deploy 2>/dev/null || true
  say "removed. Data, secrets and $KEEP are untouched."
}

case "${1:-}" in
  install) do_install ;;
  rollback) restore ;;
  uninstall) uninstall ;;
  status) status ;;
  *) die "usage: $0 install|rollback|uninstall|status" ;;
esac
