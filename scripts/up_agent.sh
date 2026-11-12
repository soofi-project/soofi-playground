#!/usr/bin/env bash
# Local convenience wrapper for the Hermes Agent combo — deliberately NOT the
# .env default (see AGENTS.md: Hermes exposes an unsandboxed, host-terminal
# agent API). Run this instead of typing the env vars every time.
#
# Env (all optional, exported if unset):
#   COMPOSE_PROFILES  default: vllm,litellm,agent
#   MAX_MODEL_LEN     default: 131072 (Hermes hard-refuses <64000)
#   HERMES_UID/GID    default: current host user, so ./hermes stays readable
#   HERMES_WORKSPACE  default: ./hermes/workspace (the terminal's directory)
#
# Anything else (VLLM_MODEL, VLLM_IMAGE, ...) still comes from .env / the
# shell as usual. Extra args are passed through to `docker compose up -d`.
set -euo pipefail

# Run from the repo root, where Compose looks for .env.
cd "$(dirname "$0")/.."

# Compose has no fallback defaults (docker/*.yml), so without .env every
# variable is empty and the services start broken.
if [ ! -f .env ]; then
  echo "No .env in $(pwd). Create it first: cp .env.template .env" >&2
  exit 1
fi

export COMPOSE_PROFILES="${COMPOSE_PROFILES:-vllm,litellm,agent}"
export MAX_MODEL_LEN="${MAX_MODEL_LEN:-131072}"
export HERMES_UID="${HERMES_UID:-$(id -u)}"
export HERMES_GID="${HERMES_GID:-$(id -g)}"
export HERMES_WORKSPACE="${HERMES_WORKSPACE:-./hermes/workspace}"

# Create the bind-mount target before `up`, or Docker creates it as root.
mkdir -p "$HERMES_WORKSPACE"

exec docker compose up -d "$@"
