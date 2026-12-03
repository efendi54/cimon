#!/usr/bin/env bash

set -euo pipefail

# Pause before the script (and thus an auto-closing terminal) exits, no matter
# how it exits, so quota/other errors stay readable instead of vanishing.
# Skipped when run non-interactively (e.g. from
# cyclic_sync.sh), so it doesn't hang waiting for a
# keypress that will never come.
if [ -z "${CIMON_SYNC_NONINTERACTIVE:-}" ]; then
  trap 'echo; read -n 1 -s -r -p "Press any key to close this window..."; echo' EXIT
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# GH_HOST, GH_OWNER, GH_REPO and STATIC_RUNNER_WORKFLOWS: from the environment or scripts/cimon.env
source "$SCRIPT_DIR/load_env.sh"

: "${GH_HOST:?GH_HOST is not set (see scripts/cimon.env.example)}"
: "${GH_OWNER:?GH_OWNER is not set (see scripts/cimon.env.example)}"
: "${GH_REPO:?GH_REPO is not set (see scripts/cimon.env.example)}"
if [ -z "${STATIC_RUNNER_WORKFLOWS+x}" ] || [ "${#STATIC_RUNNER_WORKFLOWS[@]}" -eq 0 ]; then
  echo "STATIC_RUNNER_WORKFLOWS is not set (see scripts/cimon.env.example)" >&2
  exit 1
fi
workflows=("${STATIC_RUNNER_WORKFLOWS[@]}")

export FROM_DATE="$(date -I)"
export TO_DATE="$(date -I)"
if [ $# -ge 1 ]; then
  export FROM_DATE="$1"
fi
if [ $# -ge 2 ]; then
  export TO_DATE="$2"
fi

for wf in "${workflows[@]}"; do
  rc=0
  # Capture the real exit code via "cmd || rc=$?" rather than "if ! cmd;
  # then rc=$?; fi" -- `$?` right after a negated ("!") condition reflects
  # the *negated* status (always 0 on failure), not cimon's actual exit
  # code, which would make a quota failure here look like a success to any
  # caller (e.g. cyclic_sync.sh) checking this script's
  # own exit status.
  uv run cimon sync --workflow "$wf" --from-date "$FROM_DATE" --to-date "$TO_DATE" --workers 10 || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "cimon sync failed for workflow '$wf' (exit code $rc, likely quota limit reached). Stopping sync." >&2
    exit "$rc"
  fi
done
