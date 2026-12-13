# FarmRead analysis API (Cloud Run). Build context is the repo root.
FROM mirror.gcr.io/library/python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 && rm -rf /var/lib/apt/lists/*
COPY farmread/api/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt
COPY fieldsat.py location.py suitability.py crops.csv ./
COPY farmread/data/climate_grid.npz ./farmread/data/
COPY farmread/api/*.py ./farmread/api/
WORKDIR /app/farmread/api
RUN useradd -m kp
USER kp
CMD exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --timeout-keep-alive 30 --no-server-header
