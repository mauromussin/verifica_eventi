FROM registry.gitlab.com/uo-agf-arpa-lomb/verifica_eventi:latest

WORKDIR /app/src
COPY main.py web_app.py ./
COPY verifica_eventi_lib/ ./verifica_eventi_lib/
COPY web/ ./web/

ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    PLOTLY_IMAGE_ENGINE=kaleido
EXPOSE 8000
ENTRYPOINT ["python", "-u", "/app/src/web_app.py"]
CMD []
