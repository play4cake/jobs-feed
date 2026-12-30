from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from email import policy
from email.message import Message
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
import re
from typing import Iterable, Literal
from urllib.parse import parse_qs, parse_qsl, urlsplit, urlunsplit

from .geo import city_from_avito_url, detect_city, normalize
from .models import LinkKind, Source, Vacancy, extract_salary


class EmailParseError(ValueError):
    """EN: Raised when an email cannot be parsed as a supported alert.
    RU: Письмо не удалось разобрать как поддерживаемую рассылку.
    """


class UnsupportedSenderError(EmailParseError):
    """EN: Raised when the sender is not one of the supported job sites.
    RU: Отправитель не относится к поддерживаемым сайтам вакансий.
    """


class NoVacanciesFound(EmailParseError):
    """EN: Raised when a supported alert contains no recognizable vacancy cards.
    RU: В поддерживаемой рассылке нет ни одной узнаваемой карточки вакансии.
    """


class UnverifiedSenderError(EmailParseError):
    """EN: Raised when From claims hh.ru/Avito but the receiving server did not confirm DKIM.
    RU: В From указан hh.ru/Avito, но принимающий сервер не подтвердил DKIM.
    """


# EN: 2026-12-09: sender verification. The From field is easy to forge, so we trust only
#   the TOP Authentication-Results header: it is added by Yandex's inbound MX
#   (authserv-id "mail-nwsmtp-mxfront-..."). A forged header written by the sender
#   always ends up below it. All hh.ru/Avito samples have dkim=pass header.i=@<domain>.
#   2026-12-09: in 2021-2023 mail the inbound server had a different name - <node>.qloud-c.yandex.net.
# RU: 2026-12-09: проверка отправителя. Поле From подделывается легко, поэтому доверяем
#   только ВЕРХНЕМУ заголовку Authentication-Results: его дописывает входящий MX Яндекса
#   (authserv-id «mail-nwsmtp-mxfront-...»). Поддельный заголовок, вписанный самим
#   отправителем, всегда оказывается ниже. Во всех образцах hh.ru/Avito: dkim=pass header.i=@<домен>.
#   2026-12-09: в письмах 2021-2023 входящий сервер назывался иначе - <узел>.qloud-c.yandex.net.
DEFAULT_TRUSTED_AUTHSERV = re.compile(
    r"^(?:mail-nwsmtp-mxfront-[\w.-]+|[a-z0-9-]+\.qloud-c\.yandex\.net)$", re.IGNORECASE
)
_DKIM_PASS = re.compile(
    r"\bdkim=pass\b[^;]*?\bheader\.[id]=@?(?P<domain>[a-z0-9.-]+)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class _Element:
    tag: str
    attrs: dict[str, str | None]
    parent: _Element | None = None
    children: list[_Element | str] = field(default_factory=list)

    def text(self) -> str:
        parts = [
            child.text() if isinstance(child, _Element) else child
            for child in self.children
        ]
        return " ".join(" ".join(parts).split())


class _EmailHTMLTree(HTMLParser):
    _VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Element("root", {})
        self._stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = _Element(tag.lower(), dict(attrs), self._stack[-1])
        self._stack[-1].children.append(element)
        if element.tag not in self._VOID_TAGS:
            self._stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._stack[-1].children.append(
            _Element(tag.lower(), dict(attrs), self._stack[-1])
        )

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self._stack[-1].children.append(data)


def _walk(element: _Element) -> Iterable[_Element]:
    for child in element.children:
        if isinstance(child, _Element):
            yield child
            yield from _walk(child)


def _ancestor(
    element: _Element,
    predicate,
) -> _Element | None:
    current = element.parent
    while current is not None:
        if predicate(current):
            return current
        current = current.parent
    return None


def _source_from_message(message: Message) -> Source:
    sender_addresses = (
        address.lower().rsplit("@", 1)[-1].rstrip(".")
        for _, address in getaddresses([str(message.get("From", ""))])
        if "@" in address
    )
    domains = tuple(sender_addresses)
    if any(domain == "hh.ru" or domain.endswith(".hh.ru") for domain in domains):
        return "hh.ru"
    if any(domain == "avito.ru" or domain.endswith(".avito.ru") for domain in domains):
        return "avito.ru"
    raise UnsupportedSenderError("Email sender is not hh.ru or Avito")


def _domain_matches(domain: str, base: str) -> bool:
    domain = domain.lower().rstrip(".")
    return domain == base or domain.endswith("." + base)


def _verify_sender(
    message: Message,
    source: Source,
    trusted_authserv: re.Pattern[str],
) -> None:
    results = message.get_all("Authentication-Results") or []
    if not results:
        raise UnverifiedSenderError(f"{source}: no Authentication-Results header")
    top = " ".join(str(results[0]).split())
    authserv_id = top.split(";", 1)[0].strip()
    if not trusted_authserv.match(authserv_id):
        raise UnverifiedSenderError(
            f"{source}: top Authentication-Results is from untrusted server {authserv_id!r}"
        )
    if not any(
        _domain_matches(match.group("domain"), source)
        for match in _DKIM_PASS.finditer(top)
    ):
        raise UnverifiedSenderError(f"{source}: no dkim=pass for {source} in Authentication-Results")


def _message_date(message: Message) -> datetime | None:
    date_header = message.get("Date")
    if not date_header:
        return None
    try:
        return parsedate_to_datetime(str(date_header))
    except (TypeError, ValueError, OverflowError):
        return None


def _html_parts(message: Message) -> list[str]:
    return [
        part.get_content()
        for part in message.walk()
        if part.get_content_type() == "text/html"
        and isinstance(part.get_content(), str)
    ]


def _text_parts(message: Message) -> list[str]:
    return [
        part.get_content()
        for part in message.walk()
        if part.get_content_type() == "text/plain"
        and isinstance(part.get_content(), str)
    ]


def _clean_url(url: str, *, keep_query: bool) -> str:
    parsed = urlsplit(url)
    return urlunsplit(
        (
            parsed.scheme or "https",
            parsed.netloc,
            parsed.path,
            parsed.query if keep_query else "",
            "",
        )
    )


def _salary_tail(text: str, salary: str | None, title: str) -> str | None:
    remainder = text.replace(title, " ", 1)
    if salary:
        match = re.search(re.escape(salary).replace(r"\ ", r"\s+"), remainder, re.I)
        if match:
            remainder = remainder[: match.start()] + " " + remainder[match.end() :]
    remainder = " ".join(remainder.split()).strip(" -|·•,;:")
    return remainder or None


def _city_from_text(text: str, default_city: str | None, *, where: str | None = None) -> str | None:
    # EN: 2026-12-24 (1.2.0): first the city from the card's location/address line (geo tables),
    #   otherwise DEFAULT_CITY (the city of the saved searches). Previously DEFAULT_CITY was always returned,
    #   so the "priority city, otherwise the nearest city" choice could not work.
    #   Without DEFAULT_CITY: a known city mentioned anywhere in the card text, or None.
    # RU: 2026-12-24 (1.2.0): сначала город из строки местоположения/адреса карточки (таблицы geo),
    #   иначе DEFAULT_CITY (город сохранённых поисков). Раньше всегда возвращался DEFAULT_CITY,
    #   и выбор «приоритетный город, иначе ближайший» не мог работать.
    #   Без DEFAULT_CITY: известный город, упомянутый где угодно в тексте карточки, или None.
    detected = detect_city(where) if where else None
    if detected:
        return detected
    if default_city:
        return default_city
    return detect_city(text)


def _avito_place(card_text: str, title: str) -> str:
    """EN: Avito card text without the title: it holds the salary, date and location (a metro station or a town).
    RU: Текст карточки Avito без названия: там зарплата, дата и местоположение (станция метро или город).
    """
    return card_text.replace(title, " ", 1)


def _location_from_avito(text: str) -> str | None:
    match = re.search(r"\bм\.\s*([А-ЯЁ][А-Яа-яЁё-]*(?:\s+[А-Яа-яЁё-]+){0,3})", text)
    return match.group(1).strip() if match else None


# EN: 1.6.0: the caption of the button under a card (hh.ru and the Avito selection), not a part of the title or company.
# RU: 1.6.0: подпись кнопки под карточкой (hh.ru и подборка Авито), не часть названия или компании.
_CARD_BUTTON = "Посмотреть вакансию"


def _split_hh_place(text: str | None) -> tuple[str | None, str | None, str | None]:
    """EN: "Company, City, m. Station, Station" -> (company, city, metro).
       Only a known city (geo + EXTRA_CITIES) that is a whole part between commas counts, so a company
       name with a comma is not cut; an unknown town stays in the company line.
    RU: «Компания, Город, м. Станция, Станция» -> (компания, город, метро).
       Город - только известный (geo + EXTRA_CITIES) и целым куском между запятыми, поэтому компания
       с запятой в названии не режется; неизвестный посёлок остаётся в строке компании.
    """
    if not text:
        return None, None, None
    parts = [part.strip() for part in text.split(",")]
    for index, part in enumerate(parts[1:], 1):
        name = re.sub(r"\s*\([^)]*\)", "", part)
        city = detect_city(name)
        if city and len(normalize(name).split()) == len(normalize(city).split()):  # the whole part is a city · кусок целиком - город
            metro = ", ".join(parts[index + 1 :]).removeprefix("м.").strip()
            return ", ".join(parts[:index]), city, metro or None
    return text, None, None


def _parse_hh(
    tree: _EmailHTMLTree,
    email_date: datetime | None,
    default_city: str | None,
) -> list[Vacancy]:
    vacancies: list[Vacancy] = []
    for anchor in _walk(tree.root):
        if anchor.tag != "a":
            continue
        href = anchor.attrs.get("href")
        if not href:
            continue
        parsed = urlsplit(href)
        host = (parsed.hostname or "").lower()
        match = re.search(r"/vacancy/(\d+)(?:/|$)", parsed.path)
        title = anchor.text()
        if not (host == "hh.ru" or host.endswith(".hh.ru")) or not match or not title:
            continue

        card = _ancestor(
            anchor,
            lambda element: element.tag == "table"
            and "fullwidth" in str(element.attrs.get("class", "")).split(),
        )
        card_text = card.text() if card else title
        salary = extract_salary(card_text)
        company, city, location = _split_hh_place(
            _salary_tail(card_text.replace(_CARD_BUTTON, " "), salary, title)
        )
        vacancies.append(
            Vacancy(
                source="hh.ru",
                source_id=match.group(1),
                title=title,
                company=company,
                salary=salary,
                city=city or _city_from_text(card_text, default_city),
                location=location,
                url=_clean_url(href, keep_query=False),
                link_kind="vacancy",
                email_date=email_date,
                # EN: 2026-12-24: for stop words (title, salary, company). A plain-text hh invitation has no
                #   card_text: it would be the whole e-mail, and "a manager will contact you" would filter the invitation out.
                # RU: 2026-12-24: для стоп-слов (название, зарплата, компания). У текстового приглашения hh
                #   card_text нет: там всё письмо, и «менеджер свяжется с вами» отсеяло бы приглашение.
                card_text=card_text,
            )
        )
    return vacancies


def _parse_hh_plain_text(
    text: str,
    email_date: datetime | None,
    default_city: str | None,
) -> list[Vacancy]:
    invite = re.search(
        r"(?im)^\s*Приглашаем\s+на\s+вакансию\s*:?\s*(?P<title>[^\r\n]+)",
        text,
    )
    if not invite:
        return []

    title = invite.group("title").strip(" \t:;,.—-")
    if not title:
        return []

    preceding_lines = [
        line.strip()
        for line in text[: invite.start()].splitlines()
        if line.strip()
    ]
    company = next(
        (
            line.strip(" \t:;,.—-")
            for line in reversed(preceding_lines)
            if not re.match(
                r"^(?:здравствуйте|добрый\s+день|доброе\s+утро)\b",
                line,
                re.IGNORECASE,
            )
        ),
        None,
    )
    salary = extract_salary(text)
    address_match = re.search(
        r"(?im)^\s*Адрес\s*:\s*(?P<address>[^\r\n]+)",
        text,
    )
    location = address_match.group("address").strip() if address_match else None
    url: str | None = None
    source_id: str | None = None
    for candidate in re.findall(r"https?://[^\s<>]+", text, re.IGNORECASE):
        candidate = candidate.rstrip(".,;:)")
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower()
        match = re.search(r"/vacancy/(\d+)(?:/|$)", parsed.path)
        if (host == "hh.ru" or host.endswith(".hh.ru")) and match:
            source_id = match.group(1)
            url = _clean_url(candidate, keep_query=False)
            break

    return [
        Vacancy(
            source="hh.ru",
            source_id=source_id,
            title=title,
            company=company,
            salary=salary,
            city=_city_from_text(text, default_city, where=location),
            location=location,
            url=url,
            link_kind="vacancy" if url else "none",
            email_date=email_date,
        )
    ]


def _avito_item_id(href: str) -> str | None:
    # EN: 2026-12-09: an Avito card links to a generic saved-search redirect,
    #   but the itemId parameter holds the listing ID. A direct listing link
    #   (…/vakansii/<title>_<id>) is supported as well.
    # RU: 2026-12-09: у карточки Avito ссылка ведёт на общий редирект автопоиска,
    #   но в параметре itemId лежит ID объявления. Прямая ссылка на объявление
    #   (…/vakansii/<название>_<id>) тоже поддерживается.
    parsed = urlsplit(href)
    for value in parse_qs(parsed.query).get("itemId", []):
        if value.isdigit():
            return value
    match = re.search(r"_(\d{6,})/?$", parsed.path)
    return match.group(1) if match else None


def _parse_avito(
    tree: _EmailHTMLTree,
    email_date: datetime | None,
    default_city: str | None,
) -> list[Vacancy]:
    vacancies: list[Vacancy] = []
    for anchor in _walk(tree.root):
        if anchor.tag != "a":
            continue
        href = anchor.attrs.get("href")
        if not href:
            continue
        parsed = urlsplit(href)
        host = (parsed.hostname or "").lower()
        title = anchor.text()
        if not (
            (host == "avito.ru" or host.endswith(".avito.ru"))
            and title
            and _ancestor(
                anchor,
                lambda element: "item-body"
                in str(element.attrs.get("class", "")).split(),
            )
        ):
            continue

        card = _ancestor(
            anchor,
            lambda element: "item-body"
            in str(element.attrs.get("class", "")).split(),
        )
        card_text = card.text() if card else title
        salary = extract_salary(card_text)
        item_id = _avito_item_id(href)
        if item_id:
            link_kind: LinkKind = "vacancy"
        elif "autosearch/get/" in parsed.path:
            link_kind = "search"
        else:
            link_kind = "vacancy"
        vacancies.append(
            Vacancy(
                source="avito.ru",
                source_id=item_id,
                title=title,
                company=None,
                salary=salary,
                city=city_from_avito_url(href)
                or _city_from_text(card_text, default_city, where=_avito_place(card_text, title)),
                location=_location_from_avito(card_text),
                # EN: Keep the link as in the e-mail: that is the one Avito opens on the listing.
                # RU: Ссылку оставляем как в письме: именно её Avito открывает на объявление.
                url=_clean_url(href, keep_query=True),
                link_kind=link_kind,
                email_date=email_date,
                card_text=card_text,
            )
        )
    return vacancies


def _parse_avito_digest(
    tree: _EmailHTMLTree,
    email_date: datetime | None,
    default_city: str | None,
) -> list[Vacancy]:
    """EN: 1.6.0: the e-mail "A selection of vacancies based on your searches": title, salary, schedule, address, button.
       There are no item-body blocks; the listing number is in the link avito.ru/<number> inside two redirects.
    RU: 1.6.0: письмо «Подборка вакансий на основе ваших поисков»: название, зарплата, график, адрес, кнопка.
       Блоков item-body нет, номер объявления - в ссылке avito.ru/<номер> внутри двух редиректов.
    """
    vacancies: dict[str, Vacancy] = {}
    for anchor in _walk(tree.root):
        if anchor.tag != "a":
            continue
        title = " ".join(anchor.text().split())
        if not title or title == _CARD_BUTTON:
            continue
        item_id = None
        for url in _expanded_urls(anchor.attrs.get("href") or ""):
            try:
                parsed = urlsplit(url)
                host = (parsed.hostname or "").lower()
            except ValueError:
                continue
            match = re.fullmatch(r"/(\d{6,})/?", parsed.path)
            if match and (host == "avito.ru" or host.endswith(".avito.ru")):
                item_id = match.group(1)
        # EN: The first link to a listing is its title, the next ones are the salary and the button.
        # RU: Первая ссылка на объявление - название, следующие - зарплата и кнопка.
        if not item_id or item_id in vacancies:
            continue
        card = _ancestor(anchor, lambda element: _CARD_BUTTON in element.text())
        card_text = " ".join((card.text() if card else title).split())
        address_match = re.search(r"Адрес:\s*(.+?)\s*(?:" + _CARD_BUTTON + r"|$)", card_text)
        address = address_match.group(1) if address_match else None
        vacancies[item_id] = Vacancy(
            source="avito.ru",
            source_id=item_id,
            title=title,
            company=None,
            salary=extract_salary(card_text.replace(title, " ", 1)),
            city=_city_from_text(card_text, default_city, where=address),
            location=address,
            # EN: Not the link from the e-mail: it contains the recipient's token.
            # RU: Не ссылка из письма: в ней токен получателя.
            url=f"https://www.avito.ru/{item_id}",
            link_kind="vacancy",
            email_date=email_date,
            card_text=card_text.replace(_CARD_BUTTON, " ").strip(),
        )
    return list(vacancies.values())


# EN: 2026-12-24: what an Avito listings e-mail is about. The "N new listings" subject also comes with
#   real estate (on 12-24, 20 offices and retail spaces from a "🔎🏬 20 new listings" e-mail got into the DB as "vacancies"),
#   and a vacancy may also arrive in a non-standard e-mail (e.g. a single "new vacancy found" - it should be
#   sent too). Vacancy signs: the word "vacancy" in the subject, the saved-search caption '"Query" → Vacancies', a link
#   (including one inside a redirect) with a vakansii path segment. Signs of something else: a caption "→ <another category>",
#   a link to a category /all/<category>.
# RU: 2026-12-24: о чём письмо Авито с объявлениями. Тема «N новых объявлений» приходит и с недвижимостью
#   (12-24 в базу как «вакансии» попали 20 офисов и торговых площадей из «🔎🏬 20 новых объявлений»),
#   а вакансия бывает и в нестандартном письме (например, одно «найдена новая вакансия», её тоже
#   нужно прислать). Признаки вакансий: «ваканси» в теме, подпись автопоиска «"Запрос" → Вакансии», ссылка
#   (в т.ч. внутри редиректа) с сегментом пути vakansii. Признаки другого: подпись «→ <другой раздел>»,
#   ссылка на раздел /all/<раздел>.
_AVITO_ALL_CATEGORY = re.compile(r"^/all/([a-z_]+)/?$")


def _expanded_urls(href: str, depth: int = 0) -> list[str]:
    """EN: The link and all links nested in its query parameters (mailStat/extended-profile redirects).
    RU: Ссылка и все ссылки, вложенные в её параметры (редиректы mailStat/extended-profile).
    """
    urls = [href]
    if depth < 3:
        try:
            pairs = parse_qsl(urlsplit(href).query)
        except ValueError:
            return urls
        for _, value in pairs:
            if value.startswith(("http://", "https://")):
                urls.extend(_expanded_urls(value, depth + 1))
    return urls


def avito_listing_kind(raw_message: bytes) -> Literal["jobs", "other"] | None:
    """EN: 'jobs' - an Avito e-mail about vacancies, 'other' - about another category, None - no signs either way.
    RU: «jobs» - письмо Авито про вакансии, «other» - про другой раздел, None - признаков нет.
    """
    message = BytesParser(policy=policy.default).parsebytes(raw_message)
    if re.search(r"ваканси", str(message.get("Subject") or ""), re.IGNORECASE):
        return "jobs"
    other = False
    for html in _html_parts(message):
        tree = _EmailHTMLTree()
        tree.feed(html)
        for element in _walk(tree.root):
            if element.tag != "a":
                continue
            text = " ".join(element.text().split())
            if "→" in text:
                if re.search(r"→\s*ваканси", text, re.IGNORECASE):
                    return "jobs"
                other = True
            for url in _expanded_urls(element.attrs.get("href") or ""):
                try:
                    path = urlsplit(url).path.lower()
                except ValueError:
                    continue
                if "vakansii" in path.split("/"):
                    return "jobs"
                if _AVITO_ALL_CATEGORY.match(path):
                    other = True
    return "other" if other else None


def parse_email(
    raw_message: bytes,
    *,
    default_city: str | None = None,
    verify_sender: bool = True,
    trusted_authserv: re.Pattern[str] = DEFAULT_TRUSTED_AUTHSERV,
) -> list[Vacancy]:
    message = BytesParser(policy=policy.default).parsebytes(raw_message)
    source = _source_from_message(message)
    if verify_sender:
        _verify_sender(message, source, trusted_authserv)
    html_parts = _html_parts(message)
    text_parts = _text_parts(message)
    email_date = _message_date(message)
    vacancies: list[Vacancy] = []
    for html in html_parts:
        tree = _EmailHTMLTree()
        tree.feed(html)
        if source == "hh.ru":
            vacancies.extend(_parse_hh(tree, email_date, default_city))
        else:
            vacancies.extend(
                _parse_avito(tree, email_date, default_city)
                or _parse_avito_digest(tree, email_date, default_city)
            )

    if source == "hh.ru" and not vacancies:
        for text in text_parts:
            vacancies.extend(
                _parse_hh_plain_text(text, email_date, default_city)
            )

    if not html_parts and not vacancies:
        raise EmailParseError(f"{source} alert has no recognizable HTML or text vacancy")

    # EN: 2026-12-09: cards without an ID get an "email#position" reference so that vacancies
    #   with identical fields but different identities are not merged. The hash is taken from the
    #   message bytes, so reprocessing the same e-mail yields the same keys.
    # RU: 2026-12-09: карточкам без ID даём ссылку «письмо#позиция», чтобы одинаковые
    #   по полям, но разные вакансии не склеивались. Хеш берём от байтов письма:
    #   повторная обработка того же письма даёт те же ключи.
    email_ref = sha256(raw_message).hexdigest()
    vacancies = [
        vacancy
        if vacancy.source_id
        else replace(vacancy, card_ref=f"{email_ref}#{position}")
        for position, vacancy in enumerate(vacancies)
    ]

    # EN: Duplicates within one e-mail only happen by ID (several links to the same vacancy).
    #   Keep the FIRST one: usually the title link rather than the "Apply" button.
    # RU: Дубли внутри письма бывают только по ID (несколько ссылок на одну вакансию).
    #   Оставляем ПЕРВУЮ: обычно это ссылка-заголовок, а не кнопка «Откликнуться».
    unique: dict[str, Vacancy] = {}
    for vacancy in vacancies:
        unique.setdefault(vacancy.dedupe_key, vacancy)
    if not unique:
        raise NoVacanciesFound(f"No vacancy cards recognized in {source} alert")
    return list(unique.values())
