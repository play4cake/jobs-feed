"""EN: Telegram Bot API: sending messages (standard library only).
RU: Telegram Bot API: отправка сообщений (только стандартная библиотека).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import time
import urllib.error
import urllib.request


class TelegramError(RuntimeError):
    """EN: Message was not sent. permanent=True means a retry will not help (400: bad text/button).
    RU: Сообщение не отправлено. permanent=True - повтор не поможет (400: плохой текст/кнопка).
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


@dataclass(frozen=True, slots=True)
class TelegramClient:
    token: str
    chat_id: str
    api_url: str = "https://api.telegram.org"
    timeout: float = 30
    max_retry_after: int = 60

    def send(
        self, text: str, *, button_text: str | None = None, button_url: str | None = None, silent: bool = False
    ) -> int:
        """EN: Send an HTML message and return its message_id. On 429, wait retry_after and retry once.
        RU: Отправляет HTML-сообщение, возвращает message_id. При 429 ждёт retry_after и повторяет один раз.
        """
        payload: dict[str, object] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if silent:
            # EN: 2026-12-24: the "connection restored" micro-alert is sent silently.
            # RU: 2026-12-24: «микроалерт» о восстановлении связи - без звука.
            payload["disable_notification"] = True
        if button_text and button_url:
            payload["reply_markup"] = {"inline_keyboard": [[{"text": button_text, "url": button_url}]]}
        for attempt in (1, 2):
            try:
                return self._call("sendMessage", payload)
            except _RetryAfter as exc:
                if attempt == 2 or exc.seconds > self.max_retry_after:
                    raise TelegramError(f"Telegram 429: подождать {exc.seconds} с") from None
                time.sleep(exc.seconds)
            except _NetworkError as exc:
                # EN: DNS/timeout: retry once after 3 s (the message may not have gone out; a duplicate is unlikely and harmless).
                # RU: DNS/таймаут: один повтор через 3 с (сообщение могло не уйти - дубль маловероятен и не страшен).
                if attempt == 2:
                    raise TelegramError(str(exc)) from None
                time.sleep(3)
        raise AssertionError("unreachable")

    def _call(self, method: str, payload: dict[str, object]) -> int:
        request = urllib.request.Request(
            f"{self.api_url}/bot{self.token}/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode("utf-8"))
            except (ValueError, OSError):
                body = {}
            description = str(body.get("description") or exc.reason)
            if exc.code == 429:
                retry = int((body.get("parameters") or {}).get("retry_after") or 5)
                raise _RetryAfter(retry) from None
            # EN: Never include the token in the error text, only the status code and description.
            # RU: Токен в тексте ошибки не выводим, только код и описание.
            raise TelegramError(f"Telegram {exc.code}: {description}", permanent=exc.code == 400) from None
        except (urllib.error.URLError, OSError) as exc:
            raise _NetworkError(f"Telegram недоступен: {type(exc).__name__}: {getattr(exc, 'reason', exc)}") from None
        except ValueError as exc:
            raise TelegramError(f"Telegram: неверный ответ: {exc}") from None
        if not body.get("ok"):
            raise TelegramError(f"Telegram: {body.get('description')}")
        return int(body["result"]["message_id"])


class _RetryAfter(Exception):
    def __init__(self, seconds: int) -> None:
        super().__init__(seconds)
        self.seconds = seconds


class _NetworkError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class VisorSender:
    """EN: 1.4.0 (2026-12-28): ops channel through an alert gateway (POST {url}/v1/send).

       The gateway adds a "jobs-feed · host" signature and keeps its own queue. jobs-feed ops messages are not
       retried, so there is no waiting: if the gateway rejects the key (401/403) or does not answer, the message goes
       straight to the ops bot (fallback) marked "⚠️ bypassing the gateway"; 400/413 raise
       TelegramError(permanent). The gateway does not return a message_id, so 0 is returned.
    RU: 1.4.0 (2026-12-28): служебный канал через шлюз алертов (POST {url}/v1/send).

       Шлюз ставит подпись «jobs-feed · хост» и сам держит очередь. Служебные сообщения jobs-feed не повторяются,
       поэтому без ожидания: шлюз отверг ключ (401/403) или не ответил - сообщение сразу идёт напрямую
       служебным ботом (fallback) с пометкой «⚠️ мимо шлюза»; 400/413 дают
       TelegramError(permanent). message_id шлюз не возвращает, поэтому возвращается 0.
    """

    url: str
    token: str
    fallback: TelegramClient | None = None
    timeout: float = 15

    def send(
        self, text: str, *, button_text: str | None = None, button_url: str | None = None, silent: bool = False
    ) -> int:
        payload: dict[str, object] = {"service": "jobs-feed", "text": text,
                                      "level": "info" if silent else "warn", "silent": silent}
        if button_text and button_url:
            payload["reply_markup"] = {"inline_keyboard": [[{"text": button_text, "url": button_url}]]}
        request = urllib.request.Request(
            f"{self.url}/v1/send",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                code = response.status
        except urllib.error.HTTPError as exc:
            exc.close()
            code = exc.code
        except (urllib.error.URLError, OSError, ValueError):
            code = 0
        if 200 <= code < 300:
            return 0
        if code in (400, 413):
            raise TelegramError(f"шлюз алертов отверг сообщение: HTTP {code}", permanent=True)
        if self.fallback is None:
            raise TelegramError(f"шлюз алертов недоступен (HTTP {code or 'нет ответа'}), бота для прямой отправки нет")
        why = "не принял ключ" if code in (401, 403) else "недоступен"
        return self.fallback.send(f"{text}\n<i>⚠️ мимо шлюза: {why}</i>", button_text=button_text,
                                  button_url=button_url, silent=silent)
