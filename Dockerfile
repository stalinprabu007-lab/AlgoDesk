FROM node:22-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NODE_ENV=production \
    PORT=8080 \
    PYTHON_ENGINE_PORT=8001 \
    GAMMADESK_DB_PATH=/app/data/gammadesk.db

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 \
      ca-certificates \
      curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY package.json bun.lock* package-lock.json* ./
RUN npm install --no-audit --no-fund --legacy-peer-deps

COPY . .

RUN npm run build && npm prune --omit=dev --legacy-peer-deps && mkdir -p /app/data

RUN useradd --system --create-home --shell /usr/sbin/nologin algodesk \
    && chown -R algodesk:algodesk /app

USER algodesk

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8080/api/health || exit 1

CMD ["node", "server.ts"]
