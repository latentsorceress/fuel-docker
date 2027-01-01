# The Claude bridge: a tiny HTTP server that runs the `claude` CLI for Fuel's AI logging.
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/* \
 && useradd -m -u 1000 bridge
USER bridge
RUN curl -fsSL https://claude.ai/install.sh -o /tmp/install.sh && bash /tmp/install.sh && rm /tmp/install.sh \
 && /home/bridge/.local/bin/claude --version
COPY claude-bridge.py /claude-bridge.py
ENV DISABLE_AUTOUPDATER=1 PYTHONUNBUFFERED=1 FUEL_BRIDGE_CLAUDE=/home/bridge/.local/bin/claude
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import os,urllib.request as u;u.urlopen(u.Request('http://127.0.0.1:8765/health',headers={'X-Token':os.environ['FUEL_AI_BRIDGE_TOKEN']}))"
CMD ["python", "/claude-bridge.py"]
