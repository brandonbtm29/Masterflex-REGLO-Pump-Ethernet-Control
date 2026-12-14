"""remote_view.RemoteLink: it keeps asking, backs off, says when what's shown is old, and catches up."""

import time

import pytest

import remote_api
import remote_view


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeClient:
    """Answers state() from a script: a dict, or an exception to raise."""

    def __init__(self, script):
        self.script = script
        self.asked = []

    def state(self, since=0, run="", hist=""):
        self.asked.append((since, run, hist))
        answer = self.script.pop(0) if self.script else {"log": []}
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def settle(qapp, link, timeout=3.0):
    """Let the request thread finish and its answer arrive."""
    end = time.monotonic() + timeout
    while link._busy and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.002)
    qapp.processEvents()
    assert not link._busy


@pytest.fixture
def link(qapp):
    clock = Clock()
    made = []

    def make_client(host, port, token, timeout=None):
        made.append(client)
        return client

    client = FakeClient([])
    link = remote_view.RemoteLink(make_client=make_client, clock=clock)
    link.timer.setInterval(10_000_000)  # the test ticks it
    heard = []
    states = []
    link.health.connect(lambda kind, text: heard.append((kind, text)))
    link.state.connect(states.append)
    yield link, client, clock, heard, states
    link.stop()


def test_it_backs_off_says_when_its_out_of_date_and_catches_up(link, qapp):
    link, client, clock, heard, states = link
    down = remote_api.RemoteError("lab-pc didn't answer in time.")
    client.script = [{"log": [[1, "08:00:00  hello", False]]}, down, down, down, down]
    link.start("lab-pc", 8651, "t" * 43, "lab-pc")
    settle(qapp, link)
    assert heard[0][0] == "connecting" and heard[-1] == ("ok", "Connected to lab-pc.")
    assert states[-1]["log"] == [[1, "08:00:00  hello", False]] and link._since == 1
    waits = []
    for _ in range(3):
        clock.t = link._next
        link._tick()
        settle(qapp, link)
        waits.append(link._next - clock.t)
    assert waits == [1, 2, 3] and heard[-1][0] == "retrying" and "Trying again in 3 s" in heard[-1][1]
    clock.t += 9  # over 10 s since the last answer
    link._tick()
    settle(qapp, link)
    stale = [text for kind, text in heard if kind == "stale"]
    assert stale and "Nothing from lab-pc for 13 s" in stale[0] and "didn't answer in time" in stale[0]
    # This computer slept: it asks at once instead of waiting out the back-off.
    client.script = [{"log": [[2, "08:01:00  after the gap", False]]}]
    link._next = clock.t + 100
    clock.t += 3600
    link._tick()
    settle(qapp, link)
    assert heard[-1][0] == "ok" and client.asked[-1][0] == 1
    assert states[-1]["log"][0][1].endswith("after the gap")


def test_a_restarted_app_starts_its_log_again(link, qapp):
    link, client, clock, _, states = link
    client.script = [{"log": [[5, "a", False], [6, "b", False]]}, {"log": [[1, "fresh", False]]}]
    link.start("lab-pc", 8651, "t" * 43, "lab-pc")
    settle(qapp, link)
    assert not states[-1]["log_reset"] and link._since == 6
    link.poll_now()
    settle(qapp, link)
    assert states[-1]["log_reset"] and link._since == 1


def test_the_run_and_history_come_from_the_cache_when_unchanged(link, qapp):
    link, client, clock, _, states = link
    run = {"key": "abc", "dict": {"name": "C2612"}, "events": [[1.0, "started"]]}
    client.script = [{"run": run, "history": {"rev": "h1", "rows": [[{"Event": "START"}, "yes"]]}}]
    link.start("lab-pc", 8651, "t" * 43, "lab-pc")
    settle(qapp, link)
    assert states[-1]["run"]["changed"] and states[-1]["history"]["changed"]
    client.script = [{"run": {"key": "abc"}, "history": {"rev": "h1"}}]
    link.poll_now()
    settle(qapp, link)
    assert client.asked[-1] == (0, "abc", "h1")
    assert states[-1]["run"]["dict"] == {"name": "C2612"} and not states[-1]["run"]["changed"]
    assert states[-1]["history"]["rows"] == [[{"Event": "START"}, "yes"]]


def test_unpaired_stops_asking(link, qapp):
    link, client, clock, heard, _ = link
    client.script = [remote_api.RemoteError("Not paired with this computer.", 401)]
    link.start("lab-pc", 8651, "t" * 43, "lab-pc")
    settle(qapp, link)
    assert heard[-1][0] == "unpaired" and not link.timer.isActive()
