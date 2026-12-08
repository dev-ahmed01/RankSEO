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
# PYTHONPATH, not just PATH: the runtime process runs as a non-root
# user below (its own $HOME is /home/rankseo, not /root), so Python's
# user-site-packages resolution would never find anything under
# /root/.local on its own. PYTHONPATH alone is still not enough,
# either - /root itself is 0700 (root-only), so a non-root user can't
# even traverse into it to reach /root/.local regardless of
# PYTHONPATH. Both of these were confirmed by actually running this
# image, not assumed: the first attempt still raised
# ModuleNotFoundError after adding PYTHONPATH alone, with
# os.access('/root', os.X_OK) == False from inside the container as
# the "rankseo" user.
RUN chmod 755 /root && chmod -R a+rX /root/.local
ENV PATH=/root/.local/bin:$PATH \
    PYTHONPATH=/root/.local/lib/python3.12/site-packages

# Least-privilege: the process does not need to be root.
RUN useradd --create-home --shell /bin/false rankseo
COPY . .
RUN chown -R rankseo:rankseo /app
USER rankseo

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=3).status==200 else 1)"

CMD ["uvicorn", "rankseo.app:app", "--host", "0.0.0.0", "--port", "8000"]
