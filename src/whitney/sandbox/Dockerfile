# Sandbox image for running Kilo CLI under Inspect.
# Kilo and the base image are pinned so results are comparable across runs;
# bump deliberately (update the digest with the tag, from `docker pull`).
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e

ARG KILO_VERSION=7.10.0

# Kilo runs its skill, grep and glob tools with ripgrep, and downloads it if it's missing, which it
# can't do here. The rest is what an agent is likely to run, or a project's scripts to call.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      git ca-certificates python3 ripgrep curl jq make python-is-python3 python3-pytest \
 && rm -rf /var/lib/apt/lists/*

# Without it, commands such as grep and sort see each byte of an accented letter as a character.
ENV LANG=C.UTF-8

RUN git config --system user.name "Eval Agent" \
 && git config --system user.email "agent@example.invalid" \
 && git config --system init.defaultBranch main \
 && mkdir -p /workspace /opt/kilo \
 && chown node:node /workspace /opt/kilo

# npm runs the install scripts of Kilo's packages (one links its platform
# binary into place), so it runs as the unprivileged user, into a folder that
# user owns for the install only. Root then takes the folder back, so an agent
# can't change Kilo while it runs.
# Kilo is a large download, so npm gets longer than its usual 5 minutes for a slow connection.
USER node
RUN npm install -g --prefix /opt/kilo --fetch-timeout=900000 --fetch-retries=5 "@kilocode/cli@${KILO_VERSION}" \
 && npm cache clean --force
USER root
RUN chown -R root:root /opt/kilo \
 && ln -s /opt/kilo/bin/kilo /usr/local/bin/kilo \
 && kilo --version

# Kilo and its tools run as the base image's unprivileged user: as root, an
# agent could replace the git the scorer runs, or anything else in the image.
USER node
WORKDIR /workspace
CMD ["sleep", "infinity"]
