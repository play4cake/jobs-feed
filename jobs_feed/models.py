from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
import re
import unicodedata
from typing import Literal


Source = Literal["hh.ru", "avito.ru"]
LinkKind = Literal["vacancy", "search", "none"]


def title_key(title: str | None) -> str:
    """Title key used for merging (2026-12-24): case-insensitive, ё = е, quotes and punctuation removed.
    «Администратор магазина «Пятёрочка»» = «администратор магазина пятерочка»."""
    text = unicodedata.normalize("NFKC", title or "").casefold().replace("ё", "е")
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def _normalize(value: str | None) -> str:
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(normalized.split())


@dataclass(frozen=True, slots=True)
class Vacancy:
    source: Source
    source_id: str | None
    title: str
    company: str | None
    salary: str | None
    city: str | None
    location: str | None
    url: str | None
    link_kind: LinkKind
    email_date: datetime | None
    # 2026-12-09: reference to a specific card in a specific e-mail
    # ("<e-mail sha256>#<card number>"). parse_email() sets it on cards without an ID
    # so that different vacancies with identical fields are not merged.
    card_ref: str | None = None
    # 2026-12-24: full card text from the e-mail, used for Avito stop words. Not stored in the DB and not part of any key.
    card_text: str | None = field(default=None, compare=False, repr=False)

    @property
    def title_key(self) -> str:
        return title_key(self.title)

    @property
    def dedupe_method(self) -> Literal["source_id", "card_ref", "content_fingerprint"]:
        if self.source_id:
            return "source_id"
        if self.card_ref:
            return "card_ref"
        return "content_fingerprint"

    @property
    def dedupe_key(self) -> str:
        # Primary key: the vacancy ID on the site (hh.ru: /vacancy/<id>, Avito: itemId).
        if self.source_id:
            return f"{self.source}:{self.source_id}"

        # Card without an ID: the key is tied to the e-mail and the card's position in it.
        # Reprocessing the same e-mail yields the same key (idempotent),
        # but two different cards with identical fields are not merged into one.
        if self.card_ref:
            digest = sha256(self.card_ref.encode("utf-8")).hexdigest()
            return f"{self.source}:card:{digest}"

        # Last resort, only for Vacancy objects created manually without card_ref.
        identity = "\x1f".join(
            (
                self.source,
                _normalize(self.title),
                _normalize(self.company),
                _normalize(self.salary),
                _normalize(self.city),
                _normalize(self.location),
            )
        )
        digest = sha256(identity.encode("utf-8")).hexdigest()
        return f"{self.source}:fingerprint:{digest}"


# 2026-12-09: the salary is only extracted for the card; there is no salary filter
# (by design: post all vacancies).
# Amount: «47000», «47 000», «1 500», «50 тыс.» ("50 thousand"); thousands separator is a space/nbsp.
_AMOUNT = r"\d{1,3}(?:[ \u00a0\u202f]?\d{3})*(?:[.,]\d+)?(?:\s*тыс\.?)?"
_CURRENCY = r"(?:₽|руб(?:л(?:ей|я|ь)|\.)?|р\.|\$|€|usd|eur)"
_SALARY_PATTERN = re.compile(
    # No letter/digit/"/" may precede the amount: otherwise «2/2 45 000 ₽» (a 2/2 shift schedule) gave «2 45 000 ₽».
    r"(?<![\w/.,:])"
    r"(?:(?:от|до)\s+)?" + _AMOUNT
    # Range ("from ... to ..."): «от 47 000 до 54 000», «47 000 – 54 000», «от 47 000 ₽ до 54 000 ₽».
    + r"(?:(?:\s*" + _CURRENCY + r")?\s*(?:[-–—]|до)\s*" + _AMOUNT + r")?"
    + r"\s*" + _CURRENCY + r"(?!\w)"
    + r"(?:\s+(?:за|в)\s+(?:месяц|мес\.?|день|час|смену|неделю|сутки))?"
    + r"(?:\s+(?:на\s+руки|до\s+вычета\s+налогов))?",
    re.IGNORECASE,
)


def extract_salary(text: str) -> str | None:
    match = _SALARY_PATTERN.search(text)
    if not match:
        return None
    return " ".join(match.group(0).replace("\u00a0", " ").replace("\u202f", " ").split())
