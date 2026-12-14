"""remote_api.py: pairing, tokens, addresses, and the server and client talking on 127.0.0.1."""

import http.client
import json
import os
import threading

import pytest

import remote_api


def test_tokens_codes_and_names():
    token = remote_api.new_token()
    assert len(token) >= 43 and not token.startswith("-")
    assert remote_api.token_hash(token) != remote_api.token_hash(remote_api.new_token())
    code = remote_api.new_code()
    assert len(code) == 6 and code.isdigit()
    assert remote_api.clean_name("Sam's laptop\n<script>") == "Sam's laptop script"
    assert remote_api.clean_name("") == "another computer"
    assert len(remote_api.clean_name("x" * 200)) == remote_api.MAX_NAME


@pytest.mark.parametrize(
    ("ip", "ok"),
    [
        ("100.101.1.2", True),
        ("100.127.255.254", True),
        ("100.128.0.1", False),
        ("127.0.0.1", True),
        ("::1", True),
        ("::ffff:100.64.0.9", True),
        ("fd7a:115c:a1e0::1", True),
        ("192.168.1.20", False),
        ("10.175.3.216", False),
        ("not an address", False),
    ],
)
def test_only_tailscale_and_this_computer_may_connect(ip, ok):
    assert remote_api.peer_allowed(ip) is ok


def test_split_address():
    assert remote_api.split_address("lab-pc") == ("lab-pc", 8651)
    assert remote_api.split_address(" http://lab-pc.tail0.ts.net:9000/ ") == (
        "lab-pc.tail0.ts.net",
        9000,
    )
    assert remote_api.split_address("100.64.1.2") == ("100.64.1.2", 8651)
    for bad in ("", "https://x", "x/y", "ftp://x", "a b", "x:99999"):
        with pytest.raises(remote_api.RemoteError):
            remote_api.split_address(bad)


def test_pairing_window_takes_one_code_a_few_times():
    now = [0.0]
    pairing = remote_api.Pairing(clock=lambda: now[0])
    assert not pairing.take("123456")  # nothing open
    code = pairing.open()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(remote_api.PAIR_TRIES - 1):
        assert not pairing.take(wrong)
    assert pairing.take(code)  # the last try is still good
    assert not pairing.take(code)  # used up: closed
    code = pairing.open()
    now[0] += remote_api.PAIR_MINUTES * 60 + 1
    assert pairing.seconds_left() == 0
    assert not pairing.take(code)  # ran out
    code = pairing.open()
    for _ in range(remote_api.PAIR_TRIES):
        pairing.take(wrong)
    assert not pairing.take(code)  # too many wrong codes


def test_paired_computers_keep_only_hashes(tmp_path):
    path = tmp_path / "paired_computers.json"
    paired = remote_api.PairedComputers(str(path))
    token = paired.add("MacBook")
    assert token not in path.read_text()
    assert paired.check(token) == "MacBook"
    assert paired.check(remote_api.new_token()) is None
    assert paired.check("") is None and paired.check("short") is None
    again = paired.add("MacBook")  # pairing again replaces the old token
    assert paired.check(token) is None and paired.check(again) == "MacBook"
    assert [c["name"] for c in paired.list()] == ["MacBook"]
    assert paired.remove("MacBook") and paired.check(again) is None
    if os.name == "posix":
        assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_credentials_per_address(tmp_path):
    creds = remote_api.Credentials(str(tmp_path / "remote_credentials.json"))
    assert creds.get("pc", 8651) == ""
    creds.set("PC", 8651, "t" * 43, "Lab PC")
    assert creds.get("pc", 8651) == "t" * 43
    assert creds.get("pc", 9000) == ""
    creds.forget("pc", 8651)
    assert creds.get("pc", 8651) == ""


@pytest.fixture
def server(tmp_path):
    calls = []
    access = {"mode": "control"}
    paired = remote_api.PairedComputers(str(tmp_path / "paired.json"))
    pairing = remote_api.Pairing()

    def get_state(since, known):
        return {"pump": {"running": True}, "since": since, "known": known}

    def run_command(who, command, args):
        calls.append((who, command, args))
        return {"ok": True, "messages": [f"did {command}"]}

    srv = remote_api.Server(paired, pairing, get_state, run_command, lambda: access["mode"], "Lab PC")
    srv.start("127.0.0.1", 0)
    yield srv, calls, access
    srv.stop()


def test_pair_watch_and_command(server):
    srv, calls, access = server
    host, port = srv.address
    client = remote_api.Client(host, port)
    with pytest.raises(remote_api.RemoteError) as e:
        client.state()
    assert e.value.status == 401
    code = srv.pairing.open()
    with pytest.raises(remote_api.RemoteError) as e:
        client.pair("999999" if code != "999999" else "000000", "MacBook")
    assert e.value.status == 403 and "Wrong or expired code" in str(e.value)
    token, computer = client.pair(code, "MacBook")
    assert computer == "Lab PC" and srv.paired.check(token) == "MacBook"
    state = client.state(since=7)
    assert state["pump"]["running"] and state["since"] == 7 and state["access"] == "control"
    assert state["known"] == {"run": "", "hist": ""}
    # What the other computer already has comes along (hex keys only: anything else is dropped).
    state = client.state(since=7, run="0a1b2c", hist="ff<script>")
    assert state["known"] == {"run": "0a1b2c", "hist": "ffc"}
    assert srv.watchers() == ["MacBook"]
    reply = client.command("pump.stop")
    assert reply == {"ok": True, "messages": ["did pump.stop"]}
    assert calls == [("MacBook", "pump.stop", {})]
    access["mode"] = "watch"
    with pytest.raises(remote_api.RemoteError) as e:
        client.command("pump.start")
    assert e.value.status == 403 and "watching only" in str(e.value)
    assert len(calls) == 1  # never reached the window
    assert client.state()["access"] == "watch"


def test_bad_requests_are_refused(server):
    srv, calls, _ = server
    host, port = srv.address
    token = srv.paired.add("MacBook")

    def ask(method, path, body=b"", headers=None):
        conn = http.client.HTTPConnection(host, port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}")
        conn.close()
        return resp.status, data

    auth = {"Authorization": f"Bearer {token}"}
    assert ask("GET", "/nothing", headers=auth)[0] == 404
    assert ask("POST", "/command", b"not json", {**auth, "Content-Type": "application/json"})[0] == 400
    assert ask("POST", "/command", b"[1]", auth)[0] == 400
    big = b"{" + b" " * (remote_api.MAX_BODY + 10) + b"}"
    assert ask("POST", "/command", big, auth)[0] == 413
    assert ask("GET", "/state", headers={"Authorization": "Bearer " + "x" * 43})[0] == 401
    assert ask("POST", "/command", json.dumps({"command": 3}).encode(), auth)[0] == 400
    assert calls == []


def test_a_slow_window_answers_503(tmp_path):
    paired = remote_api.PairedComputers(str(tmp_path / "paired.json"))

    def get_state(since, known):
        raise TimeoutError("timed out")

    srv = remote_api.Server(paired, remote_api.Pairing(), get_state, None, lambda: "control")
    srv.start("127.0.0.1", 0)
    try:
        client = remote_api.Client(*srv.address, token=paired.add("x"))
        with pytest.raises(remote_api.RemoteError) as e:
            client.state()
        assert e.value.status == 503
    finally:
        srv.stop()


def test_client_explains_what_went_wrong():
    # Nothing listens on this port.
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(remote_api.RemoteError) as e:
        remote_api.Client("127.0.0.1", port, "t" * 43, timeout=5).state()
    assert "refused" in str(e.value) or "didn't answer" in str(e.value)  # Windows retries a while
    with pytest.raises(remote_api.RemoteError) as e:
        remote_api.Client("no-such-host.invalid", port, "t" * 43, timeout=2).state()
    assert "Can't find" in str(e.value) or "Can't reach" in str(e.value)


def test_requests_run_in_parallel(server):
    srv, _, _ = server
    client = remote_api.Client(*srv.address, token=srv.paired.add("MacBook"))
    results = []
    threads = [threading.Thread(target=lambda: results.append(client.state())) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(results) == 5


def test_saved_pump_computers_and_ip_addresses(tmp_path):
    creds = remote_api.Credentials(str(tmp_path / "creds.json"))
    assert creds.servers() == {}
    creds.set("lab-pc.tail1234.ts.net", 8651, "t" * 43, "DESKTOP-1")
    creds.set("lab-pc", 8651, "t" * 43, "DESKTOP-1")
    assert sorted(creds.servers()) == ["lab-pc.tail1234.ts.net:8651", "lab-pc:8651"]
    assert remote_api.is_ip("100.64.1.2") and remote_api.is_ip("fd7a:115c:a1e0::1")
    assert not remote_api.is_ip("lab-pc")
