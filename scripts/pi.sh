#!/usr/bin/env bash
# Start Pi, the terminal coding agent, in its container (docker/agents.yml,
# service "pi"), against Soofi-S through LiteLLM. vllm or cpp + litellm must
# already be running. Arguments go to Pi:
#   scripts/pi.sh                      interactive TUI
#   scripts/pi.sh -p "list the files"  one prompt, print the answer, exit
#
# Env (all optional, exported if unset):
#   PI_UID/PI_GID   default: current host user, so files Pi writes stay yours
#   PI_WORKSPACE    default: ./pi/workspace
#
# Builds the image on first use (docker compose run builds a missing image).
set -euo pipefail

# Run from the repo root, where Compose looks for .env.
cd "$(dirname "$0")/.."

# Compose has no fallback defaults (docker/*.yml), so without .env every
# variable is empty and the services start broken.
if [ ! -f .env ]; then
  echo "No .env in $(pwd). Create it first: cp .env.template .env" >&2
  exit 1
fi

export PI_UID="${PI_UID:-$(id -u)}"
export PI_GID="${PI_GID:-$(id -g)}"
export PI_WORKSPACE="${PI_WORKSPACE:-./pi/workspace}"

# Create the bind-mount targets first, or Docker creates them as root.
mkdir -p "$PI_WORKSPACE" pi/home

# No terminal (a pipe, a script, CI): run without a TTY, for `-p` prompts.
tty_flag=""
if [ ! -t 0 ] || [ ! -t 1 ]; then
  tty_flag="-T"
fi

exec docker compose run --rm $tty_flag pi "$@"
