"""ntfy phone alerts for column runs, beside the Discord ones, and the Healthchecks.io heartbeat.

ntfy (https://ntfy.sh) pushes a message to every phone subscribed to a topic: the coworkers
install the free ntfy app (iPhone or Android), add the topic, and need no account. The app
publishes with one HTTPS POST from the standard library, as ``discord_notify.py`` does.

- **Anyone who knows a topic name can read and post to it.** The topic is a long random name
  (``new_topic``), kept in ``secrets.json`` (never committed or logged), and messages carry only
  times, column numbers and cartridge IDs (and, from the rota, the first name of whoever is on
  duty).
- Messages go out from a background thread, so a slow or unreachable network never holds up the
  pump. A message that can't be sent is kept and tried again every minute for up to a day; one
  that goes out late says so ("Sent late: this alert is from 03:12.").
- ``Heartbeat`` pings a Healthchecks.io check every 5 minutes while the app is open. If the app
  or the computer stops, the pings stop and Healthchecks.io alerts the topic and email by itself.
- ``on_duty`` reads ``Settings/duty_rota.csv`` (start, end, name) in the data folder, written
  from the Notion roster, so an alert can start with the name of the person on duty.

No Qt here, so it can be tested on its own.
"""

import csv
import io
import json
import logging
import os
import re
import secrets
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

log = logging.getLogger("masterflex_pump")

DEFAULT_SERVER = "https://ntfy.sh"
# event: (what it is, sent by default, priority 1-5, tags shown as emoji on the phone)
EVENTS = {
    "soon": ("A swap is due soon", True, 3, ["hourglass_flowing_sand"]),
    "due": ("A swap is due, and a reminder every 15 min while it isn't done", True, 4, ["warning"]),
    "stop": ("The pump stopped and it isn't a swap, or the app lost the pump", True, 5, ["rotating_light"]),
    "running": ("The alarm cleared: the pump is running again", True, 3, ["white_check_mark"]),
    "resumed": ("Done wasn't pressed: the pump resumed by itself", True, 4, ["warning"]),
    "run": ("The run started, a column finished, the run ended", True, 3, ["information_source"]),
    "summary": (
        "The morning summary (07:00): today's visits; also a sign the app is up",
        True,
        2,
        ["sunrise"],
    ),
}
TEST_TAGS = ["bell"]
LATE_PRIORITY = 5  # a swap still not done
TIMEOUT_S = 10
BACKOFF_S = (2, 5, 15, 30, 60)  # retries straight away, then it waits for the network
OFFLINE_RETRY_S = 60
MAX_AGE_S = 24 * 3600  # a message older than this is dropped, not sent
LATE_S = 120  # sent this long after it was made: it says so
MAX_QUEUED = 200
MAX_TITLE = 250
MAX_MESSAGE = 3800  # ntfy takes 4096 bytes
HEARTBEAT_S = 300
USER_AGENT = "Masterflex-REGLO-Pump-Ethernet-Control"
_TOPIC = re.compile(r"[A-Za-z0-9_-]{20,64}")
MIN_TOPIC = 20


def new_topic(length=28):
    """A long random topic name, which nobody can guess."""
    chars = string.ascii_letters + string.digits
    return "masterflex-" + "".join(secrets.choice(chars) for _ in range(length))


def check_topic(topic):
    """ "" if ``topic`` is a usable, hard-to-guess topic name, else what's wrong."""
    if not topic:
        return "No topic yet: press Make a topic, then add it in the ntfy app on each phone."
    if not _TOPIC.fullmatch(topic):
        return (
            f"A topic is {MIN_TOPIC} to 64 letters, digits, - or _ (anyone who guesses a short one can "
            "read the alerts)."
        )
    return ""


def check_server(url):
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or parts.query:
        return "The ntfy server must be an https:// address, like https://ntfy.sh."
    return ""


def check_click(url):
    """The link a tap on the alert opens (the Notion run sheet): https only, or none."""
    if not url:
        return ""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return "The run sheet link must start with https://."
    return ""


def check_ping_url(url):
    if not url:
        return ""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or len(parts.path) < 2:
        return "The heartbeat link must be a check's https:// ping URL, like https://hc-ping.com/…"
    return ""


def scrub(text, *hidden):
    """Blank the topic and the ping URL out of an error message."""
    text = str(text)
    for h in hidden:
        if h:
            text = text.replace(h, "<hidden>")
    return text


def settings(saved=None):
    """``config['column_run_ntfy']`` with the defaults filled in."""
    saved = saved if isinstance(saved, dict) else {}
    events = {k: bool(v[1]) for k, v in EVENTS.items()}
    events.update({k: bool(v) for k, v in (saved.get("events") or {}).items() if k in EVENTS})
    server = str(saved.get("server") or DEFAULT_SERVER).rstrip("/")
    return {
        "enabled": bool(saved.get("enabled", False)),
        "events": events,
        "server": server if not check_server(server) else DEFAULT_SERVER,
        "click": str(saved.get("click") or ""),
        "heartbeat": bool(saved.get("heartbeat", True)),
    }


def _cut(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class Note:
    event: str
    title: str
    body: str = ""
    fields: list = field(default_factory=list)  # [(name, value)], as for Discord
    priority: int | None = None
    click: str = ""
    created: float = field(default_factory=time.time)

    def message(self, now=None):
        parts = [self.body.strip()] if self.body.strip() else []
        parts += [f"{name}: {value}".strip() for name, value in self.fields if str(value).strip()]
        text = "\n".join(parts) or self.title
        now = time.time() if now is None else now
        if now - self.created >= LATE_S:
            made = time.strftime("%H:%M", time.localtime(self.created))
            text = f"Sent late: this alert is from {made}.\n{text}"
        return _cut(text, MAX_MESSAGE)


def payload(note, topic, now=None):
    """The JSON ntfy publishes (POST to the server's root)."""
    info = EVENTS.get(note.event)
    priority = note.priority or (info[2] if info else 3)
    data = {
        "topic": topic,
        "title": _cut(note.title, MAX_TITLE),
        "message": note.message(now),
        "priority": max(1, min(5, int(priority))),
        "tags": list(info[3] if info else TEST_TAGS),
    }
    if note.click and not check_click(note.click):
        data["click"] = note.click
    return data


def urllib_post(url, data, timeout=TIMEOUT_S):
    """POST JSON; returns the HTTP status (raises OSError when the network is down)."""
    body = json.dumps(data).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)  # noqa: S310 - https only
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https only (check_server)
            resp.read(4096)
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


@dataclass
class _Item:
    server: str
    topic: str
    note: Note
    on_done: object = None
    tries: int = 0
    next_try: float = 0.0


class Notifier:
    """Sends notes one at a time from a background thread; keeps them while the network is down."""

    def __init__(self, post=None, sleep=time.sleep, clock=time.time):
        self._post = post or urllib_post
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Condition()
        self._queue = deque()
        self._busy = False
        self._closing = False
        self._thread = None
        self.last_problem = ""

    def send(self, server, topic, note, on_done=None):
        """Queue ``note``. False (and on_done(False, why)) if the topic or server is unusable."""
        problem = check_topic(topic) or check_server(server)
        if problem:
            if on_done:
                on_done(False, problem)
            return False
        with self._lock:
            if len(self._queue) >= MAX_QUEUED:
                self._queue.popleft()  # the oldest goes: the newest says most about now
            self._queue.append(_Item(server.rstrip("/"), topic, note, on_done))
            self._lock.notify_all()
            self._start()
        return True

    def pending(self):
        with self._lock:
            return len(self._queue) + (1 if self._busy else 0)

    def wait_idle(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        with self._lock:
            while self._queue or self._busy:
                left = None if end is None else end - time.monotonic()
                if left is not None and left <= 0:
                    return False
                self._lock.wait(0.05 if left is None else min(0.05, left))
        return True

    def close(self, timeout=2.0):
        """Try what's queued for up to ``timeout`` seconds, then stop."""
        self.wait_idle(timeout)
        with self._lock:
            self._closing = True
            self._lock.notify_all()

    def _start(self):
        if self._thread is None or not self._thread.is_alive():
            self._closing = False
            self._thread = threading.Thread(target=self._work, name="ntfy", daemon=True)
            self._thread.start()

    def _work(self):
        while True:
            with self._lock:
                while not self._closing and (not self._queue or self._queue[0].next_try > self._clock()):
                    wait = self._queue[0].next_try - self._clock() if self._queue else None
                    self._lock.wait(None if wait is None else max(0.01, min(wait, 1.0)))
                if self._closing:
                    return
                item = self._queue.popleft()
                self._busy = True
            done = self._deliver(item)
            with self._lock:
                self._busy = False
                if not done:
                    self._queue.appendleft(item)  # keep the order: it goes first when it can
                self._lock.notify_all()

    def _deliver(self, item):
        """True when finished with ``item`` (sent, refused or too old); False to try again later."""
        now = self._clock()
        if now - item.note.created > MAX_AGE_S:
            self._done(item.on_done, False, "too old to send")
            return True
        try:
            status = self._post(item.server + "/", payload(item.note, item.topic, now))
        except (OSError, ValueError) as e:
            status, problem = None, scrub(e, item.topic)
        else:
            problem = "" if 200 <= status < 300 else f"ntfy answered {status}"
        if status is not None and 200 <= status < 300:
            self.last_problem = ""
            self._done(item.on_done, True, "")
            return True
        if status is not None and 400 <= status < 500 and status != 429:
            log.warning("ntfy refused an alert: %s", problem)
            self.last_problem = problem
            self._done(item.on_done, False, problem)
            return True
        item.tries += 1
        if item.tries == 1:
            log.warning("ntfy alert not sent yet (%s); trying again", problem)
            if item.on_done:  # a test alert says straight away that it didn't go
                self._done(item.on_done, False, problem)
                item.on_done = None
        self.last_problem = problem
        wait = BACKOFF_S[item.tries - 1] if item.tries <= len(BACKOFF_S) else OFFLINE_RETRY_S
        item.next_try = now + wait
        return False

    @staticmethod
    def _done(on_done, ok, problem):
        if on_done:
            try:
                on_done(ok, problem)
            except Exception:  # a callback's own error must never stop the sender
                log.exception("ntfy callback failed")


def _ping(url, timeout=TIMEOUT_S):
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": USER_AGENT})  # noqa: S310 - https only
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https only (check_ping_url)
        resp.read(256)
        return resp.status


class Heartbeat:
    """Pings ``url()`` every HEARTBEAT_S seconds from its own thread while ``wanted()`` says so."""

    def __init__(self, url, wanted, ping=None, interval=HEARTBEAT_S):
        self.url, self.wanted = url, wanted
        self._ping = ping or _ping
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None
        self.last_ok = 0.0
        self.last_problem = ""

    def start(self):
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._work, name="heartbeat", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def beat(self):
        """One ping now (if wanted). True if it went."""
        url = self.url()
        if not url or check_ping_url(url) or not self.wanted():
            return False
        try:
            status = self._ping(url)
        except (OSError, ValueError) as e:
            self.last_problem = scrub(e, url)
            return False
        ok = 200 <= status < 300
        self.last_problem = "" if ok else f"answered {status}"
        if ok:
            self.last_ok = time.time()
        return ok

    def _work(self):
        while not self._stop.is_set():
            self.beat()
            self._stop.wait(self.interval)


# --- who is on duty (Settings/duty_rota.csv) --------------------------------------------------


def _when(text):
    text = str(text).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    raise ValueError(text)


def parse_rota(text):
    """[(start epoch, end epoch, name)] from a CSV with start, end and name columns."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    if not rows:
        return []
    header = [re.sub(r"[^a-z]", "", h.lower()) for h in rows[0]]
    try:
        i_start, i_end, i_name = header.index("start"), header.index("end"), header.index("name")
    except ValueError:
        return []
    out = []
    for row in rows[1:]:
        if len(row) <= max(i_start, i_end, i_name):
            continue
        name = " ".join(row[i_name].split())[:40]
        try:
            start, end = _when(row[i_start]), _when(row[i_end])
        except ValueError:
            continue
        if name and end > start:
            out.append((start, end, name))
    return out


class Rota:
    """The duty rota file, read again when it changes."""

    def __init__(self, path):
        self.path = path
        self._stamp = None
        self._rows = []

    def on_duty(self, now=None):
        """The name of whoever is on duty at ``now``, or ""."""
        now = time.time() if now is None else now
        try:
            stamp = os.stat(self.path).st_mtime
        except OSError:
            return ""
        if stamp != self._stamp:
            try:
                with open(self.path, encoding="utf-8-sig", newline="") as f:
                    self._rows = parse_rota(f.read())
            except (OSError, UnicodeDecodeError):
                self._rows = []
            self._stamp = stamp
        for start, end, name in self._rows:
            if start <= now < end:
                return name
        return ""
