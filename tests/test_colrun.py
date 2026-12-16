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
        colrun.Column("CR1", "CCF400", 1, 0.25, schedule="carbons", fractions=fractions(CARBONS)),
        colrun.Column("CR2", "coated CCF400", 2, 0.25, schedule="carbons", fractions=fractions(CARBONS)),
        colrun.Column("CR3", "iPP", 3, 0.25, schedule="gels", fractions=fractions(GELS)),
        colrun.Column("CR4", "sPS", 4, 0.25, schedule="gels", fractions=fractions(GELS)),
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
    for limit, staffed in ((250, None), (250, (8, 20)), (500, (8, 20)), (1000, None)):
        changes = colrun.plan_changes(new_run().columns, limit, start=MONDAY, staffed=staffed)
        cap = limit / 15  # hours a cartridge lasts at 0.25 mL/min
        for col in new_run().columns:
            times = sorted({0.0, *(c.time_h for c in changes if c.column == col.id)})
            gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
            assert max(gaps) <= cap + 1e-6, (limit, staffed, col.id)
            assert times[-1] == col.end_h


def test_long_fractions_get_as_few_cartridges_as_the_limit_allows():
    changes = colrun.plan_changes(new_run().columns, 250)

    def count(col, name):
        frac = [n for n, _, _ in (CARBONS if col in ("CR1", "CR2") else GELS)].index(name)
        return sum(1 for c in changes if c.column == col and c.fraction == frac)

    assert count("CR3", "G05") == 1  # 180 mL: one cartridge
    assert count("CR3", "G11") == 2  # 360 mL: two
    assert count("CR1", "C09") == 11  # 2,520 mL: eleven
    assert count("CR1", "C07") == 6  # 1,440 mL


def plan_like():
    """Swaps at 08:00 and 20:00 (14:00 too on day 0), like the first run's plan, and the
    cartridges per fraction its CSV gives."""
    gel = [(0, 6), (6, 12), (12, 24), (24, 36), (36, 132), (132, 228), (228, 336)]
    carbon = [(0, 6), (6, 84), (84, 96), (96, 144), (144, 240), (240, 300)]
    carts = {"S05": 2, "S06": 2, "S07": 2, "C02": 2, "C05": 1, "C06": 2}

    def make(prefix, table):
        out = []
        for i, (a, b) in enumerate(table):
            name = f"{prefix}{i + 1:02d}"
            out.append(colrun.Fraction(name, float(a), float(b), None, carts.get(name, 1)))
        return out

    return [
        colrun.Column("1", "CCF400", 1, 0.25, schedule="carbons", fractions=make("C", carbon)),
        colrun.Column("4", "sPS gel", 4, 0.25, schedule="sPS", fractions=make("S", gel)),
    ]


def test_cartridge_changes_go_at_the_swap_time_nearest_an_even_split():
    cols = plan_like()
    changes = colrun.plan_changes(cols, 1000, start=MONDAY, staffed=(8, 20))
    got = {(c.column, cols[0 if c.column == "1" else 1].fractions[c.fraction].name): c.time_h
           for c in changes if c.kind == "cartridge"}  # fmt: skip
    # C02 (6-84 h): the split is 45 h; the nearest swap time is 48 h (08:00). S07 (228-336 h):
    # 282 h is as far from 276 h (20:00) as from 288 h (08:00): the earlier wins. S05 and S06:
    # 84 h and 180 h are swap times already. C05 (144-240 h, 1,440 mL) needs two cartridges
    # though its CSV says one: 192 h. C06 (240-300 h): 270 h is a swap time (14:00).
    assert got == {
        ("1", "C02"): 48, ("4", "S05"): 84, ("4", "S06"): 180, ("4", "S07"): 276,
        ("1", "C05"): 192, ("1", "C06"): 270,
    }  # fmt: skip
    flags = {tuple(colrun.when_flags(MONDAY + h * H)) for h in got.values()}
    assert not any("night" in f for f in flags)


def test_a_swap_list_pins_the_cartridge_changes():
    cols = plan_like()
    schedules = {"fraction_plan_carbons": cols[0].fractions, "fraction_plan_sPS_gel": cols[1].fractions}
    text = (
        "hour,day,clock,actions\n"
        "6.0,0.25,Mon 14:00,sPS S01->S02; both carbons C01->C02\n"
        "60.0,2.5,Wed 20:00,both carbons C02A->C02B (cartridge change)\n"
        "84.0,3.5,Thu 20:00,sPS S04A->S04B (cartridge change); both carbons C02->C03\n"
        "90.0,3.75,Fri 02:00,sPS S04->S05\n"
    )
    assert colrun.is_swap_list(text) and not colrun.is_swap_list("fraction,start_h,end_h\nS01,0,6\n")
    items = colrun.parse_swap_list(text, "fraction_plan_swaps")
    count, problems = colrun.apply_swap_list(items, schedules)
    assert count == 1  # C02A->C02B; S04 (24-36 h) has no 84 h in it
    assert cols[0].fractions[1].changes == [60.0]
    assert any("S04A" in p and "isn't inside" in p for p in problems)
    assert any("S04 → S05" in p and "ends S04 at 36 h" in p for p in problems)
    changes = colrun.plan_changes(cols, 1000, start=MONDAY, staffed=(8, 20))
    c02 = [c.time_h for c in changes if c.column == "1" and c.fraction == 1 and c.kind == "cartridge"]
    assert c02 == [60.0]  # the list's time, not the rule's 48 h
    # A new list replaces the old one's changes.
    colrun.apply_swap_list(colrun.parse_swap_list("hour,actions\n6,both carbons C01->C02\n"), schedules)
    assert cols[0].fractions[1].changes == []


def test_a_swap_list_in_minutes_and_bad_lines():
    items = colrun.parse_swap_list(
        "minute,actions\n5,iPP P01->P02; carbons C01->C02\n10,x C02A->C02B (cartridge change)\n"
    )
    assert [i.hours for i in items] == [5 / 60, 10 / 60]
    assert items[1].actions[0] == colrun.SwapAction("x", "C02A", "C02B", True)
    with pytest.raises(colrun.ScheduleError, match="line 2"):
        colrun.parse_swap_list("hour,actions\n6,just words\n")
    with pytest.raises(colrun.ScheduleError, match="hour"):
        colrun.parse_swap_list("when,actions\n6,a P01->P02\n")


def test_reads_cartridges_and_minutes():
    text = "fraction,start_min,end_min,vol_mL,cartridges\nP01,0,5,1.25,1\nP02,5,20,3.75,2\n"
    got = colrun.parse_schedule(text)
    assert [(f.name, round(f.start_h * 60), round(f.end_h * 60), f.cartridges) for f in got] == [
        ("P01", 0, 5, 1), ("P02", 5, 20, 2),
    ]  # fmt: skip


def test_visit_text_and_flags():
    run = new_run(staffed=None, limit_ml=250)
    visits = run.visits()
    cols = run.by_id()
    assert colrun.visit_text(visits[0], cols) == "CR3 (iPP): G01 \u2192 G02; CR4 (sPS): G01 \u2192 G02"
    cartridge = next(v for v in visits if colrun.visit_kind(v) == "Cartridges")
    assert "A \u2192 " in colrun.visit_text(cartridge, cols) and "(cartridge change)" in colrun.visit_text(
        cartridge, cols
    )
    cal = run.calendar_rows(planned_start=MONDAY)
    assert any("night" in r["Flags"] for r in cal)  # 250 mL can't keep every change in the day
    assert any("weekend" in r["Flags"] for r in cal)
    last = cal[-1]
    assert last["Kind"] == "End" and last["Hours"] == "672"
    end = run.by_id()["CR3"]
    assert "G16 ends: last cartridge off" in colrun.change_text(
        colrun.Change("CR3", "end", 336, 15, 1, 1), {"CR3": end}
    )


def test_staffed_hours_keep_cartridge_changes_off_the_night():
    run = new_run()  # 1,000 mL, staffed 08:00 to 20:00
    cal = run.calendar_rows(planned_start=MONDAY)
    assert not any("night" in r["Flags"] for r in cal)
    # At 500 mL some fractions take one more cartridge than the limit needs, to stay in the day.
    plain = colrun.plan_changes(run.columns, 500, start=MONDAY, staffed=None)
    staffed = colrun.plan_changes(run.columns, 500, start=MONDAY, staffed=(8, 20))
    assert not any("night" in colrun.when_flags(MONDAY + c.time_h * H) for c in staffed)
    assert len(staffed) >= len(plain)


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


def test_a_swap_pressed_late_gets_its_real_time():
    run = started()
    t = MONDAY + 3 * H
    run.begin_swap(t + H, 45.0, who="AB")  # the buttons were pressed an hour after the swap
    run.finish_swap(t + H + 20, 46.0)
    i = next(i for i, r in enumerate(run.rows) if r["column"] == "CR3" and r["fraction"] == "G02")
    assert sorted(run.rows[k]["column"] for k, _ in run.swap_group(i)) == ["CR3", "CR4"]
    first = next(i for i, r in enumerate(run.rows) if r["column"] == "CR1")
    with pytest.raises(colrun.EditError, match="went on when the run started"):
        run.fix_swap_time(t + 2 * H, first, t, t)
    with pytest.raises(colrun.EditError, match="pick a later time"):
        run.fix_swap_time(t + 2 * H, i, MONDAY - 60, t)
    with pytest.raises(colrun.EditError, match="can't go on before"):
        run.fix_swap_time(t + 2 * H, i, t, t - 60)
    with pytest.raises(colrun.EditError, match="hasn't come yet"):
        run.fix_swap_time(t + 2 * H, i, t, t + 3 * H)
    assert run.fix_swap_time(t + 2 * H, i, t + 60, t + 180, who="BM") == 2
    for cid in ("CR3", "CR4"):
        g01, g02 = [r for r in run.rows if r["column"] == cid]
        assert g01["end_t"] == t + 60 and g02["start_t"] == t + 180
        assert g01["counter_end"] == 45.0 and "swap time fixed" in g02["notes"]
        assert run.cursors[cid]["since"] == t + 180
    assert run.open_row("CR1")["start_t"] == MONDAY  # the carbons weren't in that swap
    assert "by BM" in run.edits[-1]["text"]
    assert any(text.startswith("Swap time fixed") for _, text in run.events)
    rows = {(r["Column"], r["Fraction"]): r for r in run.log_rows(now=t + 2 * H)}
    assert rows[("CR3", "G01")]["Hours"] == f"{(3 * H + 60) / 3600:.3f}"


def test_a_swap_done_without_the_buttons_is_recorded_afterwards():
    run = started()
    t = MONDAY + 3 * H
    pump(run, t + 30 * 60, counter=50.0)
    run.record_past_swap(t + 30 * 60, 50.0, t + 120, t + 180, who="AB")
    for cid in ("CR3", "CR4"):
        g01, g02 = [r for r in run.rows if r["column"] == cid]
        assert g01["end_t"] == t + 120 and g02["start_t"] == t + 180 and g02["placed_by"] == "AB"
    assert run.swap is None and run.weigh is None
    assert run.next_visit().time_h == 6
    assert any("Swap recorded afterwards" in text for _, text in run.events)
    assert "without the buttons" in g02["notes"] and "fixed" not in g02["notes"]
    # Times that don't fit change nothing.
    before = json.dumps(run.to_dict(), sort_keys=True)
    with pytest.raises(colrun.EditError):
        run.record_past_swap(t + 4 * H, 50.0, t, t + 60)
    assert json.dumps(run.to_dict(), sort_keys=True) == before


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
    run = started(staffed=None, limit_ml=250)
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
    assert math.isclose(colrun.Column("x").cartridge_hours(250), 250 / (colrun.DEFAULT_FLOW * 60))


# --- 2.1: holds, bottles, IDs, time zero ahead -------------------------------------------------


def test_a_hold_is_a_planned_pause_with_no_alarm():
    run = started()
    t = MONDAY + H
    run.begin_hold(t, "BM", "move the inlet lines to jug B")
    pump(run, t + 2, counter=15.0, running=False)
    assert run.alarm(t + 120) == "" and run.problem() is None
    assert run.pauses[-1]["reason"] == "hold" and run.pauses[-1]["detail"] == "move the inlet lines to jug B"
    with pytest.raises(ValueError, match="paused for"):
        run.begin_swap(t + 60, 15.0)
    assert not run.hold_overrun(t + 299) and run.hold_overrun(t + 300)
    assert "still paused" in run.alarm(t + 300)
    run.end_hold(t + 300, auto=True)
    pump(run, t + 301, counter=15.0)
    assert run.hold is None and run.pauses[-1]["end"] == t + 301
    assert any("over after 5 min (the pump resumed by itself)" in e for _, e in run.events)
    # The pause counts against the cartridges on at the time.
    row = next(r for r in run.log_rows(now=t + 600) if r["Column"] == "CR1")
    assert row["Paused (min)"] == "5.0"


def test_a_stop_turned_into_a_hold():
    run = started()
    t = MONDAY + H
    pump(run, t, running=False)
    run.begin_hold(t + 10, "BM", "tighten a fitting")
    assert run.pauses[-1]["reason"] == "hold" and run.alarm(t + 60) == ""


def test_cartridge_ids_follow_the_sop():
    run = new_run(run_id="C2612", limit_ml=250)
    run.begin(MONDAY, 0, who="BM")
    # A fraction that takes one cartridge has no letter (as the v15 labels); with more, A, B...
    assert run.log_rows(MONDAY + 60)[2]["Cartridge ID"] == "C2612-CR3-G01"
    assert colrun.cart_letter(1) == "A" and colrun.cart_letter(3) == "C"
    visit = run.next_visit()
    assert run.put_on(visit.changes) == ["C2612-CR3-G02", "C2612-CR4-G02"]
    c02 = next(
        v for v in run.visits() if any(ch.kind == "fraction" and ch.column == "CR1" for ch in v.changes)
    )
    assert "C2612-CR1-C02A" in run.put_on(c02.changes)  # C02 takes two cartridges at 250 mL
    cartridge = next(v for v in run.visits() if colrun.visit_kind(v) == "Cartridges")
    ids = run.put_on(cartridge.changes)
    assert ids and all(i.endswith("B") for i in ids)


def test_bottle_masses_give_each_cartridge_its_volume():
    run = colrun.Run("r", columns()[2:3], run_id="R1")  # CR3 only: G01 0-3 h, G02 3-6 h
    run.begin(MONDAY, 0, bottles={"CR3": 150.0})
    t = MONDAY + 3 * H
    pump(run, t - 1, counter=45)
    run.begin_swap(t, 45)
    pump(run, t + 1, counter=45, running=False)
    run.finish_swap(t + 121, 45)
    pump(run, t + 122, counter=45)
    assert run.weigh == {"t": t + 121, "columns": ["CR3"]}
    # Weighed 4 min after Done, then emptied: 1 mL of G02 went in first.
    run.record_bottles(t + 122 + 240, {"CR3": (150.0 + 45.91 + 1.0 * 0.998, 151.0)})
    assert run.weigh is None
    g01, g02 = run.log_rows(now=t + 3600)[:2]
    assert g01["Bottle start (g)"] == "150.00" and g01["Bottle volume (mL)"] == "46.00"
    assert g02["Bottle start (g)"] == "151.00"
    run.record_bottles(MONDAY + 6 * H, {"CR3": (151.0 + 44.91, None)})  # pump ran 3 h for G02
    assert run.log_rows()[1]["Bottle end (g)"] == ""  # G02 still on: its end comes at the next swap
    run.skip_bottles(MONDAY + 6 * H)
    assert any("Outflow bottles: CR3" in e for _, e in run.events)


def test_time_zero_a_little_ahead():
    run = new_run()
    run.begin(MONDAY - 600, 5.0, who="BM", t0=MONDAY)  # inlet lines moved 10 min before t0
    assert run.start == MONDAY and "in 10 min" in run.events[-1][1]
    rows = run.log_rows(now=MONDAY - 300)
    assert rows[0]["Pump ran (min)"] == "0.0" and rows[0]["Est. volume (mL)"] == "0.0"
    assert run.visit_due(MONDAY - 300)[2] == "upcoming"


def test_edits_keep_the_swap_lists_changes_in_their_fractions():
    cols = plan_like()
    cols[0].fractions[1].changes = [48.0]  # C02 6-84 h
    run = colrun.Run("r", cols)
    run.split(None, "1", 30)
    assert [f.changes for f in cols[0].fractions[1:3]] == [[], [48.0]]
    run.merge(None, "1", 1)
    assert cols[0].fractions[1].changes == [48.0]
    run.move_boundary(None, ["1"], 84, 40)
    # C02 now ends at 40 h: its change at 48 h is dropped, not handed to C03.
    assert cols[0].fractions[1].changes == [] and cols[0].fractions[2].changes == []


def test_round_trip_keeps_the_new_fields(tmp_path):
    run = new_run(run_id="C2612")
    run.begin(MONDAY, 0, bottles={"CR1": 12.5})
    run.begin_hold(MONDAY + 60, "BM", "jug B")
    run.columns[0].fractions[1].changes = [12.0]
    run.columns[0].fractions[1].cartridges = 2
    run.save(str(tmp_path))
    back = colrun.Run.load(str(tmp_path))
    assert back.run_id == "C2612" and back.hold["reason"] == "jug B"
    assert back.columns[0].fractions[1].changes == [12.0] and back.columns[0].fractions[1].cartridges == 2
    assert back.rows[0]["bottle_start"] == 12.5


def test_three_cartridges_split_at_the_plans_points():
    cols = plan_like()
    third = [
        colrun.Fraction("X00", 0.0, 24.0),
        colrun.Fraction("X01", 24.0, 84.0),
        colrun.Fraction("X02", 84.0, 168.0, None, 3),
    ]
    cols.append(colrun.Column("5", "test", 5, 0.25, fractions=third))
    changes = colrun.plan_changes(cols, 1000, start=MONDAY, staffed=(8, 20))
    # 84-168 h in three: 112 h and 140 h, each to the nearest swap time (108 h, 144 h), as the
    # plan's fraction_plan.py places them.
    assert [c.time_h for c in changes if c.column == "5" and c.kind == "cartridge"] == [108.0, 144.0]
    by = {c.id: c for c in cols}
    texts = [colrun.change_text(c, by) for c in changes if c.column == "5" and c.kind == "cartridge"]
    assert texts == ["5 (test): X02A → X02B (cartridge change)", "5 (test): X02B → X02C (cartridge change)"]


V15_CARTRIDGES = """column,media,sample,cartridge_id,on_h,off_h,on,off,hours,mL,back_up
1,CCF400,C01,C2612-1-C01,0.0,18.0,Sun 13 Dec 16:00,Mon 14 Dec 10:00,18.0,432.0,False
1,CCF400,C02,C2612-1-C02,18.0,42.0,Mon 14 Dec 10:00,Tue 15 Dec 10:00,24.0,576.0,False
4,pass-through control,E01,C2612-4-E01,0.0,6.0,Sun 13 Dec 16:00,Sun 13 Dec 22:00,6.0,144.0,False
4,pass-through control,E02,C2612-4-E02,6.0,30.0,Sun 13 Dec 22:00,Mon 14 Dec 22:00,24.0,576.0,False
4,pass-through control,E02,C2612-4-E02X,6.0,30.0,Sun 13 Dec 22:00,Mon 14 Dec 22:00,24.0,576.0,True
4,pass-through control,E03,C2612-4-E03,30.0,42.0,Mon 14 Dec 22:00,Tue 15 Dec 10:00,12.0,288.0,False
"""


def test_a_plan_with_one_row_per_cartridge():
    assert colrun.is_cartridge_list(V15_CARTRIDGES)
    assert not colrun.is_swap_list(V15_CARTRIDGES)
    cols = colrun.parse_cartridge_list(V15_CARTRIDGES, "v15_cartridges")
    assert sorted(cols) == ["1", "4"]
    media, fr = cols["4"]
    assert media == "pass-through control"
    assert [(f.name, f.start_h, f.end_h, f.cartridges) for f in fr] == [
        ("E01", 0.0, 6.0, 1),
        ("E02", 6.0, 30.0, 1),
        ("E03", 30.0, 42.0, 1),
    ]
    assert fr[1].ids == ["C2612-4-E02"] and fr[1].backups == ["C2612-4-E02X"] and fr[1].fixed
    assert colrun.Fraction.from_list(fr[1].to_list()) == fr[1]
    assert colrun.largest_cartridge_ml(fr, 0.4) == pytest.approx(576.0)
    # Its cartridges are all there is: the SOP's rule adds none...
    run = colrun.Run("C2612 v15", [colrun.Column("4", "control", 4, 0.4, 3.93, "", fr)], run_id="C2612")
    run.limit_ml = 1000
    run.begin(MONDAY, 0)
    assert [v.time_h for v in run.visits()] == [6.0, 30.0, 42.0]
    # ...and the labels and back-ups are the plan's.
    assert run.log_rows(MONDAY + 60)[0]["Cartridge ID"] == "C2612-4-E01"
    assert run.put_on(run.next_visit().changes) == ["C2612-4-E02", "C2612-4-E02X (back-up behind it)"]


def test_a_cartridge_plan_with_two_cartridges_in_a_fraction():
    text = V15_CARTRIDGES.replace(
        "1,CCF400,C02,C2612-1-C02,18.0,42.0,Mon 14 Dec 10:00,Tue 15 Dec 10:00,24.0,576.0,False",
        "1,CCF400,C02,C2612-1-C02A,18.0,30.0,,,12.0,288.0,False\n1,CCF400,C02,C2612-1-C02B,30.0,42.0,,,12.0,288.0,False",
    )
    fr = colrun.parse_cartridge_list(text)["1"][1]
    assert fr[1].changes == [30.0] and fr[1].ids == ["C2612-1-C02A", "C2612-1-C02B"] and fr[1].csv_ml == 576.0
    with pytest.raises(colrun.ScheduleError):
        colrun.parse_cartridge_list(text.replace("18.0,30.0", "19.0,30.0"))  # a gap before C02
