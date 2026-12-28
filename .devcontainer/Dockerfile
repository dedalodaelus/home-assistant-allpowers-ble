ARG PYTHON_BASE_IMAGE_TAG=python:3.14-slim-bookworm
ARG PYTHON_BASE_IMAGE_SHA256=e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d
FROM ${PYTHON_BASE_IMAGE_TAG}@sha256:${PYTHON_BASE_IMAGE_SHA256}

ARG TARGETARCH
ARG ACTIONLINT_VERSION=1.7.12
ARG ACTIONLINT_AMD64_SHA256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
ARG ACTIONLINT_ARM64_SHA256=325e971b6ba9bfa504672e29be93c24981eeb1c07576d730e9f7c8805afff0c6
ARG GITHUB_CLI_VERSION=2.106.0
ARG GITHUB_CLI_AMD64_SHA256=d76d387b8fe7619b9b7bfdf40883fa2b38f6e80cf773a3f4b1fcd5e8070ab346
ARG GITHUB_CLI_ARM64_SHA256=8951c515bd53f48b5b98803441d88673651beac96cebbc07a04c3311867148e5
ARG CODEX_VERSION=0.172.0
ARG CODEX_AMD64_SHA256=a2342a8f7f68f088be30620ccfe9cb84162c93a6b56177855961cda3ed6be392
ARG CODEX_ARM64_SHA256=0b99526c185a4425fe96a2214fb7b6a6a7f7c1471883b7afbebe97e15e83e79e

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        ca-certificates \
        curl \
        git \
        make \
        openssh-client \
        unzip \
    && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) actionlint_sha256="${ACTIONLINT_AMD64_SHA256}" ;; \
        arm64) actionlint_sha256="${ACTIONLINT_ARM64_SHA256}" ;; \
        *) echo "Unsupported Actionlint architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    actionlint_archive="actionlint_${ACTIONLINT_VERSION}_linux_${TARGETARCH}.tar.gz"; \
    curl --fail --silent --show-error --location \
        "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/${actionlint_archive}" \
        --output "/tmp/${actionlint_archive}"; \
    echo "${actionlint_sha256}  /tmp/${actionlint_archive}" | sha256sum --check --status; \
    tar -xzf "/tmp/${actionlint_archive}" -C /tmp actionlint; \
    install -m 0755 /tmp/actionlint /usr/local/bin/actionlint; \
    rm -f "/tmp/${actionlint_archive}" /tmp/actionlint

RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) gh_sha256="${GITHUB_CLI_AMD64_SHA256}" ;; \
        arm64) gh_sha256="${GITHUB_CLI_ARM64_SHA256}" ;; \
        *) echo "Unsupported GitHub CLI architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    gh_archive="gh_${GITHUB_CLI_VERSION}_linux_${TARGETARCH}.deb"; \
    curl --fail --silent --show-error --location \
        "https://github.com/cli/cli/releases/download/v${GITHUB_CLI_VERSION}/${gh_archive}" \
        --output "/tmp/${gh_archive}"; \
    echo "${gh_sha256}  /tmp/${gh_archive}" | sha256sum --check --status; \
    apt-get update; \
    apt-get install --no-install-recommends -y "/tmp/${gh_archive}"; \
    rm -rf /var/lib/apt/lists/*; \
    rm -f "/tmp/${gh_archive}"

COPY pyproject.toml .devcontainer/uv_requirement.py /tmp/uv-build/
RUN python -m venv /opt/uv \
    && uv_requirement="$(python /tmp/uv-build/uv_requirement.py /tmp/uv-build/pyproject.toml)" \
    && /opt/uv/bin/python -m pip install --no-cache-dir "${uv_requirement}" \
    && rm -rf /tmp/uv-build

RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) codex_target=x86_64-unknown-linux-musl; codex_sha256="${CODEX_AMD64_SHA256}" ;; \
        arm64) codex_target=aarch64-unknown-linux-musl; codex_sha256="${CODEX_ARM64_SHA256}" ;; \
        *) echo "Unsupported Codex architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    codex_archive="codex-${codex_target}.tar.gz"; \
    curl --fail --silent --show-error --location \
        "https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/${codex_archive}" \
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
