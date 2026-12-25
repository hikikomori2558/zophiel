FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    fonts-liberation \
    libasound2 \
    libatk-bridge2.0-0 \
    libatk1.0-0 \
    libcairo2 \
    libcups2 \
    libdbus-1-3 \
    libdrm2 \
    libgbm1 \
    libglib2.0-0 \
    libgtk-3-0 \
    libnss3 \
    libpango-1.0-0 \
    libx11-6 \
    libxcb1 \
    libxcomposite1 \
    libxdamage1 \
    libxext6 \
    libxfixes3 \
    libxkbcommon0 \
    libxrandr2 \
    wget \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
COPY config/regional_sources ./config/regional_sources

RUN groupadd --gid 10001 scraper \
    && useradd --uid 10001 --gid scraper --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /var/lib/scraper-orchestration/artifacts \
    && chown -R appuser:scraper \
        /app \
        /home/appuser \
        /var/lib/scraper-orchestration

RUN pip install ".[camoufox,docker]"

USER appuser

RUN python -m camoufox fetch

CMD ["python", "-m", "scraper_orchestration.run_worker"]
