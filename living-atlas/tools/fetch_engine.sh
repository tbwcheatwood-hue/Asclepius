#!/usr/bin/env bash
# Download the pinned Godot editor/game binary into .tools/ (about 74 MB).
# The engine is a build tool here, not part of the source. It is git-ignored.
set -eu
cd "$(dirname "$0")/.."
VERSION="4.7.2-stable"
NAME="Godot_v${VERSION}_linux.x86_64"
URL="https://github.com/godotengine/godot/releases/download/${VERSION}/${NAME}.zip"

if [ -x ".tools/${NAME}" ]; then
  echo "engine already present: $(.tools/${NAME} --version 2>/dev/null || true)"
  exit 0
fi
mkdir -p .tools
echo "downloading ${URL}"
curl -fL --retry 3 -o .tools/godot.zip "${URL}"
unzip -o -q .tools/godot.zip -d .tools
chmod +x ".tools/${NAME}"
rm -f .tools/godot.zip
".tools/${NAME}" --version | tee .tools/version.txt
