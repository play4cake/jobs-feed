"""EN: Service settings from environment variables (the container env file).
RU: Настройки сервиса из переменных окружения (env-файл контейнера).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timezone, tzinfo
import os
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .hh_notices import NOTICE_KINDS


class ConfigError(ValueError):
    """EN: A required variable is missing or a value is invalid.
    RU: Не хватает обязательной переменной или значение неверное.
    """


# EN: 2026-12-09: vacancy digests are recognised by the e-mail SUBJECT (verified on all 66 messages in the mailbox):
#     hh.ru  - "<Name>, matching vacancies", "Matching vacancies for resume: ..."
#     Avito  - "New listings", "🔎🏬 20 new listings"
#     since 1.6.0 also "Vacancies by subscription: ..." (hh.ru) and "A selection of vacancies ..." (Avito)
#   Other hh.ru/Avito mail (ads, employer conversations, "new login", "e-mail linked",
#   "the employer is not ready...", "order a service") is NOT touched by the parser: status ignored, it stays in the inbox.
#   (Subjects are quoted in English here; the real ones are in Russian, see the regex below.)
#   Override with ALERT_SUBJECTS (a case-insensitive regular expression).
# RU: 2026-12-09: рассылка вакансий определяется по ТЕМЕ письма (проверено на всех 66 письмах ящика):
#     hh.ru  - «<Имя>, подходящие вакансии», «Подходящие вакансии для резюме: ...»
#     Avito  - «Новые объявления», «🔎🏬 20 новых объявлений»
#     с 1.6.0 ещё «Вакансии по подписке: ...» (hh.ru) и «Подборка вакансий ...» (Авито)
#   Остальные письма hh.ru/Avito (реклама, переписка с работодателем, «Новый вход», «Привязка почты»,
#   «Работодатель не готов...», «Закажите услугу») парсер НЕ трогает: статус ignored, остаются во входящих.
#   (В английском тексте темы даны в переводе; настоящие темы русские, см. регулярное выражение ниже.)
#   Переопределяется переменной ALERT_SUBJECTS (регулярное выражение, без учёта регистра).
DEFAULT_ALERT_SUBJECTS = (
    r"подходящ\w*\s+ваканси|нов\w*\s+ваканси|нов\w*\s+объявлени|ваканси\w*\s+по\s+подписке|подборк\w*\s+ваканси"
)

# EN: 2026-12-24 (1.2.0): three Yandex IMAP addresses (same mailbox). They are tried in turn with an
#   IMAP_HOST_GAP pause; work goes through the first reachable one. On 12-24 imap.yandex.ru and imap.ya.ru
#   went down at the same time (timeouts on 993 from several hosts), hence imap.yandex.com in the list too.
# RU: 2026-12-24 (1.2.0): три адреса IMAP Яндекса (один ящик). Проверяются по очереди с паузой
#   IMAP_HOST_GAP; работа идёт через первый доступный. 12-24 imap.yandex.ru и imap.ya.ru
#   пропадали одновременно (таймауты на 993 с нескольких хостов), поэтому в списке и imap.yandex.com.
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
    extra_cities: tuple[tuple[str, float, float, str | None], ...]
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
    """EN: IMAP_HOSTS (comma-separated), or IMAP_HOST plus the default Yandex fallback addresses.
       An old env with a single IMAP_HOST=imap.yandex.ru automatically gets all three addresses.
    RU: IMAP_HOSTS (через запятую) или IMAP_HOST + запасные адреса Яндекса по умолчанию.
       Старый env с одним IMAP_HOST=imap.yandex.ru сам получает все три адреса.
    """
    hosts = _list(env, "IMAP_HOSTS", ())
    if hosts:
        return hosts
    single = env.get("IMAP_HOST", "").strip()
    return tuple(dict.fromkeys(((single,) if single else ()) + DEFAULT_IMAP_HOSTS))


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _weekly(env: Mapping[str, str]) -> tuple[int, int, int] | None:
    """EN: WEEKLY_REPORT="sun 10:00" -> (6, 10, 0); "off" disables weekly reports and the cleanup of the processed folder.
       2026-12-24: defaults to Sunday 10:00 (was 20:00), in the REPORT_TZ time zone.
    RU: WEEKLY_REPORT=«sun 10:00» -> (6, 10, 0); «off» - без недельных отчётов и чистки папки обработанных писем.
       2026-12-24: по умолчанию воскресенье 10:00 (было 20:00), в поясе REPORT_TZ.
    """
    raw = (env.get("WEEKLY_REPORT", "").strip().lower() or "sun 10:00")
    if raw in ("off", "0", "нет"):
        return None
    match = re.fullmatch(r"(mon|tue|wed|thu|fri|sat|sun)\s+(\d{1,2}):(\d{2})", raw)
    if not match or int(match.group(2)) > 23 or int(match.group(3)) > 59:
        raise ConfigError("WEEKLY_REPORT должен быть вида «sun 10:00» или off")
    return WEEKDAYS.index(match.group(1)), int(match.group(2)), int(match.group(3))


LOCALTIME = "/etc/localtime"


def _report_tz(env: Mapping[str, str], localtime: str = LOCALTIME) -> tzinfo:
    """EN: Time zone for the report schedule: REPORT_TZ, otherwise TZ, otherwise the system zone
       (/etc/localtime; Podman --tz and Quadlet Timezone= set only this file, not TZ), otherwise UTC.
       The python:alpine base image has tzdata, so any IANA name works.
    RU: Часовой пояс расписания отчётов: REPORT_TZ, иначе TZ, иначе системный пояс
       (/etc/localtime; Podman --tz и Quadlet Timezone= задают только этот файл, не TZ), иначе UTC.
       В базовом образе python:alpine есть tzdata, так что подходит любое имя IANA.
    """
    name = env.get("REPORT_TZ", "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            raise ConfigError(f"REPORT_TZ: неизвестный часовой пояс {name}") from None
    name = env.get("TZ", "").strip().removeprefix(":")
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            # EN: a POSIX rule such as "MSK-3" or a file path: try the system zone
            # RU: POSIX-правило вроде «MSK-3» или путь к файлу: пробуем системный пояс
            pass
    try:
        with open(localtime, "rb") as handle:
            return ZoneInfo.from_file(handle, key="localtime")
    except (OSError, ValueError):
        return timezone.utc


def _extra_cities(env: Mapping[str, str]) -> tuple[tuple[str, float, float, str | None], ...]:
    """EN: EXTRA_CITIES="Name=lat,lon[,avito-slug]; ..." - towns around your city that are not in geo.CITY_COORDS
       (large cities and regional centres). Without them such a town is not recognised in the card and counts as farthest.
    RU: EXTRA_CITIES="Название=широта,долгота[,slug Авито]; ..." - города вокруг вашего, которых нет в geo.CITY_COORDS
       (там крупные города и региональные центры). Без них такой город в карточке не распознаётся и считается самым дальним.
    """
    cities: list[tuple[str, float, float, str | None]] = []
    for entry in env.get("EXTRA_CITIES", "").split(";"):
        if not entry.strip():
            continue
        name, _, rest = entry.partition("=")
        parts = [part.strip() for part in rest.split(",")]
        try:
            if not name.strip() or len(parts) not in (2, 3):
                raise ValueError
            lat, lon = float(parts[0]), float(parts[1])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except ValueError:
            raise ConfigError(f"EXTRA_CITIES: ожидается «Город=широта,долгота[,slug Авито]», получено «{entry.strip()}»") from None
        slug = parts[2].lower() if len(parts) == 3 and parts[2] else None
        cities.append((name.strip(), lat, lon, slug))
    return tuple(cities)


def _stop_words_url(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    """EN: 2026-12-24: STOP_WORDS_URL is a public https link to stop-words.txt for the button under the weekly summary.
       jobs-feed serves its path on its own HTTP port; expose only that path on the reverse proxy (not /status, not /metrics).
       The path contains a random token so the address cannot be guessed. Empty means no button.
    RU: 2026-12-24: STOP_WORDS_URL - публичная https-ссылка на stop-words.txt для кнопки под недельной сводкой.
       Путь из неё jobs-feed отдаёт на своём HTTP-порту; на обратном прокси открывайте наружу только его (не /status, не /metrics).
       В пути случайный токен, чтобы адрес не угадывался. Пусто - без кнопки.
    """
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
    # EN: 2026-12-24: the "jobs-feed started" alert has its own setting (so connection alerts can be off while startup stays on)
    # RU: 2026-12-24: у алерта «jobs-feed запущен» своя настройка (алерты связи можно выключить, а запуск оставить)
    startup_alerts = (env.get("STARTUP_ALERTS", "").strip().lower() or "main")
    if startup_alerts not in CONNECTION_ALERT_TARGETS:
        raise ConfigError("STARTUP_ALERTS: main, ops или off")
    done_folder = env.get("IMAP_DONE_FOLDER", "Обработано").strip() or "Обработано"
    # EN: 2026-12-24: hh.ru notices as separate alerts (all kinds by default; empty = old behaviour, such mail is left alone).
    # RU: 2026-12-24: уведомления hh.ru отдельными алертами (по умолчанию все виды; пусто = как раньше, такие письма не трогаем).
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
        # EN: 2026-12-24: processed messages go to IMAP_DONE_FOLDER and are deleted once a week (a copy stays in the DB for RAW_RETENTION_DAYS days).
        #   The processed folder (IMAP_DONE_FOLDER; messages were moved there before 1.2.0) is parsed and cleaned the same way, without alerts.
        # RU: 2026-12-24: обработанные письма переносятся в IMAP_DONE_FOLDER и удаляются раз в неделю (копия остаётся в БД на RAW_RETENTION_DAYS дней).
        #   Папка обработанных писем (IMAP_DONE_FOLDER; до 1.2.0 письма переносились туда) разбирается и чистится так же, без алертов.
        imap_cleanup_folders=_list(env, "IMAP_CLEANUP_FOLDERS", (done_folder,)),
        # EN: If Yandex put messages we deleted into its Trash folder, erase them from there too (only our Message-IDs).
        # RU: Удалённые нами письма, если Яндекс положил их в папку удалённых, стираем и оттуда (только наши Message-ID).
        imap_trash_cleanup=_flag(env, "IMAP_TRASH_CLEANUP", True),
        # EN: Connection check: every POLL_INTERVAL; if no address is reachable -> IMAP_RETRY_ATTEMPTS retries
        #   every IMAP_RETRY_DELAY, then back to the normal interval. Connect timeout is IMAP_TIMEOUT.
        # RU: Проверка связи: каждые POLL_INTERVAL; нет ни одного адреса -> IMAP_RETRY_ATTEMPTS повторов
        #   через IMAP_RETRY_DELAY, потом снова обычный интервал. Таймаут подключения IMAP_TIMEOUT.
        imap_timeout=_int(env, "IMAP_TIMEOUT", 30, 1),
        imap_host_gap=float(_int(env, "IMAP_HOST_GAP", 10, 0)),
        imap_retry_attempts=_int(env, "IMAP_RETRY_ATTEMPTS", 5, 0),
        imap_retry_delay=_int(env, "IMAP_RETRY_DELAY", 60, 1),
        imap_senders=senders,
        database_url=_required(env, "DATABASE_URL"),
        telegram_token=_required(env, "TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_required(env, "TELEGRAM_CHAT_ID"),
        telegram_api_url=(env.get("TELEGRAM_API_URL", "").strip() or "https://api.telegram.org").rstrip("/"),
        # EN: Ops chat (TG_BOT_TOKEN/TG_CHAT_ID) is optional. Without it failures only go to the log.
        # RU: Служебный чат (TG_BOT_TOKEN/TG_CHAT_ID) необязателен. Без него сбои только в журнале.
        ops_token=_optional(env, "TG_BOT_TOKEN"),
        ops_chat_id=_optional(env, "TG_CHAT_ID"),
        # EN: 1.4.0 (2026-12-28): optional alert gateway (TV_URL, TV_TOKEN) for ops messages;
        #   the ops bot (TG_BOT_TOKEN/TG_CHAT_ID) is the fallback.
        # RU: 1.4.0 (2026-12-28): необязательный шлюз алертов (TV_URL, TV_TOKEN) для служебных сообщений;
        #   запасной путь - служебный бот (TG_BOT_TOKEN/TG_CHAT_ID).
        tv_url=(_optional(env, "TV_URL") or "").rstrip("/") or None,
        tv_token=_optional(env, "TV_TOKEN"),
        host_label=env.get("HOST_LABEL", "").strip() or "jobs-feed",
        # EN: No city by default: without DEFAULT_CITY a card gets only the city found in it;
        #   without PRIORITY_CITY no city takes precedence (the first vacancy of a title is sent).
        # RU: Города по умолчанию нет: без DEFAULT_CITY у карточки только город, найденный в ней самой;
        #   без PRIORITY_CITY приоритетного города нет (уходит первая вакансия с таким названием).
        default_city=_optional(env, "DEFAULT_CITY"),
        # EN: 2026-12-24: used to be FILTER_CITY (a hard filter); now a priority: this city first, otherwise the nearest one.
        # RU: 2026-12-24: был FILTER_CITY (жёсткий фильтр), теперь приоритет: этот город, иначе ближайший.
        priority_city=_optional(env, "PRIORITY_CITY", _optional(env, "FILTER_CITY")),
        extra_cities=_extra_cities(env),
        # EN: Do not resend a vacancy with the same title: 0 = never, N = at most once every N days.
        # RU: Повтор вакансии с тем же названием не присылать: 0 = никогда, N = не чаще раза в N дней.
        title_repeat_days=_int(env, "TITLE_REPEAT_DAYS", 0, 0),
        raw_retention_days=_int(env, "RAW_RETENTION_DAYS", 7, 1),
        new_mail_alerts=_flag(env, "NEW_MAIL_ALERTS", True),
        # EN: 2026-12-24: stop words (Avito and hh.ru) are applied by a separate filter process from a file; empty = disabled.
        # RU: 2026-12-24: стоп-слова (Авито и hh.ru) применяет отдельный процесс-фильтр по файлу; пусто = выключено.
        stop_words_file=env.get("STOP_WORDS_FILE", "/app/stop-words.txt").strip() or None,
        filter_interval=_int(env, "FILTER_INTERVAL", 10, 1),
        # EN: How long the main process waits for the filter's verdict on new vacancies before sending what is ready.
        # RU: Сколько основной процесс ждёт решения фильтра по новым вакансиям, прежде чем слать то, что готово.
        filter_wait=_int(env, "FILTER_WAIT", 30, 0),
        # EN: Weekly summaries (hh, then vacancies), and PROCESSED_PURGE_DELAY_MIN later the cleanup of the processed folder
        #   (by default: summary at 10:00, cleanup and its alert at 12:00).
        # RU: Недельные сводки (hh, затем вакансии) и через PROCESSED_PURGE_DELAY_MIN - чистка папки обработанных писем
        #   (по умолчанию: сводка в 10:00, чистка и алерт о ней в 12:00).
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
        # EN: 2026-12-24: no more "10 at a time" digests - each vacancy is posted separately, at most ALERT_PER_PASS per pass
        #   (40 x 3 s = 2 min); the rest of the queue goes out in later passes. ALERT_DIGEST_OVER is no longer read.
        # RU: 2026-12-24: сводок «по 10» больше нет - каждая вакансия отдельно, за проход не больше ALERT_PER_PASS
        #   (40 x 3 с = 2 мин), остаток очереди уходит в следующих проходах. ALERT_DIGEST_OVER больше не читается.
        alert_per_pass=_int(env, "ALERT_PER_PASS", 40, 1),
        stop_words_url=stop_words_url,
        stop_words_path=stop_words_path,
        send_gap=float(_int(env, "ALERT_SEND_GAP_MS", 3000, 0)) / 1000,
    )
