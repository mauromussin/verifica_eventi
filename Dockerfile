FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app/src

COPY requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt && mkdir -p /data

COPY main.py web_app.py ./
COPY verifica_eventi_lib/ ./verifica_eventi_lib/
COPY web/ ./web/

EXPOSE 8000
ENTRYPOINT ["python", "-u", "/app/src/web_app.py"]
CMD []
