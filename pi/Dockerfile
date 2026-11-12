# Pi, the coding agent, as a CLIENT of this stack (docker/agents.yml, profile
# "pi"): the whole Pi process runs in this container, so it sees only the
# mounted workspace, not the host. Pi's own recipe (docs/containerization.md
# in the package), pinned, plus the soofi wiring done by soofi-pi.sh.
FROM node:24.22.1-bookworm-slim

# The version soofi-pi-guard was measured with.
ARG PI_VERSION=1.5.0
# Extra Debian packages, e.g. language runtimes so the agent can run the code
# it writes. Fed from .env's PI_EXTRA_PACKAGES.
ARG EXTRA_PACKAGES=""

RUN apt-get update \
 && apt-get install -y --no-install-recommends bash ca-certificates git ripgrep ${EXTRA_PACKAGES} \
 && rm -rf /var/lib/apt/lists/*
RUN npm install -g --ignore-scripts "@earendil-works/pi-coding-agent@${PI_VERSION}"

COPY soofi-pi.sh /usr/local/bin/soofi-pi
WORKDIR /workspace
ENTRYPOINT ["soofi-pi"]
