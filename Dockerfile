FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data CONFIG_DIR=/srv/config PUID=1026 PGID=100
WORKDIR /srv

COPY requirements.txt ./
RUN pip install --no-cache-dir --no-compile --disable-pip-version-check --root-user-action=ignore --require-hashes --only-binary=:all: -r requirements.txt \
 && python -m compileall -q /usr/local/lib/python3.14/site-packages

COPY --chmod=755 entrypoint.sh /entrypoint.sh
COPY config ./config
COPY app ./app
RUN chmod -R a+rX /srv && mkdir /data

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

# The entrypoint drops root before it starts the app.
ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-server-header", "--no-access-log", "--timeout-keep-alive", "75", "--timeout-graceful-shutdown", "5"]
