"""Column runs: several packed columns fed by this pump for days, with cartridge swaps.

The pump feeds several columns at once, one channel each, all on one motor. Each column's
outlet runs through an SPE cartridge. A column's **schedule** splits its run into fractions
(P01, P02, ...): a swap ends one fraction and starts the next. A fraction too long for one
cartridge is collected on several (A, B, ...; they are eluted together later), and the
**cartridge changes** between them go where the plan put them:

- at the times the plan's swap list gives (``fraction_plan_swaps.csv``, see
  :func:`apply_swap_list`), when it was loaded;
- otherwise as the SOP says: split the fraction evenly into the cartridges it needs (the
  schedule CSV's ``cartridges`` column, or enough that none takes more than ``limit_ml``) and
  put each change at the swap time nearest the split. "Swap times" are the times of day at
  which the schedules' swaps fall (08:00, 14:00 and 20:00 in the first run's plan).

Either way no cartridge takes more than ``limit_ml``: a stretch that would gets more changes.

Every swap pauses the motor, so it pauses every column. All the changes due at one time make
one **visit**, done by a person: Start swap (the pump pauses), change the cartridges, Done (the
pump runs again), then weigh the outflow bottles. A pause for anything else (moving the inlet
lines to another container, tightening a fitting) is a **hold**: planned, so no alarm, and it ends
by itself after ``resume_min`` like a swap.

What a run keeps (``Run``, saved as ``run.json`` beside ``events.jsonl`` and
``fraction_log.csv`` in its own folder):

- the columns and their fractions, copied in when the run is set up, so editing the CSV later
  changes nothing;
- one **cartridge row** per cartridge per column: its ID (``C2612-3-P05A``: run ID, column,
  fraction, cartridge letter), start and end, the pump's volume counter at both ends, the
  outflow bottle's mass at both ends, the minutes the pump was paused while it was on, who put
  it on and took it off, and notes;
- every pause of the pump (``pauses``): swaps, holds, and stops that were neither.

Times are seconds since the epoch (``time.time()``). Plan times are hours after the run's start.
No Qt here, so it can be tested on its own.
"""

import copy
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
DEFAULT_LIMIT_ML = 1000.0  # one cartridge takes at most this much (a setting; the SOP's 1 L)
WATER_G_ML = 0.998  # g/mL, to turn an outflow bottle's mass gain into a volume
DEFAULT_FLOW = 0.40  # mL/min per column (the first run's plan v7)
DEFAULT_BED_ML = 3.93  # 10 mm x 50 mm bed
DEFAULT_WARN_MIN = 15.0  # warn this long before a visit is due
DEFAULT_RESUME_MIN = 5.0  # a swap longer than this resumes the pump by itself
DEFAULT_STAFFED = (8, 20)  # cartridge changes the app adds avoid the hours outside this
STOP_ALARM_S = 20.0  # a stop that isn't a swap raises the alarm after this long
SAME_VISIT_H = 0.5 / 60  # changes in the same minute are one visit
SAME_SWAP_S = 120.0  # cartridges that went on within two minutes of each other: the same swap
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
    "Bottle start (g)",
    "Bottle end (g)",
    "Bottle volume (mL)",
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
    cartridges: int | None = None  # how many cartridges the CSV planned for it
    changes: list = field(default_factory=list)  # cartridge changes the swap list put in it (hours)
    # From a per-cartridge plan (parse_cartridge_list): each cartridge's label, the back-ups that
    # go on behind the first one, and ``fixed`` = the plan's changes are all there is (none
    # added by the SOP's rule; the limit's backstop still applies).
    ids: list = field(default_factory=list)
    backups: list = field(default_factory=list)
    fixed: bool = False

    def to_list(self):
        return [
            self.name,
            self.start_h,
            self.end_h,
            self.csv_ml,
            self.cartridges,
            list(self.changes),
            list(self.ids),
            list(self.backups),
            self.fixed,
        ]

    @classmethod
    def from_list(cls, item):
        name, start, end = item[0], float(item[1]), float(item[2])
        ml = item[3] if len(item) > 3 else None
        carts = item[4] if len(item) > 4 else None
        changes = item[5] if len(item) > 5 else None
        return cls(
            str(name),
            start,
            end,
            None if ml is None else float(ml),
            None if carts is None else int(carts),
            [float(h) for h in changes or []],
            [str(x) for x in (item[6] if len(item) > 6 else None) or []],
            [str(x) for x in (item[7] if len(item) > 7 else None) or []],
            bool(item[8]) if len(item) > 8 else False,
        )


def _canon(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


_NAME_KEYS = {"fraction", "fractionid", "name", "id", "label", "sample"}
_START_KEYS = {"start", "starth", "starthour", "starthours", "startelapsedh", "from", "fromh", "t0", "t0h"}
_END_KEYS = {"end", "endh", "endhour", "endhours", "endelapsedh", "to", "toh", "stop", "stoph", "t1", "t1h"}
_START_MIN_KEYS = {"startmin", "startminute", "startminutes", "frommin"}
_END_MIN_KEYS = {"endmin", "endminute", "endminutes", "tomin"}
_ELAPSED_KEYS = {"elapsed", "elapsedh", "elapsedhours", "hours", "hoursh", "time", "timeh"}
_VOLUME_KEYS = {"volume", "volumeml", "vol", "volml", "plannedvolume", "plannedvolumeml", "plannedml"}
_CARTRIDGE_KEYS = {"cartridges", "cartridge", "ncartridges", "cartridgecount", "carts"}
_SWAP_HOUR_KEYS = {"hour", "hours", "h", "timeh", "elapsedh"}
_SWAP_MINUTE_KEYS = {"minute", "minutes", "min", "timemin", "elapsedmin"}
_SWAP_ACTION_KEYS = {"actions", "action", "what", "swaps"}
# A per-cartridge plan (v15_cartridges.csv, fraction_plan_cartridges.csv)
_CART_COLUMN_KEYS = {"column", "col", "columnid"}
_CART_ID_KEYS = {"cartridgeid", "cartid"}
_CART_SAMPLE_KEYS = {"sample", "fraction", "fractionid"}
_CART_ON_KEYS = {"onh", "starth", "onhour", "onhours"}
_CART_OFF_KEYS = {"offh", "endh", "offhour", "offhours"}
_CART_ML_KEYS = {"ml", "volumeml", "volml", "plannedml"}
_CART_BACKUP_KEYS = {"backup", "isbackup", "backupcartridge"}
_CART_MEDIA_KEYS = {"media", "material"}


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


def _csv_rows(text, name):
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
        raise ScheduleError(f"{name} needs a header row and at least one row below it.")
    return [_canon(h) for h in rows[0]], rows[1:]


def _finder(header):
    def find(keys):
        for i, h in enumerate(header):
            if h in keys:
                return i
        return None

    return find


def parse_schedule(text, name="schedule"):
    """Fractions from a schedule CSV: a fraction name, its start and end in hours after the run
    starts (start_h and end_h; or start_min and end_min; or one "elapsed" column like
    ``12–24``), and optionally its planned volume in mL and how many cartridges it takes.
    Raises ScheduleError saying what's wrong."""
    header, body = _csv_rows(text, name)
    find = _finder(header)
    i_name, i_start, i_end = find(_NAME_KEYS), find(_START_KEYS), find(_END_KEYS)
    i_start_min, i_end_min = find(_START_MIN_KEYS), find(_END_MIN_KEYS)
    i_elapsed, i_vol, i_cart = find(_ELAPSED_KEYS), find(_VOLUME_KEYS), find(_CARTRIDGE_KEYS)
    if i_name is None:
        raise ScheduleError(f"{name}: no fraction column (a column called fraction or name).")
    hours = i_start is not None and i_end is not None
    minutes = i_start_min is not None and i_end_min is not None
    if not hours and not minutes and i_elapsed is None:
        raise ScheduleError(
            f"{name}: no times. Give start and end columns in hours (start_h, end_h) or minutes "
            "(start_min, end_min), or one elapsed column like 12-24."
        )
    fractions = []
    for line, row in enumerate(body, start=2):
        row = row + [""] * (len(header) - len(row))
        label = row[i_name].strip()
        if not label:
            continue
        try:
            if hours and row[i_start].strip():
                start, end = _number(row[i_start]), _number(row[i_end])
            elif minutes and row[i_start_min].strip():
                start, end = _number(row[i_start_min]) / 60.0, _number(row[i_end_min]) / 60.0
            else:
                start, end = _range(row[i_elapsed])
        except (ValueError, IndexError, TypeError) as e:
            raise ScheduleError(f"{name}, line {line} ({label}): can't read the times.") from e
        ml = None
        if i_vol is not None and row[i_vol].strip():
            try:
                ml = _number(row[i_vol])
            except ValueError:
                ml = None
        carts = None
        if i_cart is not None and row[i_cart].strip():
            try:
                carts = max(1, int(round(_number(row[i_cart]))))
            except ValueError:
                carts = None
        fractions.append(Fraction(label, start, end, ml, carts))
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


# --- A per-cartridge plan (v15_cartridges.csv) -------------------------------------------------


def is_cartridge_list(text):
    """True if ``text`` is a plan with one row per cartridge: a column, a cartridge ID and its on
    and off times in hours."""
    try:
        header, _ = _csv_rows(text, "file")
    except ScheduleError:
        return False
    find = _finder(header)
    keys = (_CART_COLUMN_KEYS, _CART_ID_KEYS, _CART_ON_KEYS, _CART_OFF_KEYS, _CART_SAMPLE_KEYS)
    return all(find(k) is not None for k in keys)


def _truthy(text):
    return str(text).strip().lower() in ("true", "yes", "y", "1", "x", "back-up", "backup")


def parse_cartridge_list(text, name="cartridges"):
    """``{column id: (material, [Fraction])}`` from a plan with one row per cartridge. A fraction
    is the rows of one sample; its cartridges (not the back-ups) give its changes and IDs, its
    back-ups are named in the Put on list with its first cartridge. Raises ScheduleError."""
    header, body = _csv_rows(text, name)
    find = _finder(header)
    i_col, i_id, i_sample = find(_CART_COLUMN_KEYS), find(_CART_ID_KEYS), find(_CART_SAMPLE_KEYS)
    i_on, i_off, i_ml = find(_CART_ON_KEYS), find(_CART_OFF_KEYS), find(_CART_ML_KEYS)
    i_back, i_media = find(_CART_BACKUP_KEYS), find(_CART_MEDIA_KEYS)
    if None in (i_col, i_id, i_sample, i_on, i_off):
        raise ScheduleError(f"{name}: needs column, sample, cartridge_id, on_h and off_h columns.")
    columns = {}
    for line, row in enumerate(body, start=2):
        row = row + [""] * (len(header) - len(row))
        cid, sample, cart = row[i_col].strip(), row[i_sample].strip(), row[i_id].strip()
        if not (cid and sample and cart):
            continue
        cid = re.sub(r"\.0+$", "", cid)  # "1.0" from a spreadsheet is column 1
        try:
            on, off = _number(row[i_on]), _number(row[i_off])
            ml = _number(row[i_ml]) if i_ml is not None and row[i_ml].strip() else None
        except ValueError:
            raise ScheduleError(f"{name}, line {line} ({cart}): can't read the times.") from None
        backup = i_back is not None and _truthy(row[i_back])
        media = row[i_media].strip() if i_media is not None else ""
        columns.setdefault(cid, {"media": media, "samples": {}})
        columns[cid]["samples"].setdefault(sample, []).append((on, off, ml, cart, backup))
    if not columns:
        raise ScheduleError(f"{name} has no cartridges.")
    out = {}
    for cid, data in columns.items():
        fractions = []
        for sample, carts in sorted(data["samples"].items(), key=lambda kv: min(c[0] for c in kv[1])):
            fronts = sorted((c for c in carts if not c[4]), key=lambda c: c[0])
            backs = [c[3] for c in sorted(carts, key=lambda c: c[0]) if c[4]]
            if not fronts:
                raise ScheduleError(f"{name}: column {cid}, {sample} has only back-up cartridges.")
            vols = [c[2] for c in fronts]
            fractions.append(
                Fraction(
                    sample,
                    min(c[0] for c in fronts),
                    max(c[1] for c in fronts),
                    sum(vols) if all(v is not None for v in vols) else None,
                    len(fronts),
                    [c[0] for c in fronts[1:]],
                    [c[3] for c in fronts],
                    backs,
                    True,
                )
            )
        check_fractions(fractions, f"{name} (column {cid})")
        out[cid] = (data["media"], fractions)
    return out


def largest_cartridge_ml(fractions, flow_ml_min):
    """The most any one planned cartridge of these fractions takes at this flow (mL)."""
    most = 0.0
    for f in fractions:
        edges = [f.start_h, *sorted(f.changes), f.end_h]
        for a, b in zip(edges, edges[1:], strict=False):
            most = max(most, (b - a) * 60.0 * flow_ml_min)
    return most


# --- The swap list (fraction_plan_swaps.csv) -----------------------------------------------


@dataclass
class SwapAction:
    label: str  # who it's for, as the list says: "iPP", "both carbons"
    old: str  # "P01", or "C02A" for a cartridge change
    new: str  # "P02", or "C02B"
    cartridge: bool  # a cartridge change inside a fraction


@dataclass
class SwapItem:
    hours: float
    actions: list  # list[SwapAction]


def is_swap_list(text):
    """True if ``text`` looks like a swap list (a time column and an actions column) rather
    than a schedule."""
    try:
        header, _ = _csv_rows(text, "file")
    except ScheduleError:
        return False
    find = _finder(header)
    timed = find(_SWAP_HOUR_KEYS) is not None or find(_SWAP_MINUTE_KEYS) is not None
    return timed and find(_SWAP_ACTION_KEYS) is not None and find(_NAME_KEYS) is None


def _action(text):
    text = text.strip()
    cartridge = bool(re.search(r"\(\s*cartridge change\s*\)\s*$", text, re.IGNORECASE))
    text = re.sub(r"\(\s*cartridge change\s*\)\s*$", "", text, flags=re.IGNORECASE).strip()
    parts = re.split(r"\s*(?:->|→)\s*", text, maxsplit=1)
    if len(parts) != 2 or not parts[1].strip():
        raise ValueError(text)
    left = parts[0].rsplit(None, 1)
    label, old = (left[0], left[1]) if len(left) == 2 else ("", left[0])
    return SwapAction(label.strip(), old.strip(), parts[1].strip(), cartridge)


def parse_swap_list(text, name="swap list"):
    """Pump pauses from a swap list: a time (``hour``, or ``minute``) and what happens then
    (``actions``: "iPP P01->P02; both carbons C02A->C02B (cartridge change)")."""
    header, body = _csv_rows(text, name)
    find = _finder(header)
    i_hour, i_min, i_act = find(_SWAP_HOUR_KEYS), find(_SWAP_MINUTE_KEYS), find(_SWAP_ACTION_KEYS)
    if i_act is None or (i_hour is None and i_min is None):
        raise ScheduleError(f"{name}: a swap list needs an hour (or minute) column and an actions column.")
    items = []
    for line, row in enumerate(body, start=2):
        row = row + [""] * (len(header) - len(row))
        if not row[i_act].strip():
            continue
        try:
            hours = _number(row[i_hour]) if i_hour is not None else _number(row[i_min]) / 60.0
            actions = [_action(a) for a in row[i_act].split(";") if a.strip()]
        except (ValueError, IndexError) as e:
            raise ScheduleError(f"{name}, line {line}: can't read it ({row[i_act].strip()[:60]}).") from e
        items.append(SwapItem(hours, actions))
    if not items:
        raise ScheduleError(f"{name} has no swaps.")
    return items


def load_swap_list(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    return parse_swap_list(text, os.path.splitext(os.path.basename(path))[0])


def _owners(schedules):
    owners = {}
    for sname, fractions in schedules.items():
        for i, f in enumerate(fractions):
            owners.setdefault(f.name, []).append((sname, i))
    return owners


def _match(owners, label, fraction):
    """The (schedule, index) places a swap-list action means: by fraction name, narrowed by the
    words of its label ("iPP", "carbons") when two schedules have that name."""
    hits = owners.get(fraction, [])
    if len(hits) > 1:
        words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", label)]
        words = [w for w in words if w not in ("both", "all", "and")]
        narrowed = [h for h in hits if any(w in h[0].lower() for w in words)]
        hits = narrowed or hits
    return hits


def apply_swap_list(items, schedules):
    """Put the swap list's cartridge changes in the schedules' fractions (``Fraction.changes``),
    replacing any from an earlier list, and check its swaps against the schedules.
    ``schedules`` maps a name to its fractions, changed in place. Returns (cartridge changes
    put in, problems as sentences)."""
    owners = _owners(schedules)
    problems = []
    pins = {}
    for item in items:
        when = f"{fmt_hours(item.hours)} h"
        for act in item.actions:
            if act.cartridge:
                fraction = act.old[:-1] if len(act.old) > 1 and act.old[-1].isupper() else act.old
                hits = _match(owners, act.label, fraction)
                if not hits:
                    problems.append(
                        f"{when}: no schedule has the fraction {fraction} ({act.old} → {act.new})."
                    )
                for sname, i in hits:
                    f = schedules[sname][i]
                    if f.start_h + EPS < item.hours < f.end_h - EPS:
                        pins.setdefault((sname, i), set()).add(item.hours)
                    else:
                        problems.append(
                            f"{when}: the cartridge change {act.old} → {act.new} isn't inside {fraction} "
                            f"({fmt_hours(f.start_h)} to {fmt_hours(f.end_h)} h in {sname})."
                        )
                continue
            hits = _match(owners, act.label, act.old)
            if not hits:
                problems.append(f"{when}: no schedule has the fraction {act.old} ({act.old} → {act.new}).")
            for sname, i in hits:
                fractions = schedules[sname]
                f = fractions[i]
                nxt = fractions[i + 1].name if i + 1 < len(fractions) else None
                if abs(f.end_h - item.hours) > 1e-3 or nxt != act.new:
                    then = f"; {nxt or 'nothing'} follows it" if nxt != act.new else ""
                    problems.append(
                        f"{when}: the list has {act.old} → {act.new}, but {sname} ends {act.old} at "
                        f"{fmt_hours(f.end_h)} h{then}."
                    )
    for fractions in schedules.values():
        for f in fractions:
            f.changes = []
    count = 0
    for (sname, i), hours in pins.items():
        f = schedules[sname][i]
        f.changes = sorted(hours)
        count += len(f.changes)
    return count, problems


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


def cart_letter(number):
    """Cartridge 1, 2, 3 of a fraction is A, B, C (as on the labels)."""
    return chr(ord("A") + number - 1) if 1 <= number <= 26 else str(number)


def _swap_offsets(columns):
    """The times of day at which the schedules' swaps fall, as minutes after the run's start
    time of day (0 to 1439). Cartridge changes the app places go at these times."""
    return sorted({_minute(f.end_h) % 1440 for col in columns for f in col.fractions})


def _swap_times_near(ideal, low, high, offsets, tolerance):
    """The minutes strictly between ``low`` and ``high`` that fall at one of ``offsets`` (times
    of day) within ``tolerance`` of ``ideal``, nearest first (the earlier on a tie)."""
    found = []
    for day in range(int(low // 1440), int(high // 1440) + 1):
        for off in offsets:
            t = day * 1440 + off
            if low < t < high and abs(t - ideal) <= tolerance + 1e-9:
                found.append((abs(t - ideal), t))
    return [t for _, t in sorted(found)]


def _cartridges_needed(col, frac, limit_ml):
    ml = (frac.end_h - frac.start_h) * 60.0 * col.flow_ml_min
    return max(1, math.ceil(ml / limit_ml - 1e-9)) if limit_ml > 0 else 1


EXTRA_CARTRIDGES_FOR_DAYTIME = 2  # a fraction may take this many more to keep its changes off the night


def _split(n, a, b, cap, offsets, start, staffed):
    """``n`` cartridges from minute ``a`` to ``b``: the changes, each at the swap time nearest
    an even split of what's left, or at the split itself (moved into the staffed hours if it
    can be) when no swap time is near. No cartridge takes more than ``cap`` minutes."""
    points, low = [], a

    def fits(t, k):
        return low < t < b and t - low <= cap and b - t <= cap * (n - k)

    for k in range(1, n):
        # The plan's split point first (k/n of the way), then, if a change before this one
        # moved too far for it, an even split of what's left.
        left = n - k + 1  # cartridges still to place, this one included
        fixed, rest = a + (b - a) * k / n, low + (b - low) / left
        t = next((x for x in _swap_times_near(fixed, low, b, offsets, (b - a) / (2 * n)) if fits(x, k)), None)
        if t is None:
            near = _swap_times_near(rest, low, b, offsets, (b - low) / (2 * left))
            t = next((x for x in near if fits(x, k)), None)
        ideal = fixed if fits(int(round(fixed)), k) else rest
        if t is None:
            t = int(round(ideal))
            moves = [
                x
                for x in _staffed_both(t, start, staffed)
                if fits(x, k) and x - low >= MIN_STAFFED_CARTRIDGE_MIN
            ]
            if moves:
                t = min(moves, key=lambda x: (abs(x - t), x))
        if low < t < b:
            points.append(t)
            low = t
    return points


def _planned_points(col, frac, limit_ml, cap, offsets, start, staffed):
    """Minutes (after the run's start) of the cartridge changes planned inside ``frac``: the
    swap list's, or the SOP's rule (``_split``) with the cartridges it needs (the CSV's count,
    or enough for the limit). If that puts a change outside the staffed hours, up to
    EXTRA_CARTRIDGES_FOR_DAYTIME more cartridges are tried, and the first count that keeps
    every change in them is used."""
    a, b = _minute(frac.start_h), _minute(frac.end_h)
    if frac.changes or frac.fixed:
        return sorted({m for m in (_minute(h) for h in frac.changes) if a < m < b})
    n = max(_cartridges_needed(col, frac, limit_ml), int(frac.cartridges or 1))
    points = _split(n, a, b, cap, offsets, start, staffed)
    if not any(_staffed_both(p, start, staffed) for p in points):
        return points
    for more in range(1, EXTRA_CARTRIDGES_FOR_DAYTIME + 1):
        tried = _split(n + more, a, b, cap, offsets, start, staffed)
        if not any(_staffed_both(p, start, staffed) for p in tried):
            return tried
    return points


def _fill(c, end, cap, times, start, staffed):
    """Changes the limit still needs between minute ``c`` (a cartridge goes on) and ``end``:
    at a change already planned in the second half of the cartridge's life, at an earlier one
    if the rest then fits, in the staffed hours before the cartridge is full, or when it is."""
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
    return inner


def _staffed_both(minute, start, staffed):
    """For a minute outside the staffed hours: the end of the staffed hours before it and their
    start after it (minutes after ``start``). Empty if it's inside them or there are none."""
    if start is None or not staffed:
        return []
    first, last = staffed
    if first <= 0 and last >= 24:
        return []
    dt = datetime.fromtimestamp(start + minute * 60)
    of_day = dt.hour * 60 + dt.minute
    if first * 60 <= of_day <= last * 60:
        return []
    back = of_day - last * 60 if of_day > last * 60 else of_day + (24 - last) * 60
    ahead = first * 60 - of_day if of_day < first * 60 else 24 * 60 - of_day + first * 60
    return [minute - back, minute + ahead]


def plan_changes(columns, limit_ml, cursors=None, finished=(), start=None, staffed=None):
    """Every change still to come, sorted by time.

    ``cursors`` gives each column's position: ``{id: (fraction index, cartridge number,
    cartridge start in hours)}``; a column without one starts at its first fraction. Columns in
    ``finished`` have nothing left. ``start`` is the epoch of hour 0 (for the staffed hours,
    ``(from_hour, to_hour)``).

    Cartridge changes come from the swap list or the SOP's rule (``_planned_points``); the
    current fraction keeps those still to come by count, so a change done early or late isn't
    done twice. Any stretch that would still take more than ``limit_ml`` gets more changes
    (``_fill``). Times are worked in whole minutes."""
    cursors = cursors or {}
    active = [c for c in columns if c.id not in finished and c.fractions]
    offsets = _swap_offsets(columns)

    def cap_of(col):  # minutes one cartridge lasts
        return max(1, math.floor(limit_ml / col.flow_ml_min + 1e-9)) if col.flow_ml_min > 0 else 10**9

    planned, times = {}, set()
    for col in active:
        index = cursors.get(col.id, (0, 1, 0.0))[0]
        for i in range(index, len(col.fractions)):
            f = col.fractions[i]
            planned[(col.id, i)] = _planned_points(col, f, limit_ml, cap_of(col), offsets, start, staffed)
            times.add(_minute(f.end_h))
            times.update(planned[(col.id, i)])
    changes = []
    for col in active:
        index, cart_no, cart_start = cursors.get(col.id, (0, 1, 0.0))
        cap = cap_of(col)
        for i in range(index, len(col.fractions)):
            frac = col.fractions[i]
            end = _minute(frac.end_h)
            first = i == index
            c = _minute(cart_start) if first else _minute(frac.start_h)
            n = cart_no if first else 1
            points = planned[(col.id, i)]
            if first:
                points = [p for p in points[cart_no - 1 :] if p > c]
            marks = []
            for p in [*points, end]:
                marks.extend(_fill(c, p, cap, times, start, staffed))
                if p != end:
                    marks.append(p)
                c = p
            total = n - 1 + len(marks) + 1
            for k, t in enumerate(marks):
                changes.append(Change(col.id, "cartridge", t / 60, i, n + k, total))
            last = i == len(col.fractions) - 1
            changes.append(
                Change(col.id, "end" if last else "fraction", frac.end_h, i, n + len(marks), total)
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
    """'3 (iPP gel): P05 → P06', '1 (CCF400): C02A → C02B (cartridge change)',
    '3 (iPP gel): P19 ends: last cartridge off, column finished'."""
    col = columns_by_id[ch.column]
    who = col.label()
    frac = col.fractions[ch.fraction].name
    if ch.kind == "fraction":
        nxt = col.fractions[ch.fraction + 1].name
        return f"{who}: {frac} → {nxt}"
    if ch.kind == "cartridge":
        off, on = cart_letter(ch.cartridge), cart_letter(ch.cartridge + 1)
        return f"{who}: {frac}{off} → {frac}{on} (cartridge change)"
    return f"{who}: {frac} ends: last cartridge off, column finished"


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
        run_id="",
    ):
        self.name = name
        self.run_id = run_id  # the cartridge labels' prefix (C2612)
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
        self.hold = None  # a pause for something else in progress: {"started", "who", "reason"}
        self.weigh_bottles = True  # ask for the outflow bottles' masses after each swap
        self.weigh = None  # bottles still to weigh after a swap: {"t", "columns"}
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

    def begin(self, now, counter, who="", t0=None, bottles=None):
        """Start the run. ``t0`` (time zero, when influent reaches the beds) may be a little
        before or after ``now``. ``bottles`` gives each column's outflow bottle mass (g) at the
        start, if weighed."""
        problems = self.check()
        if problems:
            raise ValueError(" ".join(problems))
        self.start = t0 if t0 is not None else now
        self.status = "running"
        bottles = bottles or {}
        for col in self.columns:
            self.cursors[col.id] = {"frac": 0, "cart": 1, "since": self.start}
            self._open_row(col, 0, 1, self.start, counter, who)
            if bottles.get(col.id) is not None:
                self.rows[-1]["bottle_start"] = float(bottles[col.id])
        self.last_seen, self.last_counter = now, counter
        late = ""
        if t0 is not None and t0 - now > 60:
            late = f" (time zero {fmt_stamp(self.start)}, in {fmt_duration(t0 - now)})"
        elif t0 is not None and now - t0 > 60:
            late = f" (start time set to {fmt_stamp(self.start)})"
        self.log(now, f"Run started{late}. Counter {self._num(counter)} {self.counter_unit}.", kind="start")

    def end(self, now, counter, who="", why="Run ended."):
        if self.status != "running":
            return
        self.hold = None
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
                # the label's ID, fixed when it goes on (a later edit can rename the fraction)
                "cart_id": self.cart_id(col, frac, cart),
                "bottle_start": None,  # the outflow bottle's mass (g) when this cartridge went on
                "bottle_start_t": None,  # when it was weighed (None: at the cartridge's start)
                "bottle_end": None,
                "bottle_end_t": None,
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
                reason = "swap" if self.swap else "hold" if self.hold else "stop"
                why = "no answer from the pump (remote mode)" if not link_ok else self._why(ok, head_open)
                if reason == "hold":
                    why = self.hold["reason"]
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
        elif not running and not self.swap and not self.hold:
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
            if self.hold and self.hold_overrun(now) and self._stopped_since is not None:
                started = fmt_when(self.hold["started"])
                return (
                    f"The pause for “{self.hold['reason']}” started at {started} and the pump is still "
                    "paused. Start the pump."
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
        if self.hold:
            raise ValueError(f"The pump is paused for “{self.hold['reason']}”: resume it first.")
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
        if self.weigh_bottles:
            self.weigh = {"t": now, "columns": [c.id for c in self.columns if c.id in per_col]}
        if len(self.finished) >= len(self.columns):
            self.end(now, counter, who, "All columns finished: run ended.")

    # -- a swap's real clock time --

    def _prev_row(self, index):
        """The row of the same column just before row ``index`` (the cartridge it replaced)."""
        cid = self.rows[index]["column"]
        return next((j for j in range(index - 1, -1, -1) if self.rows[j]["column"] == cid), None)

    def swap_group(self, index):
        """The swap that put on cartridge row ``index``: ``[(on, off), ...]``, one pair of row
        indexes per column whose cartridge went on within two minutes of it. Empty for a
        column's first cartridge (it went on when the run started)."""
        t = self.rows[index]["start_t"]
        group = []
        for i, row in enumerate(self.rows):
            if abs(row["start_t"] - t) <= SAME_SWAP_S:
                j = self._prev_row(i)
                if j is not None and self.rows[j]["end_t"] is not None:
                    group.append((i, j))
        return group

    def fix_swap_time(self, now, index, off_t, on_t, column_ids=None, who="", late=False):
        """Set the real clock times of the swap that put on row ``index``, when Start swap or
        Done was pressed late (or later than the swap): the cartridges that came off end at
        ``off_t`` and the new ones start at ``on_t``. ``column_ids`` keeps it to some of that
        swap's columns. The pump counter values stay as they were read when the buttons were
        pressed. Returns how many columns changed; raises EditError if the times don't fit."""
        if not self.start:
            raise EditError("The run hasn't started.")
        if self.swap:
            raise EditError("Finish the swap in progress first.")
        if not 0 <= index < len(self.rows):
            raise EditError("Pick the row of a cartridge that went on in that swap.")
        group = self.swap_group(index)
        if column_ids is not None:
            group = [(i, j) for i, j in group if self.rows[i]["column"] in column_ids]
        if not group:
            raise EditError(
                "That cartridge went on when the run started, not in a swap: there is no swap time to fix."
            )
        if on_t < off_t:
            raise EditError("The new cartridges can't go on before the old ones came off.")
        if on_t > now + 60:
            raise EditError("That time hasn't come yet.")
        cols = self.by_id()
        for i, j in group:
            new, old = self.rows[i], self.rows[j]
            label = cols[new["column"]].label() if new["column"] in cols else new["column"]
            if off_t <= old["start_t"]:
                raise EditError(
                    f"{label}: the cartridge that came off went on at {fmt_stamp(old['start_t'])}: "
                    "pick a later time."
                )
            if new["end_t"] is not None and on_t >= new["end_t"]:
                raise EditError(
                    f"{label}: the new cartridge came off again at {fmt_stamp(new['end_t'])}: "
                    "pick an earlier time."
                )
        was_off = self.rows[group[0][1]]["end_t"]
        was_on = self.rows[group[0][0]]["start_t"]
        if late:  # record_past_swap: no button was pressed, so nothing was recorded before
            note = (
                f"swap done without the buttons, recorded {fmt_stamp(now)}: off {fmt_stamp(off_t)}, "
                f"on {fmt_stamp(on_t)}; pump counter as read then"
            )
        else:
            note = (
                f"swap time fixed ({fmt_stamp(now)}): off {fmt_stamp(off_t)}, on {fmt_stamp(on_t)}; "
                f"recorded as {fmt_stamp(was_off)} / {fmt_stamp(was_on)}, pump counter as read then"
            )
        labels = []
        for i, j in group:
            new, old = self.rows[i], self.rows[j]
            old["end_t"] = off_t
            old["paused_min"] = self.paused_minutes(old["start_t"], off_t)
            old["notes"] = f"{old['notes']}; {note}" if old["notes"] else note
            new["start_t"] = on_t
            if new["end_t"] is not None:
                new["paused_min"] = self.paused_minutes(on_t, new["end_t"])
            new["notes"] = f"{new['notes']}; {note}" if new["notes"] else note
            cur = self.cursors.get(new["column"])
            if cur is not None and self.open_row(new["column"]) is new:
                cur["since"] = on_t
            labels.append(cols[new["column"]].label() if new["column"] in cols else new["column"])
        by = f" by {who}" if who else ""
        if late:
            text = (
                f"Swap recorded afterwards ({', '.join(labels)}): off {fmt_stamp(off_t)}, "
                f"on {fmt_stamp(on_t)}{by}."
            )
        else:
            text = (
                f"Swap recorded at {fmt_stamp(was_on)} ({', '.join(labels)}) set to off "
                f"{fmt_stamp(off_t)}, on {fmt_stamp(on_t)}{by}."
            )
            self.log(now, f"Swap time fixed: {text}", kind="swap-time")
        self.edits.append({"t": now, "text": text})
        return len(group)

    def record_past_swap(self, now, counter, off_t, on_t, who=""):
        """A swap done without pressing Start swap and Done: record the visit due now as done,
        the old cartridges off at ``off_t`` and the new ones on at ``on_t``. Nothing is sent to
        the pump. Raises ValueError (EditError for times that don't fit) and then changes
        nothing."""
        if self.status != "running":
            raise ValueError("No run is going.")
        if self.swap or self.hold:
            raise ValueError("A swap or a pause is already going.")
        if on_t < off_t:
            raise EditError("The new cartridges can't go on before the old ones came off.")
        if on_t > now + 60:
            raise EditError("That time hasn't come yet.")
        changes = self.due_changes(now)
        if not changes:
            raise ValueError("Nothing is left to swap.")
        for cid in {ch.column for ch in changes}:
            row = self.open_row(cid)
            if row is not None and off_t <= row["start_t"]:
                raise EditError(
                    f"{self.by_id()[cid].label()}: the cartridge on it went on at "
                    f"{fmt_stamp(row['start_t'])}: pick a later time."
                )
        saved = (
            copy.deepcopy(self.rows),
            copy.deepcopy(self.cursors),
            list(self.finished),
            self.weigh,
            self.status,
            self.ended,
        )
        n_events = (len(self.events), len(self._new_events))
        self.begin_swap(now, counter, who)
        self.swap["paused_at"] = None
        self.finish_swap(now, counter, who)
        self.weigh = None
        new = [i for i, r in enumerate(self.rows) if r["start_t"] == now and self._prev_row(i) is not None]
        for r in self.rows:  # columns that finished in this swap: no new cartridge to fix
            if r["end_t"] == now and not any(
                x["column"] == r["column"] and x["start_t"] == now for x in self.rows
            ):
                r["end_t"] = off_t
                r["paused_min"] = self.paused_minutes(r["start_t"], off_t)
        try:
            if new:
                self.fix_swap_time(now, new[0], off_t, on_t, who=who, late=True)
        except EditError:
            self.rows, self.cursors, self.finished, self.weigh, self.status, self.ended = saved
            del self.events[n_events[0] :]
            del self._new_events[n_events[1] :]
            raise
        self.log(
            now,
            f"Swap recorded afterwards{' by ' + who if who else ''}: done {fmt_stamp(off_t)} to "
            f"{fmt_stamp(on_t)}, without Start swap and Done.",
            kind="swap-late",
        )

    # -- pauses for something else --

    def begin_hold(self, now, who="", reason=""):
        """A planned pause that isn't a swap (moving the inlet lines to another container,
        tightening a fitting): no alarm, and no cartridge changes."""
        if self.status != "running":
            raise ValueError("No run is going.")
        if self.swap:
            raise ValueError("A swap is in progress: finish it first.")
        if self.hold:
            raise ValueError("The pump is already paused.")
        reason = reason.strip() or "something else"
        self.hold = {"started": now, "who": who, "reason": reason}
        pause = self.current_pause()
        if pause and pause["reason"] == "stop":
            pause["reason"], pause["detail"] = "hold", reason
        if self._problem and self._problem[0] == "stopped":
            self._problem = None
        self.log(now, f"Paused for {reason}{' by ' + who if who else ''}.", kind="hold-start")

    def hold_overrun(self, now):
        return bool(self.hold) and now - self.hold["started"] >= self.resume_min * 60

    def end_hold(self, now, auto=False):
        if not self.hold:
            return
        hold, self.hold = self.hold, None
        took = fmt_duration(now - hold["started"])
        how = "the pump resumed by itself" if auto else "resumed"
        self.log(now, f"Pause for {hold['reason']} over after {took} ({how}).", kind="hold-done", auto=auto)

    # -- outflow bottles --

    def record_bottles(self, now, masses):
        """The outflow bottles weighed after a swap: ``{column id: (mass g, emptied to g or
        None)}``. The mass closes the cartridge that came off; the new cartridge starts from it
        (or from the emptied bottle's mass)."""
        said = []
        for cid, (mass, emptied) in masses.items():
            if mass is None:
                continue
            closed = next(
                (r for r in reversed(self.rows) if r["column"] == cid and r["end_t"] is not None), None
            )
            if closed is not None:
                closed["bottle_end"], closed["bottle_end_t"] = float(mass), now
            row = self.open_row(cid)
            if row is not None:
                row["bottle_start"] = float(emptied if emptied is not None else mass)
                row["bottle_start_t"] = now
            emptied_text = f" (emptied to {emptied:.2f} g)" if emptied is not None else ""
            said.append(f"{cid} {mass:.2f} g{emptied_text}")
        self.weigh = None
        if said:
            self.log(now, "Outflow bottles: " + ", ".join(said) + ".", kind="bottles")

    def skip_bottles(self, now):
        if self.weigh:
            self.weigh = None
            self.log(now, "Outflow bottles not weighed after that swap.", kind="bottles-skip")

    def _last_row(self, column_id):
        return next((r for r in reversed(self.rows) if r["column"] == column_id), None)

    def _run_minutes(self, a, b):
        return max(0.0, (b - a) / 60.0 - self.paused_minutes(a, b))

    def bottle_ml(self, row, col):
        """The volume through a cartridge from its outflow bottle's mass gain, corrected for the
        minutes the pump ran between the cartridge's start or end and the weighings. None
        until both masses are in."""
        b0, b1 = row.get("bottle_start"), row.get("bottle_end")
        if b0 is None or b1 is None or col is None:
            return None
        ml = (b1 - b0) / WATER_G_ML
        t1, t0 = row.get("bottle_end_t"), row.get("bottle_start_t")
        # After a column's last cartridge its line is stopped or clamped: nothing more drips in.
        last = col.id in self.finished and row is self._last_row(col.id)
        if t1 and row["end_t"] and t1 > row["end_t"] and not last:
            ml -= col.flow_ml_min * self._run_minutes(row["end_t"], t1)
        if t0 and t0 > row["start_t"]:
            ml += col.flow_ml_min * self._run_minutes(row["start_t"], t0)
        return ml

    # -- cartridge IDs --

    def cartridge_id(self, column_id, fraction, number, single=False):
        """'C2612-3-P05B': run ID, column, fraction, cartridge letter (as the SOP labels them);
        'C2612-3-P05' for a fraction that takes one cartridge (``single``)."""
        prefix = f"{self.run_id}-" if self.run_id else ""
        return f"{prefix}{column_id}-{fraction}{'' if single else cart_letter(number)}"

    def planned_cartridges(self, col, frac):
        """How many cartridges fraction ``frac`` of ``col`` takes, as planned now."""
        f = col.fractions[frac]
        cursors = self._cursors_h() if self.start else {}
        cursors[col.id] = (frac, 1, f.start_h)
        start = self.start or self.planned_start
        for ch in plan_changes(self.columns, self.limit_ml, cursors, self.finished, start, self.staffed):
            if ch.column == col.id and ch.fraction == frac:
                return ch.cartridges
            if ch.column == col.id and ch.fraction > frac:
                break
        return 1

    def cart_id(self, col, frac, cart):
        """The label of cartridge ``cart`` of fraction ``frac``: the plan's own when it names its
        cartridges, else the SOP's (with no letter when the fraction takes just one)."""
        f = col.fractions[frac]
        if 1 <= cart <= len(f.ids):
            return f.ids[cart - 1]
        single = cart == 1 and not f.ids and self.planned_cartridges(col, frac) == 1
        return self.cartridge_id(col.id, f.name, cart, single)

    def put_on(self, changes):
        """The IDs of the cartridges a swap puts on (one per column still going)."""
        per_col = {}
        for ch in changes:
            ch = ch if isinstance(ch, Change) else Change(**ch)
            per_col.setdefault(ch.column, []).append(ch)
        out = []
        for col in self.columns:
            chs = per_col.get(col.id)
            if not chs or col.id in self.finished:
                continue
            cur = self.cursors.get(col.id, {"frac": 0, "cart": 1})
            ends = sum(1 for ch in chs if ch.kind in ("fraction", "end"))
            if any(ch.kind == "end" for ch in chs) or cur["frac"] + ends >= len(col.fractions):
                continue
            frac, cart = (cur["frac"] + ends, 1) if ends else (cur["frac"], cur["cart"] + 1)
            out.append(self.cart_id(col, frac, cart))
            if cart == 1:
                out.extend(f"{b} (back-up behind it)" for b in col.fractions[frac].backups)
        return out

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
            f = col.fractions[idx]
            f.end_h = new_h
            f.changes = [h for h in f.changes if h < new_h - EPS]
            if idx + 1 < len(col.fractions):
                nxt = col.fractions[idx + 1]
                nxt.start_h = new_h
                nxt.changes = [h for h in nxt.changes if h > new_h + EPS]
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
        merged = Fraction(f"{a.name}+{b.name}", a.start_h, b.end_h, None, None, a.changes + b.changes)
        col.fractions[index : index + 2] = [merged]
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
            Fraction(f"{f.name}a", f.start_h, hours, None, None, [h for h in f.changes if h < hours - EPS]),
            Fraction(f"{f.name}b", hours, f.end_h, None, None, [h for h in f.changes if h > hours + EPS]),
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
            if stop:
                stop = max(stop, row["start_t"])  # time zero can be set a little ahead
            paused = self.paused_minutes(row["start_t"], stop, now) if stop else 0.0
            minutes = max(0.0, (stop - row["start_t"]) / 60.0 - paused) if stop else 0.0
            flow = col.flow_ml_min if col else 0.0
            est = minutes * flow
            totals[row["column"]] = totals.get(row["column"], 0.0) + est
            bed = col.bed_ml if col else 0.0
            c0, c1 = row["counter_start"], row["counter_end"]
            name = row["fraction"]
            if live and col and 0 <= row["frac"] < len(col.fractions):
                name = col.fractions[row["frac"]].name
            b0, b1 = row.get("bottle_start"), row.get("bottle_end")
            bottle = self.bottle_ml(row, col)
            out.append(
                {
                    "Run": self.name,
                    "Column": row["column"],
                    "Material": col.material if col else "",
                    "Channel": col.channel if col else "",
                    "Fraction": name,
                    "Cartridge": cart_letter(row["cartridge"]),
                    "Cartridge ID": row.get("cart_id")
                    or self.cartridge_id(row["column"], name, row["cartridge"]),
                    "Start": fmt_stamp(row["start_t"]),
                    "End": "" if live else fmt_stamp(end),
                    "Hours": f"{(stop - row['start_t']) / 3600:.3f}" if stop else "",
                    "Paused (min)": f"{paused:.1f}",
                    "Pump ran (min)": f"{minutes:.1f}",
                    "Est. volume (mL)": f"{est:.1f}",
                    "Bottle start (g)": "" if b0 is None else f"{b0:.2f}",
                    "Bottle end (g)": "" if b1 is None else f"{b1:.2f}",
                    "Bottle volume (mL)": "" if bottle is None else f"{bottle:.2f}",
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
            "run_id": self.run_id,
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
            "hold": self.hold,
            "weigh_bottles": self.weigh_bottles,
            "weigh": self.weigh,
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
            run_id=data.get("run_id", ""),
        )
        run.planned_start = data.get("planned_start")
        run.hold = data.get("hold")
        run.weigh_bottles = bool(data.get("weigh_bottles", True))
        run.weigh = data.get("weigh")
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
