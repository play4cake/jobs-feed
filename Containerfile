# EN: jobs-feed: hh.ru / Avito vacancy emails -> PostgreSQL -> Telegram.
#   Build:
#     podman build -t localhost/jobs-feed .
#     docker build -t jobs-feed -f Containerfile .
#   The tests run during the build: if they fail, there is no image.
# RU: jobs-feed: письма hh.ru / Авито с вакансиями -> PostgreSQL -> Telegram.
#   Сборка:
#     podman build -t localhost/jobs-feed .
#     docker build -t jobs-feed -f Containerfile .
#   Тесты идут во время сборки: если они упали, образа не будет.
FROM docker.io/library/python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY jobs_feed ./jobs_feed
# EN: Stop words for the filter process (STOP_WORDS_FILE=/app/stop-words.txt); a volume can replace the file.
# RU: Стоп-слова для процесса-фильтра (STOP_WORDS_FILE=/app/stop-words.txt); файл можно подменить томом.
COPY stop-words.txt ./stop-words.txt
COPY tests ./tests
RUN python -m unittest -q && rm -rf tests

# EN: 65534 = nobody: the service writes nothing to disk and needs no root.
# RU: 65534 = nobody: сервис ничего не пишет на диск, права root ему не нужны.
USER 65534:65534
EXPOSE 8080/tcp
ENTRYPOINT ["python", "-m", "jobs_feed"]
CMD ["run"]
