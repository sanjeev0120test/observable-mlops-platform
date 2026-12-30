FROM python:3.14-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_SYSTEM_PYTHON=1 \
    UV_NO_CACHE=1

WORKDIR /app

# Versions track uv.lock; only what src/ actually imports.
RUN uv pip install \
    fastapi==0.162.2 \
    "uvicorn[standard]==0.54.0" \
    pydantic==2.14.3 \
    prometheus-client==0.27.0 \
    httpx==0.28.1 \
    numpy==2.5.4 \
    pandas==2.3.3 \
    pyarrow==26.0.1 \
    scipy==1.18.1 \
    evidently==0.7.23

RUN uv pip install \
    opentelemetry-api==1.46.2 \
    opentelemetry-sdk==1.46.2 \
    opentelemetry-exporter-otlp-proto-http==1.46.2 \
    opentelemetry-instrumentation-fastapi==0.67b2 \
    opentelemetry-instrumentation-logging==0.67b2 \
    opentelemetry-instrumentation-httpx==0.67b2

COPY src/ /app/src/

RUN mkdir -p /app/reports \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app
USER 10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=4)"

CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]
