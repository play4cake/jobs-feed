__version__ = "1.2.0"

from .email_parser import (
    EmailParseError,
    NoVacanciesFound,
    UnsupportedSenderError,
    UnverifiedSenderError,
    parse_email,
)
from .filters import filter_by_city
from .models import Vacancy
from .postgres_store import EmailRecord, PostgresStore, SaveResult, StoredVacancy

__all__ = [
    "__version__",
    "EmailParseError",
    "EmailRecord",
    "NoVacanciesFound",
    "PostgresStore",
    "SaveResult",
    "StoredVacancy",
    "UnsupportedSenderError",
    "UnverifiedSenderError",
    "Vacancy",
    "filter_by_city",
    "parse_email",
]
