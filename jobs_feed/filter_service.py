"""EN: Stop-word filter process (2026-12-24: the filter runs as a separate service script,
   implemented as a second process in the same container).

   - The main (mail) process stores new vacancies in the DB with alert_state = 'new'.
   - The filter (`python -m jobs_feed filter`) looks for stop words in the title, company, location and card
     text and moves the vacancy to pending (will be posted) or to skipped with a "stop word: …" note.
   - The main process sends only pending ones. If the filter is down, vacancies wait in the DB instead of
     going out unchecked.
   - The word list is the STOP_WORDS_FILE file, the allow list is allow-words.txt next to it; the filter
     re-reads them on change, without a restart.
   - The main process wakes the filter with SIGUSR1 right after parsing mail; without a signal the filter
     checks the queue every FILTER_INTERVAL seconds.
   - FilterProcess in the main process starts the filter and restarts it after 10 s if it crashes.
RU: Процесс-фильтр стоп-слов (2026-12-24: фильтр работает как отдельный сервис-скрипт,
   сделан вторым процессом в том же контейнере).

   - Основной процесс (почта) кладёт новые вакансии в БД с alert_state = 'new'.
   - Фильтр (`python -m jobs_feed filter`) ищет стоп-слова в названии, компании, месте и тексте
     карточки и переводит вакансию в pending (уйдёт в чат) или в skipped с пометкой «стоп-слово: …».
   - Основной процесс шлёт только pending. Если фильтр не работает, вакансии ждут в базе, а не уходят
     без проверки.
   - Список слов - файл STOP_WORDS_FILE, белый список - allow-words.txt рядом с ним; фильтр
     перечитывает их при изменении, без перезапуска.
   - Основной процесс будит фильтр сигналом SIGUSR1 сразу после разбора почты; без сигнала фильтр
     смотрит очередь раз в FILTER_INTERVAL с.
   - FilterProcess в основном процессе запускает фильтр и перезапускает через 10 с, если тот упал.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from typing import Protocol

from .filters import WordFilter, allow_words_path, load_word_filter
from .postgres_store import FilterItem

log = logging.getLogger("jobs_feed.filter")

NOTE_STOP_WORD = "стоп-слово"


class FilterStore(Protocol):
    def filter_queue(self, limit: int = 500) -> list[FilterItem]: ...

    def mark_alerts(self, vacancy_ids: Sequence[int], state: str, note: str | None = None, *, from_state: str = "pending") -> int: ...


def _mtime(path: str) -> float | None:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


class FilterService:
    def __init__(self, store: FilterStore, path: str | None, *, mtime: Callable[[str], float | None] = _mtime) -> None:
        self.store = store
        self.path = path
        self._mtime = mtime
        self._loaded_mtime: tuple[float | None, float | None] | None = None
        self._words: WordFilter | None = None

    def words(self) -> WordFilter:
        """EN: The word lists; the files are re-read if they changed (or appeared/disappeared).
        RU: Списки слов; файлы перечитываются, если изменились (или появились/пропали).
        """
        allow = allow_words_path(self.path)
        current = (self._mtime(self.path) if self.path else None, self._mtime(allow) if allow else None)
        if self._words is None or current != self._loaded_mtime:
            self._words = load_word_filter(self.path)
            self._loaded_mtime = current
            log.info("стоп-слов: %d, белый список: %d (%s)", len(self._words.stop), len(self._words.allow),
                     self.path or "фильтр выключен")
        return self._words

    def run_once(self) -> tuple[int, int]:
        """EN: One pass over the 'new' queue: (passed to the chat, filtered out).
        RU: Один проход по очереди 'new': (пропущено в чат, отсеяно).
        """
        words = self.words()
        passed: list[int] = []
        excluded: dict[str, list[int]] = {}
        for item in self.store.filter_queue():
            word = words.match(item.title, item.card_text or item.company, item.location)
            if word:
                excluded.setdefault(word, []).append(item.id)
            else:
                passed.append(item.id)
        dropped = 0
        for word, ids in excluded.items():
            dropped += self.store.mark_alerts(ids, "skipped", f"{NOTE_STOP_WORD}: {word}", from_state="new")
        sent = self.store.mark_alerts(passed, "pending", from_state="new") if passed else 0
        if sent or dropped:
            log.info("фильтр: в чат %d, отсеяно %d%s", sent, dropped,
                     " (" + ", ".join(f"{w} {len(i)}" for w, i in excluded.items()) + ")" if excluded else "")
        return sent, dropped


def serve(service: FilterService, interval: float, stop: threading.Event, wake: threading.Event) -> None:
    """EN: Filter process loop: one pass, then wait for a signal (wake) or interval seconds.
    RU: Цикл процесса-фильтра: проход, потом ждём сигнала (wake) или interval секунд.
    """
    while not stop.is_set():
        try:
            service.run_once()
        except Exception as exc:  # noqa: BLE001 - DB hiccup: next pass after interval
            log.error("проход фильтра не удался: %s: %s", type(exc).__name__, exc)
        wake.wait(interval)
        wake.clear()


class FilterProcess:
    """EN: The container's second process: start, restart on crash, SIGUSR1 "kick", stop.
    RU: Второй процесс контейнера: запуск, перезапуск при падении, «пинок» SIGUSR1, остановка.
    """

    RESTART_DELAY = 10.0
    # EN: Right after start the child is still importing modules and has no SIGUSR1 handler -
    #   the default action would kill it. Do not wake it during the first seconds (it runs a pass on start anyway).
    # RU: Сразу после запуска дочерний процесс ещё импортирует модули, обработчика SIGUSR1 нет -
    #   сигнал по умолчанию убил бы его. Первые секунды не будим (он и так сделает проход при старте).
    KICK_AFTER = 5.0
    DOWN_UNHEALTHY_AFTER = 60.0

    def __init__(self, argv: list[str], *, popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> None:
        self.argv = argv
        self._popen = popen
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._started_at: float | None = None
        self._down_since: float | None = time.time()
        self.restarts = 0
        self._thread = threading.Thread(target=self._loop, name="filter-supervisor", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._proc = self._popen(self.argv)
            except OSError as exc:
                log.error("процесс-фильтр не запустился: %s", exc)
                self._stop.wait(self.RESTART_DELAY)
                continue
            self._started_at = time.time()
            self._down_since = None
            code = self._proc.wait()
            self._down_since = time.time()
            if self._stop.is_set():
                break
            self.restarts += 1
            log.warning("процесс-фильтр завершился (код %s), перезапуск через %.0f с", code, self.RESTART_DELAY)
            self._stop.wait(self.RESTART_DELAY)

    def kick(self) -> None:
        proc, started = self._proc, self._started_at
        if proc is None or proc.poll() is not None or started is None or time.time() - started < self.KICK_AFTER:
            return
        try:
            proc.send_signal(signal.SIGUSR1)
        except OSError:
            pass

    def status(self) -> dict[str, object]:
        proc = self._proc
        up = proc is not None and proc.poll() is None
        down_for = 0.0 if up or self._down_since is None else time.time() - self._down_since
        return {
            "up": up,
            "pid": proc.pid if up and proc is not None else None,
            "restarts": self.restarts,
            "healthy": up or down_for <= self.DOWN_UNHEALTHY_AFTER,
        }

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
