# the sandbox image: docker build -t sibyl-sandbox computer/
FROM python:3.12-slim-bookworm
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# one layer: the tools, then playwright with only the headless chromium shell (the small one) and its system libraries,
# then every cache removed so the layer stays as small as it can
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates nodejs npm build-essential jq unzip zip \
    && pip install playwright \
    && playwright install --with-deps --only-shell chromium \
    && chmod -R a+rX /opt/pw \
    && apt-get clean && rm -rf /var/lib/apt/lists/* /root/.cache /tmp/* \
    && useradd -m -u 1000 -s /bin/bash sandbox
COPY sibyl-browse.py /usr/local/bin/sibyl-browse
RUN tr -d '\r' < /usr/local/bin/sibyl-browse > /tmp/b && cat /tmp/b > /usr/local/bin/sibyl-browse && rm /tmp/b && chmod 755 /usr/local/bin/sibyl-browse
USER 1000:1000
WORKDIR /work
CMD ["sleep", "infinity"]
