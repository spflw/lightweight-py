#!/bin/sh
# Build the lightweight Python edition from this source checkout.
set -eu
cd "$(dirname "$0")/.."

build_one() {
  name="$1"
  edition="python/$name"
  uv run --with pyinstaller pyinstaller --noconfirm --clean --onefile --name "$name" \
    --distpath "$edition/dist" --workpath "$edition/build" --specpath "$edition/build" \
    --collect-all freehand --collect-all anthropic --collect-all prompt_toolkit --collect-all rich \
    --hidden-import freehand.terminal_child \
    --hidden-import freehand.acp_mcp \
    --hidden-import freehand.__main__ \
    "$edition/entry.py"
}

case "$#:${1-}" in
  0:) build_one lightweight ;;
  1:lightweight) build_one "$1" ;;
  *) printf 'Usage: %s [lightweight]\n' "$0" >&2; exit 2 ;;
esac
