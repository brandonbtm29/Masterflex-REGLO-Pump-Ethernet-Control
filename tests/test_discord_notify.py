"""Discord alerts: the webhook check, what's sent, retries, and the secret never shown."""

import http.server
import json
import threading

import pytest

import discord_notify as dn

URL = "https://discord.com/api/webhooks/123456789012345678/" + "b" * 68
SECRET = "b" * 68


class Reply:
    def __init__(self, code, body=None, headers=None):
        self.status_code = code
        self._body = body or {}
        self.headers = headers or {}

    def json(self):
        return self._body


class Poster:
    def __init__(self, *codes):
        self.codes = list(codes)
        self.calls = []

    def __call__(self, url, json=None, timeout=None):  # noqa: A002
        self.calls.append((url, json))
        code = self.codes.pop(0) if self.codes else 204
        if isinstance(code, Exception):
            raise code
        return Reply(code, {"message": f"no thanks {URL}", "retry_after": 0.1})


def test_check_url_and_mention():
    assert dn.check_url(URL) == ""
    assert "isn't a Discord webhook" in dn.check_url("https://example.com/x")
    assert dn.check_url("") == "No webhook URL."
    assert dn.check_mention("123456789012345678") == "" and dn.check_mention("") == ""
    assert "15 to 22 digits" in dn.check_mention("bob")


def test_scrub_blanks_the_token():
    text = f"failed posting to {URL} (timeout)"
    assert SECRET not in dn.scrub(text) and "/api/webhooks/***" in dn.scrub(text)


def test_settings_defaults():
    cfg = dn.settings(None)
    assert cfg["enabled"] is False and cfg["events"]["due"] and cfg["pings"]["stop"]
    assert not cfg["pings"]["soon"]
    assert dn.settings({"pings": {"soon": True}})["pings"]["soon"]


def test_payload_pings_only_the_one_set():
    note = dn.Note("due", "Swap due @everyone", "1: P01 → P02", [("Put on", "C2612-3-P02A")], ping=True)
    body = dn.payload(note, "123456789012345678", "role", footer="run · pc")
    assert body["content"].startswith("<@&123456789012345678>")
    assert body["allowed_mentions"] == {"parse": [], "roles": ["123456789012345678"]}
    assert "\\@everyone" not in body["content"] and "everyone" in body["content"]
    assert body["embeds"][0]["fields"][0]["value"] == "C2612\\-3\\-P02A"
    assert dn.payload(dn.Note("soon", "x"), "123456789012345678")["allowed_mentions"] == {"parse": []}


def test_sends_retries_and_gives_up():
    post = Poster(500, dn.urllib.error.URLError("down"), 204)
    n = dn.Notifier(post=post, sleep=lambda s: None)
    done = []
    assert n.send(URL, dn.Note("due", "x"), on_done=lambda ok, why: done.append((ok, why)))
    assert n.wait_idle(5) and done == [(True, "")] and len(post.calls) == 3
    post = Poster(404)
    n = dn.Notifier(post=post, sleep=lambda s: None)
    n.send(URL, dn.Note("due", "x"), on_done=lambda ok, why: done.append((ok, why)))
    n.wait_idle(5)
    assert done[-1][0] is False and "HTTP 404" in done[-1][1] and SECRET not in done[-1][1]
    assert len(post.calls) == 1  # a refusal isn't tried again


def test_a_bad_url_is_never_sent():
    post = Poster()
    n = dn.Notifier(post=post)
    assert not n.send("https://example.com/hook", dn.Note("due", "x"))
    assert post.calls == []


@pytest.fixture
def server():
    """A local HTTP server standing in for Discord, to test the urllib sender for real."""
    got = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers["Content-Length"])
            got.append((self.headers["User-Agent"], json.loads(self.rfile.read(length))))
            code = 429 if len(got) == 1 else 204
            self.send_response(code)
            body = b'{"retry_after": 0.01}' if code == 429 else b""
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}/api/webhooks/1/x", got
    httpd.shutdown()


def test_urllib_post_for_real(server):
    url, got = server
    first = dn.urllib_post(url, json={"content": "hi"})
    assert first.status_code == 429 and first.json()["retry_after"] == 0.01
    assert dn.urllib_post(url, json={"content": "again"}).status_code == 204
    assert got[0][0].startswith("DiscordBot (") and got[1][1] == {"content": "again"}
