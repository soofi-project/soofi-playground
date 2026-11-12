# opencode, the coding agent, as a CLIENT of this stack (docker/agents.yml
# service "opencode", profile "opencode"). See README "Coding agent: opencode".
#
# Why a derived image at all: the official ghcr.io/anomalyco/opencode image is
# an Alpine minirootfs carrying only the opencode binary plus ripgrep — no
# bash, no git, no curl (verified 2026-09-16 on 1.18.31). opencode's own bash
# tool shells out to /bin/bash, and a coding agent without git is pointless,
# so the three packages below are the whole reason this file exists. Language
# runtimes are a separate, deliberate decision — see the EXTRA_PACKAGES block
# after the RUN.
#
# Pinned like VLLM_IMAGE and the hermes image, for the same reason — this is
# the version the wiring was verified against. `latest` was 1.18.31 as of
# 2026-09-14; the registry also carries 2.0.x tags, which are NOT latest.
# 1.19.5 since 2026-11-09: the version the agent workarounds here were
# measured with.
FROM ghcr.io/anomalyco/opencode:1.19.5

RUN apk add --no-cache bash git ca-certificates

# --- Language runtimes: off by default, opt in via EXTRA_PACKAGES ---------
#
# Opt in to what your workspace needs. They are selectable rather than absent
# because the question comes up every time: the agent cannot RUN the code it
# writes without one. Asked to execute a Python file it reports the
# interpreter missing and degrades gracefully (verified 2026-09-22), but it
# cannot verify its own work, which is most of what a coding agent is for.
#
# The reason they are off by default is layering, not size: bash and git are
# things *opencode itself* structurally needs — its bash tool shells out to
# /bin/bash, and a coding agent without git is pointless. A language runtime
# is something the *workspace* needs, and picking a version here would make
# this serving repo the owner of a toolchain for someone else's project.
# Prefer a runtime in the workspace (a project's own image or devcontainer);
# reach for EXTRA_PACKAGES when that is not worth it.
#
# Measured on this base 2026-09-22 (installed size, currently 28.6 MiB in 36
# packages; versions are whatever the pinned base's Alpine branch carries —
# python3 3.14.7, nodejs 24.18.1, npm 11.12.1 as of that date):
#
#   python3 py3-pip          ->  75.2 MiB   (+47)
#   nodejs npm               ->  99.2 MiB   (+71)
#   both                     -> 144.3 MiB  (+116)
#
# Selected with the EXTRA_PACKAGES build arg, fed from .env's
# OPENCODE_EXTRA_PACKAGES (docker/agents.yml). Empty = none, the default:
#
#   OPENCODE_EXTRA_PACKAGES="python3 py3-pip"
#   OPENCODE_EXTRA_PACKAGES="nodejs npm"
#   OPENCODE_EXTRA_PACKAGES="python3 py3-pip nodejs npm"
#
# Rebuild after changing it: `docker compose build opencode`. The image tag
# does not change with the selection — check with
# `docker exec soofi-opencode python3 --version`.
ARG EXTRA_PACKAGES=""
RUN if [ -n "$EXTRA_PACKAGES" ]; then apk add --no-cache $EXTRA_PACKAGES; fi

# The base image sets ENTRYPOINT ["opencode"], so docker/agents.yml's
# `command:` is just the subcommand ("web", "serve", "run", ...).
