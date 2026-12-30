"""EN: hh.ru notification e-mails -> separate alerts (2026-12-24, matching the hh notification settings).

   Kinds (the "E-mail" toggles in the hh settings):
   - views_daily - "Resume views: daily summary";
   - views       - "Resume views: instant notifications";
   - invite      - invitation to a vacancy / interview ("Invitations and rejections");
   - reject      - rejection of an application ("Invitations and rejections");
   - chat        - "Chat messages".
   - avito_chat  - Avito "You have a new message" / "You have new messages"
                   (2026-12-24: an alert for every Avito message; job and personal chats cannot be told apart, so all are sent).
   "New vacancies for you" and "Saved searches" are vacancy digests; email_parser handles them.
   (Names and subjects are given in English here; the real ones are in Russian.)

   There are no samples of these e-mails, so parsing relies on generic signs:
   - kind - from the subject (for "Reply to your application" also from the body);
   - details - from hh.ru links: /employer/<id> - company, /vacancy/<id> - vacancy,
     chat / applications / view history - the button; the view count comes from the subject or body;
   - if no details are found, the alert shows the e-mail subject.
   A copy of the e-mail stays in the DB for 7 days and the alert is built from it at send time, so parsing
   can be refined on the first real e-mails without losing the queue.
RU: Письма-уведомления hh.ru -> отдельные алерты (2026-12-24, по настройкам уведомлений hh).

   Виды (переключатели «Почта» в настройках hh):
   - views_daily - «Просмотры резюме: сводка за день»;
   - views       - «Просмотры резюме: моментальные уведомления»;
   - invite      - приглашение на вакансию / собеседование («Приглашения и отказы»);
   - reject      - отказ по отклику («Приглашения и отказы»);
   - chat        - «Сообщения в чате».
   - avito_chat  - Авито «Вам пришло новое сообщение» / «Вам пришли новые сообщения»
                   (2026-12-24: алерт на каждое сообщение Авито; работу от личной переписки не отличить, приходят все).
   «Новые вакансии для вас» и «Автопоиски» - это рассылки вакансий, их разбирает email_parser.
   (В английском тексте названия и темы даны в переводе; настоящие русские.)

   Образцов этих писем нет, поэтому разбор по общим признакам:
   - вид - по теме письма (для «Ответ на ваш отклик» ещё и по тексту);
   - детали - по ссылкам hh.ru: /employer/<id> - компания, /vacancy/<id> - вакансия,
     чат / отклики / история просмотров - кнопка; число просмотров - из темы или текста;
   - деталей не нашлось - в алерте тема письма.
   Копия письма 7 дней лежит в БД, и алерт собирается из неё в момент отправки: по первым настоящим
   письмам разбор можно уточнить, не теряя очередь.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from email import policy
from email.message import Message
from email.parser import BytesParser
from typing import Literal
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from .email_parser import (
    DEFAULT_TRUSTED_AUTHSERV,
    UnsupportedSenderError,
    _EmailHTMLTree,
    _Element,
    _html_parts,
    _source_from_message,
    _text_parts,
    _verify_sender,
    _walk,
)

NoticeKind = Literal["views_daily", "views", "invite", "reject", "chat", "avito_chat"]
NOTICE_KINDS: tuple[NoticeKind, ...] = ("views_daily", "views", "invite", "reject", "chat", "avito_chat")

# EN: Where the button points if the e-mail has no suitable hh.ru link.
# RU: Куда вести кнопку, если в письме не нашлось подходящей ссылки hh.ru.
FALLBACK_URLS: dict[str, str] = {
    "views_daily": "https://hh.ru/applicant/resumes",
    "views": "https://hh.ru/applicant/resumes",
    "invite": "https://hh.ru/applicant/negotiations",
    "reject": "https://hh.ru/applicant/negotiations",
    "chat": "https://hh.ru/applicant/negotiations",
    # EN: links in Avito e-mails are extended-profile/switch with profile login parameters: never expose them in the channel
    # RU: ссылки в письме Авито - extended-profile/switch с параметрами входа в профиль: в канал их не выносим
    "avito_chat": "https://www.avito.ru/profile/messenger",
}


@dataclass(frozen=True, slots=True)
class Notice:
    kind: NoticeKind
    subject: str
    count: int | None = None
    employers: tuple[str, ...] = ()
    vacancy: str | None = None
    url: str | None = None
    snippet: str | None = None
    source: str = "hh.ru"


def _fold(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")


_VIEWS = re.compile(r"просмотр|посмотрел|смотрел|заинтересовал")
_DAILY_SUBJECT = re.compile(r"сводк|за\s+(?:день|сутки|недел)|вчера|\d+\s+(?:раз|просмотр|работодател|компани)")
_DAILY_TEXT = re.compile(r"сводк|за\s+(?:день|сутки)")
_INVITE = re.compile(r"приглаш")
_REJECT = re.compile(r"отказ|к\s+сожалению|не\s+готов\w*\s+(?:пригласить|продолжить|предложить)")
_CHAT = re.compile(r"сообщени|написал|\bчат")
# EN: 2026-12-24: "Reply to your resume" - an employer e-mail from *.hh.ru (such invitations used to end up ignored)
# RU: 2026-12-24: «Ответ на Ваше резюме» - письмо работодателя с *.hh.ru (раньше такие приглашения попадали в ignored)
_RESPONSE = re.compile(r"отклик|ответ\s+работодател|ответил|ответ\w*\s+на\s+(?:ваш\w*\s+)?резюме")
# EN: "We invite you to a webinar" and other ads: count an invitation only next to job-related words.
# RU: «Приглашаем на вебинар» и прочая реклама: приглашение считаем только рядом со словами про работу.
_JOB_CONTEXT = re.compile(r"ваканси|собеседовани|интервью|отклик|работодател")


def detect_kind(subject: str, text: str) -> NoticeKind | None:
    """EN: Notice kind from the e-mail subject (and body); None - not a notice (ads, greetings).
    RU: Вид уведомления по теме (и тексту) письма; None - не уведомление (реклама, поздравления).
    """
    s = _fold(subject)
    t = _fold(text)[:5000]
    if _VIEWS.search(s) and "резюме" in f"{s} {t}":
        return "views_daily" if (_DAILY_SUBJECT.search(s) or _DAILY_TEXT.search(t)) else "views"
    if _INVITE.search(s) and _JOB_CONTEXT.search(f"{s} {t}"):
        return "invite"
    if _REJECT.search(s):
        return "reject"
    if _CHAT.search(s):
        return "chat"
    if _RESPONSE.search(s):
        if _INVITE.search(t):
            return "invite"
        if _REJECT.search(t):
            return "reject"
        return "chat"
    return None


def safe_hh_url(href: str, _depth: int = 0) -> str | None:
    """EN: Only links to https://hh.ru / *.hh.ru, without query and fragment: e-mail links may carry
       auto-login tokens, which must not reach the channel. A tracker redirect with an hh link in a parameter is unwrapped.
    RU: Ссылка только на https://hh.ru / *.hh.ru, без query и фрагмента: в ссылках писем бывают
       токены автовхода, в канал их не выносим. Трекер-редирект с hh-ссылкой в параметре разворачивается.
    """
    try:
        parsed = urlsplit(href.strip())
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not (host == "hh.ru" or host.endswith(".hh.ru")):
        return None
    if _depth < 2:
        for _, value in parse_qsl(parsed.query):
            if value.startswith(("http://", "https://")):
                inner = safe_hh_url(value, _depth + 1)
                if inner:
                    return inner
    return urlunsplit(("https", host, parsed.path or "/", "", ""))


def _role(url: str) -> str | None:
    parsed = urlsplit(url)
    host, path = parsed.hostname or "", parsed.path.lower()
    if re.search(r"/employer/\d+", path):
        return "employer"
    if re.search(r"/vacancy/\d+", path):
        return "vacancy"
    if host.startswith("chatik.") or "/chat" in path:
        return "chat"
    if "negotiation" in path:
        return "negotiations"
    if "view_history" in path or "resume_view" in path or "/resume/" in path or "/resumes" in path:
        return "views"
    return None


# EN: 2026-12-24 (1.3.1): added the words "link/here" - in the hh rejection "You can view the vacancy via this link"
#   the /vacancy/ link text is just "link", and the alert showed "💼 link".
# RU: 2026-12-24 (1.3.1): + «ссылке/здесь/тут» - в отказе hh «Посмотреть вакансию можно по этой ссылке»
#   ссылка на /vacancy/ подписана «ссылке», и в алерте было «💼 ссылке».
_GENERIC_TEXT = re.compile(
    r"^(?:посмотреть|подробнее|перейти|открыть|ответить|смотреть|все\b|узнать|откликнуться|написать|читать"
    r"|ссылк|по\s+(?:этой\s+)?ссылк|здесь\b|тут\b)"
)
_BOILERPLATE = re.compile(
    r"отписат|настро\w*\s+уведомлени|уведомлени\w*\s+можно|вправе|©|мобильн\w*\s+приложени|не\s+отвечайте"
    r"|автоматическ|этот\s+адрес|политик|служб\w*\s+поддержк|unsubscribe"
)
_BLOCK_TAGS = {"p", "td", "div", "li", "h1", "h2", "h3", "h4", "th"}
_SKIP_TAGS = {"style", "script", "head", "title"}


def _leaf_blocks(root: _Element) -> list[str]:
    """EN: Texts of "leaf" blocks (p/td/div without nested blocks), excluding style/script.
    RU: Тексты «листовых» блоков (p/td/div без вложенных блоков), без style/script.
    """
    blocks: list[str] = []

    def visit(element: _Element) -> None:
        if element.tag in _SKIP_TAGS:
            return
        children = [child for child in element.children if isinstance(child, _Element)]
        if element.tag in _BLOCK_TAGS and not any(
            child.tag in _BLOCK_TAGS for child in _walk(element)
        ):
            text = element.text()
            if text:
                blocks.append(text)
            return
        for child in children:
            visit(child)

    visit(root)
    return blocks


def _count(subject: str, text: str) -> int | None:
    for source in (_fold(subject), _fold(text)[:3000]):
        match = re.search(r"(\d{1,5})\s+(?:раз|просмотр\w*|работодател\w*|компани\w*)", source) or re.search(
            r"просмотр\w*\D{0,20}?(\d{1,5})\b", source
        )
        if match:
            return int(match.group(1))
    return None


def _snippet(blocks: list[str], subject: str, skip: set[str]) -> str | None:
    folded_subject = _fold(subject)
    for block in blocks:
        text = " ".join(block.split())
        folded = _fold(text)
        if len(text) < 40 or folded == folded_subject or _BOILERPLATE.search(folded) or text in skip:
            continue
        return text if len(text) <= 300 else text[:299].rstrip() + "…"
    return None


def _message_subject(message: Message) -> str:
    return " ".join(str(message.get("Subject") or "").split())


def parse_notice(
    raw: bytes,
    *,
    verify_sender: bool = True,
    trusted_authserv: re.Pattern[str] = DEFAULT_TRUSTED_AUTHSERV,
) -> Notice | None:
    """EN: An hh.ru notice from the e-mail, or None. A forgery (no dkim=pass for hh.ru) -> UnverifiedSenderError.
    RU: Уведомление hh.ru из письма или None. Подделка (нет dkim=pass hh.ru) -> UnverifiedSenderError.
    """
    message = BytesParser(policy=policy.default).parsebytes(raw)
    try:
        source = _source_from_message(message)
    except UnsupportedSenderError:
        return None
    if source == "avito.ru":
        return _parse_avito_chat(message, verify_sender=verify_sender, trusted_authserv=trusted_authserv)
    if source != "hh.ru":
        return None
    subject = _message_subject(message)

    anchors: list[tuple[str, str]] = []
    blocks: list[str] = []
    for html in _html_parts(message):
        tree = _EmailHTMLTree()
        tree.feed(html)
        anchors.extend(
            (element.attrs.get("href") or "", element.text())
            for element in _walk(tree.root)
            if element.tag == "a"
        )
        blocks.extend(_leaf_blocks(tree.root))
    if not blocks:
        # EN: Plain-text part only: paragraphs split on blank lines, links found by regex.
        # RU: Только текстовая часть: абзацы через пустую строку, ссылки - регуляркой.
        for text in _text_parts(message):
            blocks.extend(" ".join(part.split()) for part in re.split(r"\n\s*\n", text) if part.strip())
            anchors.extend((url.rstrip(".,;:)"), "") for url in re.findall(r"https?://[^\s<>\"]+", text))

    kind = detect_kind(subject, " ".join(blocks))
    if kind is None:
        return None
    if verify_sender:
        _verify_sender(message, "hh.ru", trusted_authserv)

    by_role: dict[str, list[tuple[str, str]]] = {}
    for href, text in anchors:
        url = safe_hh_url(href)
        if url:
            role = _role(url)
            if role:
                by_role.setdefault(role, []).append((url, " ".join(text.split())))

    def names(role: str) -> list[str]:
        result: list[str] = []
        for _, text in by_role.get(role, []):
            if text and len(text) <= 120 and not _GENERIC_TEXT.match(_fold(text)) and text not in result:
                result.append(text)
        return result

    employers = tuple(names("employer"))
    vacancies = names("vacancy")
    order = {
        "views_daily": ("views", "employer"),
        "views": ("views", "employer"),
        "invite": ("negotiations", "chat", "vacancy"),
        "reject": ("negotiations", "chat", "vacancy"),
        "chat": ("chat", "negotiations", "vacancy"),
    }[kind]
    url = next((by_role[role][0][0] for role in order if by_role.get(role)), FALLBACK_URLS[kind])

    views = kind in ("views_daily", "views")
    return Notice(
        kind=kind,
        subject=subject,
        count=_count(subject, " ".join(blocks)) if views else None,
        employers=employers[:20],
        vacancy=vacancies[0] if vacancies else None,
        url=url,
        snippet=None if views else _snippet(blocks, subject, set(employers) | set(vacancies)),
    )


_AVITO_CHAT_SUBJECT = re.compile(r"нов\w*\s+сообщени")
_AVITO_MORE = re.compile(r"^еще\s+(\d{1,4})\s+сообщени")
_AVITO_AD = re.compile(r"^объявлени\w*[:\s]*", re.IGNORECASE)


def _parse_avito_chat(
    message: Message,
    *,
    verify_sender: bool,
    trusted_authserv: re.Pattern[str],
) -> Notice | None:
    """EN: 2026-12-24: an Avito e-mail about a chat message. Markup (as of 12-24): p.intro "Listing <title>"
       (if the chat is about a listing), p.name - the sender, p.quote__content - the text and "N more messages".
       Without classes - the same by block order up to the "Reply" button.
    RU: 2026-12-24: письмо Авито о сообщении в чате. Разметка (12-24): p.intro «Объявление <название>»
       (если чат по объявлению), p.name - кто написал, p.quote__content - текст и «Ещё N сообщения».
       Классов нет - то же по порядку блоков до кнопки «Ответить».
    """
    subject = _message_subject(message)
    if not _AVITO_CHAT_SUBJECT.search(_fold(subject)):
        return None
    ad: str | None = None
    sender: str | None = None
    texts: list[str] = []
    more: int | None = None
    blocks: list[str] = []
    for html in _html_parts(message):
        tree = _EmailHTMLTree()
        tree.feed(html)
        for element in _walk(tree.root):
            classes = str(element.attrs.get("class", "")).split()
            text = " ".join(element.text().split())
            if not text:
                continue
            if "intro" in classes and ad is None:
                ad = _AVITO_AD.sub("", text).strip() or None
            elif "name" in classes and sender is None:
                sender = text
            elif "quote__content" in classes:
                found = _AVITO_MORE.match(_fold(text))
                if found:
                    more = int(found.group(1))
                elif text not in texts:
                    texts.append(text)
        blocks.extend(_leaf_blocks(tree.root))
    if not (sender or texts):
        rest: list[str] = []
        for block in blocks:
            text = " ".join(block.split())
            folded = _fold(text)
            if folded == "ответить" or _BOILERPLATE.search(folded):
                break
            found = _AVITO_MORE.match(folded)
            if found:
                more = int(found.group(1))
            elif ad is None and not rest and _AVITO_AD.match(text):
                ad = _AVITO_AD.sub("", text).strip() or None
            else:
                rest.append(text)
        if rest:
            sender, texts = rest[0], rest[1:]
    if verify_sender:
        _verify_sender(message, "avito.ru", trusted_authserv)
    snippet = " ".join(texts) or None
    if snippet and len(snippet) > 300:
        snippet = snippet[:299].rstrip() + "…"
    return Notice(
        kind="avito_chat",
        subject=subject,
        count=more,
        employers=(sender,) if sender else (),
        vacancy=ad,
        url=FALLBACK_URLS["avito_chat"],
        snippet=snippet,
        source="avito.ru",
    )
