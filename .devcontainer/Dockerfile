FROM python:3.14-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        ca-certificates \
        git \
        make \
        unzip \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/uv \
    && /opt/uv/bin/python -m pip install --no-cache-dir "uv==0.13.5"

RUN groupadd --gid 1000 vscode \
    && useradd --uid 1000 --gid vscode --create-home --shell /bin/bash vscode \
    && mkdir -p /home/vscode/.venvs \
    && chown -R vscode:vscode /home/vscode \
    && printf '\nexport VIRTUAL_ENV=/home/vscode/.venvs/allpowers-test\nexport PATH="$VIRTUAL_ENV/bin:/opt/uv/bin:$PATH"\n' \
        >> /home/vscode/.profile

ENV VIRTUAL_ENV=/home/vscode/.venvs/allpowers-test
ENV PATH="/home/vscode/.venvs/allpowers-test/bin:/opt/uv/bin:${PATH}"

USER vscode
