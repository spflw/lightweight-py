#!/bin/sh
set -eu
exec "$(dirname "$0")/../../scripts/build-binaries.sh" lightweight "$@"
