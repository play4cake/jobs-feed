"""Настройки сервиса из переменных окружения (env-файл контейнера)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta, timezone, tzinfo
import os
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .hh_notices import NOTICE_KINDS


class ConfigError(ValueError):
    """Не хватает обязательной переменной или значение неверное."""


# 2026-12-09: рассылка вакансий определяется по ТЕМЕ письма (проверено на всех 66 письмах ящика):
#   hh.ru  - «Анна, подходящие вакансии», «Подходящие вакансии для резюме: ...»
#   Avito  - «Новые объявления», «🔎🏬 20 новых объявлений»
# Остальные письма hh.ru/Avito (реклама, переписка с работодателем, «Новый вход», «Привязка почты»,
# «Работодатель не готов...», «Закажите услугу») парсер НЕ трогает: статус ignored, остаются во входящих.
# Переопределяется переменной ALERT_SUBJECTS (регулярное выражение, без учёта регистра).
DEFAULT_ALERT_SUBJECTS = r"подходящ\w*\s+ваканси|нов\w*\s+ваканси|нов\w*\s+объявлени"

# 2026-12-24 (1.2.0): три адреса IMAP Яндекса (один ящик). Проверяются по очереди с паузой
# IMAP_HOST_GAP; работа идёт через первый доступный. 12-24 imap.yandex.ru и imap.ya.ru
# пропадали одновременно (таймаут на 993 с нескольких хостов), поэтому в списке и imap.yandex.com.
DEFAULT_IMAP_HOSTS = ("imap.yandex.ru", "imap.ya.ru", "imap.yandex.com")
CONNECTION_ALERT_TARGETS = ("main", "ops", "off")


@dataclass(frozen=True, slots=True)
class Settings:
    imap_hosts: tuple[str, ...]
    imap_port: int
    imap_user: str
    imap_password: str
    imap_mailbox: str
    imap_done_folder: str
    imap_failed_folder: str
    imap_cleanup_folders: tuple[str, ...]
    imap_trash_cleanup: bool
    imap_timeout: int
    imap_host_gap: float
    imap_retry_attempts: int
    imap_retry_delay: int
    imap_senders: tuple[str, ...]
    database_url: str
    telegram_token: str
    telegram_chat_id: str
    telegram_api_url: str
    ops_token: str | None
    ops_chat_id: str | None
    host_label: str
    tv_url: str | None
    tv_token: str | None
    default_city: str | None
    priority_city: str | None
    title_repeat_days: int
    raw_retention_days: int
    new_mail_alerts: bool
    stop_words_file: str | None
    filter_interval: int
    filter_wait: int
    weekly_report: tuple[int, int, int] | None
    purge_delay: int
    report_tz: tzinfo
    hh_notices: tuple[str, ...]
    connection_alerts: str
    startup_alerts: str
    alert_subjects: re.Pattern[str]
    poll_interval: int
    health_max_age: int
    status_host: str
    status_port: int
    alert_per_pass: int
    stop_words_url: str | None
    stop_words_path: str | None
    send_gap: float


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(f"переменная {name} не задана")
    return value


def _int(env: Mapping[str, str], name: str, default: int, minimum: int = 0) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должно быть целым числом") from exc
    if value < minimum:
        raise ConfigError(f"{name} должно быть не меньше {minimum}")
    return value


def _optional(env: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    value = env.get(name)
    if value is None:
        return default
    return value.strip() or None


def _list(env: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = env.get(name)
    if raw is None:
        return default
    return tuple(dict.fromkeys(item.strip() for item in raw.split(",") if item.strip()))


def _flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "yes", "true", "on", "да"):
        return True
    if raw in ("0", "no", "false", "off", "нет"):
        return False
    raise ConfigError(f"{name} должно быть 1/0")


def _imap_hosts(env: Mapping[str, str]) -> tuple[str, ...]:
    """IMAP_HOSTS (через запятую) или IMAP_HOST + запасные адреса Яндекса по умолчанию.
    Старый env с одним IMAP_HOST=imap.yandex.ru сам получает все три адреса."""
    hosts = _list(env, "IMAP_HOSTS", ())
    if hosts:
        return hosts
    single = env.get("IMAP_HOST", "").strip()
    return tuple(dict.fromkeys(((single,) if single else ()) + DEFAULT_IMAP_HOSTS))


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _weekly(env: Mapping[str, str]) -> tuple[int, int, int] | None:
    """WEEKLY_REPORT=«sun 10:00» -> (6, 10, 0); «off» - без недельных отчётов и чистки «Обработано».
    2026-12-24: по умолчанию воскресенье 10:00 по Самаре (польз.: «пораньше», было 20:00)."""
    raw = (env.get("WEEKLY_REPORT", "").strip().lower() or "sun 10:00")
    if raw in ("off", "0", "нет"):
        return None
    match = re.fullmatch(r"(mon|tue|wed|thu|fri|sat|sun)\s+(\d{1,2}):(\d{2})", raw)
    if not match or int(match.group(2)) > 23 or int(match.group(3)) > 59:
        raise ConfigError("WEEKLY_REPORT должен быть вида «sun 10:00» или off")
    return WEEKDAYS.index(match.group(1)), int(match.group(2)), int(match.group(3))


def _report_tz(env: Mapping[str, str]) -> tzinfo:
    """Часовой пояс расписания отчётов. В alpine нет tzdata: для Самары запасной UTC+4 (без перехода на летнее)."""
    name = env.get("REPORT_TZ", "").strip() or "Europe/Samara"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        if name == "Europe/Samara":
            return timezone(timedelta(hours=4), "Самара")
        raise ConfigError(f"REPORT_TZ: неизвестный часовой пояс {name}") from None


def _stop_words_url(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    """2026-12-24 (польз.): STOP_WORDS_URL - публичная https-ссылка на stop-words.txt для кнопки под недельной сводкой.
    Путь из неё jobs-feed отдаёт на своём HTTP-порту; на обратном прокси наружу открывается только он (не /status, не /metrics).
    В пути - случайный токен, чтобы адрес не угадывался. Пусто - без кнопки."""
    url = env.get("STOP_WORDS_URL", "").strip()
    if not url:
        return None, None
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        raise ConfigError("STOP_WORDS_URL: нужна https-ссылка без параметров")
    if not parsed.path.endswith(".txt") or len(parsed.path) < 24:
        raise ConfigError("STOP_WORDS_URL: путь должен быть вида /<случайный токен>/stop-words.txt")
    return url, parsed.path


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    status = env.get("STATUS_ADDR", "0.0.0.0:8080").strip()
    stop_words_url, stop_words_path = _stop_words_url(env)
    status_host, _, status_port = status.rpartition(":")
    if not status_host or not status_port.isdigit():
        raise ConfigError("STATUS_ADDR должен быть вида HOST:PORT")
    try:
        alert_subjects = re.compile(
            env.get("ALERT_SUBJECTS", "").strip() or DEFAULT_ALERT_SUBJECTS,
            re.IGNORECASE,
        )
    except re.error as exc:
        raise ConfigError(f"ALERT_SUBJECTS: неверное регулярное выражение: {exc}") from exc
    senders = tuple(
        sender.strip()
        for sender in env.get("IMAP_SENDERS", "hh.ru,avito.ru").split(",")
        if sender.strip()
    )
    if not senders:
        raise ConfigError("IMAP_SENDERS пуст")
    connection_alerts = (env.get("CONNECTION_ALERTS", "").strip().lower() or "main")
    if connection_alerts not in CONNECTION_ALERT_TARGETS:
        raise ConfigError("CONNECTION_ALERTS: main, ops или off")
    # 2026-12-24: алерт «jobs-feed запущен» - своя настройка (польз. выключил алерты связи, запуск оставил)
    startup_alerts = (env.get("STARTUP_ALERTS", "").strip().lower() or "main")
    if startup_alerts not in CONNECTION_ALERT_TARGETS:
        raise ConfigError("STARTUP_ALERTS: main, ops или off")
    done_folder = env.get("IMAP_DONE_FOLDER", "Обработано").strip() or "Обработано"
    # 2026-12-24: уведомления hh.ru отдельными алертами (по умолчанию все виды; пусто = как раньше, письма не трогаем).
    hh_notices = _list(env, "HH_NOTICES", NOTICE_KINDS)
    unknown = [kind for kind in hh_notices if kind not in NOTICE_KINDS]
    if unknown:
        raise ConfigError(f"HH_NOTICES: неизвестные виды {', '.join(unknown)} (есть: {', '.join(NOTICE_KINDS)})")
    return Settings(
        imap_hosts=_imap_hosts(env),
        imap_port=_int(env, "IMAP_PORT", 993, 1),
        imap_user=_required(env, "IMAP_USER"),
        imap_password=_required(env, "IMAP_PASSWORD"),
        imap_mailbox=env.get("IMAP_MAILBOX", "INBOX").strip() or "INBOX",
        imap_done_folder=done_folder,
        imap_failed_folder=env.get("IMAP_FAILED_FOLDER", "Не разобрано").strip() or "Не разобрано",
        # 2026-12-24: обработанные письма удаляются из ящика (копия в БД RAW_RETENTION_DAYS дней).
        # Папку «Обработано» (до 1.2.0 письма переносились туда) разбираем и чистим так же, без алертов.
        imap_cleanup_folders=_list(env, "IMAP_CLEANUP_FOLDERS", (done_folder,)),
        # Удалённые нами письма, если Яндекс положил их в «Удалённые», стираем и оттуда (только наши Message-ID).
        imap_trash_cleanup=_flag(env, "IMAP_TRASH_CLEANUP", True),
        # Проверка связи: каждые POLL_INTERVAL; нет ни одного адреса -> IMAP_RETRY_ATTEMPTS повторов
        # через IMAP_RETRY_DELAY, потом снова обычный интервал. Таймаут подключения IMAP_TIMEOUT.
        imap_timeout=_int(env, "IMAP_TIMEOUT", 30, 1),
        imap_host_gap=float(_int(env, "IMAP_HOST_GAP", 10, 0)),
        imap_retry_attempts=_int(env, "IMAP_RETRY_ATTEMPTS", 5, 0),
        imap_retry_delay=_int(env, "IMAP_RETRY_DELAY", 60, 1),
        imap_senders=senders,
        database_url=_required(env, "DATABASE_URL"),
        telegram_token=_required(env, "TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_required(env, "TELEGRAM_CHAT_ID"),
        telegram_api_url=(env.get("TELEGRAM_API_URL", "").strip() or "https://api.telegram.org").rstrip("/"),
        # Служебный чат (TG_BOT_TOKEN/TG_CHAT_ID) - необязательный. Без него сбои только в журнал.
        ops_token=_optional(env, "TG_BOT_TOKEN"),
        ops_chat_id=_optional(env, "TG_CHAT_ID"),
        # 1.4.0 (2026-12-28): необязательный шлюз алертов (TV_URL, TV_TOKEN) для служебных сообщений;
        # служебный бот (TG_BOT_TOKEN/TG_CHAT_ID) - запасной путь.
        tv_url=(_optional(env, "TV_URL") or "").rstrip("/") or None,
        tv_token=_optional(env, "TV_TOKEN"),
        host_label=env.get("HOST_LABEL", "").strip() or "jobs-feed",
        default_city=_optional(env, "DEFAULT_CITY", "Самара"),
        # 2026-12-24: был FILTER_CITY (жёсткий фильтр), теперь приоритет: Самара, иначе ближайший город.
        priority_city=_optional(env, "PRIORITY_CITY", _optional(env, "FILTER_CITY", "Самара")),
        # Повтор вакансии с тем же названием не присылать: 0 = никогда, N = не чаще раза в N дней.
        title_repeat_days=_int(env, "TITLE_REPEAT_DAYS", 0, 0),
        raw_retention_days=_int(env, "RAW_RETENTION_DAYS", 7, 1),
        new_mail_alerts=_flag(env, "NEW_MAIL_ALERTS", True),
        # 2026-12-24: стоп-слова (Авито и hh.ru) применяет отдельный процесс-фильтр по файлу; пусто = выключено.
        stop_words_file=env.get("STOP_WORDS_FILE", "/app/stop-words.txt").strip() or None,
        filter_interval=_int(env, "FILTER_INTERVAL", 10, 1),
        # Сколько основной процесс ждёт решения фильтра по новым вакансиям, прежде чем слать то, что готово.
        filter_wait=_int(env, "FILTER_WAIT", 30, 0),
        # Недельные сводки (hh, затем вакансии) и через PROCESSED_PURGE_DELAY_MIN - чистка «Обработано»
        # (польз. 12-24: сводка в 10:00, чистка и алерт о ней в 12:00).
        weekly_report=_weekly(env),
        purge_delay=_int(env, "PROCESSED_PURGE_DELAY_MIN", 120, 0) * 60,
        report_tz=_report_tz(env),
        hh_notices=hh_notices,
        connection_alerts=connection_alerts,
        startup_alerts=startup_alerts,
        alert_subjects=alert_subjects,
        poll_interval=_int(env, "POLL_INTERVAL", 120, 30),
        health_max_age=_int(env, "HEALTH_MAX_AGE", 900, 60),
        status_host=status_host,
        status_port=int(status_port),
        # 2026-12-24: сводок «по 10» больше нет - каждая вакансия отдельно, за проход не больше ALERT_PER_PASS
        # (40 x 3 с = 2 мин), остаток очереди уходит в следующих проходах. ALERT_DIGEST_OVER больше не читается.
        alert_per_pass=_int(env, "ALERT_PER_PASS", 40, 1),
        stop_words_url=stop_words_url,
        stop_words_path=stop_words_path,
        send_gap=float(_int(env, "ALERT_SEND_GAP_MS", 3000, 0)) / 1000,
    )
