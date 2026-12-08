"""Column runs: several packed columns fed by this pump for days, with cartridge swaps.

The pump feeds several columns at once, one channel each, all on one motor. Each column's
outlet runs through an SPE cartridge. A column's **schedule** splits its run into fractions
(G01, G02, ...): a swap ends one fraction and starts the next. A cartridge holds at most
``limit_ml``, so a fraction that would put more than that through one cartridge is collected on
several (they are eluted together later). The app adds those **cartridge changes** itself: at
the latest visit already planned before the cartridge is full, or when it is full.

Every swap pauses the motor, so it pauses every column. All the changes due at one time make
one **visit**, done by a person: Start swap (the pump pauses), change the cartridges, Done (the
pump runs again).

What a run keeps (``Run``, saved as ``run.json`` beside ``events.jsonl`` and
``fraction_log.csv`` in its own folder):

- the columns and their fractions, copied in when the run is set up, so editing the CSV later
  changes nothing;
- one **cartridge row** per cartridge per column: start and end, the pump's volume counter at
  both ends, the minutes the pump was paused while it was on, who put it on and took it off,
  and notes;
- every pause of the pump (``pauses``): swaps, and stops that were not swaps.

Times are seconds since the epoch (``time.time()``). Plan times are hours after the run's start.
No Qt here, so it can be tested on its own.
"""

import csv
import io
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime

FORMAT = 1
DEFAULT_LIMIT_ML = 250.0  # one cartridge holds about this much (a setting)
DEFAULT_FLOW = 0.25  # mL/min per column
DEFAULT_BED_ML = 3.93  # 10 mm x 50 mm bed
DEFAULT_WARN_MIN = 15.0  # warn this long before a visit is due
DEFAULT_RESUME_MIN = 5.0  # a swap longer than this resumes the pump by itself
DEFAULT_STAFFED = (8, 20)  # cartridge changes the app adds avoid the hours outside this
STOP_ALARM_S = 20.0  # a stop that isn't a swap raises the alarm after this long
SAME_VISIT_H = 0.5 / 60  # changes in the same minute are one visit
NIGHT_FROM, NIGHT_TO = 21, 7  # 21:00 to 07:00 counts as night
EVENING_FROM = 18
EPS = 1e-6

KINDS = ("fraction", "cartridge", "end")
LOG_COLUMNS = [
    "Run",
    "Column",
    "Material",
    "Channel",
    "Fraction",
    "Cartridge",
    "Cartridge ID",
    "Start",
    "End",
    "Hours",
    "Paused (min)",
    "Pump ran (min)",
    "Est. volume (mL)",
    "Pump counter start",
    "Pump counter end",
    "Pump counter change",
    "Column total est. (mL)",
    "Bed volumes at end",
    "Placed by",
    "Removed by",
    "Notes",
    "Status",
]


class ScheduleError(ValueError):
    """A schedule CSV that can't be used, with the reason in plain words."""


class EditError(ValueError):
    """A schedule edit that isn't possible, with the reason in plain words."""


# --- Schedules -----------------------------------------------------------------------------


@dataclass
class Fraction:
    name: str
    start_h: float
    end_h: float
    csv_ml: float | None = None  # the volume the CSV planned, for the record

    def to_list(self):
        return [self.name, self.start_h, self.end_h, self.csv_ml]

    @classmethod
    def from_list(cls, item):
        name, start, end = item[0], float(item[1]), float(item[2])
        ml = item[3] if len(item) > 3 else None
        return cls(str(name), start, end, None if ml is None else float(ml))


def _canon(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


_NAME_KEYS = {"fraction", "fractionid", "name", "id", "label", "sample"}
_START_KEYS = {"start", "starth", "starthour", "starthours", "startelapsedh", "from", "fromh", "t0", "t0h"}
_END_KEYS = {"end", "endh", "endhour", "endhours", "endelapsedh", "to", "toh", "stop", "stoph", "t1", "t1h"}
_ELAPSED_KEYS = {"elapsed", "elapsedh", "elapsedhours", "hours", "hoursh", "time", "timeh"}
_VOLUME_KEYS = {"volume", "volumeml", "vol", "volml", "plannedvolume", "plannedvolumeml", "plannedml"}


def _number(text):
    text = str(text).strip().replace("−", "-")
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text):
        text = text.replace(",", "")
    return float(text)


def _range(text):
    parts = re.split(r"\s*[–—-]\s*", str(text).strip(), maxsplit=1)
    if len(parts) != 2:
        raise ValueError(text)
    return _number(parts[0]), _number(parts[1])


def parse_schedule(text, name="schedule"):
    """Fractions from a schedule CSV: a fraction name, its start and end in hours after the run
    starts (or one "elapsed" column like ``12–24``), and optionally its planned volume in mL.
    Raises ScheduleError saying what's wrong."""
    text = text.lstrip("﻿")
    if not text.strip():
        raise ScheduleError(f"{name} is empty.")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [row for row in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in row)]
    if len(rows) < 2:
        raise ScheduleError(f"{name} needs a header row and at least one fraction.")
    header = [_canon(h) for h in rows[0]]

    def find(keys):
        for i, h in enumerate(header):
            if h in keys:
                return i
        return None

    i_name, i_start, i_end = find(_NAME_KEYS), find(_START_KEYS), find(_END_KEYS)
    i_elapsed, i_vol = find(_ELAPSED_KEYS), find(_VOLUME_KEYS)
    if i_name is None:
        raise ScheduleError(f"{name}: no fraction column (a column called fraction or name).")
    if (i_start is None or i_end is None) and i_elapsed is None:
        raise ScheduleError(
            f"{name}: no times. Give start and end columns in hours (start_h, end_h), or one "
            "elapsed column like 12-24."
        )
    fractions = []
    for line, row in enumerate(rows[1:], start=2):
        row = row + [""] * (len(header) - len(row))
        label = row[i_name].strip()
        if not label:
            continue
        try:
            if i_start is not None and i_end is not None and row[i_start].strip():
                start, end = _number(row[i_start]), _number(row[i_end])
            else:
                start, end = _range(row[i_elapsed])
        except (ValueError, IndexError) as e:
            raise ScheduleError(f"{name}, line {line} ({label}): can't read the times.") from e
        ml = None
        if i_vol is not None and row[i_vol].strip():
            try:
                ml = _number(row[i_vol])
            except ValueError:
                ml = None
        fractions.append(Fraction(label, start, end, ml))
    check_fractions(fractions, name)
    return fractions


def check_fractions(fractions, name="schedule"):
    """Raise ScheduleError unless the fractions start at 0 h and follow each other with no gaps."""
    if not fractions:
        raise ScheduleError(f"{name} has no fractions.")
    seen = set()
    for i, f in enumerate(fractions):
        if f.name in seen:
            raise ScheduleError(f"{name}: the fraction name {f.name} is used twice.")
        seen.add(f.name)
        if f.end_h <= f.start_h + EPS:
            raise ScheduleError(f"{name}: {f.name} ends ({f.end_h:g} h) before it starts ({f.start_h:g} h).")
        if i == 0 and abs(f.start_h) > EPS:
            raise ScheduleError(
                f"{name}: the first fraction, {f.name}, must start at 0 h (it starts at {f.start_h:g} h)."
            )
        if i and abs(f.start_h - fractions[i - 1].end_h) > 1e-3:
            prev = fractions[i - 1]
            raise ScheduleError(
                f"{name}: {f.name} starts at {f.start_h:g} h but {prev.name} ends at {prev.end_h:g} h. "
                "Each fraction must start when the one before it ends."
            )


def load_schedule(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    return parse_schedule(text, os.path.splitext(os.path.basename(path))[0])


# --- Columns and the plan ------------------------------------------------------------------


@dataclass
class Column:
    id: str
    material: str = ""
    channel: int = 1
    flow_ml_min: float = DEFAULT_FLOW
    bed_ml: float = DEFAULT_BED_ML
    schedule: str = ""
    fractions: list = field(default_factory=list)  # list[Fraction]

    def to_dict(self):
        return {
            "id": self.id,
            "material": self.material,
            "channel": self.channel,
            "flow_ml_min": self.flow_ml_min,
            "bed_ml": self.bed_ml,
            "schedule": self.schedule,
            "fractions": [f.to_list() for f in self.fractions],
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            id=str(data.get("id", "")),
            material=str(data.get("material", "")),
            channel=int(data.get("channel", 1)),
            flow_ml_min=float(data.get("flow_ml_min", DEFAULT_FLOW)),
            bed_ml=float(data.get("bed_ml", DEFAULT_BED_ML)),
            schedule=str(data.get("schedule", "")),
            fractions=[Fraction.from_list(f) for f in data.get("fractions", [])],
        )

    @property
    def end_h(self):
        return self.fractions[-1].end_h if self.fractions else 0.0

    def cartridge_hours(self, limit_ml):
        """How long one cartridge lasts at this column's flow."""
        return limit_ml / (self.flow_ml_min * 60.0) if self.flow_ml_min > 0 else math.inf

    def label(self):
        return f"{self.id} ({self.material})" if self.material else self.id


@dataclass
class Change:
    column: str  # column id
    kind: str  # "fraction": a fraction ends, the next starts; "cartridge": a cartridge change
    # inside a fraction; "end": the column's last fraction ends
    time_h: float
    fraction: int  # index of the fraction that ends (or that the cartridge is in)
    cartridge: int  # number (from 1) of the cartridge that comes off
    cartridges: int  # how many cartridges that fraction uses, as planned now


@dataclass
class Visit:
    time_h: float
    changes: list  # list[Change]

    def columns(self):
        return sorted({c.column for c in self.changes})


MIN_STAFFED_CARTRIDGE_MIN = 120  # moving a change to staffed hours never leaves a cartridge shorter than this


def _minute(hours):
    return int(round(hours * 60))


def _staffed_minute(deadline, low, start, staffed):
    """The latest minute at or before ``deadline`` (minutes after ``start``) that falls in the
    staffed hours ``(from_hour, to_hour)``, or None if that would be ``low`` or earlier."""
    if start is None or not staffed:
        return None
    first, last = staffed
    if first <= 0 and last >= 24:
        return None
    dt = datetime.fromtimestamp(start + deadline * 60)
    minute_of_day = dt.hour * 60 + dt.minute
    if first * 60 <= minute_of_day <= last * 60:
        return deadline
    back = minute_of_day - last * 60 if minute_of_day > last * 60 else minute_of_day + (24 - last) * 60
    target = deadline - back
    return target if target > low else None


def plan_changes(columns, limit_ml, cursors=None, finished=(), start=None, staffed=None):
    """Every change still to come, sorted by time.

    ``cursors`` gives each column's position: ``{id: (fraction index, cartridge number,
    cartridge start in hours)}``; a column without one starts at its first fraction. Columns in
    ``finished`` have nothing left.

    Where a cartridge change goes, best first: at a change already planned (any column) in the
    second half of the cartridge's life, so it shares that visit; at an earlier planned change
    if the rest of the fraction then fits on one cartridge; at the end of the staffed hours
    ``(from_hour, to_hour)`` before the cartridge is full (``start`` is the epoch of hour 0);
    or at the minute it is full. Times are worked in whole minutes."""
    cursors = cursors or {}
    active = [c for c in columns if c.id not in finished and c.fractions]
    times = set()
    for col in active:
        index = cursors.get(col.id, (0, 1, 0.0))[0]
        for f in col.fractions[index:]:
            times.add(_minute(f.end_h))
    changes = []
    for col in active:
        index, cart_no, cart_start = cursors.get(col.id, (0, 1, 0.0))
        cap = max(1, math.floor(limit_ml / col.flow_ml_min + 1e-9)) if col.flow_ml_min > 0 else 10**9
        for i in range(index, len(col.fractions)):
            frac = col.fractions[i]
            end = _minute(frac.end_h)
            first = i == index
            c = _minute(cart_start) if first else _minute(frac.start_h)
            n = cart_no if first else 1
            inner = []
            while end - c > cap:
                deadline = c + cap
                options = [t for t in times if c + cap / 2 < t <= deadline and t < end]
                if not options:
                    options = [t for t in times if c < t <= c + cap / 2 and end - t <= cap]
                if options:
                    t = max(options)
                else:
                    t = _staffed_minute(deadline, c + MIN_STAFFED_CARTRIDGE_MIN, start, staffed) or deadline
                inner.append(t)
                times.add(t)
                c = t
            total = n - 1 + len(inner) + 1
            for k, t in enumerate(inner):
                changes.append(Change(col.id, "cartridge", t / 60, i, n + k, total))
            last = i == len(col.fractions) - 1
            changes.append(
                Change(col.id, "end" if last else "fraction", frac.end_h, i, n + len(inner), total)
            )
    changes.sort(key=lambda ch: (round(ch.time_h * 60), ch.column))
    return changes


def group_visits(changes):
    visits = []
    for ch in changes:
        if visits and ch.time_h - visits[-1].time_h <= SAME_VISIT_H + EPS:
            visits[-1].changes.append(ch)
        else:
            visits.append(Visit(ch.time_h, [ch]))
    return visits


def plan_visits(columns, limit_ml, cursors=None, finished=(), start=None, staffed=None):
    return group_visits(plan_changes(columns, limit_ml, cursors, finished, start, staffed))


def change_text(ch, columns_by_id):
    """'CR3 (iPP): G05 → G06', 'CR1: cartridge 2 → 3 in C07', 'CR3: G16 ends, column finished'."""
    col = columns_by_id[ch.column]
    who = col.label()
    frac = col.fractions[ch.fraction].name
    if ch.kind == "fraction":
        nxt = col.fractions[ch.fraction + 1].name
        return f"{who}: {frac} → {nxt}"
    if ch.kind == "cartridge":
        return f"{who}: cartridge {ch.cartridge} → {ch.cartridge + 1} of {ch.cartridges} in {frac}"
    return f"{who}: {frac} ends, last cartridge off, column finished"


def visit_text(visit, columns_by_id, sep="; "):
    return sep.join(change_text(ch, columns_by_id) for ch in visit.changes)


def visit_kind(visit):
    kinds = {c.kind for c in visit.changes}
    if kinds == {"cartridge"}:
        return "Cartridges"
    if "end" in kinds:
        return "End"
    return "Swap"


# --- Clock helpers ---------------------------------------------------------------------------


def when_flags(epoch):
    """'night', 'weekend', 'evening' for a clock time, as a list."""
    dt = datetime.fromtimestamp(epoch)
    flags = []
    if dt.hour >= NIGHT_FROM or dt.hour < NIGHT_TO:
        flags.append("night")
    elif dt.hour >= EVENING_FROM:
        flags.append("evening")
    if dt.weekday() >= 5:
        flags.append("weekend")
    return flags


def fmt_when(epoch, now=None):
    """'Tue 14:00', or 'Tue 15 Dec 14:00' when it's more than 6 days from ``now``."""
    dt = datetime.fromtimestamp(epoch)
    if now is not None and abs(epoch - now) > 6 * 86400:
        return dt.strftime("%a %d %b %H:%M")
    return dt.strftime("%a %H:%M")


def fmt_stamp(epoch):
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S") if epoch else ""


def fmt_duration(seconds):
    seconds = max(0, int(round(seconds)))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min"
    return f"{seconds} s"


def fmt_hours(hours):
    return f"{hours:.2f}".rstrip("0").rstrip(".")


def safe_name(text):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(text)).strip(" .")
    return re.sub(r"\s+", " ", text)[:80] or "Column run"


# --- The run ---------------------------------------------------------------------------------


def _overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


class Run:
    """A column run: its columns, where each one is, and its record. See the module docstring."""

    def __init__(
        self,
        name,
        columns,
        *,
        limit_ml=DEFAULT_LIMIT_ML,
        warn_min=DEFAULT_WARN_MIN,
        resume_min=DEFAULT_RESUME_MIN,
        computer="",
        counter_unit="mL",
        staffed=DEFAULT_STAFFED,
    ):
        self.name = name
        self.columns = list(columns)
        self.limit_ml = float(limit_ml)
        self.warn_min = float(warn_min)
        self.resume_min = float(resume_min)
        self.computer = computer
        self.counter_unit = counter_unit
        self.staffed = tuple(staffed) if staffed else None  # (from hour, to hour) or None
        self.planned_start = None  # epoch the calendar uses before the run starts
        self.status = "setup"  # "setup", "running", "ended"
        self.start = None  # epoch of t0
        self.ended = None
        self.cursors = {}  # id -> {"frac": i, "cart": n, "since": epoch}
        self.finished = []  # ids of columns done
        self.rows = []  # cartridge rows; open ones have "end_t" None
        self.pauses = []  # {"start", "end", "reason": "swap" | "stop", "detail"}
        self.swap = None  # the swap in progress, or None
        self.edits = []
        self.events = []  # (epoch, text), newest last, for the screen; also in events.jsonl
        self.last_seen = None
        self.last_counter = None
        self.last_running = None  # was the pump running at the last reading?
        self.auto_restart = True  # remote mode: start the pump again after a link drop or app restart
        self.folder = None  # where it's saved
        self._new_events = []  # not yet appended to events.jsonl
        self._problem = None  # (kind, since) of a stop that isn't a swap
        self._stopped_since = None
        self._gap = None  # set by reopened(): the app was closed for a while

    # -- set-up --

    def by_id(self):
        return {c.id: c for c in self.columns}

    def check(self):
        """Problems that stop the run from starting, as a list of sentences."""
        problems = []
        ids = [c.id.strip() for c in self.columns]
        if not self.columns:
            problems.append("Add at least one column.")
        if len(set(ids)) != len(ids) or any(not i for i in ids):
            problems.append("Every column needs its own name.")
        for col in self.columns:
            if not col.fractions:
                problems.append(f"{col.label()} has no schedule.")
            if col.flow_ml_min <= 0:
                problems.append(f"{col.label()}: the flow must be above 0.")
            if col.bed_ml <= 0:
                problems.append(f"{col.label()}: the bed volume must be above 0.")
        if self.limit_ml <= 0:
            problems.append("The cartridge limit must be above 0 mL.")
        return problems

    # -- time --

    def hours(self, epoch):
        return (epoch - self.start) / 3600.0 if self.start else 0.0

    def at(self, hours, planned_start=None):
        base = self.start if self.start else planned_start
        return base + hours * 3600.0

    # -- the plan from here --

    def _cursors_h(self):
        return {cid: (c["frac"], c["cart"], self.hours(c["since"])) for cid, c in self.cursors.items()}

    def visits(self):
        """Visits still to come (all of them before the run starts)."""
        if self.status == "ended":
            return []
        return plan_visits(
            self.columns,
            self.limit_ml,
            self._cursors_h() if self.start else None,
            self.finished,
            self.start or self.planned_start,
            self.staffed,
        )

    def next_visit(self):
        visits = self.visits()
        return visits[0] if visits else None

    def visit_due(self, now):
        """(visit, due epoch, state) for the next visit; state is "upcoming", "soon" or "due"."""
        visit = self.next_visit() if self.status == "running" else None
        if visit is None:
            return None, None, None
        due = self.at(visit.time_h)
        if now >= due:
            return visit, due, "due"
        if now >= due - self.warn_min * 60:
            return visit, due, "soon"
        return visit, due, "upcoming"

    # -- events --

    def log(self, now, text, **extra):
        self.events.append((now, text))
        self._new_events.append({"t": now, "when": fmt_stamp(now), "text": text, **extra})

    # -- start and end --

    def begin(self, now, counter, who="", t0=None):
        problems = self.check()
        if problems:
            raise ValueError(" ".join(problems))
        self.start = t0 if t0 is not None else now
        self.status = "running"
        for col in self.columns:
            self.cursors[col.id] = {"frac": 0, "cart": 1, "since": self.start}
            self._open_row(col, 0, 1, self.start, counter, who)
        self.last_seen, self.last_counter = now, counter
        late = (
            f" (start time set to {fmt_stamp(self.start)})" if t0 is not None and abs(t0 - now) > 60 else ""
        )
        self.log(now, f"Run started{late}. Counter {self._num(counter)} {self.counter_unit}.", kind="start")

    def end(self, now, counter, who="", why="Run ended."):
        if self.status != "running":
            return
        if self.swap:
            self.swap = None
        for row in self.rows:
            if row["end_t"] is None:
                self._close_row(row, now, counter, who, note="")
        self._close_pause(now)
        self.status = "ended"
        self.ended = now
        self.log(now, why, kind="end")

    # -- rows --

    def _open_row(self, col, frac, cart, t, counter, who):
        self.rows.append(
            {
                "column": col.id,
                "frac": frac,
                "fraction": col.fractions[frac].name,
                "cartridge": cart,
                "start_t": t,
                "end_t": None,
                "counter_start": counter,
                "counter_end": None,
                "placed_by": who,
                "removed_by": "",
                "notes": "",
                "paused_min": 0.0,
            }
        )

    def _close_row(self, row, t, counter, who, note=""):
        col = self.by_id()[row["column"]]
        row["end_t"] = t
        row["counter_end"] = counter
        row["removed_by"] = who
        if 0 <= row["frac"] < len(col.fractions) and not row.get("merged"):
            row["fraction"] = col.fractions[row["frac"]].name
        row["paused_min"] = self.paused_minutes(row["start_t"], t)
        if note:
            row["notes"] = f"{row['notes']}; {note}" if row["notes"] else note

    def open_row(self, column_id):
        for row in reversed(self.rows):
            if row["column"] == column_id and row["end_t"] is None:
                return row
        return None

    # -- pauses --

    def paused_minutes(self, t0, t1, now=None):
        total = 0.0
        for p in self.pauses:
            end = p["end"] if p["end"] is not None else (now if now is not None else t1)
            total += _overlap(t0, t1, p["start"], end)
        return total / 60.0

    def _open_pause(self, now, reason, detail):
        if self.pauses and self.pauses[-1]["end"] is None:
            return self.pauses[-1]
        pause = {"start": now, "end": None, "reason": reason, "detail": detail}
        self.pauses.append(pause)
        return pause

    def _close_pause(self, now):
        if self.pauses and self.pauses[-1]["end"] is None:
            self.pauses[-1]["end"] = now
            return self.pauses[-1]
        return None

    def current_pause(self):
        return self.pauses[-1] if self.pauses and self.pauses[-1]["end"] is None else None

    # -- what the pump is doing --

    def observe(
        self, now, *, link_ok=True, running=True, ok=True, head_open=False, remote=False, counter=None
    ):
        """Called with each status reading while the run is on. Opens and closes pauses (a swap
        or a stop that isn't one) and keeps track of problems for :meth:`alarm`."""
        if self.status != "running":
            return
        if counter is not None and link_ok:
            if self._gap is not None:
                self._settle_gap(now, counter)
            self.last_counter = counter
        if link_ok:
            self.last_running = bool(running)
        if link_ok:
            stopped = not running
        else:
            stopped = True if remote else None  # in remote mode the pump stops when the app goes quiet
        if stopped:
            if self._stopped_since is None:
                self._stopped_since = now
            pause = self.current_pause()
            if pause is None:
                reason = "swap" if self.swap else "stop"
                why = "no answer from the pump (remote mode)" if not link_ok else self._why(ok, head_open)
                self._open_pause(now, reason, why)
                if reason == "stop":
                    self.log(
                        now, f"The pump stopped: {why}. Counter {self._num(self.last_counter)}.", kind="stop"
                    )
                if self.swap and self.swap.get("paused_at") is None:
                    self.swap["paused_at"] = now
                    self.swap["counter_at_pause"] = self.last_counter
        elif stopped is False:
            self._stopped_since = None
            pause = self._close_pause(now)
            if pause is not None and pause["reason"] == "stop":
                length = fmt_duration(now - pause["start"])
                self.log(now, f"The pump is running again after {length}.", kind="running")
        # Problems for the alarm
        if not link_ok:
            kind = "link"
        elif head_open:
            kind = "head"
        elif not ok:
            kind = "fault"
        elif not running and not self.swap:
            kind = "stopped"
        else:
            kind = None
        if kind is None:
            self._problem = None
        elif self._problem is None or self._problem[0] != kind:
            self._problem = (kind, now)

    @staticmethod
    def _why(ok, head_open):
        if head_open:
            return "the pump head is open"
        if not ok:
            return "the pump reports a fault"
        return "it stopped running"

    def alarm(self, now):
        """The alarm text for a stop that isn't a swap, or "" when all is well. An open head is
        an alarm at once (even during a swap); the rest after STOP_ALARM_S."""
        if self.status != "running" or self._problem is None:
            if self.swap and self.swap_overrun(now) and self._stopped_since is not None:
                started = fmt_when(self.swap["started"])
                return (
                    f"The swap started at {started} and the pump is still paused. "
                    "Finish the swap and start the pump."
                )
            return ""
        kind, since = self._problem
        if kind != "head" and now - since < STOP_ALARM_S:
            return ""
        at = fmt_when(since)
        counter = (
            f" Counter {self._num(self.last_counter)} {self.counter_unit}."
            if self.last_counter is not None
            else ""
        )
        if kind == "link":
            return f"No answer from the pump since {at}. Check the network cable and the pump.{counter}"
        if kind == "head":
            return f"The pump head is open (since {at}). Close it, then start the pump.{counter}"
        if kind == "fault":
            return f"The pump reports a fault (since {at}). Check its touchscreen.{counter}"
        return f"The pump stopped at {at} and it isn't a swap. Start it again.{counter}"

    def problem(self):
        return self._problem[0] if self._problem else None

    # -- swaps --

    def due_changes(self, now):
        """The changes a swap done now takes care of: the next visit's, plus any that were
        missed before it."""
        visits = self.visits()
        if not visits:
            return []
        limit = max(visits[0].time_h, self.hours(now))
        return [ch for v in visits if v.time_h <= limit + SAME_VISIT_H for ch in v.changes]

    def begin_swap(self, now, counter, who=""):
        if self.status != "running":
            raise ValueError("No run is going.")
        if self.swap:
            raise ValueError("A swap is already in progress.")
        changes = self.due_changes(now)
        if not changes:
            raise ValueError("Nothing is left to swap.")
        pause = self.current_pause()
        self.swap = {
            "started": now,
            "who": who,
            "visit_h": changes[0].time_h,
            "changes": [vars(ch).copy() for ch in changes],
            "paused_at": pause["start"] if pause else None,
            "counter_at_pause": self.last_counter if pause else None,
            "counter_at_start": counter,
        }
        if pause and pause["reason"] == "stop":
            pause["reason"] = "swap"  # it was already stopped when the swap began
        text = visit_text(Visit(changes[0].time_h, changes), self.by_id())
        self.log(now, f"Swap started{' by ' + who if who else ''}: {text}.", kind="swap-start")

    def swap_overrun(self, now):
        return bool(self.swap) and now - self.swap["started"] >= self.resume_min * 60

    def cancel_swap(self, now):
        if self.swap:
            self.swap = None
            self.log(now, "Swap cancelled: no cartridge was changed.", kind="swap-cancel")

    def finish_swap(self, now, counter, who=None, auto=False):
        """Done: close the cartridges that came off, open the new ones."""
        if not self.swap:
            return
        swap = self.swap
        who = swap["who"] if who is None else who
        off_t = swap["paused_at"] or swap["started"]
        off_counter = swap["counter_at_pause"] if swap["paused_at"] else swap["counter_at_start"]
        if off_counter is None:
            off_counter = counter
        cols = self.by_id()
        note = "Done wasn't pressed: the pump resumed by itself" if auto else ""
        per_col = {}
        for ch in swap["changes"]:
            per_col.setdefault(ch["column"], []).append(ch)
        for cid, chs in per_col.items():
            col = cols.get(cid)
            if col is None or cid in self.finished:
                continue
            cur = self.cursors[cid]
            row = self.open_row(cid)
            ends = sum(1 for ch in chs if ch["kind"] in ("fraction", "end"))
            final = any(ch["kind"] == "end" for ch in chs)
            notes = [note] if note else []
            if row is not None:
                if ends > 1:
                    last = min(cur["frac"] + ends - 1, len(col.fractions) - 1)
                    names = [f.name for f in col.fractions[cur["frac"] : last + 1]]
                    row["fraction"] = "+".join(names)
                    row["merged"] = True
                    notes.append(f"a swap was missed: {', '.join(names)} collected together")
                elif not ends and len(chs) > 1:
                    notes.append(f"{len(chs) - 1} cartridge change(s) missed")
                if ends and any(ch["kind"] == "cartridge" for ch in chs):
                    notes.append("a cartridge change was missed: this cartridge may hold more than the limit")
                self._close_row(row, off_t, off_counter, who, "; ".join(notes))
            if final or cur["frac"] + ends >= len(col.fractions):
                self.finished.append(cid)
                self.log(now, f"{col.label()} finished.", kind="column-end")
                continue
            if ends:
                cur["frac"] += ends
                cur["cart"] = 1
            else:
                cur["cart"] += 1
            cur["since"] = now
            self._open_row(col, cur["frac"], cur["cart"], now, counter, who)
        self.swap = None
        paused = (now - off_t) / 60.0
        how = "resumed by itself" if auto else "Done"
        self.log(now, f"Swap finished ({how}) after {paused:.1f} min.", kind="swap-done", auto=auto)
        if len(self.finished) >= len(self.columns):
            self.end(now, counter, who, "All columns finished: run ended.")

    # -- edits (the plan from here on) --

    def _col(self, cid):
        col = self.by_id().get(cid)
        if col is None:
            raise EditError(f"There's no column {cid}.")
        if cid in self.finished:
            raise EditError(f"{col.label()} has finished.")
        return col

    def _first_editable(self, cid):
        return self.cursors[cid]["frac"] if self.start else 0

    def _check_future(self, now, hours):
        if self.start and hours <= self.hours(now) + EPS:
            raise EditError("That time has already passed.")

    def move_boundary(self, now, column_ids, old_h, new_h):
        """Move the end of the fraction ending at ``old_h`` (and the start of the next) to
        ``new_h``, for each column given."""
        self._check_future(now, old_h)
        self._check_future(now, new_h)
        plans = []
        for cid in column_ids:
            col = self._col(cid)
            first = self._first_editable(cid)
            idx = next((i for i, f in enumerate(col.fractions) if abs(f.end_h - old_h) < 1e-3), None)
            if idx is None or idx < first:
                raise EditError(f"{col.label()} has no swap at that time to move.")
            low = col.fractions[idx].start_h
            if idx == first and self.start:
                low = max(low, self.hours(self.cursors[cid]["since"]))
            high = col.fractions[idx + 1].end_h if idx + 1 < len(col.fractions) else math.inf
            if not low + EPS < new_h < high - EPS:
                raise EditError(
                    f"{col.label()}: the new time must fall between {fmt_hours(low)} h and "
                    f"{fmt_hours(high)} h after the start."
                )
            plans.append((col, idx))
        for col, idx in plans:
            col.fractions[idx].end_h = new_h
            if idx + 1 < len(col.fractions):
                col.fractions[idx + 1].start_h = new_h
        self._edited(
            now,
            f"Moved the swap at {fmt_hours(old_h)} h to {fmt_hours(new_h)} h for {', '.join(column_ids)}.",
        )

    def merge(self, now, column_id, index):
        """Drop the swap between fraction ``index`` and the next: one fraction 'G05+G06'."""
        col = self._col(column_id)
        if index < self._first_editable(column_id) or index + 1 >= len(col.fractions):
            raise EditError(f"{col.label()}: there's no later swap there to drop.")
        self._check_future(now, col.fractions[index].end_h)
        a, b = col.fractions[index], col.fractions[index + 1]
        col.fractions[index : index + 2] = [Fraction(f"{a.name}+{b.name}", a.start_h, b.end_h, None)]
        self._edited(now, f"{col.label()}: dropped the swap between {a.name} and {b.name}.")

    def split(self, now, column_id, hours):
        """Add a swap at ``hours``: the fraction then in progress becomes two, 'G05a' and 'G05b'."""
        col = self._col(column_id)
        self._check_future(now, hours)
        first = self._first_editable(column_id)
        idx = next((i for i, f in enumerate(col.fractions) if f.start_h + EPS < hours < f.end_h - EPS), None)
        if idx is None or idx < first:
            raise EditError(f"{col.label()}: {fmt_hours(hours)} h isn't inside a fraction still to come.")
        f = col.fractions[idx]
        col.fractions[idx : idx + 1] = [
            Fraction(f"{f.name}a", f.start_h, hours, None),
            Fraction(f"{f.name}b", hours, f.end_h, None),
        ]
        self._edited(
            now,
            f"{col.label()}: added a swap at {fmt_hours(hours)} h "
            f"({f.name} split into {f.name}a and {f.name}b).",
        )

    def _edited(self, now, text):
        self.edits.append({"t": now, "text": text})
        if self.start:
            self.log(now, f"Schedule edited: {text}", kind="edit")

    # -- after the app was closed --

    def touch(self, now, counter=None):
        self.last_seen = now
        if counter is not None:
            self.last_counter = counter

    def reopened(self, now):
        """The app has just opened this running run. Returns how long nobody was watching, in
        seconds (0 if it's under a minute), and remembers it so the first counter reading can
        say whether the pump kept running."""
        if self.status != "running" or not self.last_seen:
            return 0
        gap = now - self.last_seen
        if gap < 60:
            return 0
        self._gap = {"from": self.last_seen, "to": now, "counter": self.last_counter}
        self.log(
            now,
            f"The app was closed from {fmt_when(self.last_seen)} to {fmt_when(now)} "
            f"({fmt_duration(gap)}): nobody was watching the pump.",
            kind="gap",
        )
        return gap

    def _settle_gap(self, now, counter):
        gap, self._gap = self._gap, None
        before = gap["counter"]
        if before is None:
            return
        flow = max((c.flow_ml_min for c in self.columns), default=0) or DEFAULT_FLOW
        expected = flow * (gap["to"] - gap["from"]) / 60.0
        moved = counter - before
        if moved < 0:
            self.log(
                now,
                f"The pump's volume counter went back from {self._num(before)} to {self._num(counter)} "
                "while the app was closed (reset or power cut?).",
                kind="gap-counter",
            )
            return
        if expected > 0 and moved < 0.5 * expected:
            if self.current_pause() is not None:  # already counted: the pause that was open when it closed
                self.log(
                    now,
                    f"While the app was closed the counter moved {self._num(moved)}: the pump stayed paused.",
                    kind="gap-counter",
                )
                return
            self.pauses.append(
                {
                    "start": gap["from"],
                    "end": gap["to"],
                    "reason": "stop",
                    "detail": "the app was closed and the counter hardly moved",
                }
            )
            self.pauses.sort(key=lambda p: p["start"])
            self.log(
                now,
                f"While the app was closed the counter moved {self._num(moved)} "
                f"(expected about {self._num(expected)}): the pump seems to have been stopped. "
                "Counted as a pause.",
                kind="gap-counter",
            )
        else:
            self.log(
                now,
                f"While the app was closed the counter moved {self._num(moved)} "
                f"(expected about {self._num(expected)}): the pump kept running.",
                kind="gap-counter",
            )

    # -- the record --

    @staticmethod
    def _num(value):
        return "?" if value is None else f"{value:.2f}"

    def log_rows(self, now=None):
        """The fraction log, one dict per cartridge (LOG_COLUMNS), oldest first."""
        cols = self.by_id()
        totals = {}
        out = []
        for row in self.rows:
            col = cols.get(row["column"])
            end = row["end_t"]
            live = end is None
            stop = now if live and now else end
            paused = self.paused_minutes(row["start_t"], stop, now) if stop else 0.0
            minutes = ((stop - row["start_t"]) / 60.0 - paused) if stop else 0.0
            flow = col.flow_ml_min if col else 0.0
            est = minutes * flow
            totals[row["column"]] = totals.get(row["column"], 0.0) + est
            bed = col.bed_ml if col else 0.0
            c0, c1 = row["counter_start"], row["counter_end"]
            name = row["fraction"]
            if live and col and 0 <= row["frac"] < len(col.fractions):
                name = col.fractions[row["frac"]].name
            out.append(
                {
                    "Run": self.name,
                    "Column": row["column"],
                    "Material": col.material if col else "",
                    "Channel": col.channel if col else "",
                    "Fraction": name,
                    "Cartridge": row["cartridge"],
                    "Cartridge ID": f"{row['column']}-{name}-{row['cartridge']}",
                    "Start": fmt_stamp(row["start_t"]),
                    "End": "" if live else fmt_stamp(end),
                    "Hours": f"{(stop - row['start_t']) / 3600:.3f}" if stop else "",
                    "Paused (min)": f"{paused:.1f}",
                    "Pump ran (min)": f"{minutes:.1f}",
                    "Est. volume (mL)": f"{est:.1f}",
                    "Pump counter start": "" if c0 is None else f"{c0:.3f}",
                    "Pump counter end": "" if live or c1 is None else f"{c1:.3f}",
                    "Pump counter change": "" if live or c0 is None or c1 is None else f"{c1 - c0:.3f}",
                    "Column total est. (mL)": f"{totals[row['column']]:.1f}",
                    "Bed volumes at end": f"{totals[row['column']] / bed:.1f}" if bed else "",
                    "Placed by": row["placed_by"],
                    "Removed by": row["removed_by"],
                    "Notes": row["notes"],
                    "Status": "on now" if live else "done",
                }
            )
        return out

    def calendar_rows(self, planned_start=None):
        """The visits still to come as dicts, for the calendar table and calendar.csv."""
        if planned_start is not None and not self.start:
            self.planned_start = planned_start
        base = self.start or self.planned_start
        cols = self.by_id()
        out = []
        for n, v in enumerate(self.visits(), start=1):
            t = base + v.time_h * 3600 if base else None
            out.append(
                {
                    "Visit": n,
                    "When": fmt_stamp(t) if t else "",
                    "Day": f"{int(v.time_h // 24)}",
                    "Hours": fmt_hours(v.time_h),
                    "Kind": visit_kind(v),
                    "Columns": ", ".join(v.columns()),
                    "What": visit_text(v, cols),
                    "Flags": ", ".join(when_flags(t)) if t else "",
                }
            )
        return out

    def column_status(self, now):
        """One dict per column for the 'now' table."""
        out = []
        totals = {r["Column"]: r["Column total est. (mL)"] for r in self.log_rows(now)}
        next_by_col = {}
        for v in self.visits():
            for ch in v.changes:
                next_by_col.setdefault(ch.column, (v.time_h, ch))
        for col in self.columns:
            row = self.open_row(col.id) if self.start else None
            nxt = next_by_col.get(col.id)
            item = {"column": col, "row": row, "finished": col.id in self.finished}
            item["total_ml"] = float(totals.get(col.id, 0) or 0)
            item["bv"] = item["total_ml"] / col.bed_ml if col.bed_ml else 0.0
            if row is not None:
                minutes = (now - row["start_t"]) / 60.0 - self.paused_minutes(row["start_t"], now, now)
                item["in_cartridge_ml"] = max(0.0, minutes * col.flow_ml_min)
            else:
                item["in_cartridge_ml"] = 0.0
            item["next"] = (self.at(nxt[0]) if self.start else None, nxt[1]) if nxt else None
            out.append(item)
        return out

    # -- saving --

    def to_dict(self):
        return {
            "format": FORMAT,
            "name": self.name,
            "computer": self.computer,
            "status": self.status,
            "start": self.start,
            "ended": self.ended,
            "limit_ml": self.limit_ml,
            "warn_min": self.warn_min,
            "resume_min": self.resume_min,
            "counter_unit": self.counter_unit,
            "staffed": list(self.staffed) if self.staffed else None,
            "planned_start": self.planned_start,
            "columns": [c.to_dict() for c in self.columns],
            "cursors": self.cursors,
            "finished": self.finished,
            "rows": self.rows,
            "pauses": self.pauses,
            "swap": self.swap,
            "edits": self.edits,
            "last_seen": self.last_seen,
            "last_counter": self.last_counter,
            "last_running": self.last_running,
            "auto_restart": self.auto_restart,
        }

    @classmethod
    def from_dict(cls, data):
        run = cls(
            data.get("name", "Column run"),
            [Column.from_dict(c) for c in data.get("columns", [])],
            limit_ml=data.get("limit_ml", DEFAULT_LIMIT_ML),
            warn_min=data.get("warn_min", DEFAULT_WARN_MIN),
            resume_min=data.get("resume_min", DEFAULT_RESUME_MIN),
            computer=data.get("computer", ""),
            counter_unit=data.get("counter_unit", "mL"),
            staffed=data.get("staffed", DEFAULT_STAFFED),
        )
        run.planned_start = data.get("planned_start")
        run.status = data.get("status", "setup")
        run.start = data.get("start")
        run.ended = data.get("ended")
        run.cursors = {k: dict(v) for k, v in (data.get("cursors") or {}).items()}
        run.finished = list(data.get("finished") or [])
        run.rows = list(data.get("rows") or [])
        run.pauses = list(data.get("pauses") or [])
        run.swap = data.get("swap")
        run.edits = list(data.get("edits") or [])
        run.last_seen = data.get("last_seen")
        run.last_counter = data.get("last_counter")
        run.last_running = data.get("last_running")
        run.auto_restart = bool(data.get("auto_restart", True))
        return run

    def save(self, folder=None):
        """Write run.json (in one step), add new events to events.jsonl and rewrite
        fraction_log.csv and calendar.csv."""
        folder = folder or self.folder
        if not folder:
            return
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        _write_atomic(os.path.join(folder, "run.json"), json.dumps(self.to_dict(), indent=1))
        if self._new_events:
            with open(os.path.join(folder, "events.jsonl"), "a", encoding="utf-8") as f:
                for event in self._new_events:
                    f.write(json.dumps(event) + "\n")
            self._new_events = []
        if self.start:
            _write_csv(os.path.join(folder, "fraction_log.csv"), LOG_COLUMNS, self.log_rows())
        cal = self.calendar_rows()
        if cal:
            _write_csv(os.path.join(folder, "calendar.csv"), list(cal[0]), cal)

    @classmethod
    def load(cls, folder):
        with open(os.path.join(folder, "run.json"), encoding="utf-8") as f:
            run = cls.from_dict(json.load(f))
        run.folder = folder
        run.events = load_events(folder)
        return run


def load_events(folder, limit=500):
    path = os.path.join(folder, "events.jsonl")
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    item = json.loads(line)
                    out.append((float(item["t"]), str(item["text"])))
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        return []
    return out[-limit:]


def _write_atomic(path, text):
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _write_csv(path, header, rows):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=header, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    try:
        _write_atomic(path, buf.getvalue())
    except PermissionError:  # open in Excel: keep going, the next save tries again
        pass
