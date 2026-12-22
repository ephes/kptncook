FROM python:3.14-slim

# Empty installs the latest release; set it to install a specific version.
ARG KPTNCOOK_VERSION=

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KPTNCOOK_HOME=/data

RUN pip install --no-cache-dir "kptncook${KPTNCOOK_VERSION:+==${KPTNCOOK_VERSION}}"

# Paprika and Tandoor exports are written to the current directory.
WORKDIR /data
VOLUME ["/data"]

ENTRYPOINT ["kptncook"]
