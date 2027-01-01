FROM python:3.13-slim
WORKDIR /srv
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" anthropic
COPY app ./app
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENV FUEL_DATA=/data
VOLUME /data
EXPOSE 8420
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8420/healthz')"
ENTRYPOINT ["/entrypoint.sh"]
