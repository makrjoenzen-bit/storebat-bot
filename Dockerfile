FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r bot \
    && useradd -r -g bot -u 10001 -d /app -s /sbin/nologin bot

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .
COPY app ./app
COPY scripts ./scripts
COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh \
    && mkdir -p /app/data/backups /app/data/logs \
    && chown -R bot:bot /app

# Entrypoint runs as root only to chown the mounted volume, then gosu -> bot (uid 10001)
ENTRYPOINT ["/docker-entrypoint.sh"]

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
  CMD python -c "import pathlib; pathlib.Path('/app/data').exists() or exit(1)"

CMD ["python", "bot.py"]
