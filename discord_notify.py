"""Discord alerts for column runs: tell a Discord channel (and so a phone) when a swap is due or
the pump stopped and it isn't a swap.

Ported from the Jebao Pump Sequencer's ``discord_notify.py`` (same webhook, message and retry
rules), with Python's own ``urllib`` instead of ``requests`` so the app needs no new package.

The app posts to a channel's webhook (in Discord: Server Settings → Integrations → Webhooks →
New Webhook → Copy Webhook URL). Nothing is installed in Discord, and nothing in Discord can
control the pump: a webhook can only post.

- The webhook URL holds a token. It is kept in ``secrets.json`` (never committed), never
  logged, and blanked from error messages (``scrub``).
- Messages go out one at a time from a background thread, so a slow or unreachable Discord never
  holds up the pump.
- Only the person or role set on the Setup page is ever pinged (``allowed_mentions``).
- Which events are sent, and which ping, is in ``config['column_run_discord']`` (``settings()``
  fills in the defaults).

No Qt here, so it can be tested on its own.
"""

import json
import logging
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime

log = logging.getLogger("masterflex_pump")

# event: (what it is, sent by default, pings by default)
EVENTS = {
    "due": ("A swap is due (and a reminder while it isn't done)", True, True),
    "soon": ("A swap is due soon", True, False),
    "stop": ("The pump stopped and it isn't a swap, or the app lost the pump", True, True),
    "running": ("The alarm cleared: the pump is running again", True, False),
    "resumed": ("Done wasn't pressed: the pump resumed by itself", True, True),
    "run": ("The run started, a column finished, the run ended", True, False),
    "summary": ("The morning summary (07:00): today's visits", True, False),
}
COLORS = {
    "due": 0xE67E22,  # the orange of the swap bar
    "soon": 0xF0A030,
    "stop": 0xDC3545,
    "running": 0x28A745,
    "resumed": 0xE67E22,
    "run": 0x3498DB,
    "summary": 0x95A5A6,
    "test": 0x5865F2,
}
BOT_NAME = "Masterflex Pump"
USER_AGENT = "DiscordBot (https://github.com/brandonbtm29/Masterflex-REGLO-Pump-Ethernet-Control, 2)"
TIMEOUT_S = 10
RETRIES = 3  # after the first try
BACKOFF_S = (2, 5, 15)
MAX_WAIT_S = 60  # longest a "slow down" (HTTP 429) is waited out
MAX_QUEUED = 100

# Discord's limits
MAX_CONTENT = 2000
MAX_DESCRIPTION = 4096
MAX_FIELDS = 25
MAX_FIELD_NAME = 256
MAX_FIELD_VALUE = 1024
MAX_FOOTER = 2048

_WEBHOOK = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/(\d{5,25})/([\w-]{20,200})/?$"
)
_WEBHOOK_IN_TEXT = re.compile(r"(?i)(?:https?://[^\s'\"<>]*)?/api/(?:v\d+/)?webhooks/[^\s'\"<>)]+")
_ID = re.compile(r"^\d{15,22}$")
_MARKDOWN = re.compile(r"([\\*_~`|>#\[\]()-])")


def check_url(url):
    """Empty if ``url`` looks like a Discord webhook, else what's wrong with it."""
    url = (url or "").strip()
    if not url:
        return "No webhook URL."
    if not _WEBHOOK.match(url):
        return (
            "That isn't a Discord webhook URL. It looks like "
            "https://discord.com/api/webhooks/<numbers>/<letters and numbers>."
        )
    return ""


def scrub(text):
    """Blank any webhook URL (or its path) from ``text``."""
    return _WEBHOOK_IN_TEXT.sub("/api/webhooks/***", str(text))


def check_mention(mention_id):
    """Empty if ``mention_id`` is empty or looks like a Discord user/role ID, else the problem."""
    mention_id = (mention_id or "").strip()
    if mention_id and not _ID.match(mention_id):
        return "A Discord ID is 15 to 22 digits (right-click your name → Copy User ID)."
    return ""


def escape(text):
    """Show ``text`` as typed in Discord, not as formatting."""
    return _MARKDOWN.sub(r"\\\1", str(text))


def settings(saved=None):
    """``config['column_run_discord']`` with the defaults filled in."""
    saved = saved if isinstance(saved, dict) else {}
    events = saved.get("events") if isinstance(saved.get("events"), dict) else {}
    pings = saved.get("pings") if isinstance(saved.get("pings"), dict) else {}
    kind = saved.get("mention_kind")
    return {
        "enabled": bool(saved.get("enabled", False)),
        "events": {k: bool(events.get(k, send)) for k, (_l, send, _p) in EVENTS.items()},
        "pings": {k: bool(pings.get(k, ping)) for k, (_l, _s, ping) in EVENTS.items()},
        "mention_id": str(saved.get("mention_id") or "").strip(),
        "mention_kind": kind if kind in ("user", "role") else "user",
    }


def _cut(text, limit):
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


@dataclass
class Note:
    """One alert, all plain text (``payload`` escapes it): a headline, an optional body and
    (name, value) fields."""

    event: str
    title: str
    body: str = ""
    fields: list = field(default_factory=list)
    ping: bool = False


def payload(note, mention_id="", mention_kind="user", footer="", when=None):
    """The JSON Discord expects for ``note``."""
    mention, allowed = "", {"parse": []}
    if note.ping and mention_id and not check_mention(mention_id):
        if mention_kind == "role":
            mention, allowed = f"<@&{mention_id}>", {"parse": [], "roles": [mention_id]}
        else:
            mention, allowed = f"<@{mention_id}>", {"parse": [], "users": [mention_id]}
    content = f"**{escape(note.title)}**"
    content = _cut(f"{mention} {content}" if mention else content, MAX_CONTENT)
    embed = {"color": COLORS.get(note.event, 0x95A5A6)}
    if str(note.body).strip():
        embed["description"] = _cut(escape(note.body), MAX_DESCRIPTION)
    fields = [
        {
            "name": _cut(escape(name), MAX_FIELD_NAME),
            "value": _cut(escape(value), MAX_FIELD_VALUE),
            "inline": "\n" not in str(value),
        }
        for name, value in note.fields[:MAX_FIELDS]
        if str(name).strip() and str(value).strip()
    ]
    if fields:
        embed["fields"] = fields
    if footer:
        embed["footer"] = {"text": _cut(footer, MAX_FOOTER)}
    embed["timestamp"] = (when or datetime.now(UTC)).isoformat()
    return {"username": BOT_NAME, "content": content, "embeds": [embed], "allowed_mentions": allowed}


class _Response:
    def __init__(self, status_code, body=b"", headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}

    def json(self):
        return json.loads(self._body.decode("utf-8") or "{}")


def urllib_post(url, json=None, timeout=TIMEOUT_S):  # noqa: A002 - the same call as requests.post
    """POST ``json`` to ``url`` with the standard library, returning something with
    ``status_code``, ``json()`` and ``headers`` (HTTP errors are answers, not exceptions)."""
    import json as _json

    data = _json.dumps(json).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 - Notifier.send only passes checked Discord URLs
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310 - a checked https URL
            return _Response(resp.status, resp.read(), dict(resp.headers))
    except urllib.error.HTTPError as e:
        return _Response(e.code, e.read() or b"", dict(e.headers or {}))


@dataclass
class _Item:
    url: str
    note: Note
    mention_id: str = ""
    mention_kind: str = "user"
    footer: str = ""
    on_done: object = None  # on_done(ok, problem), called from the sending thread


def _backoff(attempt):
    return BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]


def _retry_after(resp):
    try:
        wait = float(resp.json().get("retry_after", 0))
    except Exception:
        try:
            wait = float(resp.headers.get("Retry-After", 0))
        except (TypeError, ValueError):
            wait = 0.0
    return min(max(wait, 0.5), MAX_WAIT_S)


def _refusal(resp):
    try:
        detail = str(resp.json().get("message") or "")
    except Exception:
        detail = ""
    detail = _cut(scrub(detail), 120)
    return f"Discord refused it (HTTP {resp.status_code}{': ' + detail if detail else ''})"


class Notifier:
    """Sends notes to Discord webhooks, one at a time, from its own thread."""

    def __init__(self, post=None, sleep=time.sleep):
        self._post = post
        self._sleep = sleep
        self._queue = queue.Queue(maxsize=MAX_QUEUED)
        self._thread = None
        self._start_lock = threading.Lock()
        self._closing = threading.Event()
        self._waiting = 0
        self._cond = threading.Condition()
        self.sent = 0
        self.failed = 0
        self.last_problem = ""

    def send(self, url, note, mention_id="", mention_kind="user", footer="", on_done=None):
        """Queue ``note`` for the webhook ``url``. Returns False (and sends nothing) if it can't go."""
        problem = check_url(url)
        if problem or self._closing.is_set():
            self._done(on_done, False, problem or "The app is closing.")
            return False
        item = _Item(url.strip(), note, mention_id, mention_kind, footer, on_done)
        self._start()
        with self._cond:
            self._waiting += 1
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            self._finished()
            log.warning("Too many Discord alerts are waiting to go out; this one was dropped.")
            self._done(on_done, False, "Too many alerts waiting.")
            return False
        return True

    def wait_idle(self, timeout=None):
        """Wait until everything queued has been sent (or given up on). True if it has."""
        with self._cond:
            return self._cond.wait_for(lambda: self._waiting == 0, timeout)

    def _finished(self):
        with self._cond:
            self._waiting -= 1
            self._cond.notify_all()

    def close(self, timeout=2.0):
        """Send what's queued, for up to ``timeout`` s."""
        self._closing.set()
        if self._thread is None:
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout)

    def _start(self):
        with self._start_lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="discord-notify", daemon=True)
                self._thread.start()

    def _work(self):
        while True:
            item = self._queue.get()
            if item is None:
                return
            try:
                self._deliver(item)
            except Exception as e:  # never let the thread die
                log.warning(f"Discord alert not sent: {scrub(type(e).__name__)}.")
            finally:
                self._finished()

    def _deliver(self, item):
        body = payload(item.note, item.mention_id, item.mention_kind, item.footer)
        post = self._post or urllib_post
        problem = ""
        for attempt in range(RETRIES + 1):
            try:
                resp = post(item.url, json=body, timeout=TIMEOUT_S)
            except Exception as e:
                problem, wait = f"couldn't reach Discord ({scrub(type(e).__name__)})", _backoff(attempt)
            else:
                code = getattr(resp, "status_code", 0)
                if 200 <= code < 300:
                    self.sent += 1
                    self.last_problem = ""
                    self._done(item.on_done, True, "")
                    return
                if code == 429:
                    problem, wait = "Discord asked the app to slow down", _retry_after(resp)
                elif code >= 500:
                    problem, wait = f"Discord had a problem (HTTP {code})", _backoff(attempt)
                else:
                    problem = _refusal(resp)
                    break  # a wrong or deleted webhook: trying again won't help
            if attempt < RETRIES and not self._closing.is_set():
                self._sleep(wait)
            elif self._closing.is_set():
                break
        self.failed += 1
        self.last_problem = problem
        log.warning(f"Discord alert not sent: {problem}. Check the webhook on the Scheduler's Setup page.")
        self._done(item.on_done, False, problem)

    @staticmethod
    def _done(on_done, ok, problem):
        if on_done is None:
            return
        try:
            on_done(ok, problem)
        except Exception as e:
            log.debug(f"Discord: on_done failed ({type(e).__name__}).")
