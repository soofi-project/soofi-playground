#!/bin/bash
# Entrypoint of the Pi image: links the tracked provider config and the
# soofi-pi-guard extension (mounted read-only at /soofi) into Pi's agent
# directory, which lives in the gitignored pi/home, then starts Pi on
# Soofi-S. Arguments are passed through: `scripts/pi.sh -p "..."`.
set -euo pipefail

agent_dir="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"
mkdir -p "$agent_dir/extensions"
ln -sfn /soofi/models.json "$agent_dir/models.json"
ln -sfn /soofi/soofi-pi-guard.ts "$agent_dir/extensions/soofi-pi-guard.ts"

exec pi --provider soofi --model "Soofi-S (Agent Backend)" "$@"
