#!/usr/bin/env bash
# Sourced by the sync scripts: loads scripts/cimon.env (if present, see cimon.env.example)
# and exports the settings. Variables already set in the environment win.

_cimon_env_file="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/cimon.env"
if [ -f "$_cimon_env_file" ]; then
  set -a
  # shellcheck disable=SC1090
  source "$_cimon_env_file"
  set +a
fi
unset _cimon_env_file
