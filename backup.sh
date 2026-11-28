#!/usr/bin/env bash
# Same backup the server zip documents as ./backup.sh.
# The real script lives in scripts/ so a git checkout can run it too.
exec "$(cd "$(dirname "$0")" && pwd)/scripts/backup.sh" "$@"
