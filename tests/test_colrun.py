"""The column-run engine: schedules, cartridge changes, visits, swaps, stops and the record."""

import json
import math
import os
import time

import pytest

import colrun

GELS = [
    ("G01", 0, 3), ("G02", 3, 6), ("G03", 6, 9), ("G04", 9, 12), ("G05", 12, 24), ("G06", 24, 30),
    ("G07", 30, 36), ("G08", 36, 48), ("G09", 48, 60), ("G10", 60, 72), ("G11", 72, 96),
    ("G12", 96, 120), ("G13", 120, 168), ("G14", 168, 216), ("G15", 216, 264), ("G16", 264, 336),
]  # fmt: skip
CARBONS = [
    ("C01", 0, 6), ("C02", 6, 24), ("C03", 24, 48), ("C04", 48, 72), ("C05", 72, 120),
    ("C06", 120, 168), ("C07", 168, 264), ("C08", 264, 336), ("C09", 336, 504), ("C10", 504, 672),
]  # fmt: skip
# A Monday 08:00 start, like the plan's run sheet.
MONDAY = time.mktime((2026, 12, 14, 8, 0, 0, 0, 0, -1))
H = 3600.0


def fractions(table):
    return [colrun.Fraction(n, float(s), float(e)) for n, s, e in table]


def columns():
    return [
        colrun.Column("CR1", "CCF400", 1, schedule="carbons", fractions=fractions(CARBONS)),
        colrun.Column("CR2", "coated CCF400", 2, schedule="carbons", fractions=fractions(CARBONS)),
        colrun.Column("CR3", "iPP", 3, schedule="gels", fractions=fractions(GELS)),
        colrun.Column("CR4", "sPS", 4, schedule="gels", fractions=fractions(GELS)),
    ]


def new_run(**kw):
    return colrun.Run("First PFAS column run", columns(), computer="LAB", **kw)


def started(counter=0.0, **kw):
    run = new_run(**kw)
    run.begin(MONDAY, counter, who="BM")
    return run


def pump(run, t, counter=None, **kw):
    """Feed a status reading: running, OK, head closed, remote mode unless told otherwise."""
    status = dict(link_ok=True, running=True, ok=True, head_open=False, remote=True, counter=counter)
    status.update(kw)
    run.observe(t, **status)


# --- Schedules ---------------------------------------------------------------------------------


def test_reads_the_plan_table_format():
    text = (
        "Fraction,Elapsed (h),Clock,Volume (mL),Analyze (mL)\n"
        "G01,0–3,Mon 08:00–11:00,45,45\n"
        "G02,3–6,Mon 11:00–14:00,45,45\n"
        'G03,6–270,x,"3,960",250\n'
    )
    got = colrun.parse_schedule(text, "gels")
    assert [(f.name, f.start_h, f.end_h, f.csv_ml) for f in got] == [
        ("G01", 0, 3, 45), ("G02", 3, 6, 45), ("G03", 6, 270, 3960),
    ]  # fmt: skip


def test_reads_start_and_end_columns_with_a_bom_and_semicolons():
    text = "﻿fraction;start_h;end_h;volume_ml\nC01;0;6;90\nC02;6;24;270\n"
    got = colrun.parse_schedule(text)
    assert [(f.name, f.start_h, f.end_h) for f in got] == [("C01", 0, 6), ("C02", 6, 24)]


@pytest.mark.parametrize(
    "text, words",
    [
        ("fraction,start_h,end_h\nG01,0,3\nG02,4,6\n", "starts at 4 h but G01 ends at 3 h"),
        ("fraction,start_h,end_h\nG01,1,3\n", "must start at 0 h"),
        ("fraction,start_h,end_h\nG01,0,3\nG01,3,6\n", "used twice"),
        ("fraction,start_h,end_h\nG01,0,0\n", "ends"),
        ("name,clock\nG01,Mon\n", "no times"),
        ("start_h,end_h\n0,3\n", "no fraction column"),
        ("fraction,start_h,end_h\nG01,zero,3\n", "can't read the times"),
        ("", "empty"),
    ],
)
def test_bad_schedules_say_why(text, words):
    with pytest.raises(colrun.ScheduleError, match=words):
        colrun.parse_schedule(text)


# --- The plan ----------------------------------------------------------------------------------


def test_no_cartridge_ever_takes_more_than_the_limit():
    run = new_run()
    changes = colrun.plan_changes(run.columns, run.limit_ml)
    cap = 250 / 15  # hours a cartridge lasts at 0.25 mL/min
    for col in run.columns:
        times = sorted({0.0, *(c.time_h for c in changes if c.column == col.id)})
        gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
        assert max(gaps) <= cap + 1e-6, col.id
        assert times[-1] == col.end_h


def test_long_fractions_get_cartridge_changes():
    changes = colrun.plan_changes(new_run().columns, 250)

    def count(col, name):
        frac = [n for n, _, _ in (CARBONS if col in ("CR1", "CR2") else GELS)].index(name)
        return sum(1 for c in changes if c.column == col and c.fraction == frac)

    assert count("CR3", "G05") == 1  # 180 mL: one cartridge
    assert count("CR3", "G11") == 2  # 360 mL: two
    assert count("CR1", "C09") == 11  # 2,520 mL: eleven
    assert count("CR1", "C07") == 6  # 1,440 mL


def test_cartridge_changes_share_visits():
    visits = colrun.plan_visits(new_run().columns, 250)
    at = {round(v.time_h, 4): v for v in visits}
    # G11 (gels) and C05 (carbons) both start at 72 h; the first cartridge change in each falls
    # due at 88 h 40 min, and all four columns change in the same visit.
    v = at[round(72 + 250 / 15, 4)]
    assert v.columns() == ["CR1", "CR2", "CR3", "CR4"]
    assert {c.kind for c in v.changes} == {"cartridge"}
    # Swaps at the same time are one visit.
    assert at[72.0].columns() == ["CR1", "CR2", "CR3", "CR4"]
    assert len(at[3.0].changes) == 2  # only the gels change at 3 h


def test_visit_text_and_flags():
    run = new_run(staffed=None)
    visits = run.visits()
    cols = run.by_id()
    assert colrun.visit_text(visits[0], cols) == "CR3 (iPP): G01 \u2192 G02; CR4 (sPS): G01 \u2192 G02"
    cal = run.calendar_rows(planned_start=MONDAY)
    first_night = next(r for r in cal if "night" in r["Flags"])
    assert first_night["When"] == "2026-12-18 00:40:00"  # 88 h 40 min: a cartridge is full
    assert any("weekend" in r["Flags"] for r in cal)
    last = cal[-1]
    assert last["Kind"] == "End" and last["Hours"] == "672"


def test_cartridge_changes_move_into_staffed_hours():
    run = new_run()  # staffed 08:00 to 20:00 by default
    cal = run.calendar_rows(planned_start=MONDAY)
    assert not any("night" in r["Flags"] for r in cal)
    # G11 would fill its first cartridge at Fri 00:40: the change moves to Thu 20:00 instead.
    assert any(r["When"] == "2026-12-17 20:00:00" and r["Kind"] == "Cartridges" for r in cal)
    changes = colrun.plan_changes(run.columns, 250, start=MONDAY, staffed=(8, 20))
    for col in run.columns:
        times = sorted({0.0, *(c.time_h for c in changes if c.column == col.id)})
        assert max(b - a for a, b in zip(times, times[1:], strict=False)) <= 250 / 15 + 1e-6


def test_staffed_minute():
    # Deadline Fri 00:40 with staffed hours 08-20: Thu 20:00. A deadline in the day stays.
    fri_0040 = 88 * 60 + 40
    assert colrun._staffed_minute(fri_0040, 0, MONDAY, (8, 20)) == 84 * 60
    assert colrun._staffed_minute(75 * 60, 0, MONDAY, (8, 20)) == 75 * 60
    assert colrun._staffed_minute(fri_0040, 84 * 60, MONDAY, (8, 20)) is None  # too short a cartridge
    assert colrun._staffed_minute(fri_0040, 0, MONDAY, (0, 24)) is None


# --- Running -----------------------------------------------------------------------------------


def test_begin_opens_one_cartridge_per_column():
    run = started(counter=10.0)
    assert [r["fraction"] for r in run.rows] == ["C01", "C01", "G01", "G01"]
    assert all(r["counter_start"] == 10.0 and r["placed_by"] == "BM" for r in run.rows)
    assert run.status == "running"


def test_begin_refuses_a_column_without_a_schedule():
    run = new_run()
    run.columns[0].fractions = []
    with pytest.raises(ValueError, match="no schedule"):
        run.begin(MONDAY, 0)


def test_the_next_visit_warns_then_falls_due():
    run = started()
    t = MONDAY + 3 * H
    assert run.visit_due(t - 20 * 60)[2] == "upcoming"
    assert run.visit_due(t - 15 * 60)[2] == "soon"
    visit, due, state = run.visit_due(t + 1)
    assert state == "due" and due == t and visit.columns() == ["CR3", "CR4"]


def test_a_swap_in_remote_mode_closes_and_opens_cartridges():
    run = started(counter=0.0)
    t = MONDAY + 3 * H
    pump(run, t - 1, counter=45.0)
    run.begin_swap(t, counter=45.0, who="BM")
    pump(run, t + 2, counter=45.0, running=False)  # the app paused the pump
    pump(run, t + 120, counter=45.0, running=False)
    run.finish_swap(t + 130, counter=45.0)
    pump(run, t + 131, counter=45.0)
    g01 = [r for r in run.rows if r["fraction"] == "G01"]
    assert all(r["end_t"] == t + 2 and r["counter_end"] == 45.0 and r["removed_by"] == "BM" for r in g01)
    g02 = [r for r in run.rows if r["fraction"] == "G02"]
    assert len(g02) == 2 and all(r["start_t"] == t + 130 and r["end_t"] is None for r in g02)
    assert run.pauses == [{"start": t + 2, "end": t + 131, "reason": "swap", "detail": "it stopped running"}]
    assert run.alarm(t + 131) == ""
    # The carbons weren't touched.
    assert run.open_row("CR1")["fraction"] == "C01"
    # The swap's pause counts against the carbons' cartridges, not against the gels' new ones.
    rows = {(r["Column"], r["Fraction"]): r for r in run.log_rows(now=t + 131)}
    assert rows[("CR1", "C01")]["Paused (min)"] == "2.1"
    assert rows[("CR3", "G01")]["Paused (min)"] == "0.0"
    assert rows[("CR3", "G01")]["Pump counter change"] == "45.000"


def test_a_swap_early_does_the_next_visit():
    run = started()
    run.begin_swap(MONDAY + 2.9 * H, 0)
    run.finish_swap(MONDAY + 2.95 * H, 0)
    assert run.open_row("CR3")["fraction"] == "G02"
    assert run.next_visit().time_h == 6


def test_a_missed_swap_collects_two_fractions_together():
    run = started()
    run.begin_swap(MONDAY + 6.2 * H, 0)  # nobody came at 3 h
    run.finish_swap(MONDAY + 6.25 * H, 0)
    closed = [r for r in run.rows if r["column"] == "CR3" and r["end_t"]]
    assert closed[0]["fraction"] == "G01+G02" and "missed" in closed[0]["notes"]
    assert run.open_row("CR3")["fraction"] == "G03"
    # The carbons' C01 ended at 6 h too: closed normally.
    assert [r["fraction"] for r in run.rows if r["column"] == "CR1"] == ["C01", "C02"]


def test_done_not_pressed_is_noted():
    run = started()
    run.begin_swap(MONDAY + 3 * H, 0)
    assert not run.swap_overrun(MONDAY + 3 * H + 299)
    assert run.swap_overrun(MONDAY + 3 * H + 300)
    run.finish_swap(MONDAY + 3 * H + 300, 0, auto=True)
    row = next(r for r in run.rows if r["fraction"] == "G01")
    assert "Done wasn't pressed" in row["notes"]


def test_cancel_changes_nothing():
    run = started()
    run.begin_swap(MONDAY + 3 * H, 0)
    run.cancel_swap(MONDAY + 3 * H + 30)
    assert run.swap is None and run.open_row("CR3")["fraction"] == "G01"


# --- Stops that aren't swaps -------------------------------------------------------------------


def test_an_unplanned_stop_raises_the_alarm_after_a_moment():
    run = started()
    t = MONDAY + H
    pump(run, t, counter=15.0, running=False)
    assert run.alarm(t + 5) == ""
    text = run.alarm(t + colrun.STOP_ALARM_S)
    assert "stopped" in text and "isn't a swap" in text and "15.00" in text
    assert run.pauses[-1]["reason"] == "stop"
    pump(run, t + 600, counter=15.0)
    assert run.alarm(t + 601) == "" and run.pauses[-1]["end"] == t + 600
    assert any("running again after 10 min" in e for _, e in run.events)


def test_an_open_head_is_an_alarm_at_once_even_in_a_swap():
    run = started()
    t = MONDAY + 3 * H
    run.begin_swap(t, 0)
    pump(run, t + 1, running=False, head_open=True)
    assert "head is open" in run.alarm(t + 1)


def test_a_stop_during_a_swap_is_not_an_alarm():
    run = started()
    t = MONDAY + 3 * H
    run.begin_swap(t, 0)
    pump(run, t + 1, running=False)
    assert run.alarm(t + 120) == ""


def test_a_swap_that_runs_long_in_local_mode_is_an_alarm():
    run = started()
    t = MONDAY + 3 * H
    run.begin_swap(t, 0)
    pump(run, t + 1, running=False, remote=False)
    assert "still paused" in run.alarm(t + 5 * 60)


def test_no_answer_in_remote_mode_counts_as_a_stop():
    run = started()
    t = MONDAY + H
    pump(run, t, link_ok=False, remote=True)
    assert run.pauses[-1]["detail"].startswith("no answer")
    assert "No answer" in run.alarm(t + 30)


def test_no_answer_in_local_mode_is_an_alarm_but_not_a_pause():
    run = started()
    t = MONDAY + H
    pump(run, t, link_ok=False, remote=False)
    assert run.pauses == []
    assert "No answer" in run.alarm(t + 30)


# --- The end -----------------------------------------------------------------------------------


def swap_through(run, until_h, step_counter=0.0):
    """Do every visit up to ``until_h`` on time, a minute each."""
    while True:
        v = run.next_visit()
        if v is None or v.time_h > until_h:
            return
        t = run.at(v.time_h)
        run.begin_swap(t, step_counter)
        run.finish_swap(t + 60, step_counter)


def test_gel_columns_finish_and_then_the_run_ends():
    run = started(staffed=None)
    swap_through(run, 336)
    assert set(run.finished) == {"CR3", "CR4"} and run.status == "running"
    assert run.open_row("CR3") is None and run.open_row("CR1")["fraction"] == "C09"
    swap_through(run, 672)
    assert run.status == "ended"
    rows = run.log_rows()
    assert [r["Fraction"] for r in rows if r["Column"] == "CR3"][-1] == "G16"
    assert sum(1 for r in rows if r["Column"] == "CR1" and r["Fraction"] == "C09") == 11
    # Bed volumes: 28 days at 0.25 mL/min through 3.93 mL, minus the minutes spent swapping.
    last = [r for r in rows if r["Column"] == "CR1"][-1]
    assert 2550 < float(last["Bed volumes at end"]) < 2566


# --- Editing the schedule ----------------------------------------------------------------------


def test_move_a_swap_to_staffed_hours():
    run = started()
    swap_through(run, 9)
    now = MONDAY + 10 * H
    run.move_boundary(now, ["CR3", "CR4"], 12, 11)  # 20:00 -> 19:00
    assert run.next_visit().time_h == 11
    g05 = run.by_id()["CR3"].fractions[4]
    assert (g05.start_h, g05.end_h) == (11, 24)
    with pytest.raises(colrun.EditError, match="between"):
        run.move_boundary(now, ["CR3"], 24, 31)  # past the end of the next fraction
    with pytest.raises(colrun.EditError, match="passed"):
        run.move_boundary(now, ["CR3"], 9, 9.5)


def test_drop_and_add_swaps():
    run = started()
    now = MONDAY + 1 * H
    run.merge(now, "CR3", 2)  # G03 + G04
    assert [f.name for f in run.by_id()["CR3"].fractions[1:4]] == ["G02", "G03+G04", "G05"]
    run.split(now, "CR1", 3)  # C01 into C01a and C01b
    assert [f.name for f in run.by_id()["CR1"].fractions[:2]] == ["C01a", "C01b"]
    # The open cartridge takes the new name when it comes off.
    run.begin_swap(MONDAY + 3 * H, 0)
    run.finish_swap(MONDAY + 3 * H + 60, 0)
    assert next(r for r in run.rows if r["column"] == "CR1")["fraction"] == "C01a"
    assert any("Schedule edited" in e for _, e in run.events)


def test_edits_before_the_start_need_no_clock():
    run = new_run()
    run.move_boundary(0, ["CR3", "CR4"], 12, 13)
    assert run.visits()[3].time_h == 13


# --- Saving and coming back ---------------------------------------------------------------------


def test_save_and_load_round_trip(tmp_path):
    run = started(counter=5.0)
    run.begin_swap(MONDAY + 3 * H, 50.0, who="AB")
    run.folder = str(tmp_path)
    run.save()
    back = colrun.Run.load(str(tmp_path))
    assert back.to_dict() == run.to_dict()
    assert back.swap["who"] == "AB"
    assert [t for t, _ in back.events] == [t for t, _ in run.events]
    with open(tmp_path / "fraction_log.csv", encoding="utf-8") as f:
        header = f.readline().strip().split(",")
    assert header == colrun.LOG_COLUMNS
    assert os.path.exists(tmp_path / "calendar.csv")
    lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["text"].startswith("Swap started by AB")
    run.save()  # events are appended once
    assert len((tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()) == len(lines)


def test_reopening_after_a_gap_checks_the_counter():
    run = started(counter=0.0)
    run.touch(MONDAY + H, 15.0)
    gap = run.reopened(MONDAY + 3 * H)
    assert gap == 2 * H
    pump(run, MONDAY + 3 * H + 1, counter=45.0)  # 30 mL in 2 h at 0.25 mL/min: it ran
    assert "kept running" in run.events[-1][1]
    assert run.pauses == []

    run = started(counter=0.0)
    run.touch(MONDAY + H, 15.0)
    run.reopened(MONDAY + 3 * H)
    pump(run, MONDAY + 3 * H + 1, counter=15.5)
    assert "stopped" in run.events[-1][1]
    assert run.pauses[-1]["start"] == MONDAY + H and run.pauses[-1]["end"] == MONDAY + 3 * H


def test_a_short_gap_is_not_reported():
    run = started()
    run.touch(MONDAY + H)
    assert run.reopened(MONDAY + H + 30) == 0


def test_formats():
    assert colrun.fmt_duration(3 * 86400 + 2 * 3600) == "3 d 2 h"
    assert colrun.fmt_duration(3720) == "1 h 2 min"
    assert colrun.safe_name('a/b:c*"d') == "a b c d"
    assert math.isclose(colrun.Column("x").cartridge_hours(250), 250 / 15)
