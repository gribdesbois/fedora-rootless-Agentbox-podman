
ARG FEDORA_VERSION=45

FROM docker.io/library/fedora:${FEDORA_VERSION}

ENV container=podman

RUN dnf -y install \
    ca-certificates \
    curl \
    findutils \
    gcc \
    gcc-c++ \
    git \
    jq \
    make \
    nodejs \
    npm \
    openssl \
    procps-ng \
    python3 \
    python3-pip \
    shadow-utils \
    wget \
    && dnf clean all \
    && rm -rf /var/cache/dnf

RUN groupadd --gid 10001 agent \
    && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash agent \
    && chown -R 10001:10001 /home/agent

ENV HOME=/home/agent \
    PATH=/home/agent/.local/bin:${PATH} \
    npm_config_cache=/home/agent/.npm

RUN npm install --global pnpm@latest \
    && pnpm --version

USER agent

RUN test -w "$HOME" \
    && mkdir -p "$HOME/.cache" \
    && test -w "$HOME/.cache"

WORKDIR /workspace

# Google's documented Linux CLI installation method.
RUN curl -fsSL https://antigravity.google/cli/install.sh | bash

CMD ["/bin/bash"]
