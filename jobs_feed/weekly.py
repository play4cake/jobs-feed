"""EN: Weekly reports and cleanup of the "Processed" folder (2026-12-24).

   Sunday 10:00 local time (WEEKLY_REPORT; previously 20:00): first a summary of hh notifications (resume views,
   invitations, rejections, chat), then a summary of the week's vacancies (Avito + hh.ru): total count,
   per source, per title ("Librarian — 4: addresses…"), followed by a "🚫 Stop words" button linking to a
   text file (how many vacancies each word filtered out + the full list).
   The same vacancy from different e-mails is counted once. PROCESSED_PURGE_DELAY_MIN (120 min, i.e. at 12:00) after the
   report, e-mails in the "Processed" folder are deleted and a cleanup alert is sent.
RU: Недельные сводки и чистка папки «Обработано» (2026-12-24).

   Воскресенье 10:00 по местному времени (WEEKLY_REPORT; было 20:00): сначала сводка по уведомлениям hh (просмотры
   резюме, приглашения, отказы, чат), потом сводка по вакансиям за неделю (Авито + hh.ru): сколько всего,
   по источникам, по названиям («Библиотекарь — 4: адреса…»), под ней кнопка «🚫 Стоп-слова» со ссылкой на
   текстовый файл (сколько вакансий отсеяло каждое слово + весь список).
   Одна и та же вакансия из разных писем считается один раз. Через PROCESSED_PURGE_DELAY_MIN (120 мин, то есть в 12:00)
   после сводки письма из папки «Обработано» удаляются и приходит алерт о чистке.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from html import escape

from .filter_service import NOTE_STOP_WORD
from .postgres_store import ReportVacancy

SOURCE_NAMES = {"hh.ru": "hh.ru", "avito.ru": "Авито"}
# EN: Telegram allows 4096 characters per message; leave room for markup
# RU: У Telegram 4096 символов на сообщение, оставляем запас на разметку
MESSAGE_LIMIT = 3800
PLACES_SHOWN = 3
COMPANIES_SHOWN = 10
INVITES_SHOWN = 10


def last_slot(now: datetime, weekly: tuple[int, int, int]) -> datetime:
    """EN: Latest scheduled moment (weekday, hour, minute) not later than now (now must be timezone-aware).
    RU: Последний момент расписания (день недели, час, минута) не позже now (now - с часовым поясом).
    """
    weekday, hour, minute = weekly
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0) - timedelta(days=(now.weekday() - weekday) % 7)
    if slot > now:
        slot -= timedelta(days=7)
    return slot


def period_text(since: datetime, until: datetime) -> str:
    return f"{since:%d.%m}–{(until - timedelta(seconds=1)):%d.%m}"


def _summary_key(vacancy: ReportVacancy) -> tuple[str, ...]:
    """EN: One vacancy from different e-mails gets one key: the site ID if present, otherwise the card fields.
    RU: Одна вакансия из разных писем - один ключ. Есть ID на сайте - по нему, иначе по полям карточки.
    """
    if vacancy.source_id:
        return (vacancy.source, vacancy.source_id)
    return (
        vacancy.source,
        vacancy.title_key or vacancy.title.casefold(),
        (vacancy.location or vacancy.city or "").casefold(),
        (vacancy.salary or "").casefold(),
    )


def _sources_text(sources: Counter[str]) -> str:
    if len(sources) == 1:
        return SOURCE_NAMES.get(next(iter(sources)), next(iter(sources)))
    return " · ".join(f"{SOURCE_NAMES.get(name, name)} {count}" for name, count in sorted(sources.items()))


def stop_word_items(rows: Sequence[ReportVacancy]) -> list[tuple[str, str]]:
    """EN: 2026-12-24: the week's vacancies dropped by stop words as (stop word, source); one vacancy from different e-mails counts once.
    RU: 2026-12-24: отсеянные стоп-словами вакансии недели: (стоп-слово, источник), одна вакансия из разных писем - один раз.
    """
    filtered: dict[tuple[str, ...], tuple[str, str]] = {}
    for vacancy in rows:
        if (vacancy.alert_note or "").startswith(NOTE_STOP_WORD):
            word = vacancy.alert_note.partition(":")[2].strip() or "?"  # type: ignore[union-attr]
            filtered.setdefault(_summary_key(vacancy), (word, vacancy.source))
    return list(filtered.values())


def vacancy_report(rows: Sequence[ReportVacancy], since: datetime, until: datetime) -> list[str]:
    """EN: Vacancy report: totals + lines "Title — N (source): places", sorted by N descending.
       A long report is split into several messages.
    RU: Сводка по вакансиям: итоги + строки «Название — N (источник): места», по убыванию N.
       Длинная сводка делится на несколько сообщений.
    """
    seen: set[tuple[str, ...]] = set()
    filtered: set[tuple[str, ...]] = set()
    by_source: Counter[str] = Counter()
    groups: dict[str, dict[str, object]] = {}
    for vacancy in rows:
        key = _summary_key(vacancy)
        if (vacancy.alert_note or "").startswith(NOTE_STOP_WORD):
            filtered.add(key)
            continue
        if key in seen:
            continue
        seen.add(key)
        by_source[vacancy.source] += 1
        group = groups.setdefault(
            vacancy.title_key or vacancy.title.casefold(),
            {"title": vacancy.title, "count": 0, "sources": Counter(), "places": []},
        )
        group["count"] = int(group["count"]) + 1  # type: ignore[call-overload]
        group["sources"][vacancy.source] += 1  # type: ignore[index]
        place = vacancy.location or vacancy.city
        places: list[str] = group["places"]  # type: ignore[assignment]
        if place and place not in places:
            places.append(place)

    head = f"📊 <b>Вакансии за неделю</b> · {period_text(since, until)}"
    total = sum(by_source.values())
    summary = [head]
    if total:
        parts = " · ".join(f"{SOURCE_NAMES[name]} {by_source.get(name, 0)}" for name in ("avito.ru", "hh.ru"))
        summary.append(f"Всего {total}: {parts} · названий {len(groups)}")
    else:
        summary.append("Новых вакансий не было")
    if filtered:
        summary.append(f"Отсеяно стоп-словами: {len(filtered)}")

    ordered = sorted(groups.values(), key=lambda g: (-int(g["count"]), str(g["title"]).casefold()))  # type: ignore[call-overload]
    lines: list[str] = []
    for number, group in enumerate(ordered, start=1):
        places: list[str] = group["places"]  # type: ignore[assignment]
        shown = ", ".join(escape(place) for place in places[:PLACES_SHOWN])
        rest = len(places) - PLACES_SHOWN
        tail = f": {shown}" + (f" +{rest}" if rest > 0 else "") if shown else ""
        lines.append(
            f"{number}. <b>{escape(str(group['title']))}</b> — {group['count']} "
            f"({escape(_sources_text(group['sources']))}){tail}"  # type: ignore[arg-type]
        )

    messages: list[str] = []
    current = "\n".join(summary)
    if lines:
        current += "\n"
    for line in lines:
        if len(current) + 1 + len(line) > MESSAGE_LIMIT:
            messages.append(current)
            current = f"📊 <b>Вакансии за неделю</b> · продолжение"
        current += "\n" + line
    messages.append(current)
    return messages


def _fold(word: str) -> str:
    return word.casefold().replace("ё", "е")


def stop_word_counts(items: Sequence[tuple[str, str]], since: datetime, until: datetime) -> str:
    """EN: 2026-12-24: "how many vacancies each word filtered out this week" block, plain text for stop-words.txt
       behind the stop-words button under the vacancy report (no separate alert). Words sorted alphabetically (ё = е).
    RU: 2026-12-24: блок «сколько вакансий отсеяло каждое слово за неделю», обычный текст для stop-words.txt
       по кнопке стоп-слов под сводкой вакансий (отдельного алерта нет). Слова по алфавиту (ё = е).
    """
    words: dict[str, Counter[str]] = {}
    by_source: Counter[str] = Counter()
    for word, source in items:
        words.setdefault(word, Counter())[source] += 1
        by_source[source] += 1
    parts = " · ".join(f"{SOURCE_NAMES[name]} {by_source.get(name, 0)}" for name in ("avito.ru", "hh.ru"))
    lines = [f"Неделя {period_text(since, until)}: отсеяно {len(items)} ({parts})"]
    for word in sorted(words, key=_fold):
        sources = words[word]
        lines.append(f"  {word} — {sum(sources.values())} ({_sources_text(sources)})")
    return "\n".join(lines)


def _label(word: str) -> str:
    """EN: "!Example" (stronger than the allow list) is shown on the page with a mark that means "always".
    RU: "!Example" (сильнее белого списка) на странице выглядит как «Example (всегда)».
    """
    return f"{word[1:].strip()} (всегда)" if word.startswith("!") else word


def stop_words_page(counts: str | None, words: Sequence[str] | None, allowed: Sequence[str] = ()) -> str:
    """EN: Text of stop-words.txt: last week's totals + the current list (professions, companies) in alphabetical order.
       words is as returned by load_stop_words (companies prefixed with "="); None means the filter is disabled.
       allowed is the allow list; its section appears only if the list is not empty.
    RU: Текст stop-words.txt: итоги последней недели + действующий список (профессии, компании) по алфавиту.
       words - как из load_stop_words (компании с префиксом «=»); None - фильтр выключен.
       allowed - белый список; раздел есть, только если список не пуст.
    """
    lines = ["jobs-feed · стоп-слова", "", counts or "Недельной сводки ещё не было.", ""]
    if words is None:
        lines.append("Фильтр стоп-слов выключен (STOP_WORDS_FILE пустой).")
        return "\n".join(lines) + "\n"
    professions = sorted((_label(word) for word in words if not word.startswith("=")), key=_fold)
    companies = sorted((_label(word[1:]) for word in words if word.startswith("=")), key=_fold)
    lines.append(f"Профессии ({len(professions)}) — ищутся и внутри слова:")
    lines.extend(f"  {word}" for word in professions)
    lines += ["", f"Компании ({len(companies)}) — только с начала слова:"]
    lines.extend(f"  {word}" for word in companies)
    if allowed:
        lines += ["", f"Белый список ({len(allowed)}) — слово в названии, важнее стоп-слов:"]
        lines.extend(f"  {word}" for word in sorted(allowed, key=_fold))
    return "\n".join(lines) + "\n"


def notice_report(rows: Sequence[tuple[str | None, str | None]], since: datetime, until: datetime) -> str:
    """EN: Weekly summary of hh notifications: resume views (digests and instant ones, companies),
       invitations (vacancy — company), rejections and messages as counts.
    RU: Сводка уведомлений hh за неделю: просмотры резюме (сводки и моментальные, компании),
       приглашения (вакансия — компания), отказы и сообщения - числом.
    """
    seen: set[str] = set()
    daily = instant = views_total = 0
    views_known = False
    companies: Counter[str] = Counter()
    invites: list[str] = []
    rejects = chats = avito_chats = 0
    for message_id, data in rows:
        if message_id:
            if message_id in seen:
                continue
            seen.add(message_id)
        try:
            notice = json.loads(data or "{}")
        except ValueError:
            continue
        kind = notice.get("kind")
        employers = [str(name) for name in notice.get("employers") or []]
        if kind == "views_daily":
            daily += 1
            if isinstance(notice.get("count"), int):
                views_total += notice["count"]
                views_known = True
            companies.update(employers)
        elif kind == "views":
            instant += 1
            companies.update(employers)
        elif kind == "invite":
            vacancy = notice.get("vacancy")
            who = ", ".join(employers[:2])
            invites.append(" — ".join(part for part in (vacancy, who) if part) or "без деталей")
        elif kind == "reject":
            rejects += 1
        elif kind == "chat":
            chats += 1
        elif kind == "avito_chat":
            avito_chats += 1

    # EN: 2026-12-24: Avito messages get their own line; without them the title stays the same
    # RU: 2026-12-24: сообщения Авито - отдельной строкой; без них заголовок прежний
    title = "hh.ru и Авито" if avito_chats else "hh.ru"
    lines = [f"📊 <b>{title} за неделю</b> · {period_text(since, until)}"]
    if daily:
        lines.append(f"👀 Просмотры резюме: {views_total} по {daily} сводк{'е' if daily == 1 else 'ам'}"
                     if views_known else f"👀 Сводок о просмотрах резюме: {daily}")
    if instant:
        lines.append(f"👀 Моментальных уведомлений о просмотрах: {instant}")
    if companies:
        top = [f"🏢 {escape(name)}" + (f" ×{count}" if count > 1 else "") for name, count in companies.most_common(COMPANIES_SHOWN)]
        rest = len(companies) - COMPANIES_SHOWN
        lines.append("<blockquote>" + " · ".join(top) + (f" · и ещё {rest}" if rest > 0 else "") + "</blockquote>")
    if invites:
        lines.append(f"🎉 Приглашения: {len(invites)}")
        shown = [escape(item) for item in invites[:INVITES_SHOWN]]
        if len(invites) > INVITES_SHOWN:
            shown.append(f"и ещё {len(invites) - INVITES_SHOWN}")
        lines.append("<blockquote>" + "\n".join(shown) + "</blockquote>")
    tail = [
        part
        for part in (
            f"✖️ Отказы: {rejects}" if rejects else "",
            f"💬 Сообщения: {chats}" if chats else "",
            f"💬 Сообщения Авито: {avito_chats}" if avito_chats else "",
        )
        if part
    ]
    if tail:
        lines.append(" · ".join(tail))
    if len(lines) == 1:
        lines.append("Просмотров резюме, приглашений и сообщений не было")
    return "\n".join(lines)


def purge_message(folder: str, deleted: int, by_source: dict[str, int], kept: int, trash: int) -> str:
    """EN: Alert about the "Processed" folder cleanup after the weekly report.
    RU: Алерт о чистке папки «Обработано» после недельной сводки.
    """
    lines = [f"🧹 <b>Чистка «{escape(folder)}»</b> · удалено писем: {deleted}"]
    details = []
    parts = " · ".join(f"{SOURCE_NAMES.get(name, name)} {count}" for name, count in sorted(by_source.items()) if count)
    if parts:
        details.append(parts)
    if trash:
        details.append(f"из «Удалённых»: {trash}")
    if kept:
        details.append(f"оставлено (нет в базе): {kept}")
    if details:
        lines.append("<blockquote>" + "\n".join(escape(line) for line in details) + "</blockquote>")
    return "\n".join(lines)
