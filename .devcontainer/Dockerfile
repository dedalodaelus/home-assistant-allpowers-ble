FROM python:3.14-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d

ARG TARGETARCH

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        ca-certificates \
        curl \
        git \
        make \
        openssh-client \
        unzip \
    && rm -rf /var/lib/apt/lists/*

RUN install -d -m 0755 /usr/share/keyrings \
    && curl --fail --silent --show-error --location \
        https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        --output /tmp/githubcli-archive-keyring.gpg \
    && echo '6084d5d7bd8e288441e0e94fc6275570895da18e6751f70f057485dc2d1a811b  /tmp/githubcli-archive-keyring.gpg' \
        | sha256sum --check --status \
    && install -m 0644 /tmp/githubcli-archive-keyring.gpg \
        /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && architecture="$(dpkg --print-architecture)" \
    && echo "deb [arch=${architecture} signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install --no-install-recommends -y gh=2.106.0 \
    && rm -rf /var/lib/apt/lists/* /tmp/githubcli-archive-keyring.gpg

RUN python -m venv /opt/uv \
    && /opt/uv/bin/python -m pip install --no-cache-dir "uv==0.13.5"

RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) codex_target=x86_64-unknown-linux-musl; codex_sha256=a2342a8f7f68f088be30620ccfe9cb84162c93a6b56177855961cda3ed6be392 ;; \
        arm64) codex_target=aarch64-unknown-linux-musl; codex_sha256=0b99526c185a4425fe96a2214fb7b6a6a7f7c1471883b7afbebe97e15e83e79e ;; \
        *) echo "Unsupported Codex architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    codex_archive="codex-${codex_target}.tar.gz"; \
    curl --fail --silent --show-error --location \
        "https://github.com/openai/codex/releases/download/rust-v0.172.0/${codex_archive}" \
        --output "/tmp/${codex_archive}"; \
    echo "${codex_sha256}  /tmp/${codex_archive}" | sha256sum --check --status; \
    tar -xzf "/tmp/${codex_archive}" -C /tmp; \
    install -m 0755 "/tmp/codex-${codex_target}" /usr/local/bin/codex; \
    rm -f "/tmp/${codex_archive}" "/tmp/codex-${codex_target}"

RUN groupadd --gid 1000 vscode \
    && useradd --uid 1000 --gid vscode --create-home --shell /bin/bash vscode \
    && mkdir -p /home/vscode/.venvs /home/vscode/.codex \
    && chmod 0700 /home/vscode/.codex \
    && chown -R vscode:vscode /home/vscode \
    && printf '\nexport VIRTUAL_ENV=/home/vscode/.venvs/allpowers-test\nexport PATH="$VIRTUAL_ENV/bin:/opt/uv/bin:$PATH"\n' \
        >> /home/vscode/.profile

ENV VIRTUAL_ENV=/home/vscode/.venvs/allpowers-test
ENV PATH="/home/vscode/.venvs/allpowers-test/bin:/opt/uv/bin:${PATH}"

USER vscode
