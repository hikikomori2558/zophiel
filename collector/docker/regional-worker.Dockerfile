FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    REGIONAL_SOURCE_CATALOG_DIR=/app/config/regional_sources

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && groupadd --gid 10001 scraper \
    && useradd --uid 10001 --gid scraper --no-create-home scraper \
    && mkdir -p /var/lib/scraper-orchestration/artifacts \
    && chown -R scraper:scraper /var/lib/scraper-orchestration /app

COPY --chown=scraper:scraper config/regional_sources ./config/regional_sources

USER 10001:10001

CMD ["python", "-m", "scraper_orchestration.run_worker"]
