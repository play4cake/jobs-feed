"""EN: 1.4.0 (2026-12-28): ops channel through the alert gateway (VisorSender), with HTTP stubs.
RU: 1.4.0 (2026-12-28): служебный канал через шлюз алертов (VisorSender), с HTTP-заглушками.
"""

from __future__ import annotations

import http.server
import json
import threading
import unittest

from jobs_feed.config import load_settings
from jobs_feed.telegram import TelegramClient, TelegramError, VisorSender

from .test_runner import ENV


class Stub:
    """EN: HTTP stub: replies with self.code and records (path, Authorization header, JSON body).
    RU: HTTP-заглушка: отвечает self.code, запоминает (путь, заголовок Authorization, тело JSON).
    """

    def __init__(self, reply: bytes = b"{}") -> None:
        self.code, self.got = 200, []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                stub.got.append((self.path, self.headers.get("Authorization"), json.loads(body)))
                self.send_response(stub.code)
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args: object) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class VisorSenderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.visor = Stub()
        self.tg = Stub(b'{"ok":true,"result":{"message_id":77}}')
        self.addCleanup(self.visor.close)
        self.addCleanup(self.tg.close)
        self.sender = VisorSender(self.visor.url, "k1", fallback=TelegramClient("1:x", "-1", self.tg.url))

    def test_through_gateway(self) -> None:
        self.assertEqual(self.sender.send("🟠 <b>jobs-feed · письма</b>"), 0)
        path, auth, body = self.visor.got[0]
        self.assertEqual((path, auth), ("/v1/send", "Bearer k1"))
        self.assertEqual((body["service"], body["level"], body["silent"]), ("jobs-feed", "warn", False))
        self.assertEqual(self.tg.got, [])

    def test_silent_is_info_and_button_passes(self) -> None:
        self.sender.send("x", silent=True, button_text="Стоп-слова", button_url="https://example.test/s")
        body = self.visor.got[0][2]
        self.assertEqual((body["level"], body["silent"]), ("info", True))
        self.assertEqual(body["reply_markup"]["inline_keyboard"][0][0]["url"], "https://example.test/s")

    def test_wrong_key_goes_straight(self) -> None:
        self.visor.code = 401
        self.assertEqual(self.sender.send("x"), 77)
        self.assertIn("мимо шлюза: не принял ключ", self.tg.got[0][2]["text"])

    def test_gateway_down_goes_straight(self) -> None:
        self.visor.close()
        self.assertEqual(self.sender.send("x"), 77)
        self.assertIn("мимо шлюза: недоступен", self.tg.got[0][2]["text"])

    def test_refused_is_permanent(self) -> None:
        self.visor.code = 400
        with self.assertRaises(TelegramError) as ctx:
            self.sender.send("x")
        self.assertTrue(ctx.exception.permanent)
        self.assertEqual(self.tg.got, [])

    def test_no_fallback(self) -> None:
        self.visor.code = 503
        with self.assertRaises(TelegramError):
            VisorSender(self.visor.url, "k1").send("x")

    def test_settings(self) -> None:
        s = load_settings({**ENV, "TV_URL": "http://gateway.example:9890/", "TV_TOKEN": "k"})
        self.assertEqual((s.tv_url, s.tv_token), ("http://gateway.example:9890", "k"))
        s = load_settings(ENV)
        self.assertEqual((s.tv_url, s.tv_token), (None, None))


if __name__ == "__main__":
    unittest.main()
