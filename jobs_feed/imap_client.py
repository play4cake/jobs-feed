"""IMAP: address checks, searching hh.ru/Avito mail, reading without marking as read, moving and deleting."""

from __future__ import annotations

import base64
import imaplib
import re
import socket
import time
from collections.abc import Iterable


CONNECT_ATTEMPTS = 3
CONNECT_RETRY_DELAY = 3.0

# 2026-12-24 (1.2.0): "no connection" (address unreachable, retry in a minute, no alert) as opposed to
# errors from the server itself (wrong password, NO to a command) - those fail the pass as before.
# ssl.SSLError and socket.timeout are subclasses of OSError; IMAP4.abort is a dropped session (BYE, EOF).
CONNECTION_ERRORS: tuple[type[BaseException], ...] = (OSError, imaplib.IMAP4.abort, EOFError)


class MailboxError(RuntimeError):
    """IMAP server error (non-OK response)."""


def probe(host: str, port: int = 993, *, timeout: float = 30) -> str | None:
    """Check an address without logging in: TCP + TLS + server greeting, then LOGOUT.
    None - the address works, otherwise a short error description. A DNS failure (EAI_AGAIN) is retried once."""
    for attempt in (1, 2):
        try:
            conn = imaplib.IMAP4_SSL(host, port, timeout=timeout)
        except socket.gaierror as exc:
            if attempt == 1:
                time.sleep(CONNECT_RETRY_DELAY)
                continue
            return f"DNS: {exc}"
        except CONNECTION_ERRORS as exc:
            return f"{type(exc).__name__}: {exc}".strip(": ")
        try:
            conn.logout()
        except (imaplib.IMAP4.error, OSError, EOFError):
            pass
        return None
    raise AssertionError("unreachable")


def encode_mailbox_name(name: str) -> str:
    """Folder name in modified UTF-7 (RFC 3501 5.1.3), e.g. a Cyrillic name -> "&BB4EMQRA...-"."""
    result: list[str] = []
    pending: list[str] = []

    def flush() -> None:
        if pending:
            raw = "".join(pending).encode("utf-16-be")
            encoded = base64.b64encode(raw).decode("ascii").rstrip("=").replace("/", ",")
            result.append(f"&{encoded}-")
            pending.clear()

    for char in name:
        if 0x20 <= ord(char) <= 0x7E:
            flush()
            result.append("&-" if char == "&" else char)
        else:
            pending.append(char)
    flush()
    return "".join(result)


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _check(response: tuple[str, list[object]], what: str) -> list[object]:
    status, data = response
    if status != "OK":
        detail = b" ".join(part for part in data if isinstance(part, bytes)).decode("utf-8", "replace")
        raise MailboxError(f"{what}: {status} {detail}".strip())
    return data


class Mailbox:
    """One IMAP session per pass. Use it as a context manager (with)."""

    def __init__(self, host: str, port: int, user: str, password: str, *, timeout: float = 30) -> None:
        self._host = host
        self._port = port
        self._user = user
        self._password = password
        self._timeout = timeout
        self._conn: imaplib.IMAP4_SSL | None = None
        self.mailbox: str | None = None
        self.uid_validity: int | None = None

    def __enter__(self) -> Mailbox:
        # 2026-12-09: retry connect+login on
        #  - socket.gaierror EAI_AGAIN: some queries to 8.8.8.8/8.8.4.4 get lost, and the musl (alpine) resolver does not retry;
        #  - imaplib abort "* BYE problems with connection": Yandex occasionally drops the session right after the greeting.
        # 2026-12-24: connection timeouts/refusals are NO LONGER retried here (3 x 30 s) - we move straight to
        # the next address from IMAP_HOSTS, and the main loop does the overall retry.
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            try:
                self._conn = imaplib.IMAP4_SSL(self._host, self._port, timeout=self._timeout)
                _check(self._conn.login(self._user, self._password), "LOGIN")
                return self
            except (socket.gaierror, imaplib.IMAP4.abort):
                self._drop()
                if attempt == CONNECT_ATTEMPTS:
                    raise
                time.sleep(CONNECT_RETRY_DELAY)
            except BaseException:
                # Timeout/refusal during login: close the socket (__exit__ will not run) and pass the error to the loop.
                self._drop()
                raise
        raise AssertionError("unreachable")

    def _drop(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.shutdown()
            except (imaplib.IMAP4.error, OSError):
                pass

    def __exit__(self, *exc_info: object) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            if conn.state == "SELECTED":
                conn.close()
            conn.logout()
        except (imaplib.IMAP4.error, OSError):
            pass

    @property
    def conn(self) -> imaplib.IMAP4_SSL:
        if self._conn is None:
            raise MailboxError("IMAP-сессия не открыта")
        return self._conn

    def select(self, mailbox: str, *, readonly: bool = False, encoded: bool = False) -> int:
        """Select a folder and return UIDVALIDITY. encoded=True - the name is already modified UTF-7 (from LIST)."""
        name = mailbox if encoded else encode_mailbox_name(mailbox)
        _check(self.conn.select(_quote(name), readonly=readonly), f"SELECT {mailbox}")
        values = self.conn.untagged_responses.get("UIDVALIDITY") or []
        if not values:
            raise MailboxError(f"сервер не вернул UIDVALIDITY для {mailbox}")
        self.mailbox = mailbox
        self.uid_validity = int(values[-1])
        return self.uid_validity

    def search_from(self, senders: Iterable[str]) -> list[int]:
        """UIDs of messages whose From contains any of the domains (hh.ru, avito.ru)."""
        senders = list(senders)
        criteria: list[str] = []
        for _ in senders[1:]:
            criteria.append("OR")
        for sender in senders:
            criteria.extend(["FROM", _quote(sender)])
        data = _check(self.conn.uid("SEARCH", *criteria), "SEARCH")
        uids: set[int] = set()
        for part in data:
            if isinstance(part, bytes):
                uids.update(int(token) for token in part.split() if token.isdigit())
        return sorted(uids)

    def fetch(self, uid: int) -> bytes:
        """The whole message; BODY.PEEK does not set the \\Seen flag."""
        data = _check(self.conn.uid("FETCH", str(uid), "(BODY.PEEK[])"), f"FETCH {uid}")
        for part in data:
            if isinstance(part, tuple) and len(part) == 2 and isinstance(part[1], bytes):
                return part[1]
        raise MailboxError(f"письмо UID {uid} не найдено")

    def fetch_message_id(self, uid: int) -> str | None:
        """Only the Message-ID header (for the Trash cleanup), without setting \\Seen."""
        data = _check(
            self.conn.uid("FETCH", str(uid), "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])"), f"FETCH {uid} MESSAGE-ID"
        )
        for part in data:
            if isinstance(part, tuple) and len(part) == 2 and isinstance(part[1], bytes):
                match = re.search(rb"(?im)^message-id:\s*(.+?)\s*$", part[1].replace(b"\r\n ", b" "))
                return header_text(match.group(1).decode("utf-8", "replace")) if match else None
        return None

    def folder_exists(self, folder: str) -> bool:
        data = _check(self.conn.list('""', _quote(encode_mailbox_name(folder))), f"LIST {folder}")
        return any(part for part in data if part)

    def ensure_folder(self, folder: str) -> None:
        if self.folder_exists(folder):
            return
        _check(self.conn.create(_quote(encode_mailbox_name(folder))), f"CREATE {folder}")

    def trash_folder(self) -> str | None:
        """The trash folder (the \\Trash flag from LIST, RFC 6154) in modified UTF-7, or None."""
        data = _check(self.conn.list('""', "*"), "LIST *")
        for part in data:
            line = part[0] if isinstance(part, tuple) else part
            if not isinstance(line, bytes):
                continue
            match = _LIST_LINE.match(line.decode("utf-8", "replace"))
            if match and "\\trash" in match.group("flags").lower():
                name = match.group("name")
                return name[1:-1].replace('\\"', '"').replace("\\\\", "\\") if name.startswith('"') else name
        return None

    def delete(self, uids: Iterable[int]) -> int:
        """Delete messages in the selected folder with a SINGLE command (on 12-09 Yandex dropped the session after ~24 MOVEs in a row).
        Only UID EXPUNGE (UIDPLUS): a plain EXPUNGE would also erase other messages flagged \\Deleted."""
        uid_set = ",".join(str(uid) for uid in sorted(set(uids)))
        if not uid_set:
            return 0
        capabilities = {str(cap).upper() for cap in self.conn.capabilities}
        if "UIDPLUS" not in capabilities:
            raise MailboxError("сервер не поддерживает UIDPLUS - удалять письма небезопасно")
        _check(self.conn.uid("STORE", uid_set, "+FLAGS.SILENT", r"(\Deleted)"), f"STORE {uid_set}")
        _check(self.conn.uid("EXPUNGE", uid_set), f"UID EXPUNGE {uid_set}")
        return uid_set.count(",") + 1

    def move(self, uids: int | Iterable[int], folder: str) -> int:
        """Move messages with a SINGLE command for the whole UID set (2026-12-24: messages pile up in the processed folder again;
        on 12-09 Yandex dropped the session after ~24 single MOVEs in a row). Returns the number of messages."""
        uid_set = ",".join(str(uid) for uid in sorted({uids} if isinstance(uids, int) else set(uids)))
        if not uid_set:
            return 0
        target = _quote(encode_mailbox_name(folder))
        capabilities = {str(cap).upper() for cap in self.conn.capabilities}
        if "MOVE" in capabilities:
            _check(self.conn.uid("MOVE", uid_set, target), f"MOVE {uid_set} -> {folder}")
        else:
            if "UIDPLUS" not in capabilities:
                # A plain EXPUNGE would delete ALL messages flagged \Deleted, not just ours - not worth the risk.
                raise MailboxError("сервер не поддерживает ни MOVE, ни UIDPLUS")
            _check(self.conn.uid("COPY", uid_set, target), f"COPY {uid_set} -> {folder}")
            _check(self.conn.uid("STORE", uid_set, "+FLAGS.SILENT", r"(\Deleted)"), f"STORE {uid_set}")
            _check(self.conn.uid("EXPUNGE", uid_set), f"UID EXPUNGE {uid_set}")
        return uid_set.count(",") + 1


_HEADER_SPACE = re.compile(r"\s+")
_LIST_LINE = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.+?)\s*$')


def header_text(value: object) -> str | None:
    if value is None:
        return None
    text = _HEADER_SPACE.sub(" ", str(value)).strip()
    return text or None
