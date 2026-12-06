# RankSEO API + worker image. Both the "api" and "worker" services in
# compose.yaml use this same image with a different command, so a crawl job
# always runs the exact code the API was built from.
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# libpq for psycopg, and the usual TLS/cert chain for outbound crawler requests.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libpq5 \
       ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

FROM base AS builder
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock .
RUN pip install --user -r requirements.lock

FROM base AS runtime
COPY --from=builder /root/.local /root/.local
ENV PATH=/root/.local/bin:$PATH

# Least-privilege: the process does not need to be root.
RUN useradd --create-home --shell /bin/false rankseo
COPY . .
RUN chown -R rankseo:rankseo /app
USER rankseo

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=3).status==200 else 1)"

CMD ["uvicorn", "rankseo.app:app", "--host", "0.0.0.0", "--port", "8000"]
