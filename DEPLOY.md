# Kenya Pulse: deploy

**S0 first.** Your `building` skill file carries four live credentials: an
OpenRouter key, an Ollama key, and a Backblaze key pair. Your `developer` skill
§8.1.1 forbids credentials in skill files, and those skills are in a GitHub repo.
Rotate all four before anything below. Rotation first, diagnosis second.

---

Everything else is in `kenya-pulse-package.tar.gz`. Collector on the VM, app on
the Lenovo. About twenty minutes. Each step ends with **You should see**.

---

> **The VM has run Part D since 24 December 2026, and updates itself.** To change
> the collector or the push API: push to `main`, and the VM installs it within
> about 80 minutes, once every test passes. Do not use A1, A6,
> A7, C1 to C5, C7 or C8 on it: they write to the old folder and crontab, which
> run again only after a `rollback`, and A6 or C5 would send everything twice.
> They stay here for that, and for building a new VM. Everything else applies.

## 0 · Every session starts here

`$V`, `$K`, `$SRC` and the `kp` helper are shell state, not settings. They live
only in the terminal they were typed into, so a new tab, a reboot, or coming
back tomorrow loses all of them, and **every command below uses at least one**.

Run this once per terminal, before anything else. It writes the file the first
time and reads it every time after:

```bash
[ -s ~/.kenya-pulse-env ] || cat > ~/.kenya-pulse-env <<'ENV'
# Everything a Kenya Pulse session needs. Sourced, never executed.
V="bgkaranja@35.216.144.49"
K="-i $HOME/.ssh/gcp_pulse"
SRC="$HOME/kenya-pulse-src"

# The collector runs as kpulse, from a fixed directory, with an environment file
# sourced first. Retyping that is how it goes subtly wrong, so: kp --sources
# After Part D the code lives in /opt/kenya-pulse; the helper runs whichever is installed.
kp() { ssh $K $V "sudo -u kpulse bash -c 'cd /home/bgkaranja/kenya-pulse && c=. && if [ -e /opt/kenya-pulse/current ]; then c=/opt/kenya-pulse/current; fi && set -a && . /home/bgkaranja/secrets/kenya-pulse.env && KP_HOME=/home/bgkaranja/kenya-pulse && PYTHONPATH=\$c/vendor && PYTHONDONTWRITEBYTECODE=1 && set +a && /usr/bin/python3 \$c/kenya_pulse.py $*'"; }
ENV
. ~/.kenya-pulse-env
echo "V=$V"; echo "SRC=$SRC"; ssh $K $V "echo reachable"
```

**You should see** the two values, then `reachable`.

`kp <flags>` runs the collector exactly as the schedule does, so a command that works
here works on the schedule: `kp --sources`, `kp --health`, `kp --dry`.

### Tired of typing that

```bash
grep -q kenya-pulse-env ~/.bashrc || echo '. ~/.kenya-pulse-env' >> ~/.bashrc
```

One line, and every future terminal has it already. Optional: everything below
works without it, provided you run the block above first.

### If you see `hostname contains invalid characters`

That is this, and only this. With `$K` and `$V` empty, `ssh $K $V "long
command"` puts the command itself where the hostname belongs, and ssh rejects
it. Nothing ran, nothing was changed, nothing is broken: run the block above
and repeat what you were doing.

```
$ ssh $K $V "crontab -l | ..."
hostname contains invalid characters        <- $V was empty
```

Two other messages worth telling apart:

| Message | Cause |
|---|---|
| `hostname contains invalid characters` | `$V` empty |
| `kp: command not found` | the helper lives in that file too |
| `not a git repository` after `cd $SRC` | `$SRC` empty, so `cd` went to your home |
| `Permission denied (publickey)` | `$K` empty, or the wrong key path |
| `Could not resolve hostname` | `$V` set but wrong |

The first three mean one thing: the block above has not been run **in this
terminal**. Run it and repeat whatever you were doing.

---

## 0.1 · Get the code, and prove it is current

The source of truth is `github.com/bgachichio/kenya-pulse`, not a tarball in
Downloads. Deploying from a stale extraction is how a build once went out with
the wrong service worker and no push at all: everything succeeded, and the
wrong thing shipped.

```bash
SRC=~/kenya-pulse-src
if [ -d "$SRC/.git" ]; then
  git -C "$SRC" fetch origin main -q
  git -C "$SRC" checkout main -q 2>/dev/null || git -C "$SRC" checkout -B main origin/main -q
  git -C "$SRC" reset --hard origin/main -q
else
  git clone -b main https://github.com/bgachichio/kenya-pulse "$SRC"
fi
cd "$SRC" && git log --oneline -1 && git status --short
```

**You should see** one commit line and nothing else. Anything listed under
`git status` is a local edit that a `pull` did not overwrite: deal with it
before going on.

`$SRC` is a deploy mirror, never a place to commit: `reset --hard` to
`origin/main` on purpose, so it always lands on the right branch and the
right commit even if a prior session left it checked out somewhere else
(20-10-2026: found on a stale `seo-heads`, 5 commits behind; a plain `git
pull origin main` refused to merge the two, and the files on disk - silently
unchanged - got copied up to the VM anyway).

Then check the working copy really is what the remote holds:

```bash
git -C $SRC fetch origin main -q
[ "$(git -C $SRC rev-parse HEAD)" = "$(git -C $SRC rev-parse origin/main)" ] \
  && echo "up to date" || echo "BEHIND - pull before deploying"
```

**You should see** `up to date`. Every command from here runs from `$SRC`.

---

# PART A · The collector

## A1 · Copy it up

**This VM runs the collector as a dedicated service account, `kpulse`.** Not as
`bgkaranja`, and not as root. `~/kenya-pulse` and everything in it belongs to
`kpulse`; your login cannot write there, which is correct and worth keeping:
the thing that touches the internet on a schedule should not own your home
directory.

So a copy is two steps: `scp` into `/tmp`, which you can write, then `install`
into place as `kpulse`.

```bash
cd $SRC
scp $K kenya_pulse.py requirements.txt manual.example.json $V:/tmp/
ssh $K $V "sudo install -o kpulse -g kpulse -m 600 /tmp/kenya_pulse.py ~/kenya-pulse/ && \
           sudo install -o kpulse -g kpulse -m 644 /tmp/requirements.txt /tmp/manual.example.json ~/kenya-pulse/ && \
           rm -f /tmp/kenya_pulse.py /tmp/requirements.txt /tmp/manual.example.json && \
           sudo -u kpulse /usr/bin/python3 -c 'import requests,bs4,lxml; print(\"deps ok\")' && \
           sudo wc -l ~/kenya-pulse/kenya_pulse.py"
```

**You should see** `deps ok`, then the line count of what you just copied. If
the count still reads the old one, the `install` did not run: check the
`sudo` output rather than carrying on.

`kenya_pulse.py` goes in at `600` because that is how it already sits; the
other two are world-readable and stay that way.

**No virtualenv.** `/usr/bin/python3` on this box already carries `requests`,
`beautifulsoup4` and `lxml`, installed as system packages, which is the right
answer on Debian and sidesteps the externally-managed-environment error
entirely. The push service has `.venv-push` because it needs pinned versions of
`pywebpush` and `cryptography` that Debian does not ship. The collector needs
neither. Do not add one: a second environment nothing runs from is a place for
the two to drift apart.

### Never write into that directory as yourself

```bash
# wrong - and it breaks the push service, which runs as kpulse
sudo chown -R bgkaranja:bgkaranja ~/kenya-pulse
```

`push-subscriptions.json` is mode `600`. Change its owner and `kpulse` can no
longer read the subscriber list; the API stays up and quietly sends nothing.
If it has already happened:

```bash
ssh $K $V "sudo chown -R kpulse:kpulse ~/kenya-pulse && \
           sudo systemctl restart kenya-pulse-push && \
           curl -s http://127.0.0.1:8100/health"
```

## A2 · Your typed figures

```bash
ssh $K $V "cp ~/kenya-pulse/manual.example.json ~/kenya-pulse/manual.json && nano ~/kenya-pulse/manual.json"
```

**You should rarely need this.** Since 24-12-2026 bad loans, the current
account and the three Treasury bills come from Cytonn's weekly report whenever
CBK does not answer, and the policy rate, KESONIA, inflation and lending come
from Trading Economics. A typed figure wins only while its date is the same or
newer; once it is overdue it gives way by itself, so an old one does no harm.

Still worth typing, if you want them fresher than the automatic stand-in:
`debt_gdp` (otherwise the IMF's annual figure), and `discount`, `savings` and
`deposit` while CBK refuses the VM (otherwise the last reading, with its age).
Every one needs a past `asOf` date.

## A3 · Check every source

Two checks, and the second is the one that matters.

```bash
kp --health
```

**You should see** `10 of 10 reachable`. Eight is enough to proceed.

`--health` only asks whether a site answers. A site can answer perfectly while
its markup has moved, in which case the scraper returns nothing, the last good
figure is carried forward, and the app shows a stale rate wearing a fresh date.
That is the failure nobody notices. So also run:

```bash
kp --sources
```

**You should see** a row per source with the keys it actually parsed, then a row
per indicator naming where its figure came from. What to look for:

| In the output | What it means | What to do |
|---|---|---|
| `cbk bills   0  (none)  <- returned nothing` | CBK's table moved | fix `src_cbk_bills`: the log line names the headers it did find |
| `tbill182 ... <- fell back` | the first-choice source failed and a lower one is standing in | fix that source |
| `tbill182 ... <- SOURCE IS STALE` | the source answered, and its figure is weeks old | **collecting more often will not help**: the publisher has stopped |
| `tbill182 ... <- fell back, SOURCE IS STALE` | both: the first choice is gone and the stand-in is behind | this is what the 182-day looked like in September |
| `... <- no date` | typed, but with no date, so its age cannot be judged | date it in the sheet |
| `tbill182 ... <- MISSING` | no source and no typed figure | type one |
| every indicator named against its live source | working | nothing |

This is the command to run first when a rate looks frozen. The `AS OF` column
is the reading's own publication date, not when it was fetched: the
distinction that took a week to spot by hand.

The first line answers the connection question on its own:

```
connection: 7 of 8 live sources answered; SILENT: cbkbills
```

**Old is not the same as overdue.** Quarterly GDP is published about three
months after the quarter ends, so a 155-day-old GDP reading is a normal one.
Each threshold is the series' cycle *plus* its publication lag, so a figure is
only flagged when it genuinely should have been replaced by now. That matters:
a flag that fires every run on normal data is a flag nobody reads, and it is
the only thing that would have shown the 182-day bill going quiet.

### Looking at a page before writing a scraper for it

```bash
kp --tables https://www.centralbank.go.ke/bills-bonds/treasury-bills/
```

Prints every table on a page (its headers, its first rows, its size) plus any
spreadsheet it links to. Written after a scraper matched the wrong table on
that page and reported a 2016 rate as current. Guessing at markup from a
distance is how that happens.

## A4 · Dry run: read the ladder before writing anything

```bash
kp --dry | tail -40
```

**You should see** ten rungs, infrastructure bonds at the top near **11.77%**, a
five-link chain, six relationships, and **no `STALE RATES`**.

If those rates look wrong, a source has changed shape. Stop.

## A5 · Write it live

```bash
kp
curl -s https://gachichio.org/pulse/data.json | head -c 60; echo
```

**You should see** ~40 seconds, then JSON beginning `{"asOf":"2026-`.

## A6 · Change the schedule

There already is one, in **`kpulse`'s** crontab, not yours, which is why
`crontab -l` as `bgkaranja` shows only the push sender. Look before you write:

```bash
ssh $K $V "date; echo '---'; sudo crontab -u kpulse -l | grep -v '^#'"
```

What it currently says, and the problem with it:

| Line | Runs | |
|---|---|---|
| `0 7 1,16 * *` | full sweep on the 1st and 16th | **twice a month** |
| `0 7 * * 6` | `--fast` on Saturdays | weekly |
| `0 4 1 1 *` | `--compact` on 1 January | yearly |
| `*/5 * * * *` | the push sender | leave alone |

`date` says this VM is on **UTC**, so `0 7` is 07:00 UTC, 10:00 in Nairobi.

The change: the full sweep moves from twice a month to weekly, and the fast
pass from weekly to daily. Everything else about those lines (the environment
file, `/usr/bin/python3`, `run.log`) stays exactly as it is.

```bash
ssh $K $V "sudo crontab -u kpulse -l | grep -v kenya_pulse.py | {
  cat
  echo '20 15 * * *  cd /home/bgkaranja/kenya-pulse && set -a && . /home/bgkaranja/secrets/kenya-pulse.env && set +a && /usr/bin/python3 kenya_pulse.py --fast >> /home/bgkaranja/kenya-pulse/run.log 2>&1'
  echo '40 15 * * 1  cd /home/bgkaranja/kenya-pulse && set -a && . /home/bgkaranja/secrets/kenya-pulse.env && set +a && /usr/bin/python3 kenya_pulse.py >> /home/bgkaranja/kenya-pulse/run.log 2>&1'
  echo '5 3 1 * *    cd /home/bgkaranja/kenya-pulse && set -a && . /home/bgkaranja/secrets/kenya-pulse.env && set +a && /usr/bin/python3 kenya_pulse.py --compact >> /home/bgkaranja/kenya-pulse/run.log 2>&1'
} | sudo crontab -u kpulse -"
```

- **Daily, 15:20 UTC** (18:20 Nairobi), `--fast`. Evening in Nairobi, so the
  day's CBK and NSE figures are published before it runs.
- **Mondays, 15:40 UTC**, the full sweep.
- **1st of the month, 03:05 UTC**, `--compact`: monthly rather than the
  previous once a year.

Absolute paths, not `~`: cron runs this as `kpulse`, whose home is not
`/home/bgkaranja`, so a tilde would resolve somewhere else entirely. The
existing lines already do this and the new ones match them.

`grep -v kenya_pulse.py` strips the three old collector lines and leaves the
push sender, which names `push_server.py`. Safe to run twice.

### Confirm

```bash
ssh $K $V "sudo crontab -u kpulse -l | grep -v '^#'"
```

**You should see** four lines: three collector, one push. Not seven: if you
see seven, the old ones were not stripped and you now have two schedules
writing the same files. Re-run the block above.

Then force one pass and watch it land:

```bash
kp --fast | tail -5
ssh $K $V "sudo tail -5 /home/bgkaranja/kenya-pulse/run.log"
```

### Stop run.log growing for ever

A run prints about 2.5 KB. Daily, that is roughly a megabyte a year with
nothing bounding it, and `push.log` has the same problem.

```bash
ssh $K $V "sudo tee /etc/logrotate.d/kenya-pulse > /dev/null" <<'CONF'
/home/bgkaranja/kenya-pulse/run.log /home/bgkaranja/kenya-pulse/push.log {
    weekly
    rotate 4
    compress
    missingok
    notifempty
    copytruncate
    su kpulse kpulse
    create 0644 kpulse kpulse
}
CONF
ssh $K $V "sudo logrotate -d /etc/logrotate.d/kenya-pulse 2>&1 | tail -6"
```

`su kpulse kpulse` and `create` matter: the files belong to the service
account, and logrotate must not hand them to root on the first rotation.

### What it costs

| | |
|---|---|
| History rows | 1.1 KB each · 417 runs a year · **436 KB a year**, from 25 KB |
| Older than two years | archived gzipped by `--compact`, now monthly |
| `data.json` | 16 KB, overwritten each run, never appended |
| `run.log` | ~2.5 KB a run, held to four compressed weeks |
| Memory | one Python process, 15 seconds a day and 3 minutes a week |
| Supabase | untouched |

### What this fixes, and what it does not

Collecting more often fixes a figure that moves faster than you were looking.
It does **nothing** for a figure whose publisher has stopped: asking a source
frozen on 16 July five times a day returns the same number five times a day.
`kp --sources` tells the two apart, and marks the second `SOURCE IS STALE`.

### Why the charts do not get worse

History is one row per run, so a monthly figure sampled daily would have drawn
two dozen identical points: a flat line about a series that moves every month.
The collector stores the levels a figure has taken rather than the times it was
looked at, so a sparkline reads the same whatever the schedule.

The mixed schedule is safe for the slow series too. A `--fast` row omits the
indicators it does not collect, and `score()` skips absent keys rather than
reading them as gaps, so an annual figure's history and prior are built only
from the full runs that carry it. Checked in `tests/collector_test.py`.

## A7 · Rollback, tested not assumed

```bash
ssh $K $V "cd ~/kenya-pulse && cp public/data.json public/data.json.last"
```

To roll back: `cp public/data.json.last public/data.json`. One command, under a
second, no downtime: Caddy serves whatever file is there.

---

# PART B · The app

Build from the same clean checkout Part A and C1 use. Copying single files out
of `~/Downloads` was how this used to work, and it shipped a stale bundle
without saying so: the copy covered `App.jsx` and `vite.config.js`, so anything
else that changed was silently left behind, and a build from a tree that is not
a checkout has no version to name.

`.vercel/` holds the project link and is deliberately not in git. Carry it over
once, from wherever you last deployed; after that the checkout deploys to the
same project and the same alias on its own.

```bash
. ~/.kenya-pulse-env
[ -d $SRC ] && git -C $SRC pull -q || git clone https://github.com/bgachichio/kenya-pulse $SRC
[ -d $SRC/app/.vercel ] || cp -r ~/kenya-pulse/kenya-pulse-app/.vercel $SRC/app/.vercel

cd $SRC/app
git fetch -q origin main
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] \
  && echo "on origin/main: $(git log --oneline -1)" \
  || echo "STALE - not on origin/main, stop and re-pull"
npm ci
npm run build
```

**You should see** `on origin/main: <the commit you expect to ship>`, then
a `PWA v<version>` banner (whatever `vite-plugin-pwa` is pinned to - the
number itself is not worth checking, only that it prints) with `dist/sw.js`
and `dist/manifest.webmanifest`. `wc -l
src/App.jsx` is not worth checking - it changes every edit, so a fixed number
here goes stale by definition and did exactly that the last time this file
named one.

Check the bundle before it goes out. Its filename is a fresh hash every
build, so nothing here names one - what's checked is that the *content* is
current: the feature this session shipped, and the background colour
design.md specifies, not whatever a previous deploy happened to print.

```bash
ls dist/assets/index-*.js
grep -c "Share briefing" dist/assets/index-*.js
grep -o '"background_color":"[^"]*"' dist/manifest.webmanifest
```

**You should see** one `.js` file, then `1`, then `#F7FAF8`. A `0` on the
second line means the build is older than expected - re-check the first
step's commit against what you meant to ship.

```bash
npx vercel --prod
```

Build stays on the Lenovo. The 1 GB VM OOMs on `npm install`.

**Rollback:** `npx vercel rollback`: instant, atomic.

The old `~/kenya-pulse/kenya-pulse-app` is not a checkout and never was, so
`git pull` in it fails with *not a git repository*. Leave it in place: it is
where `.vercel` comes from, and it may hold untracked files, but do not build
from it again.

## On the Pixel

Open `https://kenya-pulse-app.vercel.app`, pull to refresh twice.

| Check | Expect |
|---|---|
| Header icons | Drawn sun and gear, not emoji |
| Tap targets | Icon buttons and the settings switch all 44px |
| Pulse | No core inflation, no private credit growth, no reserves, cover, debt service or REPO rate. 182-day, 364-day, discount window, NSE 25, EUR, GBP all present |
| Edge | Ten rungs, infra bonds ~11.77%, no OLD badges |
| Chain | Five links: policy → overnight → 91-day → lending → GDP |
| Trends | 24 bars, y-axis, both year labels |

---

# GATE VERDICT

```
VERDICT: APPROVE-WITH-PATCH  (patches applied below)
DELTA-4: 4, replaces a typed lane that overstated five of ten ladder rungs

THREE QUESTIONS
  Necessary?  Yes. Deleted, there is no after-tax real-return ranking for
              Kenyan instruments anywhere. The ladder is the product.
  This way?   Considered a database and a served API. Rejected: 25 years of
              history is 1.8 MB, and a daemon costs a port, a backup policy
              and an upgrade path to store it.
  This long?  Full run 40s against a 30s floor; IMF answers in 9s and is
              already parallelised. Fast run 2s. Build 4s. Within budget.
```

## Findings, and what was done

| Sev | Finding | Action |
|---|---|---|
| **S0** | Four live credentials in `building/SKILL.md`, in a GitHub repo | **Rotate now.** Outside this codebase; cannot patch it for you |
| S2 | Runtime deps unpinned: G3 auto-fail | `requirements.txt` with three pinned versions |
| S2 | Three `except: pass` swallowing errors silently | Two now report a count; one narrowed to the three exceptions actually expected |
| S2 | Font weights 700 and 800: design skill bans ≥700 | All 16 reduced to 600 |
| S2 | Emoji used as icons (☀ ☾ ◐ ⚙ ✕): banned pattern | Replaced with drawn SVG carrying `aria-label` |
| S2 | Icon buttons 34×34 and switch 31px: below the 44px floor | Both now 44px; the switch keeps its 31px visual on a 44px hit area |
| S2 | Break marker animated `left`; vitals animated `height` | Marker position is data, not motion; animation deleted. Vitals now animate opacity and transform only |
| S3 | No `prefers-reduced-transparency` handling | Added; the sheet veil goes opaque |
| S3 | One bare `px` font size | Quoted |
| S3 | `main()` 162 lines against a 50-line limit | `gather()` extracted: all network in one function, no state. Remainder is a linear pipeline threading eleven values; splitting further would trade readability for a line count |

## Entropy ledger

```
Removed:   2 indicators (core, credit) and everything that depended on them:
           1 chain link, 1 relationship, 2 sheet rows, ~1.1 KB of collector
           and ~3.5 KB of app source
           1 animation that could not be justified in a sentence
Hardened:  3 dependencies pinned · pre-commit with gitleaks, ruff, private-key
           detection · 3 silent failure paths now report · icons carry
           accessible names · tap targets meet the 44px floor
Saved:     4 typed figures a month that were each overstating the ladder;
           roughly 5 minutes monthly, and one class of silent error removed
```

## What I checked, and what I assumed

**Checked:** `pyflakes` clean. 209 app assertions across nine suites. 10 of 10
APIs reachable, live. Every collector mode timed. Zero-entry verified with an
empty `manual.json`. Rendered through headless Chrome at 412×915. No credentials
in the deliverable.

**Assumed, not verified:** `gitleaks`, `semgrep`, `osv-scanner` and `grype` are
not installed here, so I ran regex and `pyflakes` instead. Run the real scanners
on the VM before pushing. No restore drill has been performed on the VM in this
session.

---

# PART C · The daily notification

New in this version, and the only part of Kenya Pulse with a server behind it.

**Why.** A timer inside the page only runs while the page is open, which is the
one moment a reminder is worthless. Web push is the only way a browser hears
anything while it is closed, and web push needs a sender. `push_server.py` is
that sender: an API the app subscribes to, and a cron pass that does the
sending. It runs beside the collector on the same VM.

**What a device hands over:** the push endpoint the browser mints, the two keys
that encrypt to it, a time, a set of days, and a timezone name. No account, no
identifier, nothing naming the person. Switching the toggle off deletes the
record at both ends.

## C1 · Ship the files

Take the files from a clean checkout rather than a download folder: there is
no ambiguity about which version you are shipping.

Keep the checkout somewhere that survives a reboot (`/tmp` is cleared), and a
missing clone makes every `scp` below fail silently enough to be confusing.

`~/kenya-pulse` on the VM belongs to `kpulse` (A1), not `bgkaranja`, so - same
as the collector - this is a copy into `/tmp`, then an `install` into place:

```bash
SRC=~/kenya-pulse-src
[ -d $SRC ] && git -C $SRC pull -q || git clone --depth 1 https://github.com/bgachichio/kenya-pulse $SRC

scp $K $SRC/push_server.py $SRC/requirements-push.txt $V:/tmp/
ssh $K $V "sudo install -o kpulse -g kpulse -m 644 /tmp/push_server.py /tmp/requirements-push.txt ~/kenya-pulse/ && \
           rm -f /tmp/push_server.py /tmp/requirements-push.txt && \
           sudo wc -l ~/kenya-pulse/push_server.py"
```

**You should see** the line count of what you just copied. A plain `scp`
straight into `~/kenya-pulse/` fails with *Permission denied* - that is this,
not a broken clone.

Debian 12 refuses system-wide `pip install` (PEP 668, "externally-managed
environment"), so the service gets its own virtual environment. This keeps the
push dependencies away from the collector's, which is worth having anyway.

```bash
ssh $K $V "sudo apt-get install -y python3-venv"
ssh $K $V "cd ~/kenya-pulse && python3 -m venv .venv-push \
  && .venv-push/bin/pip install -q -r requirements-push.txt \
  && .venv-push/bin/python -c 'import fastapi, pywebpush; print(\"deps ok\")'"
```

**You should see** `deps ok`.

## C2 · Make the keys, once, and never in the repo

VAPID is how a push service knows the sender is you. The private half is a
credential: it never enters source, a prompt, or a screenshot.

```bash
ssh $K $V "cd ~/kenya-pulse && .venv-push/bin/python push_server.py --genkeys ~/secrets/kenya-pulse-push.env"
```

**You should see** one line: `Wrote /home/…/secrets/kenya-pulse-push.env (mode
600)` and the **public** key. Only the public half is ever printed: the app
fetches it at runtime, so nothing needs rebuilding when it rotates.

Edit `KP_VAPID_SUBJECT` in that file if you want a different contact address;
push services use it to reach you when something is wrong.

## C3 · Run the API under systemd

```bash
ssh $K $V "sudo tee /etc/systemd/system/kenya-pulse-push.service > /dev/null" <<'UNIT'
[Unit]
Description=Kenya Pulse push API
After=network-online.target

[Service]
User=bgkaranja
WorkingDirectory=/home/bgkaranja/kenya-pulse
EnvironmentFile=/home/bgkaranja/secrets/kenya-pulse-push.env
ExecStart=/home/bgkaranja/kenya-pulse/.venv-push/bin/python push_server.py --serve --port 8100
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=/home/bgkaranja/kenya-pulse
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX

[Install]
WantedBy=multi-user.target
UNIT

ssh $K $V "sudo systemctl daemon-reload && sudo systemctl enable --now kenya-pulse-push"
ssh $K $V "curl -s http://127.0.0.1:8100/health"
```

**You should see** `{"ok":true,"subscriptions":0}`.

If systemd reports *failed because of unavailable resources or another system
error*, it could not find something the unit names: almost always the env file
from C2 or the venv from C1. `systemctl status kenya-pulse-push -l` names it.

It binds `127.0.0.1` only. Caddy is the single thing on this box that faces the
internet: check with `sudo ss -tulpn | grep 8100` and expect `127.0.0.1:8100`.

## C4 · Publish it through Caddy

This goes **inside the `gachichio.org { … }` block of
`/etc/caddy/Caddyfile`** - it is configuration, not a shell command.
`handle_path` strips the prefix on the way through, so the service sees
`/health` rather than `/pulse/push/health`.

```caddy
	handle_path /pulse/push/* {
		reverse_proxy 127.0.0.1:8100
	}
```

Edit it with `sudo nano /etc/caddy/Caddyfile`, or insert it in place: the
validate step below is what makes either safe:

```bash
ssh $K $V "sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak"
ssh $K $V "sudo python3 /dev/stdin" <<'EDIT'
import re, pathlib, sys
p = pathlib.Path("/etc/caddy/Caddyfile"); s = p.read_text()
if "8100" in s:
    sys.exit("already routed")
m = re.search(r"^\s*gachichio\.org[^\n{]*\{[^\n]*$", s, re.M)
if not m:
    sys.exit("could not find the gachichio.org site block, edit by hand")
p.write_text(s[:m.end()] + "\n\thandle_path /pulse/push/* {\n\t\treverse_proxy 127.0.0.1:8100\n\t}\n" + s[m.end():])
print("inserted")
EDIT
```

If `caddy validate` fails, put the backup back before reloading anything:
`sudo cp /etc/caddy/Caddyfile.bak /etc/caddy/Caddyfile`. Caddy serves
gachichio.org, the data feed and this service, so it is the one file on the box
worth backing up before touching.

```bash
ssh $K $V "sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy"
curl -s https://gachichio.org/pulse/push/health
```

**You should see** the same `{"ok":true,…}`, now over TLS.

## C5 · Send on a schedule

**The push service runs as `kpulse` (C3's unit), same as the collector (A1), so
the cron entry has to live in `kpulse`'s crontab, not yours** - a plain
`crontab -l | ... | crontab -` writes to `bgkaranja`'s own crontab and the job
never runs as the right user. And cron gives every job an empty `$HOME`, so `~`
inside the entry itself resolves unpredictably - spell out the absolute path:

```bash
ssh $K $V "sudo crontab -u kpulse -l 2>/dev/null | { cat; echo '*/5 * * * * cd /home/bgkaranja/kenya-pulse && set -a && . /home/bgkaranja/secrets/kenya-pulse-push.env && set +a && /home/bgkaranja/kenya-pulse/.venv-push/bin/python push_server.py --send-due >> /home/bgkaranja/kenya-pulse/push.log 2>&1'; } | sudo crontab -u kpulse -"
```

Every five minutes it checks each subscription against **that device's own**
local time and sends only where the chosen minute has arrived. Five rather than
fifteen because the gap is how late a briefing can be: a run every quarter hour
means a 08:00 notification can arrive at 08:14, which reads as broken. A device is sent
to at most once a day. A briefing more than three hours late is dropped rather
than buzzing a phone at bedtime about this morning.

```bash
ssh $K $V "sudo -u kpulse bash -c 'cd /home/bgkaranja/kenya-pulse && set -a && . /home/bgkaranja/secrets/kenya-pulse-push.env && set +a && .venv-push/bin/python push_server.py --send-due'"
```

**You should see** `{"sent": 0, "failed": 0, "dropped": 0, "skipped": 0}` before
anyone has subscribed.

## C6 · Prove it on a real phone

The one part no test on a build machine can do, and the only evidence that the
whole chain (device, Google or Apple, this VM) actually carries a message.
`--test-send` fires immediately, ignoring the schedule, and deliberately does
not consume the day's real send. It needs the same `sudo -u kpulse` as C5 - run
it as plain `bgkaranja` and it dies with `PermissionError` on
`push-subscriptions.lock`, which is `kpulse`-owned (found 2026-12-19):

```bash
ssh $K $V "sudo -u kpulse bash -c 'cd /home/bgkaranja/kenya-pulse && set -a && . /home/bgkaranja/secrets/kenya-pulse-push.env && KP_HOME=\$PWD KP_PUSH_STORE=\$PWD/push-subscriptions.json KP_DATA_JSON=\$PWD/public/data.json PYTHONPATH=/opt/kenya-pulse/current/vendor PYTHONDONTWRITEBYTECODE=1 && set +a && /usr/bin/python3 /opt/kenya-pulse/current/push_server.py --test-send'"
```

It goes to every subscriber, not only to you. After a `rollback`, use
`.venv-push/bin/python push_server.py --test-send` in the data folder instead:
the command above tests the package, and that one tests the old copy.

Ten minutes, both handsets.

**Android (Pixel, Chrome):**

| Step | Expect |
|---|---|
| Open the app, Settings → Daily briefing → on | The browser asks; allow it |
| | The line "Scheduled. It arrives whether the app is open or not." |
| `ssh $K $V "sudo -u kpulse bash -c 'cd /home/bgkaranja/kenya-pulse && .venv-push/bin/python push_server.py --list'"` | one subscription, your time and days |
| Set the time to two minutes ahead, **close the app entirely** (swipe it away) | |
| Wait for the cron pass, or run `--send-due` by hand | The notification arrives with the app closed |
| Tap it | The app opens on the **Edge** tab, at the briefing |
| Toggle off, then `--list` | zero subscriptions |

**iPhone (Safari, iOS 16.4 or newer):**

| Step | Expect |
|---|---|
| Open the app in Safari, Settings → Daily notification | "Add Kenya Pulse to your home screen first" |
| Share → **Add to Home Screen**, then open it from the icon | The toggle now appears |
| Turn it on | iOS asks; allow it |
| Set a time two minutes ahead and **close the app** | |
| Run `--send-due` | The notification arrives |
| Tap it | The installed app opens on the briefing |

iOS delivers web push **only** to a home-screen app: in a Safari tab there is
no push at all, which is why the app says so rather than offering a toggle that
could not work. iOS may also delay a push by a few minutes when the phone is
idle; that is Apple's power management, not the schedule.

## C7 · Rollback

The push service is separate from the app and the feed. Stopping it stops
notifications and nothing else:

```bash
ssh $K $V "sudo systemctl stop kenya-pulse-push"     # API down, app unaffected
ssh $K $V "sudo crontab -u kpulse -l | grep -v send-due | sudo crontab -u kpulse -" # stop sending
```

Subscriptions survive in `~/kenya-pulse/push-subscriptions.json` (mode 600).
Deleting that file unsubscribes everyone; they would each have to switch the
toggle on again.

## C8 · Starting the schedule afresh

To clear every stored schedule and begin again; the store is one file, so
this is one command:

```bash
ssh $K $V "sudo -u kpulse bash -c 'cd /home/bgkaranja/kenya-pulse && .venv-push/bin/python push_server.py --forget \"\"'"
ssh $K $V "sudo -u kpulse bash -c 'cd /home/bgkaranja/kenya-pulse && .venv-push/bin/python push_server.py --why'"
```

`--forget ''` matches every endpoint. Expect `Nothing is subscribed`. Each
device then switches its toggle off and on again to re-register; nothing else
is needed, and no key changes.

To drop one device rather than all, give it a fragment of its endpoint from
`--why`:

```bash
ssh $K $V "sudo -u kpulse bash -c 'cd /home/bgkaranja/kenya-pulse && .venv-push/bin/python push_server.py --forget 5Xc_15p2'"
```

## C9 · What it costs

Measured, not estimated:

| | |
|---|---|
| One `--send-due` pass | ~300 ms, 49 MB peak, freed on exit |
| 288 passes a day (`*/5`) | ~86 s of CPU, 0.10% of one core |
| The API under systemd | one idle uvicorn worker, resident |
| `push-subscriptions.json` | a few hundred bytes per device |
| `push.log` | only written when something is sent or fails |

The sender is a process that starts, reads a small file and exits; it holds
nothing between runs. The log stays quiet deliberately: a line every five
minutes saying "nothing happened" is a file that grows for ever and tells you
nothing, so `--send-due` prints only when it sent, failed or dropped. Ask
`--why` for the current state instead.

## C10 · Living with it

```bash
ssh $K $V "sudo -u kpulse bash -c 'cd /home/bgkaranja/kenya-pulse && .venv-push/bin/python push_server.py --list'"      # who is subscribed, and when
ssh $K $V "tail -20 ~/kenya-pulse/push.log"                # what each pass did
```

A device that has uninstalled the app answers `410 Gone`; the sender drops it on
the spot. Three failures of any other kind drop it too. The store needs no
tending.

---

# PART D · Move the code into one package that updates itself

**What changes.** The code and the schedule move to `/opt/kenya-pulse` and
systemd. After that, a push to `main` that passes every test, including a full
install and rollback on a stand-in VM, is live within the hour or so. Nothing is
built on the VM or the laptop.

**What does not change.** The readings, subscribers, typed figures and secrets
stay where they are. So do Caddy, port 8100, every public address, and the app
on Vercel.

## D1 · Before

Deploy the current collector first (A1), so that the version you can go back to
is a good one. Then check that a package is waiting:

```bash
curl -sL https://github.com/bgachichio/kenya-pulse/releases/latest/download/manifest.json
```

**You should see** a `run` number, and a `sha` that matches
`git -C $SRC rev-parse HEAD`.

## D2 · Install

```bash
cd $SRC && ssh $K $V "rm -rf ~/kp-deploy" && scp -rq $K deploy $V:kp-deploy
ssh -t $K $V "sudo bash ~/kp-deploy/install.sh install"
```

It checks first and changes nothing if a check fails. If anything goes wrong
after that, a dropped connection included, it puts the old service and crontab
back by itself. The push API is away for about two seconds.

**You should see** `installed <run>-<sha> with N subscriber(s)`, the same N as
before, and five timers. Then replace the `kp` helper and look at the sources:

```bash
rm ~/.kenya-pulse-env      # then run the block in section 0 again
kp --sources
```

## D3 · Look at it, stop it, go back

```bash
ssh $K $V "sudo /usr/local/lib/kenya-pulse/install.sh status"      # release, health, feed, timers
ssh $K $V "sudo journalctl -u kenya-pulse-update -n 20 --no-pager" # what the updater did
ssh $K $V "sudo touch /opt/kenya-pulse/HOLD"                       # stop updates; remove the file to resume
ssh $K $V "sudo /usr/local/lib/kenya-pulse/install.sh rollback"    # the old unit and cron lines, seconds
ssh $K $V "sudo /usr/local/lib/kenya-pulse/install.sh uninstall"   # the same, and removes the package
```

To undo one bad change, revert it on `main`: the next package replaces it. A
package that does not start is refused by itself, and the one before it keeps
serving.

## D4 · What it guards against, and what it does not

| If this happens | Then |
|---|---|
| A package will not load or start | The updater returns to the last good one, never tries it again, and the unit fails, which vmwatch reports |
| GitHub is away | Nothing for a day, then the unit fails and vmwatch reports it |
| The VM restarts half way | The next run finishes the switch |
| The collector is broken into through a page it reads | It can write only its own data folder. It cannot change the code, see the secrets folder or the rest of `/home`, or use more than 260 MB |
| The updater is broken into | It can change Kenya Pulse's code, and can read neither subscribers nor secrets |
| **Your GitHub account is taken over** | **The attacker's code runs on the VM as `kpulse`, inside those same limits, within the hour.** Two-factor on GitHub is the control |

`deploy/update.py`, `deploy/install.sh` and the unit files are put in place by
root, once, and do not update themselves. After changing one of them, run
`rollback`, then D2 again.

---

# Living with it

- **Most weeks, nothing.** It collects daily, in full on Mondays; Telegram speaks
  when something moves or a figure is overdue, once, then weekly.
- **Optionally:** debt to GDP in `manual.json` (A2).
- **Watch the relationships.** All six read *judged* today. After 24 logged runs
  they become *measured*, computed from what this system has actually seen.

```bash
ssh $K $V "tail -20 ~/kenya-pulse/run.log"
```

---

## NEXT HIGH-IMPACT STEP

Rotate the four keys in `building/SKILL.md`, then run
`gitleaks detect --source . --log-opts="--all"` on your skills repo to see
whether anything else is already public. Under thirty minutes.

---

Made with ❤️ by [Brian Gachichio](https://gachichio.org)
