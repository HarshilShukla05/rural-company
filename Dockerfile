# KhetPulse analysis API (Cloud Run). Build context is the repo root.
FROM mirror.gcr.io/library/python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 && rm -rf /var/lib/apt/lists/*
COPY khetpulse/api/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt
COPY fieldsat.py location.py suitability.py crops.csv ./
COPY khetpulse/data/climate_grid.npz ./khetpulse/data/
COPY khetpulse/api/*.py ./khetpulse/api/
WORKDIR /app/khetpulse/api
RUN useradd -m kp
USER kp
CMD exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --timeout-keep-alive 30 --no-server-header
