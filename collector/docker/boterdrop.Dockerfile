# Сервис Boterdrop-Solver (tools/boterdrop upstream, MIT) в пуле zophiel-collector.
# Multi-stage: браузер/fpgen-модель берём из уже собранного camoufox-fetch образа
# (качать 156МБ с GitHub при каждой сборке — слишком медленно).
FROM zophiel/camoufox-fetch:latest AS browser

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl xvfb procps fonts-liberation libasound2 \
    libatk-bridge2.0-0 libatk1.0-0 libcairo2 libcups2 libdbus-1-3 \
    libdrm2 libgbm1 libglib2.0-0 libgtk-3-0 libnss3 libpango-1.0-0 \
    libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 libxfixes3 \
    libxkbcommon0 libxrandr2 && rm -rf /var/lib/apt/lists/*

RUN pip install fastapi==0.95.2 uvicorn "camoufox[fetch]" loguru psutil playwright \
    && chmod -R a+rwX /usr/local/lib/python3.12/site-packages/fpgen

COPY tools/boterdrop /app
WORKDIR /app

RUN useradd -u 10002 -s /usr/sbin/nologin boter \
    && mkdir -p /home/boter && chown -R boter /app /home/boter
USER boter
ENV HOME=/home/boter
# кэш браузера camoufox из готового образа (тот же python3.12-slim + те же пакеты)
COPY --from=browser --chown=boter /tmp/camoufox/.cache /home/boter/.cache

EXPOSE 8000
CMD ["python", "api_server.py"]
