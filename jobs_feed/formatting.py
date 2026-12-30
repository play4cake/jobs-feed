"""EN: Telegram message texts (HTML parse_mode).
RU: Тексты сообщений Telegram (HTML parse_mode).
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape

from .hh_notices import Notice
from .models import Vacancy


SOURCE_NAMES = {"hh.ru": "hh.ru", "avito.ru": "Авито"}
BUTTON_TEXT = "Открыть"


def _place(vacancy: Vacancy) -> str | None:
    parts = [part for part in (vacancy.city, vacancy.location) if part]
    # EN: On Avito the location often already includes the city - do not repeat it.
    # RU: У Avito location часто уже содержит город - не дублируем.
    if len(parts) == 2 and parts[0].casefold() in parts[1].casefold():
        parts = parts[1:]
    return " · ".join(parts) or None


def _when(vacancy: Vacancy) -> str | None:
    if vacancy.email_date is None:
        return None
    # EN: The local time zone of the process (TZ or /etc/localtime, e.g. Podman --tz / Quadlet Timezone=).
    # RU: Местный часовой пояс процесса (TZ или /etc/localtime, например Podman --tz / Quadlet Timezone=).
    return vacancy.email_date.astimezone().strftime("%d.%m %H:%M")


def vacancy_message(vacancy: Vacancy) -> str:
    """EN: A single vacancy: title, company, salary, location, source. The link goes into a button.
    RU: Одна вакансия: заголовок, компания, зарплата, место, источник. Ссылка - кнопкой.
    """
    lines = [f"💼 <b>{escape(vacancy.title)}</b>"]
    if vacancy.company:
        lines.append(f"🏢 {escape(vacancy.company)}")
    if vacancy.salary:
        lines.append(f"💰 {escape(vacancy.salary)}")
    place = _place(vacancy)
    if place:
        lines.append(f"📍 {escape(place)}")
    tail = SOURCE_NAMES.get(vacancy.source, vacancy.source)
    when = _when(vacancy)
    lines.append(f"🔗 {escape(tail)}" + (f" · {when}" if when else ""))
    return "\n".join(lines)


def button_url(vacancy: Vacancy) -> str | None:
    url = vacancy.url or ""
    return url if url.startswith(("https://", "http://")) else None


def ops_message(host_label: str, title: str, lines: Sequence[str]) -> str:
    """EN: An ops message for the ops chat.
    RU: Служебное сообщение для служебного чата.
    """
    body = [f"🟠 <b>jobs-feed · {escape(title)}</b>", f"🖥 {escape(host_label)}"]
    body.extend(escape(line) for line in lines)
    return "\n".join(body)


def new_mail_message(by_source: dict[str, int]) -> str:
    """EN: 2026-12-24 (1.2.0): "new mail arrived" - no details; the vacancies follow as separate messages.
    RU: 2026-12-24 (1.2.0): «пришли новые письма» - без деталей, вакансии идут следом отдельными сообщениями.
    """
    total = sum(by_source.values())
    parts = [f"{SOURCE_NAMES.get(source, source)} {count}" for source, count in sorted(by_source.items()) if count]
    tail = f" · {escape(' · '.join(parts))}" if parts else ""
    return f"📬 <b>Новые письма: {total}</b>{tail}"


def _duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "меньше минуты"
    if minutes < 60:
        return f"{minutes} мин"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes} мин" if minutes else f"{hours} ч"


def connection_message(statuses: Sequence[tuple[str, bool]], down_for: float | None = None) -> str:
    """EN: 2026-12-24 (1.2.0): a small "mail connection restored" alert plus the status of each IMAP address.
       Telegram has no small font, so the addresses are monospace text in a blockquote (looks smaller than the body).
    RU: 2026-12-24 (1.2.0): микроалерт «связь с почтой восстановлена» + статус каждого адреса IMAP.
       Мелкого шрифта в Telegram нет: адреса моноширинным текстом в цитате (визуально мельче основного).
    """
    head = "🟢 <b>Почта снова на связи</b>"
    if down_for:
        head += f" · не было {_duration(down_for)}"
    rows = [f"{'🟢' if ok else '🔴'} <code>{escape(host)}</code>" for host, ok in statuses]
    return head + "\n<blockquote>" + "\n".join(rows) + "</blockquote>"


# EN: 2026-12-24: hh.ru notices (resume views, invitations, rejections, chat) are separate alerts.
#   Silent: views and rejections; with sound: invitations and employer messages.
# RU: 2026-12-24: уведомления hh.ru (просмотры резюме, приглашения, отказы, чат) - отдельные алерты.
#   Без звука: просмотры и отказы; со звуком: приглашения и сообщения работодателя.
NOTICE_SILENT = frozenset({"views_daily", "views", "reject"})
NOTICE_BUTTONS = {
    "views_daily": "Кто смотрел",
    "views": "Кто смотрел",
    "invite": "Открыть отклик",
    "reject": "Открыть отклик",
    "chat": "Открыть чат",
    "avito_chat": "Открыть чат",
}
NOTICE_EMPLOYERS_SHOWN = 10


def notice_message(notice: Notice) -> str:
    """EN: Alert text for an hh notice or an Avito message. If no details were found, show the e-mail subject.
    RU: Текст алерта по уведомлению hh или сообщению Авито. Деталей не нашлось - показываем тему письма.
    """
    kind = notice.kind
    if kind == "views_daily":
        head = f"👀 <b>Резюме посмотрели: {notice.count}</b> · за день" if notice.count else "👀 <b>Просмотры резюме за день</b>"
    elif kind == "views":
        head = "👀 <b>Резюме посмотрел работодатель</b>"
    elif kind == "invite":
        head = "🎉 <b>Приглашение от работодателя</b>"
    elif kind == "reject":
        head = "✖️ <b>Отказ по отклику</b>"
    elif kind == "avito_chat":
        # EN: 2026-12-24: Avito chat message (job-related or personal - not distinguished, all are sent)
        # RU: 2026-12-24: сообщение в чате Авито (о работе или личное - не различаем, присылаем все)
        head = "💬 <b>Авито: новое сообщение</b>"
        if notice.count:
            head += f" · ещё {notice.count}"
    else:
        head = "💬 <b>Сообщение от работодателя</b>"
    lines = [head]
    avito = notice.source == "avito.ru"
    if notice.vacancy:
        lines.append(f"{'📌' if avito else '💼'} {escape(notice.vacancy)}")
    if notice.employers:
        if kind == "views_daily":
            shown = notice.employers[:NOTICE_EMPLOYERS_SHOWN]
            rows = [f"🏢 {escape(name)}" for name in shown]
            rest = len(notice.employers) - len(shown)
            if rest > 0:
                rows.append(f"и ещё {rest}")
            lines.append("<blockquote>" + "\n".join(rows) + "</blockquote>")
        else:
            lines.append(f"{'👤' if avito else '🏢'} " + escape(", ".join(notice.employers[:3])))
    if notice.snippet:
        lines.append(f"<blockquote>{escape(notice.snippet)}</blockquote>")
    if not (notice.vacancy or notice.employers or notice.snippet or notice.count):
        lines.append(f"<i>{escape(notice.subject or 'без темы')}</i>")
    lines.append("🔗 Авито" if avito else "🔗 hh.ru")
    return "\n".join(lines)


def startup_message(statuses: Sequence[tuple[str, bool]], filter_up: bool | None = None) -> str:
    """EN: 2026-12-24: the "service started" alert: login to each IMAP address (one by one) and the filter process.
    RU: 2026-12-24: алерт «сервис запущен»: вход в каждый адрес IMAP (по очереди) и процесс-фильтр.
    """
    ok = sum(1 for _, up in statuses if up)
    head = f"🚀 <b>jobs-feed запущен</b> · почта {ok}/{len(statuses)}"
    rows = [f"{'🟢' if up else '🔴'} <code>{escape(host)}</code>" for host, up in statuses]
    if filter_up is not None:
        rows.append(f"{'🟢' if filter_up else '🔴'} фильтр стоп-слов")
    return head + "\n<blockquote>" + "\n".join(rows) + "</blockquote>"
