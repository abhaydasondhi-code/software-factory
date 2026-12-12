# Factory dashboard in a container: python3 + git for the factory, Node 22 for Next.js projects,
# poppler-utils to read PDF requirement documents. Build and run with:  docker compose up -d --build
FROM node:22-bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 git poppler-utils ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 # project folders are mounted from the Mac and owned by another user id
 && git config --system --add safe.directory '*'

WORKDIR /factory
COPY . .

# Listen on all interfaces inside the container, reach the Mac's own services (Ollama) through
# host.docker.internal, and expose "Try the app" servers on 8120-8139 (see compose.yaml).
ENV FACTORY_IN_DOCKER=1 \
    DASHBOARD_HOST=0.0.0.0 \
    FACTORY_LOCALHOST_ALIAS=host.docker.internal \
    APP_PORT_START=8120 \
    PYTHONUNBUFFERED=1

EXPOSE 8765 8120-8139
CMD ["python3", "dashboard.py"]
