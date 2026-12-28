"""Service settings from environment variables (the container env file)."""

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
    """A required variable is missing or a value is invalid."""


# 2026-12-09: vacancy digests are recognised by the e-mail SUBJECT (verified on all 66 messages in the mailbox):
#   hh.ru  - "<Name>, matching vacancies", "Matching vacancies for resume: ..."
#   Avito  - "New listings", "🔎🏬 20 new listings"
# Other hh.ru/Avito mail (ads, employer conversations, "new login", "e-mail linked",
# "the employer is not ready...", "order a service") is NOT touched by the parser: status ignored, it stays in the inbox.
# (Subjects are quoted in English here; the real ones are in Russian, see the regex below.)
# Override with ALERT_SUBJECTS (a case-insensitive regular expression).
DEFAULT_ALERT_SUBJECTS = r"подходящ\w*\s+ваканси|нов\w*\s+ваканси|нов\w*\s+объявлени"

# 2026-12-24 (1.2.0): three Yandex IMAP addresses (same mailbox). They are tried in turn with an
# IMAP_HOST_GAP pause; work goes through the first reachable one. On 12-24 imap.yandex.ru and imap.ya.ru
# went down at the same time (timeouts on 993 from several hosts), hence imap.yandex.com in the list too.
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
    """IMAP_HOSTS (comma-separated), or IMAP_HOST plus the default Yandex fallback addresses.
    An old env with a single IMAP_HOST=imap.yandex.ru automatically gets all three addresses."""
    hosts = _list(env, "IMAP_HOSTS", ())
    if hosts:
        return hosts
    single = env.get("IMAP_HOST", "").strip()
    return tuple(dict.fromkeys(((single,) if single else ()) + DEFAULT_IMAP_HOSTS))


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _weekly(env: Mapping[str, str]) -> tuple[int, int, int] | None:
    """WEEKLY_REPORT="sun 10:00" -> (6, 10, 0); "off" disables weekly reports and the cleanup of the processed folder.
    2026-12-24: defaults to Sunday 10:00 Samara time (was 20:00)."""
    raw = (env.get("WEEKLY_REPORT", "").strip().lower() or "sun 10:00")
    if raw in ("off", "0", "нет"):
        return None
    match = re.fullmatch(r"(mon|tue|wed|thu|fri|sat|sun)\s+(\d{1,2}):(\d{2})", raw)
    if not match or int(match.group(2)) > 23 or int(match.group(3)) > 59:
        raise ConfigError("WEEKLY_REPORT должен быть вида «sun 10:00» или off")
    return WEEKDAYS.index(match.group(1)), int(match.group(2)), int(match.group(3))


def _report_tz(env: Mapping[str, str]) -> tzinfo:
    """Time zone for the report schedule. Alpine has no tzdata, so Samara falls back to UTC+4 (no DST)."""
    name = env.get("REPORT_TZ", "").strip() or "Europe/Samara"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        if name == "Europe/Samara":
            return timezone(timedelta(hours=4), "Самара")
        raise ConfigError(f"REPORT_TZ: неизвестный часовой пояс {name}") from None


def _stop_words_url(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    """2026-12-24: STOP_WORDS_URL is a public https link to stop-words.txt for the button under the weekly summary.
    jobs-feed serves its path on its own HTTP port; expose only that path on the reverse proxy (not /status, not /metrics).
    The path contains a random token so the address cannot be guessed. Empty means no button."""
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
    # 2026-12-24: the "jobs-feed started" alert has its own setting (so connection alerts can be off while startup stays on)
    startup_alerts = (env.get("STARTUP_ALERTS", "").strip().lower() or "main")
    if startup_alerts not in CONNECTION_ALERT_TARGETS:
        raise ConfigError("STARTUP_ALERTS: main, ops или off")
    done_folder = env.get("IMAP_DONE_FOLDER", "Обработано").strip() or "Обработано"
    # 2026-12-24: hh.ru notices as separate alerts (all kinds by default; empty = old behaviour, such mail is left alone).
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
        # 2026-12-24: processed messages are deleted from the mailbox (a copy stays in the DB for RAW_RETENTION_DAYS days).
        # The processed folder (IMAP_DONE_FOLDER; messages were moved there before 1.2.0) is parsed and cleaned the same way, without alerts.
        imap_cleanup_folders=_list(env, "IMAP_CLEANUP_FOLDERS", (done_folder,)),
        # If Yandex put messages we deleted into its Trash folder, erase them from there too (only our Message-IDs).
        imap_trash_cleanup=_flag(env, "IMAP_TRASH_CLEANUP", True),
        # Connection check: every POLL_INTERVAL; if no address is reachable -> IMAP_RETRY_ATTEMPTS retries
        # every IMAP_RETRY_DELAY, then back to the normal interval. Connect timeout is IMAP_TIMEOUT.
        imap_timeout=_int(env, "IMAP_TIMEOUT", 30, 1),
        imap_host_gap=float(_int(env, "IMAP_HOST_GAP", 10, 0)),
        imap_retry_attempts=_int(env, "IMAP_RETRY_ATTEMPTS", 5, 0),
        imap_retry_delay=_int(env, "IMAP_RETRY_DELAY", 60, 1),
        imap_senders=senders,
        database_url=_required(env, "DATABASE_URL"),
        telegram_token=_required(env, "TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_required(env, "TELEGRAM_CHAT_ID"),
        telegram_api_url=(env.get("TELEGRAM_API_URL", "").strip() or "https://api.telegram.org").rstrip("/"),
        # Ops chat (TG_BOT_TOKEN/TG_CHAT_ID) is optional. Without it failures only go to the log.
        ops_token=_optional(env, "TG_BOT_TOKEN"),
        ops_chat_id=_optional(env, "TG_CHAT_ID"),
        # 1.4.0 (2026-12-28): optional alert gateway (TV_URL, TV_TOKEN) for ops messages;
        # the ops bot (TG_BOT_TOKEN/TG_CHAT_ID) is the fallback.
        tv_url=(_optional(env, "TV_URL") or "").rstrip("/") or None,
        tv_token=_optional(env, "TV_TOKEN"),
        host_label=env.get("HOST_LABEL", "").strip() or "jobs-feed",
        default_city=_optional(env, "DEFAULT_CITY", "Самара"),
        # 2026-12-24: used to be FILTER_CITY (a hard filter); now a priority: Samara first, otherwise the nearest city.
        priority_city=_optional(env, "PRIORITY_CITY", _optional(env, "FILTER_CITY", "Самара")),
        # Do not resend a vacancy with the same title: 0 = never, N = at most once every N days.
        title_repeat_days=_int(env, "TITLE_REPEAT_DAYS", 0, 0),
        raw_retention_days=_int(env, "RAW_RETENTION_DAYS", 7, 1),
        new_mail_alerts=_flag(env, "NEW_MAIL_ALERTS", True),
        # 2026-12-24: stop words (Avito and hh.ru) are applied by a separate filter process from a file; empty = disabled.
        stop_words_file=env.get("STOP_WORDS_FILE", "/app/stop-words.txt").strip() or None,
        filter_interval=_int(env, "FILTER_INTERVAL", 10, 1),
        # How long the main process waits for the filter's verdict on new vacancies before sending what is ready.
        filter_wait=_int(env, "FILTER_WAIT", 30, 0),
        # Weekly summaries (hh, then vacancies), and PROCESSED_PURGE_DELAY_MIN later the cleanup of the processed folder
        # (by default: summary at 10:00, cleanup and its alert at 12:00).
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
        # 2026-12-24: no more "10 at a time" digests - each vacancy is posted separately, at most ALERT_PER_PASS per pass
        # (40 x 3 s = 2 min); the rest of the queue goes out in later passes. ALERT_DIGEST_OVER is no longer read.
        alert_per_pass=_int(env, "ALERT_PER_PASS", 40, 1),
        stop_words_url=stop_words_url,
        stop_words_path=stop_words_path,
        send_gap=float(_int(env, "ALERT_SEND_GAP_MS", 3000, 0)) / 1000,
    )
