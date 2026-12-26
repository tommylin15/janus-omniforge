FROM python:3.12.8-slim-bookworm AS mart-python-base

# Dev deployment controller: .github/workflows/deploy-dev.yml via scripts/gcp/deploy-dev.sh.
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    PYTHONPATH=/app:/app/jobs/intelligence-mart:/app/jobs/ingestion-core \
    PORT=8080

COPY jobs/intelligence-mart/requirements.lock ./requirements.lock
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN if [ -s requirements.lock ] && ! grep -q '^# No Python dependencies' requirements.lock; then \
      pip install --no-cache-dir --require-hashes -r requirements.lock; \
    fi
COPY . .

# Deterministic Python/SQL Intelligence Mart runtime (CEO/Codex batch retired 2026-12-26).
FROM mart-python-base AS mart-specialist
EXPOSE 8080
CMD ["python", "-m", "intelligence_mart.provider_main"]
