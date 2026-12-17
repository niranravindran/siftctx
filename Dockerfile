# Siftctx proxy in a container.
#   docker build -t siftctx .
#   docker run -p 127.0.0.1:8787:8787 -v siftctx-data:/data siftctx
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SIFTCTX_HOME=/data \
    SIFTCTX_AUTO_UPDATE=0 \
    SIFTCTX_DASHBOARD_ANY_CLIENT=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY siftctx ./siftctx
COPY editors/vscode ./editors/vscode
RUN pip install --no-cache-dir ".[mcp,tokens,images]" \
 && useradd --create-home --uid 10001 siftctx \
 && mkdir -p /data && chown siftctx /data

USER siftctx
VOLUME ["/data"]
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/siftctx/health')"

# Listens on all interfaces inside the container; publish it to 127.0.0.1 only
# (as docker-compose.yml does) unless you mean to share it.
CMD ["siftctx", "proxy", "--host", "0.0.0.0", "--port", "8787"]
