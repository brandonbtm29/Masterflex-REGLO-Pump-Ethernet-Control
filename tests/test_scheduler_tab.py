"""The Scheduler tab with a fake pump and a fake clock: set-up, swaps, alarms and restarts."""

import os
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


def test_the_rail_opens_the_pump_and_column_run_sections(window):
    import rail

    assert list(window.rail.buttons) == rail.SECTION_KEYS
    assert rail.SECTION_KEYS[:4] == ["control", "events", "notes", "settings"]
    assert (
        window.open_section_key == "control"
        and window.panel_title.text() == "Connection, mode and parameters"
    )
    assert window.scheduler.bar.isHidden()
    window.rail.buttons["setup"].click()
    assert window.open_section_key == "setup" and window.scheduler.pages.currentIndex() == 1
    assert window.section_stack.currentWidget() is window.scheduler
    assert window.rail.buttons["setup"].isChecked() and not window.rail.buttons["control"].isChecked()
    window.rail.buttons["setup"].click()  # the open one again closes the panel
    assert window.open_section_key is None and window.panel.isHidden()
    window.scheduler.show_page(2)  # the Scheduler showing a page from code opens its section
    assert window.open_section_key == "calendar" and not window.panel.isHidden()
    window.rail.buttons["events"].click()
    assert window.console_textbox.isVisibleTo(window._section_pages["events"])
    assert window.run_table.isVisibleTo(window.main_view)  # the run history is under the readouts
    window.open_section("params")  # a section saved by 2.3.0 means the one it went into
    assert window.open_section_key == "control"
    window.open_section("runlog")
    assert window.open_section_key == "events"
    # The pump's state is along the top now, beside Start and Remote, not along the bottom.
    assert window.status_strip.isAncestorOf(window.status_label)
    assert window.status_strip.isAncestorOf(window.tube_indicator)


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
    assert run.open_row("3")["fraction"] == "G02" and run.open_row("1")["fraction"] == "C01"
    g01 = next(r for r in run.rows if r["column"] == "3")
    assert g01["removed_by"] == "AB" and g01["counter_end"] == 145.0
    assert tab.alarm_text == ""
    assert window.config_data["column_run_last_who"] == "AB"


def test_swapped_earlier_then_fix_swap_time(sched):
    window, _, tab = sched
    start(tab)
    window.output_data[0] = 1  # the pump is running on the app's command
    tab.clock.t = T0 + 3 * H + 40 * 60
    tab.tick(tab.clock.t)
    assert "Swap due now" in tab.bar.label.text() and not tab.bar.earlier_btn.isHidden()
    assert tab.swapped_earlier(T0 + 3 * H + 60, T0 + 3 * H + 120, "AB")
    assert run_bit(window)  # the pump wasn't touched
    run = tab.run
    g02 = run.open_row("3")
    assert g02["fraction"] == "G02" and g02["start_t"] == T0 + 3 * H + 120
    assert tab.bar.isHidden() or "Swap due now" not in tab.bar.label.text()
    assert window.config_data["column_run_last_who"] == "AB"
    # Fix it again from the log.
    assert tab.fix_swap_time(run.rows.index(g02), T0 + 3 * H + 30, T0 + 3 * H + 90, None, "BM")
    assert g02["start_t"] == T0 + 3 * H + 90 and run.open_row("4")["start_t"] == T0 + 3 * H + 90
    # Times that don't fit: a warning, nothing changed.
    assert not tab.fix_swap_time(run.rows.index(g02), T0 + 3 * H, T0 + 9 * H, None, "BM")
    assert g02["start_t"] == T0 + 3 * H + 90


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
    row = next(r for r in tab.run.rows if r["column"] == "3")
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
    assert tab.run.open_row("3")["fraction"] == "G02" and tab.alarm_text == ""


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
        assert other.run.open_row("3")["fraction"] == "G02"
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


# --- 2.1: the plan's swap list, bottles, holds, alerts, time zero ahead ------------------------


def test_loading_the_plan_csvs_together(sched, tmp_path):
    window, _, tab = sched
    (tmp_path / "plan_carbons.csv").write_text(
        "fraction,start_h,end_h,vol_mL,cartridges\nC01,0,6,144,1\nC02,6,54,1152,2\n", encoding="utf-8"
    )
    (tmp_path / "plan_gels.csv").write_text("fraction,start_h,end_h\nG01,0,6\nG02,6,40\n", encoding="utf-8")
    (tmp_path / "plan_swaps.csv").write_text(
        "hour,day,clock,actions\n6,0.25,x,gels G01->G02; carbons C01->C02\n"
        "30,1.25,x,carbons C02A->C02B (cartridge change)\n",
        encoding="utf-8",
    )
    loaded, problems = tab.load_plan_files([str(p) for p in sorted(tmp_path.glob("plan_*.csv"))])
    assert problems == [] and len(loaded) == 3
    assert tab.schedules["plan_carbons"][1].changes == [30.0]
    assert tab.schedules["plan_carbons"][1].cartridges == 2
    for row, name in enumerate(["plan_carbons", "plan_carbons", "plan_gels", "plan_gels"]):
        combo = tab.columns_table.cellWidget(row, 5)
        combo.setCurrentIndex(combo.findData(name))
    assert tab.run.columns[0].fractions[1].changes == [30.0]
    cartridge = [v for v in tab.run.visits() if colrun.visit_kind(v) == "Cartridges"]
    assert [v.time_h for v in cartridge] == [30.0]
    assert "from the swap list plan_swaps: 1" in tab.swap_list_label.text()
    # A list that doesn't match the schedules says so.
    (tmp_path / "bad_swaps.csv").write_text("hour,actions\n7,gels G01->G02\n", encoding="utf-8")
    _, problems = tab.load_plan_files([str(tmp_path / "bad_swaps.csv")])
    assert any("ends G01 at 6 h" in p for p in problems)


def swap_once(tab, window, at):
    tab.clock.t = at
    tab.tick(at)
    tab.start_swap()
    status(window, STOPPED, 145.0)
    tab.clock.t = at + 60
    tab.tick(tab.clock.t)
    tab.done_swap()
    status(window, RUNNING, 145.0)
    tab.clock.t = at + 61
    tab.tick(tab.clock.t)


def test_bottle_masses_after_a_swap(sched):
    window, _, tab = sched
    tab.run.run_id = "C2612"
    start(tab)
    window.output_data[0] = 1
    swap_once(tab, window, T0 + 3 * H)
    run = tab.run
    assert run.weigh["columns"] == ["3", "4"]
    assert not tab.bar.isHidden() and not tab.bar.bottles.isHidden()
    assert "Weigh the outflow bottles" in tab.bar.label.text()
    assert list(tab.bar.bottle_edits) == ["3", "4"]
    tab.bar.bottle_edits["3"][0].setText("200.5")
    assert not tab.save_bottles()  # column 4 still needs a mass
    tab.bar.bottle_edits["4"][0].setText("201,25")
    tab.bar.bottle_edits["4"][1].setText("150")
    assert tab.save_bottles()
    assert run.weigh is None and tab.bar.isHidden()
    g01 = next(r for r in run.rows if r["column"] == "4")
    assert g01["bottle_end"] == 201.25 and run.open_row("4")["bottle_start"] == 150.0
    row = next(r for r in run.log_rows(tab.clock.t) if r["Column"] == "3" and r["Fraction"] == "G02")
    assert row["Cartridge ID"] == "C2612-3-G02" and row["Bottle start (g)"] == "200.50"


def test_a_mass_typed_in_the_log(sched):
    window, _, tab = sched
    start(tab)
    tab.show_page(3)
    col = scheduler_tab.LOG_SHOWN.index("Bottle start (g)")
    item = next(
        tab.log_table.item(r, col)
        for r in range(tab.log_table.rowCount())
        if tab.log_table.item(r, 0).text() == "1"
    )
    item.setText("123.4")
    assert tab.run.rows[0]["bottle_start"] == 123.4


def test_the_next_swap_skips_bottles_not_weighed(sched):
    window, _, tab = sched
    start(tab)
    window.output_data[0] = 1
    swap_once(tab, window, T0 + 3 * H)
    swap_once(tab, window, T0 + 6 * H)
    assert any("not weighed" in e for _, e in tab.run.events)


def test_a_pause_for_something_else(sched):
    window, _, tab = sched
    start(tab)
    window.output_data[0] = 1
    tab.clock.t = T0 + H
    tab.start_hold("Move the inlet lines to the next jug", "BM")
    assert not run_bit(window) and tab.run.hold["app_paused"]
    status(window, STOPPED, 115.0)
    for dt in (1, 60, 120):
        tab.tick(T0 + H + dt)
    assert tab.alarm_text == "" and tab.sounds == []
    assert "Pump paused" in tab.bar.label.text() and tab.bar.done_btn.text() == "Resume"
    assert not tab.hold_btn.isEnabled()
    tab.clock.t = T0 + H + 5 * 60
    tab.tick(tab.clock.t)  # 5 min: it resumes by itself
    assert run_bit(window) and tab.run.hold is None and tab.sounds == ["alarm"]
    assert tab.run.pauses[-1]["reason"] == "hold"


def test_resume_ends_a_pause(sched):
    window, _, tab = sched
    start(tab)
    tab.clock.t = T0 + H
    tab.start_hold("Tighten a fitting")
    tab.clock.t += 90
    tab._bar_done()
    assert run_bit(window) and tab.run.hold is None
    assert any("over after 1 min" in e for _, e in tab.run.events)


class Discord:
    """Catches what would go to Discord."""

    def __init__(self):
        self.sent = []

    def __call__(self, url, json=None, timeout=None):  # noqa: A002
        self.sent.append(json)

        class Ok:
            status_code = 204

        return Ok()

    def titles(self):
        return [p["content"] for p in self.sent]


WEBHOOK = "https://discord.com/api/webhooks/123456789012345678/" + "a" * 68


@pytest.fixture
def discord(sched):
    window, _, tab = sched
    fake = Discord()
    tab.notifier = scheduler_tab.discord_notify.Notifier(post=fake, sleep=lambda s: None)
    window.secrets_data["discord_webhook"] = WEBHOOK
    window.config_data["column_run_discord"] = {"enabled": True, "mention_id": "123456789012345678"}
    tab._fill_discord()
    return fake


def test_alerts_go_to_discord(sched, discord):
    window, _, tab = sched
    start(tab)
    window.output_data[0] = 1
    tab.tick(T0 + 3 * H - 14 * 60)  # soon
    tab.clock.t = T0 + 3 * H + 1
    tab.tick(tab.clock.t)  # due
    tab.notifier.wait_idle(5)
    titles = discord.titles()
    assert any("Column run started" in t for t in titles)
    assert any("Swap due at" in t for t in titles) and any("Swap due now" in t for t in titles)
    due = next(p for p in discord.sent if "Swap due now" in p["content"])
    assert due["content"].startswith("<@123456789012345678>")  # due pings
    assert any(f["name"] == "Put on" for f in due["embeds"][0]["fields"])
    # A stop that isn't a swap: one alert, and one when it clears.
    tab.clock.t = T0 + 3 * H + 120
    tab.start_swap()
    status(window, STOPPED, 145.0)
    tab.done_swap()
    status(window, STOPPED, 145.0)
    for dt in (1, 80, 200):
        tab.tick(tab.clock.t + dt)
    status(window, RUNNING, 145.0)
    tab.tick(tab.clock.t + 300)
    tab.notifier.wait_idle(5)
    titles = discord.titles()
    assert sum("Column run alarm" in t for t in titles) == 1
    assert any("The alarm cleared" in t for t in titles)
    secret = WEBHOOK.rsplit("/", 1)[1]
    assert all(secret not in str(p) for p in discord.sent)


def test_no_alerts_when_switched_off(sched, discord):
    window, _, tab = sched
    window.config_data["column_run_discord"]["enabled"] = False
    start(tab)
    tab.tick(T0 + 3 * H + 1)
    tab.notifier.wait_idle(5)
    assert discord.sent == []


def test_the_test_alert(sched, discord):
    _, _, tab = sched
    assert tab.send_test_alert()
    tab.notifier.wait_idle(5)
    from PyQt6.QtWidgets import QApplication

    QApplication.processEvents()
    assert "Test alert" in discord.sent[-1]["content"]
    assert "Discord: sent" in tab.alert_status.text()
    tab.webhook_edit.setText("https://example.com/hook")
    tab._discord_changed()
    assert "a Discord webhook URL" in tab.alert_status.text()


def test_time_zero_a_little_ahead(sched):
    _, _, tab = sched
    tab.clock.t = T0 - 600
    assert tab.begin_run(t0=T0) == ""
    tab.refresh(T0 - 600)
    assert "time zero in 10 min" in tab.status_label.text()
    dialog = scheduler_tab.StartRunDialog(tab, T0, "", [], tab.run.columns, 0.25)
    dialog.inlet.setValue(2.5)  # 2.5 mL at 0.25 mL/min: 10 min
    assert dialog.when.dateTime().toSecsSinceEpoch() == int(T0 + 600)
    dialog.bottle_boxes["1"].setText("150.5")
    assert dialog.bottles()["1"] == 150.5 and dialog.bottles()["2"] is None


# --- The one-hour dry run in examples/dry-run-1h, done the way its checklist says ------------

DRY_RUN = os.path.join(os.path.dirname(__file__), "..", "examples", "dry-run-1h")
OK_REMOTE, MOVING, HEAD = 0b10000001, 0b10, 0b10000


class Bench:
    """A pump on the bench in remote mode: it runs when the app sets the run bit, stops when the
    head is open or the link drops (and stays stopped until the app runs it again), and counts
    1.6 mL a minute for four channels at 0.40 mL/min (the dry run's flow)."""

    def __init__(self, window, tab):
        self.window, self.tab = window, tab
        self.vol, self.head_open, self.link = 100.0, False, True
        self.t = tab.clock.t
        self.bottles = dict.fromkeys("1234", 50.0)  # g; each outlet drips into its bottle
        self.flowing = set("1234")  # a finished column's line is clamped

    def running(self):
        return self.link and not self.head_open and run_bit(self.window)

    def until(self, minute, t0, step=5):
        end = t0 + minute * 60
        while self.t < end:
            dt = min(step, end - self.t)
            if self.running() and self.t >= self.tab.run.start:
                self.vol += dt / 60.0 * 1.6
                for c in self.flowing:
                    self.bottles[c] += dt / 60.0 * 0.40 * colrun.WATER_G_ML
            self.t += dt
            self.tab.clock.t = self.t
            self.window.link_ok = self.link
            bits = OK_REMOTE | (MOVING if self.running() else 0) | (HEAD if self.head_open else 0)
            self.window.input_data = fake_input(
                status=bits, cum_vol=self.vol, flow=0.40 if self.running() else 0
            )
            self.tab.tick(self.t)

    def drop_link(self):
        self.link = False
        proto.set_bit(self.window.output_data, proto.RUN, False)  # the pump's watchdog stopped it


def bottles(tab, bench, emptied=None):
    emptied = emptied or {}
    for cid, (mass, empty) in tab.bar.bottle_edits.items():
        mass.setText(f"{bench.bottles[cid]:.3f}")
        if cid in emptied:
            bench.bottles[cid] = emptied[cid]
            empty.setText(f"{emptied[cid]:.3f}")
    assert tab.save_bottles()


def test_the_one_hour_dry_run(sched, discord):
    window, _, tab = sched
    files = [os.path.join(DRY_RUN, f) for f in sorted(os.listdir(DRY_RUN)) if f.endswith(".csv")]
    loaded, problems = tab.load_plan_files(files)
    assert problems == [] and len(loaded) == 4
    # Set-up, as the checklist says.
    tab.name_edit.setText("Dry run")
    tab.run_id_edit.setText("DRY1")
    tab.warn_spin.setValue(2)
    tab.resume_spin.setValue(2)
    tab.staffed_from.setValue(0)
    tab.staffed_to.setValue(24)
    tab._setup_changed()
    for row, (name, material) in enumerate(
        [("dry_run_carbons", "CCF400"), ("dry_run_carbons", "coated CCF400"), ("dry_run_iPP_gel", "iPP gel"),
         ("dry_run_sPS_gel", "sPS gel")]
    ):  # fmt: skip
        tab.columns_table.item(row, 1).setText(material)
        combo = tab.columns_table.cellWidget(row, 5)
        combo.setCurrentIndex(combo.findData(name))
    run = tab.run
    assert [round(v.time_h * 60) for v in run.visits()] == [5, 10, 15, 20, 30, 45, 60]
    # Start: time zero 2 min ahead (0.8 mL of inlet line at 0.40 mL/min), bottles weighed empty.
    now = tab.clock.t
    t0 = now + 120
    assert tab.begin_run(t0=t0, who="BM", bottles={c: 50.0 for c in "1234"}) == ""
    window.output_data[0] = 1  # the pump runs on the app's command
    bench = Bench(window, tab)

    def visit(at, wait_done=1.0, emptied=None, ending=()):
        bench.until(at, t0)
        assert "Swap due now" in tab.bar.label.text()
        tab.start_swap(who="BM")
        bench.until(at + wait_done, t0)
        bench.flowing -= set(ending)  # the finished columns' lines are clamped during the swap
        if wait_done < 2:
            tab.done_swap()
        bench.until(at + 2.5, t0)
        bottles(tab, bench, emptied)

    # 0 to 5 min: the first fraction on every column.
    bench.until(3.5, t0)
    assert "Swap due at" in tab.bar.label.text() and "Put on: DRY1-1-C02A" in tab.bar.label.text()
    visit(5)
    visit(10, emptied={"3": 40.0})  # column 3's bottle emptied to 40 g after weighing
    visit(15, wait_done=3)  # nobody presses Done: it resumes by itself at 17 min
    assert any("resumed by itself" in e for _, e in run.events)
    visit(20)
    # 23 min: the head is opened (a stop that isn't a swap), closed, and the pump resumed.
    bench.until(23, t0)
    bench.head_open = True
    bench.until(23.5, t0)
    assert "head is open" in tab.alarm_text
    bench.head_open = False
    bench.until(24, t0)
    tab.cmd_resume_pump()
    bench.until(24.5, t0)
    assert tab.alarm_text == ""
    # 26 min: a fitting is tightened (a pause for something else).
    bench.until(26, t0)
    tab.start_hold("Tighten a fitting", "BM")
    bench.until(27, t0)
    assert tab.alarm_text == ""
    tab.end_hold()
    visit(30, ending="34")  # the gels end
    assert set(run.finished) == {"3", "4"}
    # 40 min: the network cable is pulled for 40 s, then plugged back in.
    bench.until(40, t0)
    bench.drop_link()
    bench.until(40 + 40 / 60, t0)
    assert "No answer" in tab.alarm_text
    bench.link = True
    bench.until(41.5, t0)
    assert tab.alarm_text == "" and bench.running()
    assert any("link to the pump came back" in e for _, e in run.events)
    visit(45)
    # 50 min: a swap added on the Calendar for the carbons at 55 min.
    bench.until(50, t0)
    tab.add_swap(t0 + 55 * 60, ["1", "2"])
    assert [round(v.time_h * 60) for v in run.visits()] == [55, 60]
    visit(55)
    visit(60, ending="12")  # the last cartridges off: the run ends; the last bottles are still asked for
    assert run.status == "ended" and run.weigh is None
    rows = run.log_rows()
    assert len(rows) == 6 + 6 + 5 + 5 + 2  # + C04b on the two carbons
    ids = [r["Cartridge ID"] for r in rows if r["Column"] == "1"]
    # The IDs are the labels': C04B went on at 45 min, before C04 was split into C04a and C04b.
    # A fraction with one cartridge has no letter.
    assert ids == ["DRY1-1-C01", "DRY1-1-C02A", "DRY1-1-C02B", "DRY1-1-C03", "DRY1-1-C04A", "DRY1-1-C04B",
                   "DRY1-1-C04b"]  # fmt: skip
    # Every cartridge's volume from its bottle is close to what the pump moved through it.
    for r in rows:
        assert r["Bottle volume (mL)"], r
        assert abs(float(r["Bottle volume (mL)"]) - float(r["Est. volume (mL)"])) < 0.06, r
    tab.notifier.wait_idle(5)
    titles = " | ".join(discord.titles())
    expected = (
        "Column run started", "Swap due at", "Swap due now", "Done wasn't pressed", "Column run alarm",
        "The alarm cleared", "finished", "Column run ended",
    )  # fmt: skip
    for words in expected:
        assert words in titles, words
    with open(os.path.join(run.folder, "fraction_log.csv"), encoding="utf-8") as f:
        assert f.read().count("DRY1-") == len(rows)


def test_not_connected_is_an_alarm_only_after_a_moment(sched):
    window, _, tab = sched
    start(tab)
    window.connected = False
    tab.tick(T0 + 60)
    assert tab.alarm_text == ""  # it reconnects by itself a moment after it opens
    tab.tick(T0 + 60 + colrun.STOP_ALARM_S)
    assert "isn't connected" in tab.alarm_text
    window.connected = True


def test_loading_a_plan_with_one_row_per_cartridge(sched, tmp_path):
    from test_colrun import V15_CARTRIDGES

    window, _, tab = sched
    path = tmp_path / "v15_cartridges.csv"
    path.write_text(V15_CARTRIDGES, encoding="utf-8")
    tab.run.limit_ml = 250.0  # below the plan's 576 mL cartridges: said, not silently re-split
    warned = []
    tab._warn = lambda title, text: warned.append(text)
    loaded, problems = tab.load_plan_files([str(path)])
    assert loaded == ["v15_cartridges (2 columns, 1 back-ups, picked for columns 1, 4)"]
    by_id = tab.run.by_id()
    assert by_id["1"].schedule == "v15_cartridges col 1" and by_id["4"].schedule == "v15_cartridges col 4"
    assert [f.name for f in by_id["4"].fractions] == ["E01", "E02", "E03"]
    assert any("576 mL" in p and "above the limit (250 mL)" in p for p in problems) and warned
    # Columns named otherwise (CR1...) are matched by their pump channel.
    for col in tab.run.columns:
        col.id, col.schedule = "CR" + str(col.channel), ""
    loaded, _ = tab.load_plan_files([str(path)])
    assert loaded == ["v15_cartridges (2 columns, 1 back-ups, picked for columns CR1, CR4)"]
    assert tab.run.by_id()["CR4"].schedule == "v15_cartridges col 4"


NTFY_TOPIC = "masterflex-testtopic1234567890"


@pytest.fixture
def ntfy(sched):
    """Catches what would go to ntfy."""
    window, _, tab = sched
    sent = []

    def post(url, data):
        sent.append(data)
        return 200

    tab.ntfy = scheduler_tab.ntfy_notify.Notifier(post=post)
    window.secrets_data["ntfy_topic"] = NTFY_TOPIC
    window.config_data["column_run_ntfy"] = {"enabled": True, "click": "https://www.notion.so/run-sheet"}
    tab._fill_discord()
    return sent


def test_alerts_go_to_ntfy_with_their_priorities(sched, ntfy):
    window, _, tab = sched
    start(tab)
    window.output_data[0] = 1
    tab.tick(T0 + 3 * H - 14 * 60)  # soon
    tab.clock.t = T0 + 3 * H + 1
    tab.tick(tab.clock.t)  # due
    tab.clock.t += scheduler_tab.DUE_REMIND_S + 1
    tab.tick(tab.clock.t)  # still not done
    tab.ntfy.wait_idle(5)
    by_title = {d["title"]: d for d in ntfy}
    soon = next(d for t, d in by_title.items() if t.startswith("Swap due at"))
    due = next(d for t, d in by_title.items() if t.startswith("Swap due now"))
    late = next(d for t, d in by_title.items() if t.startswith("Swap still not done"))
    assert (soon["priority"], due["priority"], late["priority"]) == (3, 4, 5)
    assert "Put on: " in due["message"] and due["click"] == "https://www.notion.so/run-sheet"
    assert all(d["topic"] == NTFY_TOPIC for d in ntfy)
    assert any(t.startswith("Column run started") for t in by_title)


def test_the_test_alert_goes_to_both(sched, discord, ntfy, qapp):
    _, _, tab = sched
    assert tab.send_test_alert()
    tab.notifier.wait_idle(5)
    tab.ntfy.wait_idle(5)
    qapp.processEvents()
    assert ntfy[-1]["title"] == "Test alert from the Masterflex pump app" and ntfy[-1]["priority"] == 3
    assert "Discord: sent" in tab.alert_status.text() and "ntfy: sent" in tab.alert_status.text()


def test_a_short_topic_is_refused(sched, ntfy, monkeypatch):
    window, _, tab = sched
    tab.topic_edit.setText("easy-to-guess")
    tab._discord_changed()
    assert "20 to 64" in tab.alert_status.text()
    asked = []
    monkeypatch.setattr(window, "_confirm", lambda title, text: asked.append(title) or True)
    tab.make_topic_btn.click()  # asks first, since phones are subscribed to the old one
    assert asked == ["Make a new topic?"]
    assert len(tab.topic_edit.text()) >= 30 and window.secrets_data["ntfy_topic"] == tab.topic_edit.text()
    assert tab.alert_status.text() == ""


def test_the_morning_summary_once_a_day(sched, ntfy):
    window, _, tab = sched
    start(tab)  # Monday 08:00: the summary goes out at once (07:00 to 10:00), for today
    window.output_data[0] = 1
    tab.tick(T0 + 60)
    tab.tick(T0 + 120)
    tab.ntfy.wait_idle(5)
    summaries = [d for d in ntfy if d["priority"] == 2]
    assert len(summaries) == 1
    assert summaries[0]["title"].startswith("Mon 14 Dec: ") and "visits" in summaries[0]["title"]
    assert "11:00 swap: " in summaries[0]["message"] and "No summary by 07:15" in summaries[0]["message"]
    tab.tick(T0 + 4 * H)  # noon: not again
    next_day = T0 + 23 * H  # Tuesday 07:00
    tab.clock.t = next_day
    tab.tick(next_day)
    tab.ntfy.wait_idle(5)
    summaries = [d for d in ntfy if d["priority"] == 2]
    assert len(summaries) == 2 and summaries[1]["title"].startswith("Tue 15 Dec")


def test_alerts_start_with_who_is_on_duty(sched, ntfy, tmp_path):
    window, _, tab = sched
    rota = tmp_path / "duty_rota.csv"
    rota.write_text("start,end,name\n2026-12-14 00:00,2026-12-15 00:00,Sam\n", encoding="utf-8")
    tab.rota = scheduler_tab.ntfy_notify.Rota(str(rota))
    start(tab)
    tab.clock.t = T0 + 3 * H + 1
    tab.tick(tab.clock.t)
    tab.ntfy.wait_idle(5)
    assert any(d["title"].startswith("Sam: Swap due now") for d in ntfy)
