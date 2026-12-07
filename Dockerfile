FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install --no-install-recommends -y build-essential gosu libpq-dev tar \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

RUN addgroup --system app && adduser --system --ingroup app app \
    && mkdir -p /app/staticfiles /app/media \
    && chown -R app:app /app

COPY scripts/docker-entrypoint.sh /usr/local/bin/docker-entrypoint
COPY scripts/start-web.sh /usr/local/bin/start-web
RUN chmod 755 /usr/local/bin/docker-entrypoint /usr/local/bin/start-web

EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/docker-entrypoint"]

CMD ["/usr/local/bin/start-web"]
