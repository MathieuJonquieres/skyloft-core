# Skyloft core image: no modules inside; install them into the /data volume.
#   docker build -t skyloft .
#   docker run -p 127.0.0.1:8000:8000 -v skyloft-data:/data skyloft
# The default auth mode is `trusted` (no login): publish the port on loopback and put the
# HTTPS reverse proxy in front, never on a public interface.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY skyloft ./skyloft
RUN uv sync --frozen --no-dev

RUN useradd --system --uid 10001 --home-dir /data skyloft \
    && mkdir -p /data && chown skyloft:skyloft /data
USER skyloft

ENV PATH=/app/.venv/bin:$PATH \
    SKYLOFT_HOME=/data \
    SKYLOFT_HOST=0.0.0.0 \
    SKYLOFT_PORT=8000
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"
CMD ["skyloft", "serve"]
