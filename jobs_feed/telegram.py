"""Telegram Bot API: отправка сообщений (только стандартная библиотека)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import time
import urllib.error
import urllib.request


class TelegramError(RuntimeError):
    """Сообщение не отправлено. permanent=True - повтор не поможет (400: плохой текст/кнопка)."""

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
        """Отправляет HTML-сообщение, возвращает message_id. При 429 ждёт retry_after и повторяет один раз."""
        payload: dict[str, object] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if silent:
            # 2026-12-24: «микроалерт» о восстановлении связи - без звука.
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
                # DNS/таймаут: один повтор через 3 с (сообщение могло не уйти - дубль маловероятен и не страшен).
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
            # Токен в тексте ошибки не печатаем - только код и описание.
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
