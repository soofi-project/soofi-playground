#!/bin/sh
# Start of the openclaw service (docker/agents.yml). Seeds OpenClaw's config
# from the tracked openclaw/openclaw.json (mounted read-only at /soofi) on the
# very first start only, then hands over to the image's own start unchanged:
# docker-entrypoint.mjs runs `openclaw doctor --fix`, then the gateway.
# From the first start on, the config belongs to OpenClaw (doctor rewrites
# it); delete $OPENCLAW_CONFIG_PATH on the host to seed it again.
set -eu

if [ ! -f "$OPENCLAW_CONFIG_PATH" ]; then
  mkdir -p "$(dirname "$OPENCLAW_CONFIG_PATH")"
  cp /soofi/openclaw.json "$OPENCLAW_CONFIG_PATH"
  echo "soofi: seeded $OPENCLAW_CONFIG_PATH from openclaw/openclaw.json"
fi

cd /app
exec node /app/docker-entrypoint.mjs node openclaw.mjs gateway
