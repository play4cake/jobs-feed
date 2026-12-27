# jobs-feed: hh.ru / Avito vacancy emails -> PostgreSQL -> Telegram.
# Build:
#   podman build -t localhost/jobs-feed .
#   docker build -t jobs-feed -f Containerfile .
# The tests run during the build: if they fail, there is no image.
FROM docker.io/library/python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY jobs_feed ./jobs_feed
# Stop words for the filter process (STOP_WORDS_FILE=/app/stop-words.txt); a volume can replace the file.
COPY stop-words.txt ./stop-words.txt
COPY tests ./tests
RUN python -m unittest -q && rm -rf tests

# 65534 = nobody: the service writes nothing to disk and needs no root.
USER 65534:65534
EXPOSE 8080/tcp
ENTRYPOINT ["python", "-m", "jobs_feed"]
CMD ["run"]
