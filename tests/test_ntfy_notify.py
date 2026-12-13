"""ntfy_notify.py: message text, priorities, the offline queue, the heartbeat and the rota."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import ntfy_notify

TOPIC = "masterflex-testtopic1234567890"


def test_topics_and_links_are_checked():
    topic = ntfy_notify.new_topic()
    assert ntfy_notify.check_topic(topic) == "" and len(topic) >= 30
    assert (
        ntfy_notify.check_topic("")
        and ntfy_notify.check_topic("short")
        and ntfy_notify.check_topic("a b" * 10)
    )
    assert ntfy_notify.check_server("https://ntfy.sh") == ""
    assert ntfy_notify.check_server("http://ntfy.sh") and ntfy_notify.check_server("https://x/y")
    assert ntfy_notify.check_click("") == "" and ntfy_notify.check_click("https://www.notion.so/x") == ""
    assert ntfy_notify.check_click("javascript:alert(1)")
    assert ntfy_notify.check_ping_url("https://hc-ping.com/abc") == ""
    assert ntfy_notify.check_ping_url("http://hc-ping.com/abc") and ntfy_notify.check_ping_url("https://x")
    assert ntfy_notify.scrub(f"failed for {TOPIC}", TOPIC) == "failed for <hidden>"


def test_settings_defaults():
    cfg = ntfy_notify.settings(None)
    assert not cfg["enabled"] and cfg["server"] == "https://ntfy.sh" and all(cfg["events"].values())
    cfg = ntfy_notify.settings(
        {"enabled": True, "events": {"soon": False, "nope": True}, "server": "http://x"}
    )
    assert cfg["enabled"] and not cfg["events"]["soon"] and "nope" not in cfg["events"]
    assert cfg["server"] == "https://ntfy.sh"  # an http server is never used


def test_payload():
    note = ntfy_notify.Note("due", "Swap due now (22:00)", "3: P01 → P02", [("Put on", "C2612-3-P02")])
    note.created = 1000.0
    data = ntfy_notify.payload(note, TOPIC, now=1030.0)
    assert data == {
        "topic": TOPIC,
        "title": "Swap due now (22:00)",
        "message": "3: P01 → P02\nPut on: C2612-3-P02",
        "priority": 4,
        "tags": ["warning"],
    }
    note.priority, note.click = 5, "https://www.notion.so/run-sheet"
    data = ntfy_notify.payload(note, TOPIC, now=1000.0 + 600)
    assert data["priority"] == 5 and data["click"] == "https://www.notion.so/run-sheet"
    assert data["message"].startswith("Sent late: this alert is from ")
    test = ntfy_notify.payload(ntfy_notify.Note("test", "Test"), TOPIC)
    assert test["priority"] == 3 and test["tags"] == ["bell"] and test["message"] == "Test"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_kept_while_the_network_is_down_and_sent_late():
    clock = Clock()
    sent, down = [], {"on": True}

    def post(url, data):
        if down["on"]:
            raise OSError("Network is unreachable")
        sent.append((url, data))
        return 200

    notifier = ntfy_notify.Notifier(post=post, clock=clock)
    results = []
    note = ntfy_notify.Note("stop", "Pump stopped at 03:12", created=clock.t)
    assert notifier.send("https://ntfy.sh", TOPIC, note, on_done=lambda ok, why: results.append((ok, why)))
    deadline = time.monotonic() + 5
    while not results and time.monotonic() < deadline:
        time.sleep(0.01)
    assert results == [(False, "Network is unreachable")]  # told at once, still kept
    assert notifier.pending() == 1
    clock.t += 300  # five minutes later the network is back
    down["on"] = False
    assert notifier.wait_idle(5)
    url, data = sent[0]
    assert url == "https://ntfy.sh/" and data["priority"] == 5
    assert data["message"].startswith("Sent late") and TOPIC == data["topic"]
    notifier.close()


def test_a_refused_alert_is_dropped_and_too_old_ones_too():
    clock = Clock()
    answers = [400]
    notifier = ntfy_notify.Notifier(post=lambda url, data: answers.pop(0), clock=clock)
    results = []
    notifier.send("https://ntfy.sh", TOPIC, ntfy_notify.Note("due", "x"), lambda ok, why: results.append(ok))
    assert notifier.wait_idle(5) and results == [False] and "400" in notifier.last_problem
    old = ntfy_notify.Note("due", "old", created=clock.t - ntfy_notify.MAX_AGE_S - 1)
    notifier.send("https://ntfy.sh", TOPIC, old, lambda ok, why: results.append(why))
    assert notifier.wait_idle(5) and results[-1] == "too old to send"
    assert not notifier.send("https://ntfy.sh", "short", ntfy_notify.Note("due", "x"))
    notifier.close()


def test_against_a_local_server():
    got = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            got.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status = ntfy_notify.urllib_post(
            f"http://127.0.0.1:{server.server_address[1]}/", {"topic": TOPIC, "message": "hi"}
        )
        assert status == 200 and got == [("/", {"topic": TOPIC, "message": "hi"})]
    finally:
        server.shutdown()


def test_heartbeat():
    pings = []
    url = {"value": ""}
    wanted = {"value": True}
    beat = ntfy_notify.Heartbeat(
        lambda: url["value"], lambda: wanted["value"], ping=lambda u: pings.append(u) or 200
    )
    assert not beat.beat() and pings == []  # no URL yet
    url["value"] = "https://hc-ping.com/abc-123"
    assert beat.beat() and pings == ["https://hc-ping.com/abc-123"] and beat.last_ok
    wanted["value"] = False
    assert not beat.beat() and len(pings) == 1
    wanted["value"] = True
    beat._ping = lambda u: (_ for _ in ()).throw(OSError(f"can't reach {u}"))
    assert not beat.beat() and beat.last_problem == "can't reach <hidden>"


def test_the_rota(tmp_path):
    path = tmp_path / "duty_rota.csv"
    rota = ntfy_notify.Rota(str(path))
    assert rota.on_duty() == ""  # no file: no name
    rows = [
        "start,end,name",
        "2026-12-16 08:00,2026-12-17 08:00,Sam",
        "2026-12-17T08:00,2026-12-18 08:00,Alex",
    ]
    path.write_text("\n".join([*rows, "bad,row,x"]) + "\n", encoding="utf-8")
    at = time.mktime((2026, 12, 16, 20, 0, 0, 0, 0, -1))
    assert rota.on_duty(at) == "Sam"
    assert rota.on_duty(at + 24 * 3600) == "Alex"
    assert rota.on_duty(at - 24 * 3600) == ""
    assert ntfy_notify.parse_rota("who,when\nx,y\n") == []


@pytest.mark.parametrize("event", sorted(ntfy_notify.EVENTS))
def test_every_event_has_a_priority_and_tags(event):
    info = ntfy_notify.EVENTS[event]
    assert 1 <= info[2] <= 5 and info[3]
