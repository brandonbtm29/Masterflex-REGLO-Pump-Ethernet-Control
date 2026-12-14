"""Remote access end to end: the window's server on 127.0.0.1, a client, and a second window showing
the first one's pump (remote_view.py)."""

import socket
import struct
import threading
import time

import pytest
from conftest import fake_input
from test_scheduler_tab import RUNNING, STOPPED, T0, H, run_bit, sched, start, status  # noqa: F401

import protocol as proto
import remote_api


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
    dialog = window.settings_panel
    tabs = [dialog.tabview.tabText(i) for i in range(dialog.tabview.count())]
    assert "Remote" in tabs
    assert dialog.remote_box.mode.currentData() == "off"
    assert not dialog.remote_box.pair_btn.isEnabled()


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
    assert pump["tiles"][0].startswith("Flow Rate") and pump["params"]["unit"] == "mL/min"
    assert state["access"] == "control" and state["run"]["dict"]["status"] == "setup"
    # The run and the history come again only when they've changed.
    again = ask(qapp, lambda: client.state(run=state["run"]["key"], hist=state["history"]["rev"]))
    assert "dict" not in again["run"] and "rows" not in again["history"]
    assert again["run"]["key"] == state["run"]["key"]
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
    assert run["active"] and run["dict"]["run_id"] == "C2612" and run["dict"]["status"] == "running"
    reply = ask(qapp, lambda: client.command("run.start_swap", who="AB"))
    assert reply["ok"] and tab.run.swap and not run_bit(window)
    status(window, STOPPED, 145.0)
    tab.clock.t += 60
    tab.tick(tab.clock.t)
    assert ask(qapp, client.state)["run"]["dict"]["swap"]["who"] == "AB"
    reply = ask(qapp, lambda: client.command("run.done"))
    assert reply["ok"] and run_bit(window) and tab.run.swap is None
    status(window, RUNNING, 145.0)
    tab.clock.t += 1
    tab.tick(tab.clock.t)
    weigh = ask(qapp, client.state)["run"]["dict"]["weigh"]
    assert weigh["columns"] == ["3", "4"]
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


# --- a second window showing the first one's pump (remote_view.py) --------------------------------


@pytest.fixture
def viewer(remote, pump_gui, qapp, tmp_path, monkeypatch):
    """A second window (the MacBook's), paired with the first and showing its pump."""
    window, pump, tab, client = remote
    window.update_dashboard()
    other = pump_gui.MasterflexPumpGUI()
    other.config_data["remote_access"] = "off"  # it doesn't serve: it only shows the first window
    other.timer.stop()
    other.scheduler.timer.stop()
    other.scheduler.clock = tab.clock
    asked = []

    def confirm(title, text):
        asked.append(title)
        return True

    other._confirm = confirm
    other.asked = asked
    creds = remote_api.Credentials(str(tmp_path / "creds.json"))
    creds.set("127.0.0.1", window.remote.server.address[1], client.token, "Lab PC")
    other.view.credentials = creds
    other.view.fill_picker()
    try:
        yield window, pump, tab, other
    finally:
        other.view.link.stop()
        other.connected = False
        other.close()


def show_lab_pc(other, qapp):
    choice = other.view.choices()[0]
    assert choice[0] == "Lab PC"
    assert other.view.show(choice)
    assert wait_for(qapp, lambda: other.view.state is not None)


def test_the_window_shows_another_computers_pump(viewer, qapp):
    window, _, _, other = viewer
    window.log_msg("Something on the lab PC")
    own_flow = other.flow_entry.text()
    assert [other.pc_picker.itemText(i) for i in range(other.pc_picker.count())] == [
        "This computer",
        "Lab PC",
        "Pair another computer…",
    ]
    show_lab_pc(other, qapp)
    assert wait_for(qapp, lambda: "Something on the lab PC" in other.remote_console.toPlainText())
    # The same layout, filled from the other computer.
    assert other.windowTitle().endswith(": Lab PC") and other.pc_picker.currentText() == "Lab PC"
    assert other.status_label.text() == window.status_label.text() == "Status: Connected (IP)"
    assert other.lbl_mon_flow.text() == window.lbl_mon_flow.text()
    assert (
        other.running_indicator.text() == "● Pump Running" and other.remote_indicator.text() == "Remote Mode"
    )
    assert other.start_stop_btn.text() == "Stop / Pause" and other.start_stop_btn.isEnabled()
    assert not other.connect_btn.isEnabled() and not other.conn_note.isHidden()
    assert other.console_textbox.isHidden() and not other.remote_console.isHidden()
    assert not other.view_banner.isHidden() and "Lab PC" in other.view_banner.text()
    # Stop from here: asked first, done there, written in its log with this computer's name.
    window.output_data[0] = 1
    other.start_stop_btn.click()
    assert other.asked[-1] == "Stop the pump?"
    assert wait_for(qapp, lambda: not run_bit(window))
    assert "Remote (MacBook): Stop the pump." in console(window)
    # Parameters: typed here, sent with Apply (no question), applied there.
    other.flow_entry.setText("0.4")
    other.view.mark_dirty()
    assert other.apply_params_btn.text().endswith("(not sent yet)")
    asked = len(other.asked)
    other.apply_params_btn.click()
    assert wait_for(qapp, lambda: window.flow_entry.text() == "0.4")
    assert wait_for(qapp, lambda: other.apply_params_btn.text() == "Apply Parameters")
    assert len(other.asked) == asked
    # Back to this computer: its own boxes and log again.
    other.view.show_local()
    assert other.windowTitle() == "Masterflex REGLO Pump Control" and other.connect_btn.isEnabled()
    assert other.flow_entry.text() == own_flow != "0.4" and not other.console_textbox.isHidden()
    assert other.status_label.text() == "Status: Disconnected" and other.view_banner.isHidden()
    assert other.config_data["remote_view"] == ""


def test_a_column_run_from_another_computer(viewer, qapp):
    window, _, tab, other = viewer
    tab.run.run_id = "C2612"
    start(tab)
    window.output_data[0] = 1
    show_lab_pc(other, qapp)
    mirror = other.scheduler
    assert wait_for(qapp, lambda: mirror.run.status == "running" and mirror.run.run_id == "C2612")
    assert not mirror.active() and mirror._live()  # shown and driven from here, never run here
    assert not mirror.name_edit.isEnabled() and "Lab PC" in mirror.setup_note.text()
    tab.clock.t = T0 + 3 * H + 30
    tab.tick(tab.clock.t)
    mirror.tick(tab.clock.t)
    assert not mirror.bar.isHidden() and "Swap due now" in mirror.bar.label.text()
    assert "warn" in tab.sounds  # (both windows' sounds go to the same list here)
    mirror.bar.who.setCurrentText("Alex")
    mirror.bar.start_btn.click()
    assert other.asked[-1] == "Start the swap?"
    assert wait_for(qapp, lambda: tab.run.swap is not None and tab.run.swap["who"] == "Alex")
    assert wait_for(qapp, lambda: mirror.run.swap is not None)
    mirror.tick(tab.clock.t)
    assert "Swap in progress" in mirror.bar.label.text() and not mirror.bar.done_btn.isHidden()
    mirror.bar.done_btn.click()
    assert wait_for(qapp, lambda: tab.run.swap is None)
    assert wait_for(qapp, lambda: mirror.run.swap is None)
    # A note typed in the fraction log, and a pause, from here.
    assert mirror.edit_log(0, "Notes", "from the MacBook")
    assert wait_for(qapp, lambda: tab.run.rows[0].get("notes") == "from the MacBook")
    mirror.start_hold("Tighten a fitting", "BM")
    assert wait_for(qapp, lambda: tab.run.hold is not None and tab.run.hold["reason"] == "Tighten a fitting")
    # Nothing is saved, alerted or sent to a pump from the window that only shows the run.
    assert mirror._alert("run", "test") is False and "column_run_active" not in other.config_data
    other.view.show_local()
    assert mirror.mirror is None and mirror.run.status == "setup" and mirror.name_edit.isEnabled()


def test_a_window_with_its_own_pump_stays_on_it(viewer, qapp):
    window, _, _, other = viewer
    told = []
    other._tell = lambda title, text: told.append(text)
    other.connected = True
    assert not other.view.show(other.view.choices()[0])
    assert "connected to a pump" in told[0] and not other.view.remote
    other.connected = False


def test_it_opens_on_the_computer_shown_last_time(viewer, qapp):
    _, _, _, other = viewer
    choice = other.view.choices()[0]
    other.config_data["remote_view"] = remote_api.address_key(choice[1], choice[2])
    assert other.view.restore() and other.view.remote
    assert wait_for(qapp, lambda: other.view.state is not None)
    other.view.show_local()
    other.config_data["remote_view"] = "forgotten-pc:8651"
    assert not other.view.restore() and other.config_data["remote_view"] == ""


def test_switching_to_remote_mode_keeps_a_running_pump_running(remote, qapp, monkeypatch):
    """Enable Remote on a pump running from its touchscreen takes it over at its own rate."""
    window, pump, _, client = remote
    window.input_data = fake_input(status=0b00000011, flow=0.4, unit=1)  # local mode, running
    window._setup_pending = False
    window.output_data[6] = 0  # as after connecting to a running pump in 2.4
    proto.set_bit(window.output_data, proto.DIRECTION_CCW, True)
    asked = []
    monkeypatch.setattr(
        window, "_ask_take_over", lambda flow, ccw, where="": asked.append((flow, ccw)) or False
    )
    window.cmd_remote_toggle()
    assert asked == [("0.4000 mL/min", True)]
    out = window.output_data
    assert proto.get_bit(out, proto.RUN) and out[6] == 1 and not proto.get_bit(out, proto.DIRECTION_CCW)
    assert abs(struct.unpack_from("<f", out, 8)[0] - 0.4) < 1e-6
    assert proto.get_bit(out, proto.TOGGLE_REMOTE)  # the switch itself (dropped 0.5 s later)
    assert window.dir_cw_radio.isChecked() and window.flow_entry.text() == "0.4"
    assert "keeps the pump running at 0.4 mL/min, clockwise" in console(window)
    # A stopped pump stays stopped: the app's Run is cleared before the switch.
    proto.set_bit(window.output_data, proto.TOGGLE_REMOTE, False)
    window.input_data = fake_input(status=0b00000001)
    proto.set_bit(window.output_data, proto.RUN, True)
    window.cmd_remote_toggle()
    assert not proto.get_bit(window.output_data, proto.RUN)
    # From another computer: it has to say which way the pump turns.
    proto.set_bit(window.output_data, proto.TOGGLE_REMOTE, False)
    window.input_data = fake_input(status=0b00000011, flow=0.4, unit=1)
    reply = ask(qapp, lambda: client.command("pump.remote", on=True))
    assert not reply["ok"] and "which way" in reply["messages"][0]
    reply = ask(qapp, lambda: client.command("pump.remote", on=True, ccw=True))
    assert reply["ok"] and proto.get_bit(window.output_data, proto.DIRECTION_CCW)


def test_one_choice_per_pairing(tmp_path):
    import remote_view

    creds = remote_api.Credentials(str(tmp_path / "creds.json"))
    token = "a" * 43
    for host in ("100.88.1.2", "lab-pc.tail1234.ts.net", "lab-pc"):
        creds.set(host, 8651, token, "DESKTOP-1")
    creds.set("100.90.0.9", 8651, "b" * 43, "BENCH")
    assert remote_view.choices(creds) == [
        ("BENCH", "100.90.0.9", 8651, "b" * 43),
        ("lab-pc", "lab-pc", 8651, token),
    ]
