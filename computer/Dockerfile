# the sandbox image: docker build -t sibyl-sandbox computer/
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates nodejs npm build-essential jq unzip zip \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 -s /bin/bash sandbox
USER 1000:1000
WORKDIR /work
CMD ["sleep", "infinity"]
