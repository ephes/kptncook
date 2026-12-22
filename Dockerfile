FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KPTNCOOK_HOME=/data

RUN pip install --no-cache-dir kptncook

# Paprika and Tandoor exports are written to the current directory.
WORKDIR /data
VOLUME ["/data"]

ENTRYPOINT ["kptncook"]
