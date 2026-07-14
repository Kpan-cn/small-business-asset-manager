FROM python:3.12-slim

WORKDIR /app

COPY app.py index.html login.html ./

RUN useradd --system --uid 10001 --create-home assetapp \
    && mkdir -p /data \
    && chown assetapp:assetapp /data

USER assetapp

ENV DATA_DIR=/data \
    PYTHONUNBUFFERED=1

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/login', timeout=2)"]

CMD ["python", "app.py"]
