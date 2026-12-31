#!/usr/bin/env bash
set -euo pipefail
export KOTLIN_MAIN_KTS_COMPILED_SCRIPTS_CACHE_DIR=""
export RENDER_DIR=${RENDER_DIR:-"$PWD/out"}
mkdir -p "$RENDER_DIR/.github/workflows"
file="$RENDER_DIR/.github/workflows/build.yaml"
kotlinr pipeline/build.main.kts "$TARGET"
first=$(sha256sum "$file")
kotlinr pipeline/build.main.kts "$TARGET"
echo "$first" | sha256sum -c -
actionlint "$file"
