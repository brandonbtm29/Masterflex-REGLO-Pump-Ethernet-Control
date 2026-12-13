"""Remote access end to end: the window's server on 127.0.0.1, a client, and the Remote window."""

import socket
import threading
import time

import pytest
from test_scheduler_tab import RUNNING, STOPPED, T0, H, run_bit, sched, start, status  # noqa: F401

import remote_api
import remote_ui


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def ask(qapp, fn, timeout=10.0):
    """Run ``fn`` (a client call) in a thread while this thread runs the window, as the app does."""
    box = {}

    def work():
        try:
            box["value"] = fn()
        except Exception as e:  # handed back to the test
            box["error"] = e

    t = threading.Thread(target=work)
    t.start()
    end = time.monotonic() + timeout
    while t.is_alive() and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.002)
    assert not t.is_alive(), "the client call never finished"
    if "error" in box:
        raise box["error"]
    return box["value"]


def wait_for(qapp, condition, timeout=5.0):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)
    return condition()


@pytest.fixture
def remote(sched, tmp_path, qapp):  # noqa: F811 - the fixture imported above
    """The window from ``sched`` serving on 127.0.0.1, and a client paired as "MacBook"."""
    window, pump, tab = sched
    host = window.remote
    host.paired = remote_api.PairedComputers(str(tmp_path / "paired.json"))
    host.bind_host = "127.0.0.1"
    window.config_data["remote_port"] = free_port()
    host.set_access("control")
    assert host.server is not None, host.status
    client = remote_api.Client("127.0.0.1", host.server.address[1], token=host.paired.add("MacBook"))
    yield window, pump, tab, client
    host.close()


def console(window):
    return window.console_textbox.toPlainText()


def test_off_until_switched_on(window, pump_gui):
    assert window.remote.access() == "off" and window.remote.server is None
    dialog = pump_gui.SettingsDialog(window)
    tabs = [dialog.tabview.tabText(i) for i in range(dialog.tabview.count())]
    assert "Remote" in tabs
    assert dialog.remote_box.mode.currentData() == "off"
    assert not dialog.remote_box.pair_btn.isEnabled()
    dialog.close()


def test_waits_for_tailscale(window, monkeypatch):
    monkeypatch.setattr(remote_api, "tailscale_address", lambda: "")
    window.remote.set_access("watch")
    assert window.remote.server is None and "Waiting for Tailscale" in window.remote.status
    window.remote.set_access("off")
    assert "Off" in window.remote.status


def test_watching_the_pump_and_its_log(remote, qapp):
    window, _, _, client = remote
    window.update_dashboard()
    state = ask(qapp, client.state)
    pump = state["pump"]
    assert pump["connected"] and pump["running"] and pump["remote"]
    assert pump["tiles"][0].startswith("Flow Rate") and pump["unit"] == "mL/min"
    assert state["access"] == "control" and state["run"]["status"] == "setup"
    assert any("Application started" in line for _, line, _ in state["log"])
    last = state["log"][-1][0]
    window.log_msg("Something new")
    later = ask(qapp, lambda: client.state(since=last))
    assert [line.split("  ", 1)[1] for _, line, _ in later["log"]] == ["Something new"]
    assert wait_for(qapp, lambda: window.remote_watchers_label.text() == "Remote: MacBook", 3)


def test_pump_commands_go_through_the_windows_own_buttons(remote, qapp):
    window, pump, _, client = remote
    window.output_data[0] = 1
    reply = ask(qapp, lambda: client.command("pump.stop"))
    assert reply["ok"] and not run_bit(window)
    assert "Remote (MacBook): Stop the pump." in console(window)
    reply = ask(qapp, lambda: client.command("pump.flow", flow=0.4))
    assert reply["ok"] and window.flow_entry.text() == "0.4"
    assert "Parameters applied." in reply["messages"]
    reply = ask(qapp, lambda: client.command("pump.flow", flow=-1))
    assert not reply["ok"] and "out of range" in reply["messages"][0]
    reply = ask(qapp, lambda: client.command("pump.start"))
    assert reply["ok"] and run_bit(window)
    reply = ask(qapp, lambda: client.command("nonsense"))
    assert not reply["ok"] and "Unknown command" in reply["messages"][0]


def test_direction_waits_until_the_pump_is_idle(remote, qapp):
    window, _, tab, client = remote
    start(tab)
    reply = ask(qapp, lambda: client.command("pump.direction", ccw=False))
    assert not reply["ok"] and "A column run is going." in reply["messages"][0]
    assert window.dir_ccw_radio.isChecked()


def test_watch_only(remote, qapp):
    window, _, _, client = remote
    window.remote.set_access("watch")
    assert ask(qapp, client.state)["access"] == "watch"
    with pytest.raises(remote_api.RemoteError) as e:
        ask(qapp, lambda: client.command("pump.stop"))
    assert e.value.status == 403
    assert "Remote (MacBook)" not in console(window)


def test_a_swap_from_another_computer(remote, qapp):
    window, _, tab, client = remote
    tab.run.run_id = "C2612"
    start(tab)
    window.output_data[0] = 1
    tab.clock.t = T0 + 3 * H + 30
    tab.tick(tab.clock.t)
    run = ask(qapp, client.state)["run"]
    assert run["bar"]["due"] and run["bar"]["start"] and "Swap due now" in run["bar"]["html"]
    assert run["rows"] and run["headers"][0] == "Column"
    reply = ask(qapp, lambda: client.command("run.start_swap", who="AB"))
    assert reply["ok"] and tab.run.swap and not run_bit(window)
    status(window, STOPPED, 145.0)
    tab.clock.t += 60
    tab.tick(tab.clock.t)
    bar = ask(qapp, client.state)["run"]["bar"]
    assert "Swap in progress" in bar["html"] and bar["done"] and bar["cancel"]
    reply = ask(qapp, lambda: client.command("run.done"))
    assert reply["ok"] and run_bit(window) and tab.run.swap is None
    status(window, RUNNING, 145.0)
    tab.clock.t += 1
    tab.tick(tab.clock.t)
    bar = ask(qapp, client.state)["run"]["bar"]
    assert bar["bottles"] == [["3", "3"], ["4", "4"]] or [c for c, _ in bar["bottles"]] == ["3", "4"]
    reply = ask(qapp, lambda: client.command("run.save_bottles", values={"3": [200.5, None]}))
    assert not reply["ok"] and "Column 4" in reply["messages"][0]
    reply = ask(
        qapp, lambda: client.command("run.save_bottles", values={"3": [200.5, None], "4": ["201.25", 150]})
    )
    assert reply["ok"] and tab.run.weigh is None
    g01 = next(r for r in tab.run.rows if r["column"] == "4")
    assert g01["bottle_end"] == 201.25 and g01["removed_by"] == "AB"


def test_a_pause_and_a_warning_come_back_in_the_answer(remote, qapp):
    window, _, tab, client = remote
    start(tab)
    window.output_data[0] = 1
    tab.clock.t = T0 + H
    reply = ask(qapp, lambda: client.command("run.hold", reason="Tighten a fitting", who="BM"))
    assert reply["ok"] and tab.run.hold and not run_bit(window)
    reply = ask(qapp, lambda: client.command("run.end_hold"))
    assert reply["ok"] and tab.run.hold is None and run_bit(window)
    window.input_data = bytearray(window.input_data)
    window.input_data[0] = 0b10010001  # head open
    reply = ask(qapp, lambda: client.command("run.resume_pump"))
    assert any("head is open" in m for m in reply["messages"])


def test_no_run_no_run_commands(remote, qapp):
    _, _, _, client = remote
    reply = ask(qapp, lambda: client.command("run.start_swap"))
    assert not reply["ok"] and "No column run" in reply["messages"][0]


def test_the_remote_window(remote, qapp, tmp_path, monkeypatch):
    window, _, tab, client = remote
    window.update_dashboard()
    creds = remote_api.Credentials(str(tmp_path / "creds.json"))
    port = window.remote.server.address[1]
    creds.set("127.0.0.1", port, client.token, "Lab PC")
    config = {"remote_address": f"127.0.0.1:{port}"}
    win = remote_ui.RemoteWindow(config, creds)
    monkeypatch.setattr(win, "_sure", lambda title, text: True)
    try:
        win.cmd_connect()
        assert wait_for(qapp, lambda: win.state is not None)
        assert "Connected to" in win.conn_label.text() and "watch and control" in win.conn_label.text()
        assert win.tiles[0].text().startswith("Flow Rate") and win.stop_btn.isEnabled()
        assert "Application started" in win.log.toPlainText()
        window.output_data[0] = 1
        win.stop_btn.click()
        assert wait_for(qapp, lambda: not run_bit(window))
        assert wait_for(qapp, lambda: "Stop the pump: done" in win.result_label.text())
        # A swap bar shows there too, and Start swap works from here.
        start(tab)
        window.output_data[0] = 1
        tab.clock.t = T0 + 3 * H + 30
        tab.tick(tab.clock.t)
        win.poll()
        assert wait_for(qapp, lambda: not win.bar.isHidden() and not win.start_swap_btn.isHidden())
        win.who.setCurrentText("Alex")
        win.start_swap_btn.click()
        assert wait_for(qapp, lambda: tab.run.swap is not None)
        assert tab.run.swap["who"] == "Alex"
        win.disconnect()
        assert win.client is None and win.bar.isHidden()
    finally:
        win.close()


def test_pairing_from_the_remote_window(remote, qapp, tmp_path, monkeypatch):
    window, _, _, _ = remote
    creds = remote_api.Credentials(str(tmp_path / "creds.json"))
    port = window.remote.server.address[1]
    win = remote_ui.RemoteWindow({"remote_address": f"127.0.0.1:{port}", "remote_name": "MacBook Air"}, creds)
    try:
        win.cmd_connect()
        assert "isn't paired" in win.conn_label.text() and win.client is None
        code = window.remote.pairing.open()
        monkeypatch.setattr(
            remote_ui.QInputDialog, "getText", lambda *a, **k: (code[:3] + " " + code[3:], True)
        )
        win.cmd_pair()  # /pair needs nothing from the window, so it can be asked from its thread
        assert creds.get("127.0.0.1", port) != ""
        assert [c["name"] for c in window.remote.paired.list()] == ["MacBook", "MacBook Air"]
        assert wait_for(qapp, lambda: win.state is not None)
        assert "Paired MacBook Air for remote access." in console(window)
    finally:
        win.close()
