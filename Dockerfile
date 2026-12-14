# Slimctx proxy in a container.
#   docker build -t slimctx .
#   docker run -p 127.0.0.1:8787:8787 -v slimctx-data:/data slimctx
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SLIMCTX_HOME=/data

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY slimctx ./slimctx
RUN pip install --no-cache-dir ".[mcp,tokens,images]" \
 && useradd --create-home --uid 10001 slimctx \
 && mkdir -p /data && chown slimctx /data

USER slimctx
VOLUME ["/data"]
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/slimctx/health')"

# Listens on all interfaces inside the container; publish it to 127.0.0.1 only
# (as docker-compose.yml does) unless you mean to share it.
CMD ["slimctx", "proxy", "--host", "0.0.0.0", "--port", "8787"]
