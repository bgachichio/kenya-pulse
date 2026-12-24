#!/usr/bin/env bash
# package.sh OUT RUN SHA - one tarball holding everything the VM runs, and the manifest that describes it.
# Built by CI after the tests pass. The VM never runs pip, npm or a compiler.
set -euo pipefail
out=$1 run=$2 sha=$3
root=$(cd "$(dirname "$0")/.." && pwd)
label="$run-${sha:0:7}"
stage=$(mktemp -d); trap 'rm -rf "$stage"' EXIT

cp "$root/kenya_pulse.py" "$root/push_server.py" "$stage/"
echo "$label" > "$stage/RELEASE"
# Wheels for the VM's Python (Debian 12: 3.11), never for whatever this machine runs.
python3 -m pip install -q --disable-pip-version-check --root-user-action=ignore --no-compile --only-binary=:all: \
  --python-version 3.11 --implementation cp \
  --platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux_2_34_x86_64 \
  --target "$stage/vendor" -r "$root/requirements.txt" -r "$root/requirements-push.txt"
rm -rf "$stage/vendor/bin"
# bs4's CSS selectors, which nothing here uses. Every release that Debian 12's Python 3.11.2 can run has open advisories
# (GHSA-6655-6qjp-jx7x, GHSA-mmhr-3c5m-f64f), so it is left out rather than shipped. bs4 works without it.
rm -rf "$stage"/vendor/soupsieve*
python3 -I - "$stage/vendor" "$root"/requirements{,-push}.txt <<'PY'
import importlib.metadata as md, re, sys
name = lambda n: re.sub(r"[-_.]+", "-", n).lower()
have = {name(d.metadata["Name"]): d.version for d in md.distributions(path=[sys.argv[1]])}
pins = dict((name(l.split("==")[0]), l.split("==")[1].strip()) for f in sys.argv[2:] for l in open(f) if re.match(r"[\w.-]+==", l))
if have != pins:
    sys.exit(f"package and pins differ: {sorted(set(have.items()) ^ set(pins.items()))}")
PY

mkdir -p "$out"
file="kenya-pulse-$label.tar.gz"
tar -C "$stage" --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -cf - . | gzip -n > "$out/$file"
python3 - "$out" "$file" "$run" "$sha" <<'PY'
import hashlib, json, pathlib, sys
out, name, run, sha = sys.argv[1:]
blob = (pathlib.Path(out) / name).read_bytes()
(pathlib.Path(out) / "manifest.json").write_text(json.dumps(
    {"run": int(run), "sha": sha, "file": name, "size": len(blob),
     "sha256": hashlib.sha256(blob).hexdigest()}, indent=1) + "\n")
PY
du -h "$out/$file"
