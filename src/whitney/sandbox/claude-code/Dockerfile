# Sandbox image for running Claude Code under Inspect, as ../Dockerfile is for Kilo.
# Claude Code and the base image are pinned so results are comparable across runs;
# bump deliberately (update the digest with the tag, from `docker pull`).
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e

ARG CLAUDE_CODE_VERSION=2.1.358

# curl isn't needed by Claude Code. It is here so an agent asked to fetch a page gets curl's own
# "Could not resolve host", which shows the missing network, and not "command not found".
# Nor is jq. It is here for a project's own scripts: many Claude Code hooks read their input with it.
# The rest is what an agent is likely to run, as in Kilo's image.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      git ca-certificates python3 ripgrep curl jq make python-is-python3 python3-pytest \
 && rm -rf /var/lib/apt/lists/*

# As in Kilo's image: without it, grep and sort see each byte of an accented letter as a character.
ENV LANG=C.UTF-8

RUN git config --system user.name "Eval Agent" \
 && git config --system user.email "agent@example.invalid" \
 && git config --system init.defaultBranch main \
 && mkdir -p /workspace /opt/claude \
 && chown node:node /workspace /opt/claude

# As Kilo's image: npm's install scripts run as the unprivileged user, and root then takes
# the folder back, so an agent can't change Claude Code while it runs.
USER node
# As in Kilo's image: a large download, so npm gets longer than its usual 5 minutes for a slow connection.
RUN npm install -g --prefix /opt/claude --fetch-timeout=900000 --fetch-retries=5 "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force
USER root
RUN chown -R root:root /opt/claude \
 && ln -s /opt/claude/bin/claude /usr/local/bin/claude \
 && claude --version

# Claude Code and its tools run as the unprivileged user, as Kilo's do.
USER node
WORKDIR /workspace
CMD ["sleep", "infinity"]
