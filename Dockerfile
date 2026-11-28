FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DC_HOST=0.0.0.0 \
    DC_PORT=9010

WORKDIR /srv/datacenter
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY docs ./docs
COPY config.example.yaml ./config.yaml

RUN useradd --system --uid 10001 datacenter && mkdir -p data && chown datacenter data
USER datacenter

EXPOSE 9010
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:9010/healthz', timeout=4).status == 200 else 1)"

CMD ["python", "-m", "app"]
