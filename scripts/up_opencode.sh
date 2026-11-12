#!/usr/bin/env bash
# Local convenience wrapper for the opencode combo — the coding-agent twin of
# up_agent.sh, and deliberately NOT the .env default for the same reason:
# opencode executes shell commands and edits files in the mounted workspace.
# MAX_MODEL_LEN is set here too in case a shell or .env lowered it: it must
# fit opencode's ~7,700-token per-turn overhead plus any real conversation.
#
# Env (all optional, exported if unset):
#   COMPOSE_PROFILES    default: vllm,litellm,opencode
#   MAX_MODEL_LEN       default: 131072 (matches opencode/opencode.jsonc's
#                       limit.context, which this file cannot set for you)
#   OPENCODE_UID/GID    default: current host user, so files the agent writes
#                       into the workspace stay yours
#   OPENCODE_WORKSPACE  default: ./opencode/workspace — what the agent may read/write
#
# Anything else (VLLM_MODEL, VLLM_IMAGE, OPENCODE_SERVER_PASSWORD, ...) still
# comes from .env / the shell as usual. Extra args are passed through to
# `docker compose up -d`.
set -euo pipefail

# Run from the repo root, so a relative OPENCODE_WORKSPACE means the same
# thing here as it does to Compose (which resolves it against the project
# directory, not your shell's cwd).
cd "$(dirname "$0")/.."

# Compose has no fallback defaults (docker/*.yml), so without .env every
# variable is empty and the services start broken.
if [ ! -f .env ]; then
  echo "No .env in $(pwd). Create it first: cp .env.template .env" >&2
  exit 1
fi

export COMPOSE_PROFILES="${COMPOSE_PROFILES:-vllm,litellm,opencode}"
export MAX_MODEL_LEN="${MAX_MODEL_LEN:-131072}"
export OPENCODE_UID="${OPENCODE_UID:-$(id -u)}"
export OPENCODE_GID="${OPENCODE_GID:-$(id -g)}"
export OPENCODE_WORKSPACE="${OPENCODE_WORKSPACE:-./opencode/workspace}"

# Create the bind-mount targets before `up`, or Docker creates them as root
# and the container's non-root user cannot write to them.
mkdir -p "$OPENCODE_WORKSPACE" opencode/home

exec docker compose up -d "$@"
