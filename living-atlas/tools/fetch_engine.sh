#!/usr/bin/env bash
# Download the pinned Godot editor/game binary into .tools/ (about 74 MB).
# The engine is a build tool here, not part of the source. It is git-ignored.
#
# The zip is checked against a pinned SHA256. To move to another engine version,
# change VERSION and NAME, download the zip once, run `sha256sum` on it, and put
# the value in GODOT_SHA256 below (or pass GODOT_SHA256=... for one run).
set -eu
cd "$(dirname "$0")/.."
VERSION="4.7.2-stable"
NAME="Godot_v${VERSION}_linux.x86_64"
URL="https://github.com/godotengine/godot/releases/download/${VERSION}/${NAME}.zip"
GODOT_SHA256="${GODOT_SHA256:-cadd3204e728a35d3f13adb7fd0d7902636b79f6b95c40c265eb73b6c35329e4}"

if [ -x ".tools/${NAME}" ]; then
  echo "engine already present: $(.tools/${NAME} --version 2>/dev/null || true)"
  exit 0
fi

hash_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    echo "no sha256 tool found; install coreutils (sha256sum)" >&2
    return 1
  fi
}

mkdir -p .tools
echo "downloading ${URL}"
curl -fL --retry 3 -o .tools/godot.zip "${URL}"
actual="$(hash_file .tools/godot.zip)" || { rm -f .tools/godot.zip; exit 1; }
if [ "$actual" != "$GODOT_SHA256" ]; then
  rm -f .tools/godot.zip
  echo "checksum mismatch for the engine download." >&2
  echo "expected: $GODOT_SHA256" >&2
  echo "actual:   $actual" >&2
  echo "The release file may have changed. Download it once, check the hash, and" >&2
  echo "set GODOT_SHA256 to the value you trust." >&2
  exit 1
fi
unzip -o -q .tools/godot.zip -d .tools
chmod +x ".tools/${NAME}"
rm -f .tools/godot.zip
".tools/${NAME}" --version | tee .tools/version.txt
