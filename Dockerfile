# StegaTrack demo website.
# Works on Hugging Face Spaces (Docker SDK, port 7860) and on Render/Railway/Fly
# (they set $PORT). The first visitor creates the admin account: do that right after deploying.
FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./reqs/core.txt
COPY webapp/requirements.txt ./reqs/web.txt
RUN pip install --no-cache-dir -r reqs/core.txt -r reqs/web.txt gunicorn==23.0.0

COPY stegatrack ./stegatrack
COPY tools ./tools
COPY webapp ./webapp
RUN mkdir -p /app/webapp/data && chmod 777 /app/webapp/data

ENV PORT=7860 STEGATRACK_DATA=/app/webapp/data PYTHONUNBUFFERED=1
EXPOSE 7860
# one worker keeps encoding progress in one process; threads serve requests in parallel
CMD gunicorn -w 1 --threads 8 --timeout 600 -b 0.0.0.0:${PORT} webapp.server:app
