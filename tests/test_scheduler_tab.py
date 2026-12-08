"""The Scheduler tab with a fake pump and a fake clock: set-up, swaps, alarms and restarts."""

import struct
import time

import pytest
from conftest import fake_input

import colrun
import protocol as proto
import scheduler_tab

GELS = [("G01", 0, 3), ("G02", 3, 6), ("G03", 6, 9), ("G04", 9, 12), ("G05", 12, 24)]
CARBONS = [("C01", 0, 6), ("C02", 6, 24)]
T0 = time.mktime((2026, 12, 14, 8, 0, 0, 0, 0, -1))  # a Monday 08:00
H = 3600.0
RUNNING = 0b10000011  # OK + running + remote
STOPPED = 0b10000001  # OK + remote
LOCAL_RUNNING = 0b00000011
HEAD_OPEN = 0b10010001  # OK + head open + remote


def fractions(table):
    return [colrun.Fraction(n, float(s), float(e)) for n, s, e in table]


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def sched(connected, monkeypatch):
    """The Scheduler tab of a connected window, with two schedules picked and a fake clock."""
    window, pump = connected
    tab = window.scheduler
    tab.timer.stop()
    tab.clock = Clock(T0 - 600)
    sounds = []
    monkeypatch.setattr(scheduler_tab, "play", lambda kind="warn": sounds.append(kind))
    tab.sounds = sounds
    tab.add_schedule("carbons", fractions(CARBONS))
    tab.add_schedule("gels", fractions(GELS))
    for row, name in enumerate(["carbons", "carbons", "gels", "gels"]):
        combo = tab.columns_table.cellWidget(row, 5)
        combo.setCurrentIndex(combo.findData(name))
    window.input_data = fake_input(status=RUNNING, cum_vol=100.0, flow=0.25)
    window.flow_entry.setText("0.25")
    yield window, pump, tab
    if tab.active():  # don't leave a run going: closing would ask first
        tab.end_run()


def status(window, bits, vol):
    window.input_data = fake_input(status=bits, cum_vol=vol, flow=0.25 if bits & 2 else 0.0)


def run_bit(window):
    return proto.get_bit(window.output_data, proto.RUN)


def test_two_tabs_and_a_hidden_swap_bar(window):
    tabs = [window.tabs.tabText(i) for i in range(window.tabs.count())]
    assert tabs == ["Pump", "Scheduler"]
    assert window.scheduler.bar.isHidden()


def test_set_up_shows_the_calendar(sched):
    window, _, tab = sched
    run = tab.run
    assert [c.schedule for c in run.columns] == ["carbons", "carbons", "gels", "gels"]
    assert run.check() == []
    tab.show_page(2)
    assert tab.cal_table.rowCount() == len(run.visits()) > 3
    assert "visits" in tab.cal_summary.text()
    # The set-up is kept in the settings until the run starts.
    assert window.config_data["column_run_draft"]["columns"][2]["schedule"] == "gels"


def test_a_column_without_a_schedule_cant_start(sched):
    _, _, tab = sched
    combo = tab.columns_table.cellWidget(0, 5)
    combo.setCurrentIndex(0)  # (none)
    assert "no schedule" in tab.begin_run()
    assert not tab.active()


def test_a_run_needs_continuous_mode(sched):
    window, _, tab = sched
    window.mode_radio1.setChecked(True)
    window.mode_group.idClicked.emit(1)
    assert "Continuous" in tab.begin_run()


def start(tab, at=T0):
    tab.clock.t = at
    assert tab.begin_run(who="BM") == ""


def test_start_run_opens_cartridges_and_a_folder(sched, tmp_path):
    window, _, tab = sched
    start(tab)
    run = tab.run
    assert tab.active() and run.start == T0 and run.folder
    assert [r["fraction"] for r in run.rows] == ["C01", "C01", "G01", "G01"]
    assert all(r["counter_start"] == 100.0 for r in run.rows)
    assert window.busy_reason() == "A column run is going."
    assert "column_run_draft" not in window.config_data


def test_a_swap_in_remote_mode(sched):
    window, pump, tab = sched
    start(tab)
    window.output_data[0] = 1  # the pump is running on the app's command
    # 15 min before: the bar warns, with a sound.
    tab.tick(T0 + 3 * H - 14 * 60)
    assert not tab.bar.isHidden()
    assert "Swap due at" in tab.bar.label.text() and "G01" in tab.bar.label.text()
    assert tab.sounds == ["warn"]
    tab.clock.t = T0 + 3 * H + 30
    tab.tick(tab.clock.t)
    assert "Swap due now" in tab.bar.label.text() and tab.sounds == ["warn", "warn"]
    # Start swap pauses the pump.
    tab.bar.who.setCurrentText("AB")
    tab.start_swap()
    assert not run_bit(window) and tab.run.swap["app_paused"]
    status(window, STOPPED, 145.0)
    tab.tick(tab.clock.t + 1)
    assert "Swap in progress" in tab.bar.label.text() and not tab.bar.done_btn.isHidden()
    # Done runs it again and moves the gels on to G02.
    tab.clock.t += 90
    tab.done_swap()
    assert run_bit(window)
    status(window, RUNNING, 145.0)
    tab.tick(tab.clock.t + 1)
    run = tab.run
    assert run.open_row("CR3")["fraction"] == "G02" and run.open_row("CR1")["fraction"] == "C01"
    g01 = next(r for r in run.rows if r["column"] == "CR3")
    assert g01["removed_by"] == "AB" and g01["counter_end"] == 145.0
    assert tab.alarm_text == ""
    assert window.config_data["column_run_last_who"] == "AB"


def test_done_not_pressed_resumes_by_itself(sched):
    window, _, tab = sched
    start(tab)
    tab.clock.t = T0 + 3 * H
    tab.start_swap(who="AB")
    status(window, STOPPED, 145.0)
    tab.tick(T0 + 3 * H + 60)
    assert tab.run.swap
    tab.clock.t = T0 + 3 * H + 5 * 60
    tab.tick(tab.clock.t)
    assert tab.run.swap is None and run_bit(window)
    row = next(r for r in tab.run.rows if r["column"] == "CR3")
    assert "Done wasn't pressed" in row["notes"]
    assert "alarm" in tab.sounds


def test_an_open_head_is_never_resumed(sched):
    window, _, tab = sched
    start(tab)
    tab.clock.t = T0 + 3 * H
    tab.start_swap(who="AB")
    status(window, HEAD_OPEN, 145.0)
    tab.clock.t = T0 + 3 * H + 6 * 60
    tab.tick(tab.clock.t)
    assert tab.run.swap is not None and not run_bit(window)
    assert "head is open" in window.alarm_banner.text()


def test_a_stop_that_isnt_a_swap_sounds_the_alarm(sched):
    window, _, tab = sched
    start(tab)
    window.output_data[0] = 1
    status(window, STOPPED, 130.0)
    t = T0 + 2 * H
    tab.tick(t)
    assert tab.alarm_text == ""  # not at once: it might be a blip
    tab.tick(t + colrun.STOP_ALARM_S + 1)
    banner = window.alarm_banner.text()
    assert "isn't a swap" in banner and banner.startswith("⚠ Column run")
    assert not window.alarm_silence_btn.isHidden() and not window.alarm_resume_btn.isHidden()
    assert tab.sounds == ["alarm"]
    tab.tick(t + colrun.STOP_ALARM_S + 2)
    assert tab.sounds == ["alarm"]  # not every second
    window.alarm_silence_btn.click()
    tab.tick(t + 200)
    assert tab.sounds == ["alarm"]  # silenced
    window.output_data[0] = 0
    window.alarm_resume_btn.click()
    assert run_bit(window)
    status(window, RUNNING, 130.0)
    tab.tick(t + 300)
    assert tab.alarm_text == "" and window.alarm_banner.isHidden()
    assert tab.run.pauses[-1]["reason"] == "stop" and tab.run.pauses[-1]["end"] == t + 300


def test_in_local_mode_the_app_only_watches(sched):
    window, _, tab = sched
    start(tab)
    status(window, LOCAL_RUNNING, 120.0)
    tab.clock.t = T0 + 3 * H
    tab.start_swap(who="AB")
    assert not tab.run.swap["app_paused"]
    tab.tick(tab.clock.t + 1)
    assert "local mode" in tab.bar.label.text()
    status(window, 0b00000001, 121.0)  # paused at the touchscreen
    tab.tick(tab.clock.t + 20)
    tab.clock.t += 120
    tab.done_swap()
    tab.tick(tab.clock.t + 30)
    assert tab.alarm_text == ""  # a minute to start it at the touchscreen
    status(window, LOCAL_RUNNING, 121.0)
    tab.tick(tab.clock.t + 40)
    assert tab.run.open_row("CR3")["fraction"] == "G02" and tab.alarm_text == ""


def test_changes_that_would_stop_the_pump_are_refused(sched):
    window, _, tab = sched
    start(tab)
    window.mode_radio2.setChecked(True)
    window.mode_group.idClicked.emit(2)
    assert window.mode_group.checkedId() == 0
    assert "column run is going" in window.console_textbox.toPlainText()


def test_closing_asks_first(sched, qapp):
    window, _, tab = sched
    start(tab)
    asked = []
    window._confirm = lambda title, text: asked.append(text) or False
    window.show()
    assert not window.close()
    assert "remote mode" in asked[0] and window.isVisible()


def test_the_run_carries_on_after_a_restart(sched, pump_gui):
    window, pump, tab = sched
    start(tab)
    tab.clock.t = T0 + 3 * H
    tab.start_swap(who="AB")
    tab.clock.t += 60
    tab.done_swap()
    status(window, RUNNING, 145.0)
    tab.tick(T0 + 3 * H + 61)  # the pump is running when the app closes
    tab.run.touch(time.time() - 2 * H, 145.0)  # the new window opens on the real clock
    tab._save()
    window.save_all_settings()
    again = pump_gui.MasterflexPumpGUI()
    again._confirm = lambda title, text: True
    try:
        other = again.scheduler
        assert other.active() and other.run.name == tab.run.name
        again.plc, again.connected, again.link_ok = pump, True, True
        again.flow_entry.setText("0.25")
        status(again, STOPPED, 160.0)  # closing the app stopped the pump (remote mode)
        other.tick(time.time())
        assert proto.get_bit(again.output_data, proto.RUN)
        assert any("app was reopened" in text for _, text in other.run.events)
        assert other.run.open_row("CR3")["fraction"] == "G02"
        assert any("app was closed" in text for _, text in other.run.events)
        other.end_run()
    finally:
        again.timer.stop()
        again.scheduler.timer.stop()
        again.close()
    tab.run = colrun.Run.load(tab.run.folder)  # the other window ended it; the fixture won't end it again


def test_notes_typed_in_the_log_are_kept(sched):
    window, _, tab = sched
    start(tab)
    tab.show_page(3)
    item = tab.log_table.item(0, scheduler_tab.LOG_SHOWN.index("Notes"))
    item.setText("bubble in line")
    index = item.data(scheduler_tab.Qt.ItemDataRole.UserRole)
    assert tab.run.rows[index]["notes"] == "bubble in line"


def test_moving_a_swap_from_the_calendar(sched):
    window, _, tab = sched
    start(tab)
    tab.clock.t = T0 + H
    visit = tab.run.next_visit()
    assert visit.time_h == 3
    assert tab.move_visit(visit, T0 + 2.5 * H)
    assert tab.run.next_visit().time_h == 2.5


def test_ending_the_run(sched):
    window, _, tab = sched
    start(tab)
    tab.clock.t = T0 + H
    tab.end_run()
    assert not tab.active() and tab.run.status == "ended"
    assert "column_run_active" not in window.config_data
    assert all(r["end_t"] == T0 + H for r in tab.run.rows)
    tab.cmd_start_run()  # "New run…": a new set-up with the same columns
    assert tab.run.status == "setup" and [c.schedule for c in tab.run.columns][0] == "carbons"


def test_resuming_sends_the_flow_first(sched):
    window, _, tab = sched
    start(tab)
    window.flow_entry.setText("0.25")
    assert struct.unpack_from("<f", window.output_data, 8)[0] == 0  # nothing sent since the app opened
    assert tab._set_run_bit(True)
    assert struct.unpack_from("<f", window.output_data, 8)[0] == pytest.approx(0.25)
    assert run_bit(window)


def test_the_pump_is_started_again_when_the_link_comes_back(sched):
    window, _, tab = sched
    window.flow_entry.setText("0.25")
    start(tab)
    t = T0 + H
    tab.tick(t)
    window.link_ok = False  # the cable is out: in remote mode the pump stops by itself
    tab.tick(t + 5)
    assert tab.run.current_pause()["detail"].startswith("no answer")
    window.link_ok = True
    status(window, STOPPED, 115.0)
    window.output_data[0] = 0  # the main window matched the stop it saw
    tab.tick(t + 60)
    assert run_bit(window)
    assert "link to the pump came back" in tab.run.events[-1][1]


def test_no_restart_when_switched_off_or_the_head_is_open(sched):
    window, _, tab = sched
    window.flow_entry.setText("0.25")
    start(tab)
    t = T0 + H
    tab.tick(t)
    window.link_ok = False
    tab.tick(t + 5)
    window.link_ok = True
    status(window, HEAD_OPEN, 115.0)
    tab.tick(t + 60)
    assert not run_bit(window)
    tab.run.auto_restart = False
    window.link_ok = False
    tab.tick(t + 70)
    window.link_ok = True
    status(window, STOPPED, 115.0)
    tab.tick(t + 80)
    assert not run_bit(window)
