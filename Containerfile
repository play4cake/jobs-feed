# jobs-feed: парсер писем hh.ru/Avito -> PostgreSQL -> Telegram.
# Сборка на целевом хосте:
#   podman build -t localhost/jobs-feed:<версия> .
# Тесты прогоняются при сборке: упали - образ не собирается.
FROM docker.io/library/python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY jobs_feed ./jobs_feed
# 2026-12-24: список стоп-слов для процесса-фильтра (STOP_WORDS_FILE=/app/stop-words.txt); можно подменить томом.
COPY stop-words.txt ./stop-words.txt
COPY tests ./tests
RUN python -m unittest -q && rm -rf tests

# 65534 = nobody: приложению не нужны ни запись на диск, ни права root.
USER 65534:65534
EXPOSE 8080/tcp
ENTRYPOINT ["python", "-m", "jobs_feed"]
CMD ["run"]
