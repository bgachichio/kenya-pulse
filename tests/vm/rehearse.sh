#!/usr/bin/env bash
# rehearse.sh PACKAGE_DIR - install, update, break, roll back and uninstall on a real Debian 12 with systemd.
# A container stands in for the VM: same OS, same Python, the old layout, the old cron, two fake subscribers.
# Needs Docker. Offline: the collector finds no source and must carry its last figures forward.
set -Eeuo pipefail
pkg=$(cd "$1" && pwd); repo=$(cd "$(dirname "$0")/../.." && pwd); box=kp-rehearsal
pass=0; ok() { pass=$((pass+1)); echo "  ✓ $*"; }; bad() { echo "  ✗ $*"; docker exec $box journalctl -n 40 --no-pager 2>/dev/null | tail -40; exit 1; }
in_vm() { docker exec -i $box bash -c "$1"; }
check() { local n=$1; shift; if in_vm "$*" >/dev/null 2>&1; then ok "$n"; else bad "$n"; fi; }
trap 'docker rm -f $box >/dev/null 2>&1 || true' EXIT
for port in 8100 9000; do if (exec 3<>/dev/tcp/127.0.0.1/$port) 2>/dev/null; then echo "port $port must be free"; exit 1; fi; done
docker rm -f $box >/dev/null 2>&1 || true
docker image inspect kpvm >/dev/null 2>&1 || docker build -q --network host -t kpvm "$repo/tests/vm" >/dev/null
docker run -d --name $box --privileged --cgroupns host --network host --tmpfs /run --tmpfs /tmp -v /sys/fs/cgroup:/sys/fs/cgroup:rw kpvm >/dev/null
docker cp -q "$repo/deploy" $box:/root/deploy
docker exec $box mkdir -p /srv/rel
docker cp -q "$pkg/." $box:/srv/rel/pkg
for _ in $(seq 20); do in_vm 'systemctl is-system-running 2>/dev/null | grep -qE "running|degraded"' && break; sleep 0.5; done

# --- the VM as it is today
docker cp -q "$repo/requirements-push.txt" $box:/root/
in_vm 'cat > /root/seed.sh' <<'SEED'
set -e
useradd -m bgkaranja; useradd --system --shell /usr/sbin/nologin kpulse; chmod 700 /home/bgkaranja
setfacl -m u:kpulse:x /home/bgkaranja
D=/home/bgkaranja/kenya-pulse; S=/home/bgkaranja/secrets; install -d $D/public $S; chmod 750 $S; setfacl -m u:kpulse:x $S
mkdir /srv/v; tar -xzf /srv/rel/pkg/kenya-pulse-*.tar.gz -C /srv/v
mkdir -p $D/.venv-push/bin; ln -s /usr/bin/python3 $D/.venv-push/bin/python; cp -r /srv/v/vendor $D/oldvendor
cp /srv/v/*.py $D/
export PYTHONPATH=/srv/v/vendor; python3 $D/push_server.py --genkeys $S/kenya-pulse-push.env >/dev/null
echo "KP_Z=1.5" > $S/kenya-pulse.env; chmod 640 $S/*.env; setfacl -m u:kpulse:r $S/*.env
echo '{"https://fcm.googleapis.com/a":{"subscription":{"endpoint":"https://fcm.googleapis.com/a","keys":{"p256dh":"x","auth":"y"}},"time":"08:00","days":[],"tz":"Africa/Nairobi"},"https://fcm.googleapis.com/b":{"subscription":{"endpoint":"https://fcm.googleapis.com/b","keys":{"p256dh":"x","auth":"y"}},"time":"08:00","days":[],"tz":"Africa/Nairobi"}}' > $D/push-subscriptions.json
echo '{"generated":"old"}' > $D/public/data.json; touch -d '1 day ago' $D/public/data.json
echo '{"lastGood":{"inflation":7.6,"cbr":8.75,"deposit":6.94},"seenAt":{"inflation":"2026-12-03","cbr":"2026-12-03","deposit":"2026-12-03"}}' > $D/state.json
echo '{"debt_gdp":{"value":68.5,"asOf":"2026-09-30"}}' > $D/manual.json
rmdir /opt   # the VM has none
chown -R kpulse:kpulse $D; chmod 600 $D/push-subscriptions.json
cat > /etc/systemd/system/kenya-pulse-push.service <<U
[Service]
User=kpulse
WorkingDirectory=$D
Environment=PYTHONPATH=$D/oldvendor
EnvironmentFile=$S/kenya-pulse-push.env
ExecStart=$D/.venv-push/bin/python push_server.py --serve --port 8100
Restart=on-failure
[Install]
WantedBy=multi-user.target
U
printf '%s\n' '# kpulse jobs' "*/5 * * * * cd $D && python push_server.py --send-due" "20 15 * * * python3 kenya_pulse.py --fast" "40 15 * * 1 python3 kenya_pulse.py" "5 3 1 * * python3 kenya_pulse.py --compact" '7 7 7 7 * /bin/true # someone else' | crontab -u kpulse -
mkdir -p /srv/www/latest/download
publish() { :; }
systemctl daemon-reload; systemctl enable -q --now kenya-pulse-push
SEED
in_vm 'bash /root/seed.sh'
# a stand-in for the GitHub releases page
in_vm 'cat > /root/publish.py' <<'PUB'
"""publish.py RUN [broken|liar|evil] - put a new package on the stand-in releases page."""
import hashlib, io, json, pathlib, sys, tarfile, gzip
run, how = int(sys.argv[1]), (sys.argv[2:] or [""])[0]
src = next(pathlib.Path("/srv/rel/pkg").glob("*.tar.gz")); sha = f"{run:040x}"; label = f"{run}-{sha[:7]}"
raw = io.BytesIO()
with tarfile.open(src) as i, tarfile.open(fileobj=raw, mode="w") as o:
    for m in i:
        data = i.extractfile(m).read() if m.isfile() else None
        if m.name == "./RELEASE": data = label.encode()
        if m.name == "./kenya_pulse.py":   # offline: fail each source at once instead of retrying it
            data = data.replace(b"time.sleep(1.2 * (n + 1))", b"pass")
        if m.name == "./push_server.py" and how == "broken":
            data = data.replace(b'        import uvicorn\n', b'        raise SystemExit("broken on purpose")\n')
        if data is not None: m.size = len(data)
        o.addfile(m, io.BytesIO(data) if data is not None else None)
    if how == "evil":
        m = tarfile.TarInfo("../../../tmp/owned"); m.size = 1; o.addfile(m, io.BytesIO(b"x"))
blob = gzip.compress(raw.getvalue(), 1); name = f"kenya-pulse-{label}.tar.gz"
w = pathlib.Path("/srv/www"); (w / "download" / label).mkdir(parents=True, exist_ok=True); (w / "latest/download").mkdir(parents=True, exist_ok=True)
(w / "download" / label / name).write_bytes(blob)
digest = "0" * 64 if how == "liar" else hashlib.sha256(blob).hexdigest()
(w / "latest/download/manifest.json").write_text(json.dumps({"run": run, "sha": sha, "file": name, "size": len(blob), "sha256": digest}))
print(label)
PUB
in_vm 'systemd-run -q --unit=releases --working-directory=/srv/www python3 -m http.server 9000 --bind 127.0.0.1'
in_vm "mkdir -p /etc/systemd/system/kenya-pulse-update.service.d; printf '[Service]\nEnvironment=KP_RELEASES=http://127.0.0.1:9000\n' > /etc/systemd/system/kenya-pulse-update.service.d/t.conf; rm -f /etc/resolv.conf 2>/dev/null; echo > /etc/resolv.conf || true"
upd() { in_vm 'systemctl reset-failed; systemctl start kenya-pulse-update.service'; }
rel() { in_vm 'curl -s http://127.0.0.1:8100/health'; }
in_vm 'python3 /root/publish.py 201' >/dev/null
check "the old service is up with 2 subscribers" 'for i in $(seq 20); do curl -s 127.0.0.1:8100/health | grep -q "\"subscriptions\":2" && exit 0; sleep 0.5; done; exit 1'

echo "── a connection that drops half way"
# docker exec sometimes starts with HUP ignored, which bash cannot undo (the installer then simply finishes).
# The collection is held for 8 seconds, so the drop always lands after the switch has begun and before it is finished.
in_vm 'mkdir -p /etc/systemd/system/kenya-pulse-collect@fast.service.d; printf "[Service]\nExecStartPre=/bin/sleep 8\n" > /etc/systemd/system/kenya-pulse-collect@fast.service.d/slow.conf
KP_RELEASES=http://127.0.0.1:9000 setsid env --default-signal=HUP bash /root/deploy/install.sh install >/root/drop.log 2>&1 & p=$!
for i in $(seq 600); do grep -q "^collecting" /root/drop.log && break; sleep 0.1; done
kill -HUP -$p || { echo "the installer had already ended, so this proves nothing:"; tail -5 /root/drop.log; exit 1; }
! wait $p' || bad "the drop was not noticed"
in_vm 'rm -r /etc/systemd/system/kenya-pulse-collect@fast.service.d; systemctl daemon-reload'
check "the schedule and the old service come back by themselves" 'test $(crontab -u kpulse -l | grep -cE "kenya_pulse|push_server") = 4 && ! grep -q /opt/ /etc/systemd/system/kenya-pulse-push.service && curl -s 127.0.0.1:8100/health | grep -q "\"subscriptions\":2" && test $(systemctl list-timers --no-legend "kenya-pulse-*" | wc -l) = 0'
in_vm '{ KP_RELEASES=http://127.0.0.1:9000 bash /root/deploy/install.sh install 2>&1; echo "rc $?" > /root/pipe.rc; } | sed -n "/^staged/q"; for i in $(seq 200); do test -e /root/pipe.rc && break; sleep 0.2; done; bash /root/deploy/install.sh status >/dev/null'
check "an output that closes half way ends in one whole state" 'c=$(crontab -u kpulse -l | grep -cE "kenya_pulse|push_server"); t=$(systemctl list-timers --no-legend "kenya-pulse-*" | wc -l); { [ $c = 4 ] && [ $t = 0 ]; } || { [ $c = 0 ] && [ $t = 5 ]; }'
in_vm 'test ! -e /opt/kenya-pulse/current || bash /root/deploy/install.sh rollback' >/dev/null
echo "── install"
t=$SECONDS; in_vm 'KP_RELEASES=http://127.0.0.1:9000 bash /root/deploy/install.sh install' || bad "install"; echo "  ($((SECONDS-t))s)"
check "serving release 201 with both subscribers" 'curl -s 127.0.0.1:8100/health | grep "\"subscriptions\":2" | grep -q "\"release\":\"201-"'
check "the Kenya Pulse cron lines are gone, the other line stays" 'c=$(crontab -u kpulse -l); ! grep -qE "kenya_pulse|push_server" <<<"$c" && grep -q "someone else" <<<"$c"'
check "five timers armed" 'test $(systemctl list-timers --no-legend "kenya-pulse-*" | wc -l) = 5'
check "the feed is fresh, whole and readable by Caddy" 'python3 -c "import json; d=json.load(open(\"/home/bgkaranja/kenya-pulse/public/data.json\")); assert d[\"signals\"] and d[\"generated\"]>\"2026\"" && test "$(stat -c %a /home/bgkaranja/kenya-pulse/public/data.json)" = 644'
check "the running code cannot be changed by the account that runs it" '! runuser -u kpulse -- touch /opt/kenya-pulse/current/kenya_pulse.py && ! runuser -u kpulse -- touch /opt/kenya-pulse/x'
check "the service cannot see the secrets folder or the rest of home" 'p=$(systemctl show -P MainPID kenya-pulse-push); test "$(ls /proc/$p/root/home/bgkaranja)" = kenya-pulse'
check "the updater account cannot read subscribers or secrets" '! runuser -u kpulse-deploy -- cat /home/bgkaranja/kenya-pulse/push-subscriptions.json && ! runuser -u kpulse-deploy -- cat /home/bgkaranja/secrets/kenya-pulse.env'
in_vm 'systemctl show -p MemoryCurrent -p MemoryMax kenya-pulse-push; for u in push update send collect@fast; do systemd-analyze security --no-pager kenya-pulse-$u.service | tail -1; done'

check "the weekly and monthly runs work too, started together" 'systemctl start kenya-pulse-collect@full kenya-pulse-collect@compact'
echo "── update"
in_vm 'python3 /root/publish.py 202' >/dev/null; t=$SECONDS; upd || bad "good update"; echo "  ($((SECONDS-t))s)"
[[ $(rel) == *'"202-'* ]] && ok "a good package goes live by itself" || bad "202 not live: $(rel)"
upd && [[ $(rel) == *'"202-'* ]] && ok "nothing new, nothing done" || bad "idle run"
in_vm 'python3 /root/publish.py 203 broken' >/dev/null; if upd 2>/dev/null; then bad "a broken package was reported as fine"; else ok "a package that will not start fails loudly"; fi
[[ $(rel) == *'"202-'* ]] && ok "and 202 is serving again" || bad "no rollback: $(rel)"
upd && ok "and it is not tried again" || bad "retry of a rejected package"
in_vm 'python3 /root/publish.py 204 liar' >/dev/null; ! upd 2>/dev/null && [[ $(rel) == *'"202-'* ]] && ok "a wrong checksum is refused" || bad "liar"
in_vm 'python3 /root/publish.py 205 evil' >/dev/null; ! upd 2>/dev/null && in_vm '! ls /opt/tmp/owned /tmp/owned 2>/dev/null' && [[ $(rel) == *'"202-'* ]] && ok "an archive reaching outside its folder is refused" || bad "evil"
in_vm 'python3 /root/publish.py 150' >/dev/null; upd && [[ $(rel) == *'"202-'* ]] && ok "an older package is never installed" || bad "downgrade"
in_vm 'python3 /root/publish.py 206 && touch /opt/kenya-pulse/HOLD' >/dev/null; upd && [[ $(rel) == *'"202-'* ]] && ok "HOLD stops updates" || bad "hold"
in_vm 'rm /opt/kenya-pulse/HOLD; systemctl stop kenya-pulse-push; runuser -u kpulse-deploy -- env KP_RELEASES=http://127.0.0.1:9000 python3 -I /usr/local/lib/kenya-pulse/update.py stage' >/dev/null
upd && [[ $(rel) == *'"206-'* ]] && ok "a switch cut off half way finishes on the next run" || bad "resume: $(rel)"
in_vm 'systemctl stop kenya-pulse-push; printf "{\"from\": \"%s\", \"to\": \"%s\", \"back\": true}" "$(basename $(readlink /opt/kenya-pulse/current))" 999-0000000 > /opt/kenya-pulse/pending; ln -sfn releases/999-0000000 /opt/kenya-pulse/current; chown -h kpulse-deploy: /opt/kenya-pulse/pending /opt/kenya-pulse/current'
! upd 2>/dev/null && [[ $(rel) == *'"206-'* ]] && ok "a way back cut off half way finishes too" || bad "interrupted return: $(rel)"
in_vm 'echo "{" > /opt/kenya-pulse/pending; chown kpulse-deploy: /opt/kenya-pulse/pending'; upd && [[ $(rel) == *'"206-'* ]] && in_vm 'test ! -e /opt/kenya-pulse/pending' && ok "a damaged note of a switch clears itself" || bad "damaged pending"
in_vm 'systemctl stop releases'; upd && ok "GitHub away for an hour is no alarm" || bad "offline"
in_vm 'touch -d "2 days ago" /opt/kenya-pulse/checked'; ! upd 2>/dev/null && ok "GitHub away for two days is" || bad "offline 2d"
in_vm 'systemctl reset-failed; systemd-run -q --unit=releases2 --working-directory=/srv/www python3 -m http.server 9000 --bind 127.0.0.1; sleep 1'
for r in 207 208 209; do in_vm "python3 /root/publish.py $r" >/dev/null; upd; done
check "only three releases are kept" 'test $(ls /opt/kenya-pulse/releases | wc -l) = 3'
in_vm 'du -sh /opt/kenya-pulse; systemctl show -P MemoryCurrent kenya-pulse-push'

echo "── way back"
in_vm 'bash /root/deploy/install.sh rollback' || bad "rollback"
check "the old unit serves both subscribers again" 'curl -s 127.0.0.1:8100/health | grep -q "\"subscriptions\":2" && ! grep -q /opt/ /etc/systemd/system/kenya-pulse-push.service'
check "all four cron lines are back and no timer is left" 'test $(crontab -u kpulse -l | grep -cE "kenya_pulse|push_server") = 4 && test $(systemctl list-timers --no-legend "kenya-pulse-*" | wc -l) = 0'
in_vm 'KP_RELEASES=http://127.0.0.1:9000 bash /root/deploy/install.sh install' >/dev/null || bad "reinstall"; ok "it installs again after a rollback"
in_vm 'bash /root/deploy/install.sh uninstall' >/dev/null; check "uninstall leaves the old service, the data and nothing else" 'curl -s 127.0.0.1:8100/health | grep -q "\"subscriptions\":2" && test ! -e /opt/kenya-pulse && test ! -e /usr/local/lib/kenya-pulse && ! id kpulse-deploy'
echo "$pass checks passed"
