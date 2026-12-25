FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl fonts-liberation libasound2 libatk-bridge2.0-0 \
    libatk1.0-0 libcairo2 libcups2 libdbus-1-3 libdrm2 libgbm1 \
    libglib2.0-0 libgtk-3-0 libnss3 libpango-1.0-0 libx11-6 libxcb1 \
    libxcomposite1 libxdamage1 libxext6 libxfixes3 libxkbcommon0 \
    libxrandr2 && rm -rf /var/lib/apt/lists/*

RUN pip install "camoufox[geoip]" fastapi uvicorn pydantic \
    && chmod -R a+rwX /usr/local/lib/python3.12/site-packages/fpgen

WORKDIR /app
COPY docker/camoufox_fetch_service.py /app/service.py

RUN useradd -u 10001 -s /usr/sbin/nologin camou \
    && mkdir -p /tmp/camoufox && chown camou /tmp/camoufox
USER camou
ENV HOME=/tmp/camoufox
# браузер+аддоны печём в образ под тем же пользователем, что и рантайм:
# иначе кэш попадёт в /root и первый запрос уйдёт в 156МБ скачивание
RUN python -m camoufox fetch && python -m camoufox test || true

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=10s --start-period=90s --retries=3 \
    CMD curl -sf http://127.0.0.1:8000/health || exit 1

CMD ["python", "/app/service.py"]
