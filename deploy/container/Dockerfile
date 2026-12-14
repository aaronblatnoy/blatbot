# One bot in one container: the same gateway as on the server, for AWS (ECS, App Runner, Lightsail
# containers, an EC2 host with Docker) or any container host. Build from the repository root:
#
#   docker build -f deploy/container/Dockerfile -t blatbot-bot .
#   docker run -d --name my-bot -p 8781:8781 -v my-bot-data:/data \
#       -e BOT_NAME="My Bot" -e BOT_OWNER="Owner Name" -e BOT_PORT=8781 \
#       -e BOT_MEMORY=local -e BOT_AGENT=claude_code blatbot-bot
#
# Everything the bot keeps (database, home, memory, files, its own .env of generated secrets) is
# in /data, so the volume is the bot. Keys and identities go into /data/.env (or the container's
# environment from the host's secret store, e.g. AWS Secrets Manager); none are baked in.
# Sign the agent in once:  docker exec -it my-bot inkbox-claude instance login <slug>
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir . && useradd -m -u 1000 bot && mkdir -p /data && chown bot:bot /data
USER bot
ENV BOT_DATA=/data BOT_PORT=8781 PYTHONUNBUFFERED=1
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fs "http://127.0.0.1:${BOT_PORT}/health" || exit 1
CMD ["python", "/app/deploy/container/start.py"]
