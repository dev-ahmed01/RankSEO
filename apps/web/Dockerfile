# Multi-stage build producing a minimal Next.js standalone server image.
FROM node:20-slim AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm install --no-audit --no-fund

FROM node:20-slim AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# This DOES need to be correct at build time, not just at runtime - confirmed
# by actually running the built image against a real multi-container compose
# stack and watching the proxy fail. next.config.ts's rewrites() reads
# process.env.RANKSEO_API_ORIGIN at module-load time, and next build bakes
# the resolved destination into .next's routes manifest; next start reads
# that static manifest rather than re-evaluating rewrites() against the
# container's own runtime environment. Setting RANKSEO_API_ORIGIN again at
# `docker run`/compose `environment:` time (every compose file in this repo
# already does, for clarity) has no effect on this value - it is cosmetic
# once the image is built. Every compose topology in this repo reaches the
# API at the same internal Docker DNS name, so that is the correct default;
# override with --build-arg only if a future topology genuinely differs.
ARG RANKSEO_API_ORIGIN=http://api:8000
ENV RANKSEO_API_ORIGIN=${RANKSEO_API_ORIGIN} \
    NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:20-slim AS runtime
WORKDIR /app
# HOSTNAME=0.0.0.0 is load-bearing, not cosmetic: Docker itself sets
# $HOSTNAME to the container's ID for every container, and the
# standalone server.js this image ships reads
# `process.env.HOSTNAME || '0.0.0.0'` as its bind address - so without
# this override it binds only to the container's own IP on the Docker
# bridge network, never to loopback. Confirmed by actually running
# this image: the server was unreachable at 127.0.0.1:3000 from inside
# its own container (ECONNREFUSED), which is exactly what both this
# image's own HEALTHCHECK and compose's healthcheck probe, while the
# host could still reach it through Docker's port-publish NAT, which
# routes directly to the container's real IP, masking the problem
# unless something inside the container itself tries to connect.
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000

RUN useradd --create-home --shell /bin/false rankseo
COPY --from=builder /app/public ./public
COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static
RUN chown -R rankseo:rankseo /app
USER rankseo

EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD node -e "require('http').get('http://127.0.0.1:3000/sign-in',res=>process.exit(res.statusCode<500?0:1)).on('error',()=>process.exit(1))"

CMD ["node", "server.js"]
