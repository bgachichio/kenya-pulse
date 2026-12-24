#!/usr/bin/env python3
"""Fetch, check and switch to the newest Kenya Pulse package.

Runs on the VM as kpulse-deploy, hourly, from kenya-pulse-update.service. That
unit calls it three times with a root-owned restart of the push service between:

    stage    download, verify, try-import, then point `current` at it
    verify   ask the restarted service which release it is; if wrong, go back
    finish   after going back, confirm the old one is up, and fail loudly

`pending` exists only while a switch is under way, so a reboot half way through
resumes at verify. A release that failed is never tried again. To stop updates:
touch /opt/kenya-pulse/HOLD. Standard library only: this file is installed once,
by root, and is not part of the package it installs.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("KP_ROOT", "/opt/kenya-pulse"))
BASE = os.environ.get("KP_RELEASES", "https://github.com/bgachichio/kenya-pulse/releases")
HEALTH = os.environ.get("KP_HEALTH", "http://127.0.0.1:8100/health")
CURRENT, PENDING, REJECTED = ROOT / "current", ROOT / "pending", ROOT / "rejected"
CHECKED = ROOT / "checked"
KEEP = 3
MAX_TAR, MAX_TREE, MIN_FREE = 80_000_000, 300_000_000, 1_000_000_000


def say(text):
    print(text, flush=True)


def fetch(url, limit):
    with urllib.request.urlopen(url, timeout=60) as r:
        blob = r.read(limit + 1)
    if len(blob) > limit:
        raise ValueError(f"{url} is larger than {limit} bytes")
    return blob


def manifest():
    m = json.loads(fetch(f"{BASE}/latest/download/manifest.json", 10_000))
    run, sha = m["run"], m["sha"]
    if type(run) is not int or run < 1 or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("manifest: bad run or sha")
    label = f"{run}-{sha[:7]}"
    if m["file"] != f"kenya-pulse-{label}.tar.gz" or not re.fullmatch(r"[0-9a-f]{64}", m["sha256"]):
        raise ValueError("manifest: bad file or sha256")
    return label, run, m


def current_label():
    return os.readlink(CURRENT).rsplit("/", 1)[-1] if CURRENT.is_symlink() else None


def run_of(label):
    return int(label.split("-")[0]) if label else 0


def rejected():
    return REJECTED.read_text().split() if REJECTED.exists() else []


def write(path, text):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def pending():
    """The switch under way, or None. An unreadable note counts as none."""
    try:
        p = json.loads(PENDING.read_text())
        if p["from"] and p["to"]:
            return p
        raise ValueError("incomplete")
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError):
        # Rewritten, not dropped: the restarts that follow then bring the
        # service in line with whatever `current` says.
        say("the note of the last switch is unreadable, checking what is live")
        live = {"from": current_label(), "to": current_label()}
        write(PENDING, json.dumps(live))
        return live


def newest():
    """The manifest, or None when GitHub cannot be reached just now. One missed
    hour is nothing; a day without an answer is a fault worth an alert."""
    try:
        found = manifest()
    except (OSError, ValueError) as e:
        since = time.time() - CHECKED.stat().st_mtime if CHECKED.exists() else 1e9
        if since > 86400:
            raise
        say(f"could not check this time: {type(e).__name__}: {e}")
        return None
    write(CHECKED, "")
    return found


def point_at(label):
    tmp = ROOT / "current.tmp"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(f"releases/{label}")
    os.replace(tmp, CURRENT)


def unpack(blob_path, dest):
    """Plain files and folders only, all inside dest, bounded in size."""
    total = 0
    with tarfile.open(blob_path, "r:gz") as tar:
        for m in tar:
            parts = Path(m.name).parts
            if m.name.startswith("/") or ".." in parts or not (m.isfile() or m.isdir()):
                raise ValueError(f"refused archive member {m.name!r}")
            total += m.size
            if total > MAX_TREE:
                raise ValueError("archive unpacks too large")
            target = dest.joinpath(*parts)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(m) as src, open(target, "xb") as out:
                shutil.copyfileobj(src, out)


def try_import(tree):
    """Load both programs on this machine's Python before trusting them."""
    code = ("import sys; sys.path[:0] = [sys.argv[1], sys.argv[1] + '/vendor']; "
            "import kenya_pulse, push_server, pywebpush; push_server.build_app()")
    with tempfile.TemporaryDirectory() as home:
        done = subprocess.run(["/usr/bin/python3", "-I", "-B", "-c", code, str(tree)],
                              env={"KP_HOME": home}, cwd=home, timeout=120,
                              capture_output=True, text=True)
    if done.returncode < 0:
        raise OSError(f"the import check was killed by signal {-done.returncode}")
    if done.returncode:
        raise ValueError("the package does not load here: " + done.stderr.strip()[-400:])


def stage(switch=True):
    half = pending()
    if half and not half.get("back"):
        point_at(half["to"])
        return say("a switch was interrupted, resuming it")
    if half:   # going back was interrupted: finish that, unless something newer is out
        point_at(half["from"])
    if (ROOT / "HOLD").exists():
        return say("on hold: remove /opt/kenya-pulse/HOLD to resume updates")
    found = newest()
    if not found:
        return
    label, run, m = found
    if run <= run_of(current_label()):
        return say(f"up to date: {current_label()}")
    if label in rejected():
        return say(f"{label} failed here before, waiting for a newer one")
    if shutil.disk_usage(ROOT).free < MIN_FREE:
        raise OSError("under 1 GB free, not updating")

    incoming = ROOT / "incoming"
    shutil.rmtree(incoming, ignore_errors=True)
    incoming.mkdir()
    blob = fetch(f"{BASE}/download/{label}/{m['file']}", MAX_TAR)
    if hashlib.sha256(blob).hexdigest() != m["sha256"]:
        raise ValueError("checksum does not match the manifest")
    (incoming / "package").write_bytes(blob)
    del blob
    tree = incoming / "tree"
    tree.mkdir()
    unpack(incoming / "package", tree)
    if (tree / "RELEASE").read_text().strip() != label:
        raise ValueError("the package is not the release it claims to be")
    try:
        try_import(tree)
    except ValueError:   # its own fault; being killed or timing out is the machine's, and is tried again
        write(REJECTED, "\n".join(rejected() + [label]))
        raise
    final = ROOT / "releases" / label
    shutil.rmtree(final, ignore_errors=True)
    os.replace(tree, final)
    shutil.rmtree(incoming)
    if switch:
        write(PENDING, json.dumps({"from": current_label(), "to": label}))
    point_at(label)
    say(f"staged {label}")


def serving(label, seconds=40):
    end = time.monotonic() + seconds
    seen = "no answer"
    while time.monotonic() < end:
        try:
            seen = json.loads(urllib.request.urlopen(HEALTH, timeout=5).read())
            if seen.get("ok") and seen.get("release") == label:
                return True
        except (OSError, ValueError):
            pass
        time.sleep(1)
    say(f"wanted {label}, last heard: {seen}")
    return False


def verify():
    p = pending()
    if not p or p.get("back"):
        return
    if serving(p["to"]):
        PENDING.unlink()
        prune()
        return say(f"live: {p['to']}")
    write(REJECTED, "\n".join(rejected() + [p["to"]]))
    write(PENDING, json.dumps({**p, "back": True}))
    point_at(p["from"])
    say(f"{p['to']} did not come up, returning to {p['from']}")


def finish():
    p = pending()
    if not p:
        return
    if serving(p["from"]):
        PENDING.unlink()
        raise SystemExit(f"update to {p['to']} failed; {p['from']} is serving again")
    # `pending` stays, so every hour restarts it, checks again and fails again until it answers.
    raise SystemExit(f"update to {p['to']} failed and {p['from']} is NOT ANSWERING EITHER, look now")


def prune():
    """Keep the newest few, and always the one in use."""
    trees = sorted((ROOT / "releases").iterdir(), key=lambda d: run_of(d.name), reverse=True)
    for old in trees[KEEP:]:
        if old.name != current_label():
            shutil.rmtree(old, ignore_errors=True)


if __name__ == "__main__":
    os.umask(0o022)  # code the service account can read and never write
    steps = {"stage": stage, "verify": verify, "finish": finish,
             "bootstrap": lambda: stage(switch=False)}
    steps[sys.argv[1]]()
