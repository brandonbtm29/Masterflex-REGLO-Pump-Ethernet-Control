"""The Scheduler tab: plan a column run, follow it, and keep its fraction log.

Four pages, picked with the buttons at the top:

- **Run:** where each column is now (fraction, cartridge, how much is on it, bed volumes), the
  next visit, Start run / Swap now / End run, and the run's events.
- **Setup:** the run's name, the columns (pump channel, material, flow, bed volume and which
  schedule), the schedules loaded from CSV, the cartridge limit, the staffed hours, and when
  to warn. Locked once the run starts, apart from the settings that only change what's planned.
- **Calendar:** every visit still to come, with the columns due and nights or weekends flagged.
  Swaps can be moved, dropped or added here, before and during the run.
- **Log:** the fraction log, one row per cartridge per column, with notes you can type in.

The **swap bar** (orange, above the tabs, so it shows on the Pump tab too) warns
``warn_min`` before a visit and again when it's due, with a sound and the taskbar flashing.
*Start swap* pauses the pump when it's in remote mode (otherwise it asks you to pause it at
the touchscreen), *Done* runs it again. If Done isn't pressed within ``resume_min`` the app
resumes the pump by itself (remote mode only), and says so in the log.

A stop that isn't a swap (head opened, a fault, no answer, or the pump just stopped) puts a
red message in the main window's alarm banner, with a sound every ``ALARM_REPEAT_S`` until it's
silenced or fixed. An open head is never resumed by the app.

The run's state is saved in ``Data/Column runs/<run>/`` (run.json, events.jsonl,
fraction_log.csv, calendar.csv) whenever something happens and every minute, so the app can be
closed or the computer restarted and the run carries on from the same record. The engine is
``colrun.py``; this file is only the window. The main window (``host``) provides ``connected``,
``link_ok``, ``input_data``, ``output_data``, ``ctrl_lock``, ``dispense``,
``write_output_data()``, ``mode_group``, ``unit_menu``, ``config_data``,
``save_all_settings()``, ``log_msg()``, ``log_error()``, ``_confirm()`` and ``refresh_alarm()``.
"""

import copy
import html
import logging
import os
import platform
import struct
import sys
import time
import types
from datetime import datetime, timedelta

from PyQt6.QtCore import QDateTime, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QDoubleValidator
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import colrun
import discord_notify
import ntfy_notify
import protocol as proto

log = logging.getLogger("masterflex_pump")

TICK_MS = 1000
SAVE_EVERY_S = 60  # the run is saved at least this often (and whenever something happens)
ALARM_REPEAT_S = 15  # an alarm sounds again this often until it's silenced
OVERDUE_REPEAT_S = 600  # an overdue visit flashes and sounds again this often
DONE_GRACE_S = 60  # after Done in local mode, this long to start the pump before it's an alarm
DUE_REMIND_S = 900  # a swap still not started is sent to Discord again this often
SUMMARY_HOUR = 7  # the morning summary goes out at 07:00...
SUMMARY_UNTIL_HOUR = 10  # ...or as soon after as the app is open, until 10:00
MAX_T0_AHEAD_S = 2 * 3600  # time zero can be set this far ahead (the inlet line's delay)
HOLD_REASONS = [
    "Tighten a fitting",
    "Clear an air bubble",
    "Move the inlet lines to the next container",
    "Change pump tubing",
]
MAX_EVENTS_SHOWN = 300
PAGES = ("Run", "Setup", "Calendar", "Log")

BAR_STYLE = (
    "QFrame#swapBar { background: #8a4b00; border: 1px solid #F0A030; border-radius: 4px; }"
    "QFrame#swapBar QLabel { color: white; font-size: 14px; background: transparent; }"
)
BAR_DUE_STYLE = (
    "QFrame#swapBar { background: #b85c00; border: 2px solid #FFC060; border-radius: 4px; }"
    "QFrame#swapBar QLabel { color: white; font-size: 15px; font-weight: bold; background: transparent; }"
)
BIG_BUTTON = "QPushButton { font-weight: bold; padding: 6px 14px; }"
SEGMENTED = (
    "QPushButton { padding: 4px 14px; border: 1px solid #555; }"
    "QPushButton:checked { background: #F04E23; color: white; border-color: #F04E23; }"
)
SETUP_COLUMNS = ["Column", "Material", "Channel", "Flow (mL/min)", "Bed (mL)", "Schedule"]
NOW_COLUMNS = [
    "Column",
    "Ch",
    "Fraction",
    "Cartridge",
    "On since",
    "On it (mL, est.)",
    "Bed volumes",
    "Next change",
]
CAL_COLUMNS = ["When", "Day", "Kind", "Flags", "What"]
LOG_SHOWN = [
    "Column",
    "Cartridge ID",
    "Fraction",
    "Cartridge",
    "Start",
    "End",
    "Hours",
    "Paused (min)",
    "Est. volume (mL)",
    "Bottle start (g)",
    "Bottle end (g)",
    "Bottle volume (mL)",
    "Pump counter change",
    "Bed volumes at end",
    "Placed by",
    "Removed by",
    "Status",
    "Notes",
]


LOG_EDITABLE = ("Notes", "Bottle start (g)", "Bottle end (g)")


def _small(value):
    """0.4, 3.7, 12, 1000: a decimal only where it says something (a short or early run)."""
    return f"{value:.1f}" if value < 10 else f"{value:.0f}"


def default_columns():
    """Four columns, numbered like the SOP (1 and 2 the carbons, 3 and 4 the gels)."""
    return [colrun.Column(str(i), "", i) for i in range(1, 5)]


def default_run_id(now=None):
    """'C2612': C for column, then the year and month (the SOP's run ID)."""
    return f"C{datetime.fromtimestamp(now or time.time()):%y%m}"


def play(kind="warn"):
    """A sound: the system's alert sound for an alarm, its notice sound for a warning."""
    if sys.platform == "win32":
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONHAND if kind == "alarm" else winsound.MB_ICONEXCLAMATION)
            return
        except Exception:  # noqa: S110 - a missing sound is never worth stopping for
            pass
    QApplication.beep()


def _item(text, editable=False, tip=""):
    item = QTableWidgetItem("" if text is None else str(text))
    if not editable:
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if tip:
        item.setToolTip(tip)
    return item


def _table(headers, stretch_last=True):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setWordWrap(False)
    table.horizontalHeader().setStretchLastSection(stretch_last)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    return table


def _qdt(epoch):
    return QDateTime.fromSecsSinceEpoch(int(epoch))


class SwapBar(QFrame):
    """The orange bar: what's due, who's swapping, Start swap / Done / Cancel; a pause for
    something else (Resume); and, after a swap, the outflow bottles' masses."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("swapBar")
        self.setStyleSheet(BAR_STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 6, 10, 6)
        outer.setSpacing(4)
        layout = QHBoxLayout()
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.label, 1)
        self.who = QComboBox()
        self.who.setEditable(True)
        self.who.setMinimumWidth(110)
        self.who.setToolTip("Who is doing the swap (saved in the fraction log)")
        self.who.lineEdit().setPlaceholderText("Your name")
        layout.addWidget(self.who)
        self.start_btn = QPushButton("Start swap")
        self.start_btn.setStyleSheet(BIG_BUTTON)
        layout.addWidget(self.start_btn)
        self.earlier_btn = QPushButton("Swapped earlier…")
        self.earlier_btn.setToolTip(
            "The cartridges were already changed without pressing Start swap and Done: "
            "type when, and the log takes those times (the pump isn't touched)"
        )
        layout.addWidget(self.earlier_btn)
        self.done_btn = QPushButton("Done")
        self.done_btn.setStyleSheet(BIG_BUTTON)
        layout.addWidget(self.done_btn)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setToolTip("Nothing was changed: run the pump again and keep the same cartridges")
        layout.addWidget(self.cancel_btn)
        outer.addLayout(layout)
        # The outflow bottles, after a swap: one column of boxes per column swapped.
        self.bottles = QWidget()
        self.bottle_grid = QGridLayout(self.bottles)
        self.bottle_grid.setContentsMargins(0, 0, 0, 0)
        self.bottle_grid.setHorizontalSpacing(6)
        self.bottle_grid.setVerticalSpacing(2)
        self.save_bottles_btn = QPushButton("Save masses")
        self.save_bottles_btn.setStyleSheet(BIG_BUTTON)
        self.skip_bottles_btn = QPushButton("Skip")
        self.skip_bottles_btn.setToolTip("Not weighed this time (masses can be typed later on the Log page)")
        self.bottle_edits = {}  # column id -> (mass box, emptied-to box)
        self._bottle_columns = None
        outer.addWidget(self.bottles)
        self.bottles.hide()
        self.hide()

    def set_bottle_columns(self, columns):
        """Boxes for these columns (``[(id, label)]``), made again only when they change."""
        key = tuple(columns)
        if key == self._bottle_columns:
            return
        self._bottle_columns = key
        grid = self.bottle_grid
        while grid.count():
            item = grid.takeAt(0)
            if item.widget() is not None and item.widget() not in (
                self.save_bottles_btn,
                self.skip_bottles_btn,
            ):
                item.widget().deleteLater()
        self.bottle_edits = {}
        grid.addWidget(QLabel("Column"), 0, 0)
        grid.addWidget(QLabel("Bottle (g)"), 1, 0)
        grid.addWidget(QLabel("Emptied to (g)"), 2, 0)
        validator = QDoubleValidator(0.0, 100000.0, 3)
        for n, (cid, label) in enumerate(columns, start=1):
            grid.addWidget(QLabel(f"<b>{html.escape(label)}</b>"), 0, n)
            mass, emptied = QLineEdit(), QLineEdit()
            for box in (mass, emptied):
                box.setValidator(validator)
                box.setMaximumWidth(110)
            mass.setPlaceholderText("g")
            emptied.setPlaceholderText("if emptied")
            emptied.setToolTip("Only if you emptied the bottle after weighing it: its mass now")
            grid.addWidget(mass, 1, n)
            grid.addWidget(emptied, 2, n)
            self.bottle_edits[cid] = (mass, emptied)
        n = len(columns) + 1
        grid.addWidget(self.save_bottles_btn, 1, n)
        grid.addWidget(self.skip_bottles_btn, 2, n)
        grid.setColumnStretch(n + 1, 1)

    def bottle_values(self):
        """``({column id: (mass, emptied to or None)}, problem)``: every column needs a mass."""
        values, missing = {}, []
        for cid, (mass, emptied) in self.bottle_edits.items():
            try:
                m = float(mass.text().replace(",", ".")) if mass.text().strip() else None
                e = float(emptied.text().replace(",", ".")) if emptied.text().strip() else None
            except ValueError:
                return {}, f"Column {cid}: that isn't a number."
            if m is None:
                missing.append(cid)
            values[cid] = (m, e)
        if missing:
            return {}, "Type a mass for every bottle (or press Skip): " + ", ".join(missing) + "."
        return values, ""

    def clear_bottles(self):
        for mass, emptied in self.bottle_edits.values():
            mass.clear()
            emptied.clear()


def _html_lines(text):
    """Plain lines (column names come from a plan, or from another computer) as the bar's list."""
    return "<br>• ".join(html.escape(line) for line in text.split("\n"))


def _mirror_status(pump):
    """Enough of the other computer's pump for the Start run question (None: not connected)."""
    if not pump.get("connected") or not pump.get("link_ok"):
        return None
    return types.SimpleNamespace(moving=bool(pump.get("moving") or pump.get("running")))


class StartRunDialog(QDialog):
    """Time zero (when influent reaches the beds: a little earlier, now, or up to two hours
    ahead), who started it, and the outflow bottles' masses at the start."""

    def __init__(self, parent, now, summary, who_items, columns=(), flow=colrun.DEFAULT_FLOW):
        super().__init__(parent)
        self.setWindowTitle("Start the column run")
        self._now = now
        self._flow = flow if flow > 0 else colrun.DEFAULT_FLOW
        layout = QVBoxLayout(self)
        text = QLabel(summary)
        text.setWordWrap(True)
        layout.addWidget(text)
        form = QFormLayout()
        self.when = QDateTimeEdit(_qdt(now))
        self.when.setDisplayFormat("ddd d MMM yyyy HH:mm")
        self.when.setMaximumDateTime(_qdt(now + MAX_T0_AHEAD_S))
        self.when.setMinimumDateTime(_qdt(now - 24 * 3600))
        self.when.setToolTip(
            "Time zero: when influent reaches the beds. Set it back if you started earlier, or ahead by "
            "the inlet line's delay."
        )
        form.addRow("Time zero:", self.when)
        self.inlet = QDoubleSpinBox()
        self.inlet.setRange(0, 200)
        self.inlet.setDecimals(2)
        self.inlet.setSuffix(" mL")
        self.inlet.setToolTip(
            "The inlet line's volume from the stock to the bed. Time zero becomes now plus this volume "
            f"divided by the flow ({self._flow:g} mL/min), as the SOP sets it."
        )
        self.inlet.valueChanged.connect(self._inlet_changed)
        form.addRow("Inlet line volume:", self.inlet)
        self.who = QComboBox()
        self.who.setEditable(True)
        self.who.addItems(who_items)
        form.addRow("Started by:", self.who)
        self.bottle_boxes = {}
        validator = QDoubleValidator(0.0, 100000.0, 3)
        for col in columns:
            box = QLineEdit()
            box.setValidator(validator)
            box.setPlaceholderText("g, if weighed (the empty bottle)")
            self.bottle_boxes[col.id] = box
            form.addRow(f"Outflow bottle, {col.label()}:", box)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Start run")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _inlet_changed(self, volume):
        self.when.setDateTime(_qdt(self._now + volume / self._flow * 60))

    def bottles(self):
        out = {}
        for cid, box in self.bottle_boxes.items():
            try:
                out[cid] = float(box.text().replace(",", ".")) if box.text().strip() else None
            except ValueError:
                out[cid] = None
        return out


class HoldDialog(QDialog):
    """A pause that isn't a swap: why, and who."""

    def __init__(self, parent, who_items, resume_min):
        super().__init__(parent)
        self.setWindowTitle("Pause the pump")
        layout = QVBoxLayout(self)
        text = QLabel(
            "The pump pauses (every column) without changing cartridges, and with no alarm. Press "
            f"Resume when you're done; it resumes by itself after {resume_min:g} min."
        )
        text.setWordWrap(True)
        layout.addWidget(text)
        form = QFormLayout()
        self.reason = QComboBox()
        self.reason.setEditable(True)
        self.reason.addItems(HOLD_REASONS)
        form.addRow("Why:", self.reason)
        self.who = QComboBox()
        self.who.setEditable(True)
        self.who.addItems(who_items)
        form.addRow("Who:", self.who)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Pause")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class _Signals(QObject):
    test_result = pyqtSignal(str, bool, str)  # channel, sent, problem: from the senders' threads


class SwapTimesDialog(QDialog):
    """When the old cartridges came off and the new ones went on, who did it, and (to fix a
    recorded swap) which of its columns."""

    def __init__(self, parent, title, text, off_t, on_t, earliest, latest, who_items, who="", columns=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(label)
        form = QGridLayout()
        self.off = QDateTimeEdit(_qdt(off_t))
        self.on = QDateTimeEdit(_qdt(on_t))
        for n, (edit, what) in enumerate(
            [(self.off, "Old cartridges came off"), (self.on, "New cartridges went on")]
        ):
            edit.setDisplayFormat("ddd d MMM yyyy HH:mm")
            edit.setMinimumDateTime(_qdt(earliest))
            edit.setMaximumDateTime(_qdt(latest))
            form.addWidget(QLabel(what), n, 0)
            form.addWidget(edit, n, 1)
        self.who = QComboBox()
        self.who.setEditable(True)
        self.who.addItems(who_items)
        self.who.setCurrentText(who)
        self.who.lineEdit().setPlaceholderText("Your name")
        form.addWidget(QLabel("Who"), 2, 0)
        form.addWidget(self.who, 2, 1)
        layout.addLayout(form)
        self.boxes = []
        for cid, text in columns or []:
            box = QCheckBox(text)
            box.setChecked(True)
            box.column_id = cid
            self.boxes.append(box)
            layout.addWidget(box)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def times(self):
        return (
            float(self.off.dateTime().toSecsSinceEpoch()),
            float(self.on.dateTime().toSecsSinceEpoch()),
        )

    def chosen(self):
        return [b.column_id for b in self.boxes if b.isChecked()]

    def who_text(self):
        return self.who.currentText().strip()


class WhenDialog(QDialog):
    """Pick a time (and, for Add swap, which columns)."""

    def __init__(self, parent, title, text, start, columns=None, earliest=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)
        self.when = QDateTimeEdit(_qdt(start))
        self.when.setDisplayFormat("ddd d MMM yyyy HH:mm")
        if earliest:
            self.when.setMinimumDateTime(_qdt(earliest))
        layout.addWidget(self.when)
        self.boxes = []
        for col in columns or []:
            box = QCheckBox(col.label())
            box.setChecked(True)
            box.column_id = col.id
            self.boxes.append(box)
            layout.addWidget(box)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def epoch(self):
        return float(self.when.dateTime().toSecsSinceEpoch())

    def chosen(self):
        return [b.column_id for b in self.boxes if b.isChecked()]


class SchedulerTab(QWidget):
    def __init__(self, host, runs_dir, clock=time.time, opener=None):
        super().__init__()
        self.host = host
        self.runs_dir = runs_dir
        self.clock = clock
        self.opener = opener  # opens a file or folder with the system's app (pump_gui.open_path)
        self._last_heavy = 0.0
        self._events_key = None
        self._resume_check = False  # after reopening a running run: start the pump if it was running
        self._had_status = False
        self.computer = platform.node()
        self.alarm_text = ""
        self._alarm_silenced = ""  # the alarm text that was silenced
        self._alarm_sounded = 0.0
        self._bar_state = None
        self._bar_sounded = 0.0
        self._last_save = 0.0
        self._last_remote = False
        self._done_grace_until = 0.0
        self._refreshing = False
        self._alarm_alerted = ""  # the alarm last sent to Discord
        self._unconnected_since = None
        self._log_fitted = None
        self._due_alerted = 0.0
        self._bottles_for = None  # the swap whose bottles the bar's boxes are for
        self.remote_sink = None  # set while a remote command runs (remote_ui.RemoteHost)
        # While the window shows another computer's pump (remote_view.py): its run is shown here
        # (read-only: nothing is saved, alerted or sent to a pump from here) and the buttons send
        # commands to that computer through ``mirror``.
        self.mirror = None
        self.mirror_name = ""
        self._local_run = None
        self._mirror_who = []
        self._mirror_pump = {}
        self.page_hook = None  # the window's: told when a page is shown (its rail follows)
        self.notifier = discord_notify.Notifier()
        self.ntfy = ntfy_notify.Notifier()
        self.rota = ntfy_notify.Rota(getattr(host, "duty_rota_path", "") or "")
        self.heartbeat = ntfy_notify.Heartbeat(
            lambda: self._secrets().get("healthchecks_url", ""), lambda: self._ntfy()["heartbeat"]
        )
        self.heartbeat.start()
        self._test_results = {}
        self._signals = _Signals()
        self._signals.test_result.connect(self._test_result)
        self.bar = SwapBar()
        self.bar.start_btn.clicked.connect(lambda: self.start_swap())
        self.bar.earlier_btn.clicked.connect(lambda: self.cmd_swapped_earlier())
        self.bar.done_btn.clicked.connect(lambda: self._bar_done())
        self.bar.cancel_btn.clicked.connect(lambda: self.cancel_swap())
        self.bar.save_bottles_btn.clicked.connect(lambda: self.save_bottles())
        self.bar.skip_bottles_btn.clicked.connect(lambda: self.skip_bottles())
        self.schedules = {}
        self._build()
        self.run = self._load()
        self._fill_setup()
        self.refresh()
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.tick())
        self.timer.start(TICK_MS)

    # --- layout ------------------------------------------------------------------------------

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        top = QHBoxLayout()
        self.page_group = QButtonGroup(self)
        self.page_buttons = []
        for i, name in enumerate(PAGES):
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setStyleSheet(SEGMENTED)
            self.page_group.addButton(btn, i)
            self.page_buttons.append(btn)
            top.addWidget(btn)
        self.page_buttons[0].setChecked(True)
        self.page_group.idClicked.connect(self.show_page)
        top.addSpacing(12)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        top.addWidget(self.status_label, 1)
        outer.addLayout(top)
        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)
        self.pages.addWidget(self._build_run_page())
        self.pages.addWidget(self._build_setup_page())
        self.pages.addWidget(self._build_calendar_page())
        self.pages.addWidget(self._build_log_page())

    def show_page(self, index):
        self.pages.setCurrentIndex(index)
        self.page_buttons[index].setChecked(True)
        if self.page_hook:
            self.page_hook(index)
        self.refresh()

    def _build_run_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        buttons = QHBoxLayout()
        self.start_run_btn = QPushButton("Start run…")
        self.start_run_btn.setStyleSheet(BIG_BUTTON)
        self.start_run_btn.clicked.connect(lambda: self.cmd_start_run())
        buttons.addWidget(self.start_run_btn)
        self.swap_now_btn = QPushButton("Swap now…")
        self.swap_now_btn.setToolTip("Do the next visit now, before it's due")
        self.swap_now_btn.clicked.connect(lambda: self.cmd_swap_now())
        buttons.addWidget(self.swap_now_btn)
        self.silence_btn = QPushButton("Silence alarm")
        self.silence_btn.clicked.connect(lambda: self.silence())
        buttons.addWidget(self.silence_btn)
        self.resume_btn = QPushButton("Resume pump")
        self.resume_btn.setToolTip("Run the pump again after a stop that wasn't a swap (remote mode)")
        self.resume_btn.clicked.connect(lambda: self.cmd_resume_pump())
        buttons.addWidget(self.resume_btn)
        self.hold_btn = QPushButton("Pause for…")
        self.hold_btn.setToolTip(
            "Pause the pump for something that isn't a swap (tightening a fitting, clearing an air bubble, "
            "moving the inlet lines to another container): logged, no alarm"
        )
        self.hold_btn.clicked.connect(lambda: self.cmd_hold())
        buttons.addWidget(self.hold_btn)
        buttons.addStretch()
        self.open_folder_btn = QPushButton("Open run folder")
        self.open_folder_btn.clicked.connect(lambda: self.open_folder())
        buttons.addWidget(self.open_folder_btn)
        self.end_run_btn = QPushButton("End run…")
        self.end_run_btn.clicked.connect(lambda: self.cmd_end_run())
        buttons.addWidget(self.end_run_btn)
        layout.addLayout(buttons)
        self.next_label = QLabel()
        self.next_label.setWordWrap(True)
        self.next_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.next_label)
        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        self.now_table = _table(NOW_COLUMNS)
        self.now_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        split.addWidget(self.now_table)
        events_box = QWidget()
        events_layout = QVBoxLayout(events_box)
        events_layout.setContentsMargins(0, 0, 0, 0)
        events_layout.addWidget(QLabel("<b>Run events</b> (newest first; also in events.jsonl)"))
        self.events_list = QListWidget()
        events_layout.addWidget(self.events_list, 1)
        split.addWidget(events_box)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        layout.addWidget(split, 1)
        return page

    def _build_setup_page(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        page = QWidget()
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        self.setup_note = QLabel()
        self.setup_note.setWordWrap(True)
        layout.addWidget(self.setup_note)

        form = QGridLayout()
        self.name_edit = QLineEdit()
        self.name_edit.editingFinished.connect(lambda: self._setup_changed())
        form.addWidget(QLabel("Run name:"), 0, 0)
        form.addWidget(self.name_edit, 0, 1)
        self.run_id_edit = QLineEdit()
        self.run_id_edit.setToolTip(
            "Starts every cartridge ID: C2612-3-P05A is run C2612, column 3, fraction P05, cartridge A"
        )
        self.run_id_edit.editingFinished.connect(lambda: self._setup_changed())
        form.addWidget(QLabel("Run ID:"), 0, 2)
        form.addWidget(self.run_id_edit, 0, 3)
        self.planned_edit = QDateTimeEdit()
        self.planned_edit.setDisplayFormat("ddd d MMM yyyy HH:mm")
        self.planned_edit.setToolTip(
            "For the calendar before the run starts. The run's real start is set by Start run."
        )
        self.planned_edit.dateTimeChanged.connect(lambda *_: self._setup_changed())
        form.addWidget(QLabel("Planned start:"), 1, 0)
        form.addWidget(self.planned_edit, 1, 1)
        self.limit_spin = QDoubleSpinBox()
        self.limit_spin.setRange(1, 100000)
        self.limit_spin.setDecimals(0)
        self.limit_spin.setSuffix(" mL")
        self.limit_spin.setToolTip(
            "Most a cartridge takes. A fraction needing more is split evenly over more cartridges, "
            "each change at the swap time nearest the split (unless the swap list gives the times)."
        )
        self.limit_spin.valueChanged.connect(lambda *_: self._setup_changed())
        form.addWidget(QLabel("Cartridge limit:"), 1, 2)
        form.addWidget(self.limit_spin, 1, 3)
        self.staffed_from = QSpinBox()
        self.staffed_to = QSpinBox()
        for spin in (self.staffed_from, self.staffed_to):
            spin.setRange(0, 24)
            spin.setSuffix(":00")
            spin.valueChanged.connect(lambda *_: self._setup_changed())
        staffed = QHBoxLayout()
        staffed.addWidget(self.staffed_from)
        staffed.addWidget(QLabel("to"))
        staffed.addWidget(self.staffed_to)
        staffed.addStretch()
        staffed_box = QWidget()
        staffed_box.setLayout(staffed)
        staffed_box.setToolTip(
            "Cartridge changes the app places avoid the hours outside these when they can (a fraction may "
            "take up to two more cartridges to stay in them). 0 to 24 turns this off. Swaps from the "
            "schedule CSVs and the swap list are never moved."
        )
        form.addWidget(QLabel("Staffed hours:"), 2, 0)
        form.addWidget(staffed_box, 2, 1)
        self.warn_spin = QSpinBox()
        self.warn_spin.setRange(0, 240)
        self.warn_spin.setSuffix(" min before")
        self.warn_spin.valueChanged.connect(lambda *_: self._setup_changed())
        form.addWidget(QLabel("Warn:"), 2, 2)
        form.addWidget(self.warn_spin, 2, 3)
        self.resume_spin = QSpinBox()
        self.resume_spin.setRange(1, 120)
        self.resume_spin.setSuffix(" min")
        self.resume_spin.setToolTip(
            "In remote mode the app runs the pump again by itself if Done isn't pressed by then."
        )
        self.resume_spin.valueChanged.connect(lambda *_: self._setup_changed())
        form.addWidget(QLabel("Resume a swap after:"), 3, 0)
        form.addWidget(self.resume_spin, 3, 1)
        self.people_edit = QLineEdit()
        self.people_edit.setPlaceholderText("Names, separated by commas")
        self.people_edit.setToolTip("Offered in the swap bar's name box")
        self.people_edit.editingFinished.connect(lambda: self._people_changed())
        form.addWidget(QLabel("People:"), 3, 2)
        form.addWidget(self.people_edit, 3, 3)
        self.restart_box = QCheckBox(
            "Remote mode: start the pump again by itself after the link to it drops or the app restarts"
        )
        self.restart_box.setToolTip(
            "In remote mode the pump stops when it stops hearing from the app. With this on, the app starts "
            "it again once it hears from it, unless the head is open or the pump reports a fault."
        )
        self.restart_box.toggled.connect(lambda *_: self._setup_changed())
        form.addWidget(self.restart_box, 4, 0, 1, 4)
        self.bottles_box = QCheckBox(
            "After each swap, ask for the outflow bottles' masses (the SOP's fraction volume)"
        )
        self.bottles_box.toggled.connect(lambda *_: self._setup_changed())
        form.addWidget(self.bottles_box, 5, 0, 1, 4)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        layout.addLayout(form)

        sched_row = QHBoxLayout()
        sched_row.addWidget(QLabel("<b>Schedules</b>"))
        self.schedules_label = QLabel()
        self.schedules_label.setWordWrap(True)
        sched_row.addWidget(self.schedules_label, 1)
        self.load_csv_btn = QPushButton("Load plan CSVs…")
        self.load_csv_btn.setToolTip(
            "Pick the schedule CSVs (a fraction column and its start and end: start_h and end_h, "
            "start_min and end_min, or one elapsed column like 12-24; optionally vol_mL and cartridges) "
            "and the swap list (fraction_plan_swaps.csv: hour and actions) together. Loading them again "
            "replaces them."
        )
        self.load_csv_btn.clicked.connect(lambda: self.cmd_load_plan())
        sched_row.addWidget(self.load_csv_btn)
        layout.addLayout(sched_row)
        self.swap_list_label = QLabel()
        self.swap_list_label.setWordWrap(True)
        layout.addWidget(self.swap_list_label)

        layout.addWidget(QLabel("<b>Columns</b> (one pump channel each; they all pause together)"))
        self.columns_table = _table(SETUP_COLUMNS)
        self.columns_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.columns_table.itemChanged.connect(lambda *_: self._columns_edited())
        self.columns_table.setMinimumHeight(150)
        layout.addWidget(self.columns_table)
        col_buttons = QHBoxLayout()
        self.add_col_btn = QPushButton("+ Column")
        self.add_col_btn.clicked.connect(lambda: self.cmd_add_column())
        col_buttons.addWidget(self.add_col_btn)
        self.remove_col_btn = QPushButton("− Column")
        self.remove_col_btn.clicked.connect(lambda: self.cmd_remove_column())
        col_buttons.addWidget(self.remove_col_btn)
        col_buttons.addStretch()
        layout.addLayout(col_buttons)
        self.check_label = QLabel()
        self.check_label.setWordWrap(True)
        layout.addWidget(self.check_label)
        # The phone alerts are set up in the window's Settings (its Alerts tab shows this box).
        self.alerts_box = self._build_alerts_box()
        layout.addStretch()
        return scroll

    def _build_alerts_box(self):
        box = QGroupBox("Phone alerts (Discord and ntfy)")
        form = QGridLayout(box)
        self.discord_on = QCheckBox("Send alerts to Discord")
        self.discord_on.setToolTip(
            "Swap due (and a reminder every 15 min while it isn't done), the pump stopped and it isn't a "
            "swap, Done wasn't pressed, the run started or ended. Only the person or role below is pinged."
        )
        self.discord_on.toggled.connect(lambda *_: self._discord_changed())
        form.addWidget(self.discord_on, 0, 0, 1, 4)
        self.webhook_edit = QLineEdit()
        self.webhook_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.webhook_edit.setPlaceholderText("https://discord.com/api/webhooks/…")
        self.webhook_edit.setToolTip(
            "In Discord: Server Settings → Integrations → Webhooks → New Webhook → Copy Webhook URL. "
            "Kept in secrets.json on this computer, never in the repo or the logs."
        )
        self.webhook_edit.editingFinished.connect(lambda: self._discord_changed())
        form.addWidget(QLabel("Webhook URL:"), 1, 0)
        form.addWidget(self.webhook_edit, 1, 1, 1, 2)
        self.webhook_show = QCheckBox("Show")
        self.webhook_show.toggled.connect(
            lambda on: self.webhook_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        form.addWidget(self.webhook_show, 1, 3)
        self.mention_edit = QLineEdit()
        self.mention_edit.setPlaceholderText("Discord user or role ID (optional)")
        self.mention_edit.setToolTip("Who is pinged: right-click your name in Discord → Copy User ID")
        self.mention_edit.editingFinished.connect(lambda: self._discord_changed())
        form.addWidget(QLabel("Ping:"), 2, 0)
        form.addWidget(self.mention_edit, 2, 1)
        self.mention_kind = QComboBox()
        self.mention_kind.addItem("a person", "user")
        self.mention_kind.addItem("a role", "role")
        self.mention_kind.currentIndexChanged.connect(lambda *_: self._discord_changed())
        form.addWidget(self.mention_kind, 2, 2)
        # ntfy: a push to every phone subscribed to the topic (ntfy_notify.py)
        self.ntfy_on = QCheckBox("Send alerts to ntfy (the ntfy app on each phone)")
        self.ntfy_on.setToolTip(
            "The same alerts, plus a summary of the day's visits at 07:00. Each person installs the free "
            "ntfy app and adds the topic below; no account needed."
        )
        self.ntfy_on.toggled.connect(lambda *_: self._discord_changed())
        form.addWidget(self.ntfy_on, 3, 0, 1, 4)
        self.topic_edit = QLineEdit()
        self.topic_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.topic_edit.setPlaceholderText("press Make a topic")
        self.topic_edit.setToolTip(
            "Anyone who knows the topic can read the alerts, so it's long and random. Kept in "
            "secrets.json on this computer, never in the repo or the logs."
        )
        self.topic_edit.editingFinished.connect(lambda: self._discord_changed())
        form.addWidget(QLabel("Topic:"), 4, 0)
        form.addWidget(self.topic_edit, 4, 1)
        self.make_topic_btn = QPushButton("Make a topic")
        self.make_topic_btn.clicked.connect(lambda: self.cmd_make_topic())
        form.addWidget(self.make_topic_btn, 4, 2)
        self.topic_show = QCheckBox("Show")
        self.topic_show.toggled.connect(
            lambda on: self.topic_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        form.addWidget(self.topic_show, 4, 3)
        self.click_edit = QLineEdit()
        self.click_edit.setPlaceholderText("https://… (optional)")
        self.click_edit.setToolTip("Opens when an alert is tapped: the run sheet with the swap list")
        self.click_edit.editingFinished.connect(lambda: self._discord_changed())
        form.addWidget(QLabel("Run sheet link:"), 5, 0)
        form.addWidget(self.click_edit, 5, 1, 1, 3)
        self.ping_edit = QLineEdit()
        self.ping_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.ping_edit.setPlaceholderText("https://hc-ping.com/… (optional)")
        self.ping_edit.setToolTip(
            "A Healthchecks.io check's ping URL. The app pings it every 5 minutes while it's open; if the "
            "pings stop (app closed or crashed, PC off, network down), Healthchecks.io alerts you by itself."
        )
        self.ping_edit.editingFinished.connect(lambda: self._discord_changed())
        form.addWidget(QLabel("Heartbeat:"), 6, 0)
        form.addWidget(self.ping_edit, 6, 1, 1, 3)
        self.test_alert_btn = QPushButton("Send test alert")
        self.test_alert_btn.clicked.connect(lambda: self.send_test_alert())
        form.addWidget(self.test_alert_btn, 7, 0)
        self.alert_status = QLabel()
        self.alert_status.setWordWrap(True)
        form.addWidget(self.alert_status, 7, 1, 1, 3)
        form.setColumnStretch(1, 1)
        return box

    def _build_calendar_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        self.cal_summary = QLabel()
        self.cal_summary.setWordWrap(True)
        layout.addWidget(self.cal_summary)
        self.cal_table = _table(CAL_COLUMNS)
        self.cal_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.cal_table, 1)
        buttons = QHBoxLayout()
        self.move_btn = QPushButton("Move swap…")
        self.move_btn.setToolTip("Move the selected swap (every column in it) to another time")
        self.move_btn.clicked.connect(lambda: self.cmd_move())
        buttons.addWidget(self.move_btn)
        self.drop_btn = QPushButton("Drop swap")
        self.drop_btn.setToolTip("Collect the two fractions on each side of the selected swap together")
        self.drop_btn.clicked.connect(lambda: self.cmd_drop())
        buttons.addWidget(self.drop_btn)
        self.add_swap_btn = QPushButton("Add swap…")
        self.add_swap_btn.setToolTip("Split a fraction in two at a time you choose")
        self.add_swap_btn.clicked.connect(lambda: self.cmd_add_swap())
        buttons.addWidget(self.add_swap_btn)
        buttons.addStretch()
        self.export_cal_btn = QPushButton("Export calendar…")
        self.export_cal_btn.clicked.connect(lambda: self.cmd_export_calendar())
        buttons.addWidget(self.export_cal_btn)
        layout.addLayout(buttons)
        return page

    def _build_log_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.addWidget(
            QLabel(
                "One row per cartridge per column. Double-click Notes or a bottle mass to type it. If Start "
                "swap or Done was pressed late, click a cartridge that went on in that swap and press Fix "
                "swap time. The whole log is in fraction_log.csv in the run folder, with the pump counter "
                "at both ends of each cartridge."
            )
        )
        self.log_table = _table(LOG_SHOWN)
        self.log_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.log_table.itemChanged.connect(self._log_edited)
        layout.addWidget(self.log_table, 1)
        buttons = QHBoxLayout()
        self.fix_time_btn = QPushButton("Fix swap time…")
        self.fix_time_btn.setToolTip(
            "The swap that put on the selected cartridge: set when the old cartridges really came off "
            "and the new ones went on"
        )
        self.fix_time_btn.clicked.connect(lambda: self.cmd_fix_swap_time())
        buttons.addWidget(self.fix_time_btn)
        buttons.addStretch()
        self.open_log_btn = QPushButton("Open fraction_log.csv")
        self.open_log_btn.clicked.connect(lambda: self.open_folder("fraction_log.csv"))
        buttons.addWidget(self.open_log_btn)
        layout.addLayout(buttons)
        return page

    # --- the run on disk --------------------------------------------------------------------

    def _config(self):
        return self.host.config_data

    def _active_folder(self):
        rel = self._config().get("column_run_active")
        if not rel:
            return None
        return rel if os.path.isabs(rel) else os.path.join(self.runs_dir, rel)

    def _load(self):
        self.schedules = {
            name: [colrun.Fraction.from_list(f) for f in fr]
            for name, fr in (self._config().get("column_run_schedules") or {}).items()
        }
        folder = self._active_folder()
        if folder and os.path.exists(os.path.join(folder, "run.json")):
            try:
                run = colrun.Run.load(folder)
            except (OSError, ValueError, KeyError, TypeError) as e:
                self.host.log_error(f"Couldn't open the column run in {folder}: {e}")
            else:
                if run.status == "running":
                    if run.computer and run.computer != self.computer:
                        self.host.log_error(
                            f"The column run “{run.name}” is driven from another computer "
                            f"({run.computer}): shown here, but this copy won't change it."
                        )
                        run.read_only = True
                    else:
                        self._resume_check = bool(run.last_running) and not run.swap
                        gap = run.reopened(self.clock())
                        if gap:
                            self.host.log_error(
                                f"Column run “{run.name}”: the app was closed for "
                                f"{colrun.fmt_duration(gap)}. "
                                "The first reading from the pump shows whether it kept running (see "
                                "the Run page)."
                            )
                        self._save(run)
                    return run
        draft = self._config().get("column_run_draft")
        if draft:
            try:
                return colrun.Run.from_dict(draft)
            except (ValueError, KeyError, TypeError) as e:
                self.host.log_error(f"Couldn't read the column run set-up ({e}). Started a new one.")
        run = colrun.Run(
            f"Column run {datetime.now():%Y-%m-%d}",
            default_columns(),
            computer=self.computer,
            run_id=default_run_id(self.clock()),
        )
        run.planned_start = _next_monday_8(self.clock())
        return run

    def active(self):
        """True while a run is going (on this computer)."""
        return (
            self.run is not None
            and self.run.status == "running"
            and not getattr(self.run, "read_only", False)
        )

    def _live(self):
        """A run going here, or on the computer the window shows (its buttons then work)."""
        return self.active() or (self.mirror is not None and self.run.status == "running")

    def _send(self, command, args=None, sure=None, on_done=None):
        """In the other computer's run: send ``command`` there (asking ``sure`` first)."""
        self.mirror.send(command, args or {}, on_done=on_done, sure=sure)

    # --- another computer's run (remote_view.py) ---------------------------------------------

    def mirror_begin(self, sender, name):
        """Show the run of the computer ``name``; commands go through ``sender.send``."""
        if self.mirror is None:
            self._local_run = self.run
        self.mirror = sender
        self.mirror_name = name
        waiting = colrun.Run(f"Waiting for {name}…", [])
        waiting.read_only = True
        waiting.mirror_waiting = True
        self.run = waiting
        self._mirror_who = []
        self._mirror_pump = {}
        self._reset_shown()

    def mirror_end(self):
        if self.mirror is None:
            return
        self.mirror = None
        self.mirror_name = ""
        self.run = self._local_run
        self._local_run = None
        self._reset_shown()
        self.host.refresh_alarm()

    def _reset_shown(self):
        self.alarm_text = ""
        self._alarm_silenced = ""
        self._alarm_alerted = ""
        self._bar_state = None
        self._bottles_for = None
        self._events_key = None
        self._log_fitted = None
        self.bar.clear_bottles()
        self._fill_setup()
        self.refresh()
        self._update_bar(self.clock())

    def mirror_update(self, data, pump=None):
        """The other computer's run, as remote_ui._run_state sends it."""
        if self.mirror is None:
            return
        changed = bool(data.get("changed")) or getattr(self.run, "mirror_key", None) != data.get("key")
        if changed:
            try:
                run = colrun.Run.from_dict(data["dict"])
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                self.host.log_error(f"Couldn't show {self.mirror_name}'s column run: {e}")
                return
            run.events = [(float(t), str(text)) for t, text in data.get("events") or []]
            run.read_only = True
            run.mirror_key = data.get("key")
        else:
            run = self.run
        light = data.get("light") or {}
        run.last_seen = light.get("last_seen")
        run.last_counter = light.get("last_counter")
        run.last_running = light.get("last_running")
        problem = data.get("problem")
        run._problem = tuple(problem) if isinstance(problem, (list, tuple)) and len(problem) == 2 else None
        run._stopped_since = data.get("stopped_since")
        self.run = run
        self._mirror_who = [str(w) for w in data.get("who_items") or []]
        self._mirror_pump = pump or {}
        alarm = str(data.get("alarm") or "")
        if alarm != self.alarm_text:
            self._alarm_sounded = 0.0
        self.alarm_text = alarm
        self._alarm_silenced = alarm if data.get("silenced") else ""
        if changed:
            self._fill_setup()
        self.refresh(light=not changed)
        self._update_bar(self.clock())

    def _mirror_tick(self, now):
        alarm = self.alarm_text
        if alarm and alarm != self._alarm_silenced and now - self._alarm_sounded >= ALARM_REPEAT_S:
            self._alarm_sounded = now
            play("alarm")
            QApplication.alert(self.window(), 0)
        self._update_bar(now)
        if self.isVisible():
            self.refresh(now, light=True)

    def _save(self, run=None):
        run = run or self.run
        if getattr(run, "read_only", False) or self.mirror is not None:
            return
        if run.status == "setup":
            self._config()["column_run_draft"] = run.to_dict()
            self._config()["column_run_schedules"] = {
                n: [f.to_list() for f in fr] for n, fr in self.schedules.items()
            }
            self.host.save_all_settings()
            return
        try:
            run.save()
        except OSError as e:
            self.host.log_error(f"Couldn't save the column run: {e}")
        self._last_save = self.clock()

    def _new_folder(self, name):
        base = os.path.join(self.runs_dir, colrun.safe_name(name))
        folder, n = base, 2
        while os.path.exists(folder):
            folder = f"{base} ({n})"
            n += 1
        return folder

    # --- pump helpers -----------------------------------------------------------------------

    def status(self):
        host = self.host
        if not host.connected or not host.link_ok or len(host.input_data) < proto.INPUT_SIZE:
            return None
        return proto.decode_status(host.input_data)

    def _counter(self, st=None):
        st = st or self.status()
        return st.cum_volume if st else self.run.last_counter

    def _set_run_bit(self, on):
        host = self.host
        if on:
            with host.ctrl_lock:
                flow = struct.unpack_from("<f", host.output_data, 8)[0]
            # After the app starts, the pump hasn't been sent a flow rate yet: send the Pump tab's
            # parameters first, or the pump would be asked to run at 0.
            if not flow > 0 and host.cmd_apply_params() is None:
                host.log_error("Column run: couldn't start the pump: check the flow rate on the Pump tab.")
                return False
        with host.ctrl_lock:
            host.dispense.cancel()
            proto.set_bit(host.output_data, proto.RUN, on)
        host.write_output_data()
        return True

    def _who_items(self):
        if self.mirror is not None:
            return list(self._mirror_who)
        people = [p.strip() for p in (self._config().get("column_run_people") or "").split(",") if p.strip()]
        last = self._config().get("column_run_last_who", "")
        if last and last not in people:
            people.insert(0, last)
        return people

    # --- the run: start, swaps, end ----------------------------------------------------------

    def begin_run(self, t0=None, who="", bottles=None):
        """Start the run now (time zero ``t0``, by default now; ``bottles``: the outflow bottles'
        masses). Returns "" or why not."""
        run = self.run
        if self.mirror is not None:
            if run.status == "setup":
                self._send("run.start", {"t0": t0, "who": who, "bottles": bottles})
            return ""
        if run.status != "setup":
            return "A run is already going."
        problems = run.check()
        if problems:
            return " ".join(problems)
        if self.host.mode_group.checkedId() != 0:
            return "Set the pump to Continuous mode on the Pump tab first (a column run pumps continuously)."
        now = self.clock()
        st = self.status()
        run.computer = self.computer
        run.counter_unit = proto.volume_unit(self.host.unit_menu.currentText())
        run.begin(now, st.cum_volume if st else None, who=who, t0=t0, bottles=bottles)
        folder = self._new_folder(run.name)
        run.folder = folder
        self._config()["column_run_active"] = os.path.relpath(folder, self.runs_dir)
        self._config().pop("column_run_draft", None)
        self.host.save_all_settings()
        self._save()
        self.host.log_msg(f"Column run “{run.name}” started. Its record is in {folder}.")
        visit = run.next_visit()
        first = f" First visit {colrun.fmt_when(run.at(visit.time_h))}." if visit else ""
        self._alert("run", f"Column run started: {run.name}", f"{len(run.columns)} columns.{first}")
        self.refresh()
        return ""

    def cmd_start_run(self):
        run = self.run
        if run.status == "ended" and self.mirror is not None:
            self._send(
                "run.new_setup",
                sure=("New run", f"Set up a new run on {self.mirror_name} with the same columns?"),
            )
            return
        if run.status == "ended":
            self.new_setup()
            self.show_page(1)
            return
        problems = run.check()
        if run.status != "setup":
            return
        if problems:
            self._warn("Start run", " ".join(problems))
            return
        now = self.clock()
        st = self.status()
        if self.mirror is not None:
            st = _mirror_status(self._mirror_pump)
        lines = [
            f"Start “{run.name}” with {len(run.columns)} column(s): "
            + ", ".join(f"{c.label()} on channel {c.channel}" for c in run.columns)
            + "."
        ]
        if st is None:
            lines.append(
                "The app isn't connected to the pump, so the pump's volume counter won't be recorded."
            )
        elif not st.moving:
            lines.append("The pump isn't running. Start it on the Pump tab (or its touchscreen) as well.")
        lines.append(
            "Starting the run doesn't start or stop the pump: it starts the clock for the schedule and "
            "the first "
            "cartridge of every column."
        )
        flow = max((c.flow_ml_min for c in run.columns), default=colrun.DEFAULT_FLOW)
        dialog = StartRunDialog(
            self, now, "\n\n".join(lines), self._who_items(), run.columns if run.weigh_bottles else (), flow
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        t0 = float(dialog.when.dateTime().toSecsSinceEpoch())
        problem = self.begin_run(
            t0 if abs(t0 - now) > 60 else None, dialog.who.currentText().strip(), dialog.bottles()
        )
        if problem:
            self._warn("Start run", problem)

    def end_run(self, stop_pump=False):
        run = self.run
        if run.status != "running":
            return
        if self.mirror is not None:
            self._send("run.end")
            return
        run.end(self.clock(), self._counter())
        if stop_pump:
            self._set_run_bit(False)
        self._save()
        self._config().pop("column_run_active", None)
        self.host.save_all_settings()
        self.host.log_msg(f"Column run “{run.name}” ended.")
        self._alert("run", f"Column run ended: {run.name}")
        self._set_alarm("")
        self.refresh()

    def cmd_end_run(self):
        if not self._live():
            return
        if not self.host._confirm(
            "End the column run?",
            f"End “{self.run.name}” now? The cartridges on now are closed in the fraction log, and the "
            "app stops "
            "following the schedule. The pump keeps running (stop it on the Pump tab if you want).",
        ):
            return
        self.end_run()

    def new_setup(self):
        """After a run has ended: start a new set-up from the same columns and schedules."""
        old = self.run
        run = colrun.Run(
            f"Column run {datetime.now():%Y-%m-%d}",
            copy.deepcopy(old.columns),
            limit_ml=old.limit_ml,
            warn_min=old.warn_min,
            resume_min=old.resume_min,
            staffed=old.staffed,
            computer=self.computer,
            run_id=default_run_id(self.clock()),
        )
        run.weigh_bottles = old.weigh_bottles
        run.planned_start = _next_monday_8(self.clock())
        self.run = run
        self._save()
        self._fill_setup()
        self.refresh()

    def start_swap(self, who=None):
        run = self.run
        if not self._live() or run.swap or run.hold:
            return
        now = self.clock()
        who = (self.bar.who.currentText() if who is None else who).strip()
        if self.mirror is not None:
            self._send(
                "run.start_swap", {"who": who}, sure=("Start the swap?", self._sure_text("Start the swap"))
            )
            return
        st = self.status()
        if run.weigh:
            run.skip_bottles(now)  # the next swap started before the last one's bottles were in
        try:
            run.begin_swap(now, self._counter(st), who)
        except ValueError as e:
            self._warn("Start swap", str(e))
            return
        if who:
            self._config()["column_run_last_who"] = who
        app_pauses = bool(st and st.remote)
        run.swap["app_paused"] = app_pauses
        if app_pauses:
            self._set_run_bit(False)
            self.host.log_msg("Swap started: the app paused the pump.")
        else:
            self.host.log_msg("Swap started. The pump is in local mode: pause it at its touchscreen.")
        self._save()
        self._update_bar(self.clock())
        self.refresh()

    def done_swap(self, auto=False):
        run = self.run
        if not self._live() or not run.swap:
            return
        if self.mirror is not None:
            self._send("run.done", sure=("Swap done?", self._sure_text("Swap done: run the pump again")))
            return
        now = self.clock()
        st = self.status()
        app_paused = run.swap.get("app_paused")
        changes = [colrun.Change(**c) for c in run.swap["changes"]]
        text = colrun.visit_text(colrun.Visit(changes[0].time_h, changes), run.by_id(), sep="\n")
        finished = set(run.finished)
        run.finish_swap(now, self._counter(st), auto=auto)
        for col in run.columns:
            if col.id in run.finished and col.id not in finished:
                self._alert("run", f"Column {col.label()} finished")
        if run.status == "ended":
            self._alert("run", f"Column run ended: {run.name}", "All columns finished.")
        if app_paused:
            if st is not None and st.head_open:
                self.host.log_error("Swap done, but the pump head is open: close it, then press Resume pump.")
            else:
                self._set_run_bit(True)
                self.host.log_msg(
                    "The pump resumed by itself: Done wasn't pressed in time."
                    if auto
                    else "Swap done: pump running again."
                )
        else:
            self._done_grace_until = now + DONE_GRACE_S
            self.host.log_msg("Swap done. Start the pump at its touchscreen if it isn't running.")
        if auto:
            play("alarm")
            self._alert("resumed", "Done wasn't pressed: the pump resumed by itself", text)
        self._save()
        self._update_bar(self.clock())
        self.refresh()

    def _bar_done(self):
        if self.run.hold:
            self.end_hold()
        else:
            self.done_swap()

    def cancel_swap(self):
        run = self.run
        if not self._live() or not run.swap:
            return
        if self.mirror is not None:
            self._send("run.cancel_swap", sure=("Cancel the swap?", self._sure_text("Cancel the swap")))
            return
        app_paused = run.swap.get("app_paused")
        run.cancel_swap(self.clock())
        if app_paused:
            self._set_run_bit(True)
        self.host.log_msg("Swap cancelled: nothing was changed.")
        self._save()
        self._update_bar(self.clock())
        self.refresh()

    def cmd_swap_now(self):
        visit = self.run.next_visit() if self._live() else None
        if visit is None or self.run.swap:
            return
        text = colrun.visit_text(visit, self.run.by_id(), sep="\n")
        due = self.run.at(visit.time_h)
        if not self.host._confirm(
            "Swap now?",
            f"Do the visit due {colrun.fmt_when(due)} now?\n\n{text}\n\nThe swap bar then guides you.",
        ):
            return
        self.start_swap()

    def cmd_resume_pump(self):
        if self.mirror is not None:
            self._send("run.resume_pump", sure=("Resume the pump?", self._sure_text("Run the pump again")))
            return
        st = self.status()
        if st is None:
            self._warn("Resume pump", "The pump isn't answering.")
            return
        if st.head_open:
            self._warn("Resume pump", "The pump head is open. Close it first.")
            return
        if not st.remote:
            self._warn("Resume pump", "The pump is in local mode: start it at its touchscreen.")
            return
        self._set_run_bit(True)
        self.host.log_msg("Column run: pump resumed.")

    def cmd_hold(self):
        if not self._live() or self.run.swap or self.run.hold:
            return
        dialog = HoldDialog(self, self._who_items(), self.run.resume_min)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.start_hold(dialog.reason.currentText(), dialog.who.currentText())

    def start_hold(self, reason, who=""):
        """Pause the pump for something that isn't a swap (the app pauses it in remote mode)."""
        run = self.run
        if not self._live() or run.swap or run.hold:
            return
        if self.mirror is not None:
            self._send("run.hold", {"reason": reason, "who": who.strip()})
            return
        now = self.clock()
        st = self.status()
        try:
            run.begin_hold(now, who.strip(), reason)
        except ValueError as e:
            self._warn("Pause", str(e))
            return
        app_pauses = bool(st and st.remote)
        run.hold["app_paused"] = app_pauses
        if app_pauses:
            self._set_run_bit(False)
            self.host.log_msg(f"Paused for {run.hold['reason']}: the app paused the pump.")
        else:
            self.host.log_msg(
                f"Paused for {run.hold['reason']}. The pump is in local mode: pause it at its touchscreen."
            )
        self._save()
        self._update_bar(self.clock())
        self.refresh()

    def end_hold(self, auto=False):
        run = self.run
        if not self._live() or not run.hold:
            return
        if self.mirror is not None:
            self._send(
                "run.end_hold", sure=("End the pause?", self._sure_text("End the pause: run the pump again"))
            )
            return
        now = self.clock()
        st = self.status()
        app_paused = run.hold.get("app_paused")
        reason = run.hold["reason"]
        run.end_hold(now, auto=auto)
        if app_paused:
            if st is not None and st.head_open:
                self.host.log_error(
                    "The pause is over, but the pump head is open: close it, then press Resume pump."
                )
            else:
                self._set_run_bit(True)
                self.host.log_msg(
                    f"The pause for {reason} ran long: the pump resumed by itself."
                    if auto
                    else "Pump running again."
                )
        else:
            self._done_grace_until = now + DONE_GRACE_S
            self.host.log_msg("Start the pump at its touchscreen if it isn't running.")
        if auto:
            play("alarm")
            self._alert("resumed", f"The pause for {reason} ran long: the pump resumed by itself")
        self._save()
        self._update_bar(self.clock())
        self.refresh()

    # --- outflow bottles ---------------------------------------------------------------------

    def save_bottles(self, values=None):
        """The masses typed in the swap bar (or ``values``: ``{column id: (mass, emptied to)}``)."""
        run = self.run
        if not run.weigh:
            return False
        if values is None:
            values, problem = self.bar.bottle_values()
            if problem:
                self._warn("Outflow bottles", problem)
                return False
        if self.mirror is not None:
            sent = {cid: list(pair) for cid, pair in values.items()}
            self._send(
                "run.save_bottles", {"values": sent}, on_done=lambda ok: ok and self.bar.clear_bottles()
            )
            return True
        run.record_bottles(self.clock(), values)
        self.bar.clear_bottles()
        self._save()
        self._update_bar(self.clock())
        self.refresh()
        return True

    def skip_bottles(self):
        if self.run.weigh and self.mirror is not None:
            self._send(
                "run.skip_bottles",
                sure=("Skip the bottle masses?", self._sure_text("Skip the bottle masses")),
            )
            return
        if self.run.weigh:
            self.run.skip_bottles(self.clock())
            self.bar.clear_bottles()
            self._save()
            self._update_bar(self.clock())
            self.refresh()

    def silence(self):
        if self.mirror is not None:
            self._alarm_silenced = self.alarm_text  # quiet here at once; the other computer follows
            self._send("alarm.silence")
            self.refresh()
            return
        self._alarm_silenced = self.alarm_text
        self.refresh()

    def _sure_text(self, what):
        return f"{what} on {self.mirror_name}?"

    # --- the clock ----------------------------------------------------------------------------

    def tick(self, now=None):
        """Every second: feed the pump's status to the run, resume a long swap, sound alarms,
        save, and refresh the bar and the pages."""
        now = self.clock() if now is None else now
        run = self.run
        if self.mirror is not None:
            self._mirror_tick(now)
            return
        if not self.active():
            self._set_alarm("")
            self._update_bar(now)
            return
        host = self.host
        st = self.status()
        link_back = st is not None and not self._had_status
        self._had_status = st is not None
        if st is not None:
            self._last_remote = st.remote
            run.observe(
                now,
                link_ok=True,
                running=st.moving,
                ok=st.ok,
                head_open=st.head_open,
                remote=st.remote,
                counter=st.cum_volume,
            )
        else:
            run.observe(now, link_ok=False, remote=self._last_remote)
        if st is not None:
            self._restart_if_needed(now, st, link_back)
        if run.swap and run.swap.get("app_paused") and run.swap_overrun(now):
            if st is not None and st.remote and st.ok and not st.head_open:
                self.done_swap(auto=True)
        if run.hold and run.hold.get("app_paused") and run.hold_overrun(now):
            if st is not None and st.remote and st.ok and not st.head_open:
                self.end_hold(auto=True)
        if run.status != "running":  # the last swap ended the run
            self._set_alarm("")
            self._update_bar(now)
            return
        self._maybe_summary(now)
        alarm = run.alarm(now)
        if alarm and now < self._done_grace_until and run.problem() == "stopped":
            alarm = ""
        if host.connected:
            self._unconnected_since = None
        else:
            # Not straight away: the app reconnects by itself a moment after it opens.
            if self._unconnected_since is None:
                self._unconnected_since = now
            if now - self._unconnected_since >= colrun.STOP_ALARM_S:
                alarm = (
                    "The app isn't connected to the pump, so it can't watch the column run. "
                    "Connect on the Pump tab."
                )
        self._set_alarm(alarm)
        if alarm and alarm != self._alarm_silenced and now - self._alarm_sounded >= ALARM_REPEAT_S:
            self._alarm_sounded = now
            play("alarm")
            QApplication.alert(self.window(), 0)
        if now - self._last_save >= SAVE_EVERY_S or run._new_events:
            run.touch(now, st.cum_volume if st else None)
            self._save()
        self._update_bar(now)
        if self.isVisible():
            self.refresh(now, light=True)

    def _restart_if_needed(self, now, st, link_back):
        """In remote mode, start the pump again when it stopped only because the app or the
        link was gone: after the app reopens a run that was pumping, or when the link comes
        back after the pump stopped for lack of answers. Never with the head open or a fault."""
        run = self.run
        check, self._resume_check = self._resume_check, False
        if run.swap or run.hold or st.moving or not st.remote or not st.ok or st.head_open:
            return
        if not run.auto_restart:
            return
        pause = run.current_pause()
        if check:
            reason = "the app was reopened and the pump had been running"
        elif link_back and pause and pause["reason"] == "stop" and pause["detail"].startswith("no answer"):
            reason = "the link to the pump came back"
        else:
            return
        if self._set_run_bit(True):
            run.log(now, f"The app started the pump again: {reason}.", kind="restart")
            self.host.log_msg(f"Column run: started the pump again ({reason}).")

    def _set_alarm(self, text):
        if text != self.alarm_text:
            self.alarm_text = text
            if not text:
                self._alarm_silenced = ""
            self.host.refresh_alarm()
        # Discord: once per alarm (the counter in its text doesn't make it a new one), and once
        # when it clears.
        key = text.split(" Counter ")[0]
        if key and key != self._alarm_alerted:
            self._alarm_alerted = key
            self._alert("stop", "Column run alarm", text)
        elif not key and self._alarm_alerted:
            self._alarm_alerted = ""
            if self.active():
                self._alert("running", "The alarm cleared", "The pump is running again.")

    # --- the swap bar -------------------------------------------------------------------------

    def _update_bar(self, now):
        bar = self.bar
        run = self.run
        ro = getattr(run, "read_only", False) and self.mirror is None
        weigh = run.weigh if run.weigh and run.weigh_bottles and not ro else None
        if not self._live() and not (weigh and run.status == "ended"):
            bar.hide()
            self._bar_state = None
            return
        cols = run.by_id()
        if weigh:
            if self._bottles_for != weigh["t"]:
                self._bottles_for = weigh["t"]
                bar.clear_bottles()
            bar.set_bottle_columns([(cid, cols[cid].label()) for cid in weigh["columns"] if cid in cols])
        bar.bottles.setVisible(bool(weigh))
        bar.done_btn.setText("Resume" if run.hold else "Done")
        lines = []
        if run.swap:
            swap = run.swap
            changes = [colrun.Change(**c) for c in swap["changes"]]
            text = _html_lines(colrun.visit_text(colrun.Visit(changes[0].time_h, changes), cols, sep="\n"))
            took = colrun.fmt_duration(now - swap["started"])
            if swap.get("app_paused"):
                back = colrun.fmt_when(swap["started"] + run.resume_min * 60)
                how = (
                    "The pump is paused. Change the cartridges, then press <b>Done</b>. "
                    f"It resumes by itself at {back}."
                )
            else:
                how = (
                    "The pump is in local mode: <b>pause it at its touchscreen</b>, change the "
                    "cartridges, press "
                    "<b>Done</b>, then start the pump at the touchscreen."
                )
            ids = run.put_on(changes)
            put_on = f"<br>Put on: {html.escape(', '.join(ids))}" if ids else ""
            lines.append(f"<b>Swap in progress</b> ({took})<br>• {text}{put_on}<br>{how}")
            state = "swap"
        elif run.hold:
            hold = run.hold
            took = colrun.fmt_duration(now - hold["started"])
            if hold.get("app_paused"):
                back = colrun.fmt_when(hold["started"] + run.resume_min * 60)
                how = f"Press <b>Resume</b> when you're done. It resumes by itself at {back}."
            else:
                how = (
                    "The pump is in local mode: <b>pause it at its touchscreen</b>, then press "
                    "<b>Resume</b> and start it at the touchscreen when you're done."
                )
            lines.append(f"<b>Pump paused</b> for {html.escape(hold['reason'])} ({took}). {how}")
            state = "hold"
        else:
            visit, due, state = run.visit_due(now) if self._live() else (None, None, None)
            if state in ("soon", "due"):
                text = _html_lines(colrun.visit_text(visit, cols, sep="\n"))
                if state == "due":
                    late = now - due
                    lateness = f", {colrun.fmt_duration(late)} late" if late >= 60 else ""
                    head = f"<b>Swap due now</b> ({colrun.fmt_when(due)}{lateness})"
                else:
                    head = f"<b>Swap due at {colrun.fmt_when(due)}</b> (in {colrun.fmt_duration(due - now)})"
                ids = run.put_on(visit.changes)
                put_on = f"<br>Put on: {html.escape(', '.join(ids))}" if ids else ""
                lines.append(f"{head}<br>• {text}{put_on}")
        if weigh and state != "swap":
            lines.insert(
                0,
                f"<b>Weigh the outflow bottles</b> (swap at {colrun.fmt_when(weigh['t'])}) and type their "
                "masses below. If you empty a bottle into waste, type its mass after emptying too.",
            )
        if not lines:
            bar.hide()
            self._bar_state = state
            return
        bar.label.setText("<br>".join(lines))
        swapping = state in ("swap", "hold")
        bar.start_btn.setVisible(state in ("soon", "due"))
        bar.earlier_btn.setVisible(state in ("soon", "due"))
        bar.done_btn.setVisible(swapping)
        bar.cancel_btn.setVisible(state == "swap")
        bar.who.setVisible(state in ("soon", "due", "swap"))
        bar.who.setEnabled(not swapping)
        if bar.who.count() == 0 or (bar.who.property("items") != self._who_items()):
            current = bar.who.currentText()
            bar.who.clear()
            bar.who.addItems(self._who_items())
            bar.who.setProperty("items", self._who_items())
            if current:
                bar.who.setCurrentText(current)
        bar.setStyleSheet(BAR_DUE_STYLE if state == "due" else BAR_STYLE)
        bar.show()
        if state != self._bar_state:
            if state in ("soon", "due"):
                play("warn")
                QApplication.alert(self.window(), 0)
                self._bar_sounded = now
                if self.mirror is None:
                    self.host.log_msg(
                        "Column run: " + ("a swap is due now." if state == "due" else "a swap is due soon.")
                    )
                    self._alert_visit(state, visit, due, now)
            self._bar_state = state
        elif state == "due" and now - self._bar_sounded >= OVERDUE_REPEAT_S:
            play("warn")
            QApplication.alert(self.window(), 0)
            self._bar_sounded = now
        if state == "due" and now - self._due_alerted >= DUE_REMIND_S and self.mirror is None:
            self._alert_visit("late", visit, due, now)

    def _alert_visit(self, state, visit, due, now):
        cols = self.run.by_id()
        body = colrun.visit_text(visit, cols, sep="\n")
        ids = self.run.put_on(visit.changes)
        fields = [("Put on", "\n".join(ids))] if ids else []
        if state == "soon":
            self._alert("soon", f"Swap due at {colrun.fmt_when(due)}", body, fields)
            return
        self._due_alerted = now
        if state == "due":
            self._alert("due", f"Swap due now ({colrun.fmt_when(due)})", body, fields)
        else:
            late = colrun.fmt_duration(now - due)
            self._alert(
                "due",
                f"Swap still not done: due {colrun.fmt_when(due)}, {late} late",
                body,
                fields,
                priority=ntfy_notify.LATE_PRIORITY,
            )

    # --- set-up page ----------------------------------------------------------------------------

    def _fill_setup(self):
        run = self.run
        self._refreshing = True
        try:
            self.name_edit.setText(run.name)
            self.run_id_edit.setText(run.run_id)
            self.bottles_box.setChecked(run.weigh_bottles)
            self._fill_discord()
            self.planned_edit.setDateTime(_qdt(run.start or run.planned_start or self.clock()))
            self.limit_spin.setValue(run.limit_ml)
            first, last = run.staffed or (0, 24)
            self.staffed_from.setValue(int(first))
            self.staffed_to.setValue(int(last))
            self.warn_spin.setValue(int(run.warn_min))
            self.resume_spin.setValue(int(run.resume_min))
            self.restart_box.setChecked(run.auto_restart)
            self.people_edit.setText(self._config().get("column_run_people", ""))
            self._fill_columns()
        finally:
            self._refreshing = False
        self._update_setup_state()

    def _fill_columns(self):
        run = self.run
        table = self.columns_table
        was = self._refreshing
        self._refreshing = True
        try:
            table.setRowCount(len(run.columns))
            names = sorted(self.schedules)
            for r, col in enumerate(run.columns):
                table.setItem(r, 0, _item(col.id, True))
                table.setItem(r, 1, _item(col.material, True))
                table.setItem(r, 2, _item(col.channel, True))
                table.setItem(r, 3, _item(f"{col.flow_ml_min:g}", True))
                table.setItem(r, 4, _item(f"{col.bed_ml:g}", True))
                # One schedule box per row, made once and refilled: a box replaced while it is
                # being drawn can linger on screen over the other cells.
                combo = table.cellWidget(r, 5)
                if combo is None:
                    combo = QComboBox()
                    combo.currentIndexChanged.connect(
                        lambda _i, row=r, box=combo: self._schedule_chosen(row, box)
                    )
                    table.setCellWidget(r, 5, combo)
                combo.blockSignals(True)
                combo.clear()
                combo.addItem("(none)", "")
                for name in names:
                    combo.addItem(name, name)
                if col.schedule and col.schedule not in names and col.fractions:
                    combo.addItem(f"{col.schedule} (in this run)", col.schedule)
                combo.setCurrentIndex(max(0, combo.findData(col.schedule)))
                combo.blockSignals(False)
        finally:
            self._refreshing = was
        table.resizeColumnsToContents()

    def _update_setup_state(self):
        run = self.run
        setup = run.status == "setup" and not getattr(run, "read_only", False)
        for w in (
            self.name_edit,
            self.run_id_edit,
            self.add_col_btn,
            self.remove_col_btn,
            self.columns_table,
            self.planned_edit,
        ):
            w.setEnabled(setup)
        live = run.status != "ended" and not getattr(run, "read_only", False)
        for w in (
            self.limit_spin,
            self.staffed_from,
            self.staffed_to,
            self.warn_spin,
            self.resume_spin,
            self.restart_box,
            self.bottles_box,
        ):
            w.setEnabled(live)
        self.load_csv_btn.setEnabled(not getattr(run, "read_only", False))
        self.people_edit.setEnabled(self.mirror is None)
        if self.mirror is not None:
            self.setup_note.setText(
                f"This is {html.escape(self.mirror_name)}'s column run: its set-up is changed on that "
                "computer. Swaps can be moved, dropped and added on the Calendar page."
            )
        elif run.status == "running":
            self.setup_note.setText(
                "The run is going: its columns and schedules are fixed. The limit, staffed hours and "
                "warnings can "
                "still change; edit swaps on the Calendar page."
            )
        elif run.status == "ended":
            self.setup_note.setText("This run has ended. Start run sets up a new one with the same columns.")
        else:
            self.setup_note.setText(
                "Set up the columns, load the schedule CSVs and pick one per column. The Calendar page "
                "shows every "
                "visit before you start."
            )
        problems = run.check() if setup else []
        self.check_label.setText(
            "<span style='color:#ff9b6b;'>Before starting: " + html.escape(" ".join(problems)) + "</span>"
            if problems
            else ""
        )
        names = ", ".join(
            f"{n} ({len(fr)} fractions, {colrun.fmt_hours(fr[-1].end_h)} h)"
            for n, fr in sorted(self.schedules.items())
        )
        self.schedules_label.setText(names or "none loaded yet")
        pinned = sum(len(f.changes) for fr in self.schedules.values() for f in fr)
        swap_list = self._config().get("column_run_swap_list", "")
        if pinned:
            self.swap_list_label.setText(
                f"Cartridge changes from the swap list{' ' + swap_list if swap_list else ''}: {pinned}. "
                "Fractions without one get the SOP's rule (the swap time nearest an even split)."
            )
        elif self.schedules:
            self.swap_list_label.setText(
                "No swap list loaded: cartridge changes follow the SOP's rule (the swap time nearest an even "
                "split)."
            )
        else:
            self.swap_list_label.setText("")

    def _setup_changed(self):
        if self._refreshing:
            return
        run = self.run
        if getattr(run, "read_only", False) or run.status == "ended":
            return
        if run.status == "setup":
            run.name = self.name_edit.text().strip() or run.name
            run.run_id = (
                colrun.safe_name(self.run_id_edit.text()).replace(" ", "")
                if self.run_id_edit.text().strip()
                else ""
            )
            run.planned_start = float(self.planned_edit.dateTime().toSecsSinceEpoch())
        run.limit_ml = self.limit_spin.value()
        first, last = self.staffed_from.value(), self.staffed_to.value()
        run.staffed = None if (first <= 0 and last >= 24) or first >= last else (first, last)
        run.warn_min = self.warn_spin.value()
        run.resume_min = self.resume_spin.value()
        run.auto_restart = self.restart_box.isChecked()
        run.weigh_bottles = self.bottles_box.isChecked()
        if not run.weigh_bottles:
            run.weigh = None
        self._save()
        self._update_setup_state()
        self.refresh()

    def _people_changed(self):
        self._config()["column_run_people"] = self.people_edit.text().strip()
        self.host.save_all_settings()

    def _columns_edited(self):
        if self._refreshing or self.run.status != "setup":
            return
        table = self.columns_table
        for r, col in enumerate(self.run.columns):

            def cell(c, default="", r=r):
                item = table.item(r, c)
                return item.text().strip() if item else default

            col.id = cell(0) or col.id
            col.material = cell(1)
            for c, attr, cast in ((2, "channel", int), (3, "flow_ml_min", float), (4, "bed_ml", float)):
                try:
                    setattr(col, attr, cast(cell(c)))
                except ValueError:
                    pass
        self._save()
        self._update_setup_state()

    def _schedule_chosen(self, row, combo):
        if self._refreshing or self.run.status != "setup":
            return
        name = combo.currentData()
        col = self.run.columns[row]
        col.schedule = name or ""
        col.fractions = copy.deepcopy(self.schedules.get(name, [])) if name else []
        self._save()
        self._update_setup_state()
        self.refresh()

    def add_schedule(self, name, fractions):
        """Keep a schedule (from CSV) for the columns to pick; columns already on a schedule of
        that name get the new fractions."""
        self.schedules[name] = list(fractions)
        if self.run.status == "setup":
            for col in self.run.columns:
                if col.schedule == name:
                    col.fractions = copy.deepcopy(self.schedules[name])
        self._save()
        self._fill_columns()
        self._update_setup_state()
        self.refresh()

    def cmd_load_schedule(self):  # the 2.0 name
        self.cmd_load_plan()

    def cmd_load_plan(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Load the plan's CSVs (schedules and swap list)", "", "CSV files (*.csv);;All files (*)"
        )
        if paths:
            self.load_plan_files(paths)

    def load_plan_files(self, paths):
        """Load schedule CSVs and a swap list together: the schedules first, then the swap list's
        cartridge changes put in them and its swaps checked against them. Returns (what was
        loaded, problems)."""
        loaded, problems, lists, names = [], [], [], []
        for path in paths:
            name = os.path.splitext(os.path.basename(path))[0]
            try:
                with open(path, encoding="utf-8-sig", newline="") as f:
                    text = f.read()
                if colrun.is_swap_list(text):
                    lists.append((name, colrun.parse_swap_list(text, name)))
                    continue
                if colrun.is_cartridge_list(text):
                    loaded.append(
                        self._load_cartridge_list(name, colrun.parse_cartridge_list(text, name), problems)
                    )
                    continue
                fractions = colrun.parse_schedule(text, name)
            except (OSError, UnicodeDecodeError, colrun.ScheduleError) as e:
                problems.append(str(e))
                continue
            self.schedules[name] = fractions
            names.append(name)
            loaded.append(f"{name} ({len(fractions)} fractions, {colrun.fmt_hours(fractions[-1].end_h)} h)")
        # A swap list goes with the schedules picked with it (all of them if it came alone).
        target = {n: self.schedules[n] for n in names} if names else self.schedules
        for name, items in lists[-1:]:
            count, trouble = colrun.apply_swap_list(items, target)
            problems.extend(f"{name}: {t}" for t in trouble)
            self._config()["column_run_swap_list"] = name
            loaded.append(f"{name} ({len(items)} pauses, {count} cartridge changes put in the schedules)")
        if len(lists) > 1:
            problems.append("Only one swap list can be used: the last one picked was.")
        if self.run.status == "setup":
            for col in self.run.columns:
                if col.schedule in self.schedules:
                    col.fractions = copy.deepcopy(self.schedules[col.schedule])
            for col in self.run.columns:
                most = colrun.largest_cartridge_ml(col.fractions, col.flow_ml_min) if col.fractions else 0
                if most > self.run.limit_ml + 0.5:
                    problems.append(
                        f"Column {col.label()}: a planned cartridge takes {most:.0f} mL at "
                        f"{col.flow_ml_min:g} mL/min, above the limit ({self.run.limit_ml:.0f} mL), so the "
                        "app would add cartridge changes. Set the limit on the Setup page to at least that "
                        "if the plan is right."
                    )
        elif loaded:
            problems.append("The run going keeps its own schedules: these are for the next run.")
        self._save()
        self._fill_columns()
        self._update_setup_state()
        self.refresh()
        if loaded:
            self.host.log_msg("Loaded " + "; ".join(loaded) + ".")
        if problems:
            self._warn("Load plan CSVs", "\n".join(problems))
        return loaded, problems

    def _load_cartridge_list(self, name, columns, problems):
        """A plan with one row per cartridge: a schedule per column, picked for the run's column
        with that ID (while setting up), with the plan's cartridge IDs and back-ups."""
        by_id = self.run.by_id()
        by_channel = {str(c.channel): c for c in self.run.columns}
        picked = []
        for cid, (media, fractions) in columns.items():
            sched = f"{name} col {cid}"
            self.schedules[sched] = fractions
            col = by_id.get(cid) or by_channel.get(cid)  # the plan's column 1 is channel 1
            if col is None:
                problems.append(f"{name}: the run has no column {cid}; its schedule is {sched}.")
            elif self.run.status == "setup":
                col.schedule = sched
                if media and not col.material:
                    col.material = media
                picked.append(col.id)
        backups = sum(len(f.backups) for _, fr in columns.values() for f in fr)
        extra = f", {backups} back-ups" if backups else ""
        where = f", picked for columns {', '.join(picked)}" if picked else ""
        return f"{name} ({len(columns)} columns{extra}{where})"

    def cmd_add_column(self):
        if self.run.status != "setup":
            return
        n = len(self.run.columns) + 1
        ids = {c.id for c in self.run.columns}
        name = next(f"CR{i}" for i in range(n, n + 100) if f"CR{i}" not in ids)
        self.run.columns.append(colrun.Column(name, "", min(n, 4)))
        self._save()
        self._fill_columns()
        self._update_setup_state()

    def cmd_remove_column(self):
        if self.run.status != "setup" or not self.run.columns:
            return
        row = self.columns_table.currentRow()
        row = row if 0 <= row < len(self.run.columns) else len(self.run.columns) - 1
        del self.run.columns[row]
        self._save()
        self._fill_columns()
        self._update_setup_state()

    # --- calendar edits -------------------------------------------------------------------------

    def _selected_visit(self):
        row = self.cal_table.currentRow()
        visits = self.run.visits()
        return visits[row] if 0 <= row < len(visits) else None

    def _base(self):
        return self.run.start or self.run.planned_start or self.clock()

    def cmd_move(self):
        visit = self._selected_visit()
        if visit is None:
            return
        cols = [ch.column for ch in visit.changes if ch.kind in ("fraction", "end")]
        if not cols:
            self._warn(
                "Move swap",
                "This visit only has cartridge changes. They follow the swaps and the staffed hours: move a "
                "swap, or change the staffed hours or the cartridge limit on the Setup page.",
            )
            return
        base = self._base()
        dialog = WhenDialog(
            self,
            "Move swap",
            f"Move the swap at {colrun.fmt_when(base + visit.time_h * 3600)} for {', '.join(cols)} to:",
            base + visit.time_h * 3600,
            earliest=self.clock() if self.run.start else None,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.move_visit(visit, dialog.epoch())

    def move_visit(self, visit, epoch):
        cols = [ch.column for ch in visit.changes if ch.kind in ("fraction", "end")]
        new_h = (epoch - self._base()) / 3600.0
        old_h = next(ch.time_h for ch in visit.changes if ch.kind in ("fraction", "end"))
        return self.move_hours(cols, old_h, new_h)

    def move_hours(self, cols, old_h, new_h):
        """Move the swap of columns ``cols`` at hour ``old_h`` of the run to hour ``new_h``."""
        if self.mirror is not None:
            self._send("run.move_swap", {"columns": list(cols), "old_h": old_h, "new_h": new_h})
            return True
        try:
            self.run.move_boundary(self.clock(), cols, old_h, new_h)
        except colrun.EditError as e:
            self._warn("Move swap", str(e))
            return False
        self._save()
        self.refresh()
        return True

    def cmd_drop(self):
        visit = self._selected_visit()
        if visit is None:
            return
        cols = [ch for ch in visit.changes if ch.kind == "fraction"]
        if not cols:
            self._warn("Drop swap", "Only a swap between two fractions can be dropped.")
            return
        names = self.run.by_id()
        text = "; ".join(
            f"{names[c.column].label()}: {names[c.column].fractions[c.fraction].name} + "
            f"{names[c.column].fractions[c.fraction + 1].name}"
            for c in cols
        )
        if not self.host._confirm("Drop swap", f"Collect these fractions together?\n\n{text}"):
            return
        self.drop_fractions([(c.column, c.fraction) for c in cols])

    def drop_fractions(self, pairs):
        """Merge fraction ``f`` of each ``(column, f)`` with the next one."""
        if self.mirror is not None:
            self._send("run.drop_swap", {"changes": [list(p) for p in pairs]})
            return True
        ok = True
        try:
            for column, fraction in sorted(pairs):
                self.run.merge(self.clock(), column, fraction)
        except colrun.EditError as e:
            self._warn("Drop swap", str(e))
            ok = False
        self._save()
        self.refresh()
        return ok

    def cmd_add_swap(self):
        run = self.run
        live = [c for c in run.columns if c.id not in run.finished and c.fractions]
        if not live:
            return
        base = self._base()
        start = max(self.clock(), base) + 3600
        dialog = WhenDialog(
            self, "Add swap", "Split the fraction going at this time in two, for:", start, live
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.add_swap(dialog.epoch(), dialog.chosen())

    def add_swap(self, epoch, column_ids):
        if self.mirror is not None:
            self._send("run.add_swap", {"epoch": epoch, "columns": list(column_ids)})
            return True
        hours = (epoch - self._base()) / 3600.0
        ok = True
        try:
            for cid in column_ids:
                self.run.split(self.clock(), cid, hours)
        except colrun.EditError as e:
            self._warn("Add swap", str(e))
            ok = False
        self._save()
        self.refresh()
        return ok

    def cmd_export_calendar(self):
        rows = self.run.calendar_rows(planned_start=self._base())
        if not rows:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export calendar", f"{colrun.safe_name(self.run.name)} calendar.csv", "CSV files (*.csv)"
        )
        if path:
            try:
                colrun._write_csv(path, list(rows[0]), rows)
            except OSError as e:
                self._warn("Export calendar", str(e))

    # --- a swap's real clock time ------------------------------------------------------------

    def cmd_fix_swap_time(self):
        run = self.run
        if not run.start or getattr(run, "mirror_waiting", False):
            return
        item = self.log_table.currentItem()
        index = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if index is None or not 0 <= index < len(run.rows):
            self._warn("Fix swap time", "Click the row of a cartridge that went on in that swap first.")
            return
        group = run.swap_group(index)
        if not group:
            self._warn(
                "Fix swap time",
                "That cartridge went on when the run started, not in a swap: there is no swap time to fix.",
            )
            return
        cols = run.by_id()
        choices = []
        for i, j in group:
            new, old = run.rows[i], run.rows[j]
            col = cols.get(new["column"])
            label = col.label() if col else new["column"]
            choices.append(
                (new["column"], f"{label}: {old.get('cart_id', '')} off, {new.get('cart_id', '')} on")
            )
        off_t = run.rows[group[0][1]]["end_t"]
        on_t = run.rows[group[0][0]]["start_t"]
        earliest = max(run.rows[j]["start_t"] for _, j in group) + 60
        now = self.clock()
        text = (
            f"The swap recorded at {colrun.fmt_stamp(on_t)}. Set when it really happened: the old "
            "cartridges' end and the new ones' start change in the log (the pump counter stays as it "
            "was read). Notion's Actual on and Actual off are still the record for volumes."
        )
        dialog = SwapTimesDialog(
            self,
            "Fix swap time",
            text,
            off_t,
            on_t,
            earliest,
            max(now, on_t),
            self._who_items(),
            self._config().get("column_run_last_who", ""),
            choices,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        off, on = dialog.times()
        self.fix_swap_time(index, off, on, dialog.chosen(), dialog.who_text())

    def fix_swap_time(self, index, off_t, on_t, column_ids=None, who=""):
        """Set the clock times of the swap that put on fraction-log row ``index``."""
        if self.mirror is not None:
            self._send(
                "run.fix_swap_time",
                {"index": index, "off": off_t, "on": on_t, "columns": list(column_ids or []), "who": who},
            )
            return True
        try:
            n = self.run.fix_swap_time(self.clock(), index, off_t, on_t, column_ids or None, who)
        except colrun.EditError as e:
            self._warn("Fix swap time", str(e))
            return False
        self.host.log_msg(f"Column run: swap time fixed on {n} column(s).")
        self._save()
        self.refresh()
        return True

    def cmd_swapped_earlier(self):
        run = self.run
        if not self._live() or run.swap or run.hold:
            return
        now = self.clock()
        visit, due, state = run.visit_due(now) if self.mirror is None else (run.next_visit(), None, None)
        if visit is None:
            return
        due = due if due is not None else run.at(visit.time_h)
        starts = [r["start_t"] for c in visit.columns() for r in [run.open_row(c)] if r is not None]
        earliest = (max(starts) if starts else run.start) + 60
        when = min(max(due, earliest), now)
        text = (
            "These cartridges were changed without pressing Start swap and Done:\n"
            + colrun.visit_text(visit, run.by_id(), sep="\n")
            + "\n\nType when the old ones came off and the new ones went on. The log takes those times; "
            "the pump isn't touched."
        )
        dialog = SwapTimesDialog(
            self,
            "Swapped earlier",
            text,
            when,
            when,
            earliest,
            now,
            self._who_items(),
            self.bar.who.currentText() or self._config().get("column_run_last_who", ""),
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        off, on = dialog.times()
        self.swapped_earlier(off, on, dialog.who_text())

    def swapped_earlier(self, off_t, on_t, who=""):
        """Record the swap due now as done between ``off_t`` and ``on_t`` (no button was pressed)."""
        run = self.run
        if self.mirror is not None:
            self._send("run.swapped_earlier", {"off": off_t, "on": on_t, "who": who})
            return True
        now = self.clock()
        finished = set(run.finished)
        if run.weigh:
            run.skip_bottles(now)
        try:
            run.record_past_swap(now, self._counter(), off_t, on_t, who)
        except ValueError as e:
            self._warn("Swapped earlier", str(e))
            return False
        if who:
            self._config()["column_run_last_who"] = who
        for col in run.columns:
            if col.id in run.finished and col.id not in finished:
                self._alert("run", f"Column {col.label()} finished")
        if run.status == "ended":
            self._alert("run", f"Column run ended: {run.name}", "All columns finished.")
        self.host.log_msg("Column run: a swap done earlier was recorded.")
        self._save()
        self._update_bar(self.clock())
        self.refresh()
        return True

    # --- log notes ------------------------------------------------------------------------------

    def _log_edited(self, item):
        if self._refreshing:
            return
        key = LOG_SHOWN[item.column()]
        if key not in LOG_EDITABLE:
            return
        index = item.data(Qt.ItemDataRole.UserRole)
        if index is None:
            return
        self.edit_log(index, key, item.text().strip())

    def edit_log(self, index, key, text):
        """A note or bottle mass typed in the fraction log (row ``index`` of the run's rows)."""
        if key not in LOG_EDITABLE:
            return False
        if self.mirror is not None:
            self._send("run.log_edit", {"index": index, "key": key, "text": text})
            return True
        if not (0 <= index < len(self.run.rows)):
            return False
        row = self.run.rows[index]
        if key == "Notes":
            row["notes"] = text
        else:
            field = "bottle_start" if key == "Bottle start (g)" else "bottle_end"
            try:
                row[field] = float(text.replace(",", ".")) if text else None
            except ValueError:
                self._warn("Fraction log", f"{key}: that isn't a number.")
                return False
            self.run.log(
                self.clock(),
                f"{key} of {row['column']} {row['fraction']} typed in the log: {text or 'cleared'}.",
            )
        self._save()
        return True

    # --- Discord ------------------------------------------------------------------------------

    def _discord(self):
        return discord_notify.settings(self._config().get("column_run_discord"))

    def _ntfy(self):
        return ntfy_notify.settings(self._config().get("column_run_ntfy"))

    def _secrets(self):
        secrets = getattr(self.host, "secrets_data", None)
        return secrets if isinstance(secrets, dict) else {}

    def _webhook(self):
        return self._secrets().get("discord_webhook", "")

    def _topic(self):
        return self._secrets().get("ntfy_topic", "")

    def _fill_discord(self):
        cfg, ncfg = self._discord(), self._ntfy()
        was, self._refreshing = self._refreshing, True
        try:
            self.discord_on.setChecked(cfg["enabled"])
            self.webhook_edit.setText(self._webhook())
            self.mention_edit.setText(cfg["mention_id"])
            self.mention_kind.setCurrentIndex(max(0, self.mention_kind.findData(cfg["mention_kind"])))
            self.ntfy_on.setChecked(ncfg["enabled"])
            self.topic_edit.setText(self._topic())
            self.click_edit.setText(ncfg["click"])
            self.ping_edit.setText(self._secrets().get("healthchecks_url", ""))
        finally:
            self._refreshing = was

    def _set_secret(self, key, value):
        secrets = getattr(self.host, "secrets_data", None)
        if secrets is not None and value != secrets.get(key, ""):
            secrets[key] = value
            self.host.save_secrets()

    def _discord_changed(self):
        if self._refreshing:
            return
        saved = dict(self._config().get("column_run_discord") or {})
        saved["enabled"] = self.discord_on.isChecked()
        saved["mention_id"] = self.mention_edit.text().strip()
        saved["mention_kind"] = self.mention_kind.currentData()
        self._config()["column_run_discord"] = saved
        nsaved = dict(self._config().get("column_run_ntfy") or {})
        nsaved["enabled"] = self.ntfy_on.isChecked()
        nsaved["click"] = self.click_edit.text().strip()
        self._config()["column_run_ntfy"] = nsaved
        self.host.save_all_settings()
        url = self.webhook_edit.text().strip()
        topic = self.topic_edit.text().strip()
        ping = self.ping_edit.text().strip()
        self._set_secret("discord_webhook", url)
        self._set_secret("ntfy_topic", topic)
        self._set_secret("healthchecks_url", ping)
        problems = [
            (discord_notify.check_url(url) if url else "")
            or discord_notify.check_mention(saved["mention_id"]),
            ntfy_notify.check_topic(topic) if (topic or nsaved["enabled"]) else "",
            ntfy_notify.check_click(nsaved["click"]),
            ntfy_notify.check_ping_url(ping),
        ]
        problem = " ".join(p for p in problems if p)
        self.alert_status.setText(
            f"<span style='color:#ff9b6b;'>{html.escape(problem)}</span>" if problem else ""
        )

    def cmd_make_topic(self):
        if self.topic_edit.text().strip() and not self.host._confirm(
            "Make a new topic?",
            "Phones subscribed to the old topic stop getting alerts until they add the new one. "
            "Make a new one?",
        ):
            return
        self.topic_edit.setText(ntfy_notify.new_topic())
        self.topic_show.setChecked(True)
        self._discord_changed()

    def _alert(self, event, title, body="", fields=(), test=False, on_done=None, priority=None):
        """Send one alert to Discord and to ntfy, each if it's switched on for ``event`` (``test``:
        always, to whichever is set up). An alert starts with the name of whoever is on duty when
        the rota has one. ``on_done(channel, sent, problem)`` hears from each. True if any went."""
        if self.mirror is not None and not test:
            return False  # the computer that runs the column sends its alerts
        name = "" if test else self.rota.on_duty(self.clock())
        if name:
            title = f"{name}: {title}"
        sent = False
        cfg = self._discord()
        url = self._webhook()
        if url and (test or (cfg["enabled"] and cfg["events"].get(event, False))):
            note = discord_notify.Note(
                event, title, body, list(fields), ping=test or cfg["pings"].get(event, False)
            )
            footer = f"{self.run.name} · {self.computer}"
            done = (lambda ok, why: on_done("Discord", ok, why)) if on_done else None
            sent |= bool(self.notifier.send(url, note, cfg["mention_id"], cfg["mention_kind"], footer, done))
        ncfg = self._ntfy()
        topic = self._topic()
        if topic and (test or (ncfg["enabled"] and ncfg["events"].get(event, False))):
            note = ntfy_notify.Note(
                event if event in ntfy_notify.EVENTS else "test",
                title,
                body,
                list(fields),
                priority,
                ncfg["click"],
            )
            done = (lambda ok, why: on_done("ntfy", ok, why)) if on_done else None
            sent |= bool(self.ntfy.send(ncfg["server"], topic, note, done))
        return sent

    def send_test_alert(self):
        self._discord_changed()
        url, topic = self._webhook(), self._topic()
        problem = (discord_notify.check_url(url) if url else "") or (
            ntfy_notify.check_topic(topic) if topic else ""
        )
        if not url and not topic:
            problem = "Set up Discord (a webhook) or ntfy (a topic) first."
        if problem:
            self.alert_status.setText(f"<span style='color:#ff9b6b;'>{html.escape(problem)}</span>")
            return False
        self._test_results = {name: None for name, on in (("Discord", url), ("ntfy", topic)) if on}
        self.alert_status.setText("Sending…")
        return self._alert(
            "test",
            "Test alert from the Masterflex pump app",
            "If this reached your phone, swap and stop alerts will too.",
            test=True,
            on_done=lambda channel, ok, problem: self._signals.test_result.emit(channel, ok, problem),
        )

    def _test_result(self, channel, ok, problem):
        self._test_results[channel] = (ok, problem)
        parts = []
        for name, result in self._test_results.items():
            if result is None:
                parts.append(f"{name}: sending…")
            elif result[0]:
                parts.append(f"{name}: sent, check your phone.")
            else:
                parts.append(
                    f"<span style='color:#ff9b6b;'>{name}: not sent: {html.escape(result[1])}</span>"
                )
        self.alert_status.setText(" ".join(parts))

    def close_alerts(self, timeout=2.0):
        """Before the app closes: send what's queued (a run-ended alert) first, then stop."""
        self.heartbeat.stop()
        self.notifier.close(timeout)
        self.ntfy.close(timeout)

    # --- the morning summary -------------------------------------------------------------------

    def summary(self, now):
        """(title, body) of the morning summary for the day of ``now``."""
        run = self.run
        day = time.localtime(now)
        midnight = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1))
        tomorrow = time.mktime((day.tm_year, day.tm_mon, day.tm_mday + 1, 0, 0, 0, 0, 0, -1))
        cols = run.by_id()
        lines = []
        for visit in run.visits():
            due = run.at(visit.time_h)
            if due >= tomorrow:
                break
            if due < midnight:
                continue
            kind = colrun.visit_kind(visit).lower()
            lines.append(
                f"{time.strftime('%H:%M', time.localtime(due))} {kind}: {colrun.visit_text(visit, cols)}"
            )
        date = time.strftime("%a %d %b", day)
        count = len(lines)
        title = f"{date}: {count} visit{'s' if count != 1 else ''}" if count else f"{date}: no visits today"
        state = self.alarm_text or ("Pump running." if run.problem() is None else "")
        body = "\n".join(lines + ([state] if state else []))
        body += "\nNo summary by 07:15 means the app or the lab PC is down: check the pump."
        return title, body

    def _maybe_summary(self, now):
        lt = time.localtime(now)
        if not (SUMMARY_HOUR <= lt.tm_hour < SUMMARY_UNTIL_HOUR):
            return
        today = time.strftime("%Y-%m-%d", lt)
        cfg = self._config()
        if cfg.get("column_run_summary_day") == today:
            return
        cfg["column_run_summary_day"] = today
        self.host.save_all_settings()
        title, body = self.summary(now)
        self._alert("summary", title, body)

    # --- refreshing -----------------------------------------------------------------------------

    def refresh(self, now=None, light=False):
        now = self.clock() if now is None else now
        run = self.run
        if run.status == "running":
            if run.start > now:
                elapsed = f"time zero in {colrun.fmt_duration(run.start - now)}"
            else:
                elapsed = f"running for {colrun.fmt_duration(now - run.start)}"
            alarm = " <span style='color:#ff6b6b;'>⚠ alarm</span>" if self.alarm_text else ""
            self.status_label.setText(f"<b>{html.escape(run.name)}</b>: {elapsed}{alarm}")
        elif run.status == "ended":
            self.status_label.setText(f"<b>{html.escape(run.name)}</b>: ended {colrun.fmt_stamp(run.ended)}")
        else:
            self.status_label.setText(f"<b>{html.escape(run.name)}</b>: set-up (not started)")
        page = self.pages.currentIndex()
        self._refresh_run_page(now)
        if page == 0 or not light:
            self._refresh_events()
        if not light:
            self._update_setup_state()
        # Tables you select in or type in are rebuilt every few seconds, not every tick, and the
        # log never while a note is being typed.
        heavy = not light or now - self._last_heavy >= 15
        if heavy:
            self._last_heavy = now
        if (page == 2 and heavy) or not light:
            self._refresh_calendar()
        editing = self.log_table.state() == QAbstractItemView.State.EditingState
        if ((page == 3 and heavy) or not light) and not editing:
            self._refresh_log(now)

    def _refresh_run_page(self, now):
        run = self.run
        running = self._live()
        self.start_run_btn.setVisible(run.status != "running" and not getattr(run, "mirror_waiting", False))
        self.start_run_btn.setText("Start run…" if run.status == "setup" else "New run…")
        self.swap_now_btn.setEnabled(running and not run.swap and run.next_visit() is not None)
        self.end_run_btn.setEnabled(running)
        self.silence_btn.setVisible(bool(self.alarm_text) and self.alarm_text != self._alarm_silenced)
        self.resume_btn.setVisible(running and run.problem() in ("stopped", "head", "fault") and not run.swap)
        self.hold_btn.setEnabled(running and not run.swap and not run.hold)
        self.open_folder_btn.setEnabled(bool(run.folder))
        if run.status == "setup":
            visit = run.next_visit()
            first = (
                colrun.fmt_when(run.at(visit.time_h, run.planned_start), now)
                if visit and run.planned_start
                else ""
            )
            self.next_label.setText(
                f"Not started. First visit {first} if it starts at the planned time."
                if first
                else "Not started."
            )
        elif running:
            visit, due, state = run.visit_due(now)
            if run.swap:
                self.next_label.setText("<b>Swap in progress</b>: see the orange bar.")
            elif run.hold:
                self.next_label.setText(
                    f"<b>Paused</b> for {html.escape(run.hold['reason'])}: see the orange bar."
                )
            elif visit is None:
                self.next_label.setText("No more visits.")
            else:
                when = "now" if state == "due" else f"in {colrun.fmt_duration(due - now)}"
                text = colrun.visit_text(visit, run.by_id(), sep="; ")
                self.next_label.setText(
                    f"<b>Next visit:</b> {colrun.fmt_when(due, now)} ({when}): {html.escape(text)}"
                )
        else:
            self.next_label.setText("")
        rows = run.column_status(now)
        table = self.now_table
        table.setRowCount(len(rows))
        for r, item in enumerate(rows):
            col, row = item["column"], item["row"]
            if item["finished"]:
                cells = [col.label(), col.channel, "finished", "", "", "", _small(item["bv"]), ""]
            elif row is None:
                first = col.fractions[0].name if col.fractions else "(no schedule)"
                cells = [col.label(), col.channel, first, "1", "", "", "", ""]
            else:
                nxt = item["next"]
                nxt_text = ""
                if nxt and nxt[0]:
                    ch = nxt[1]
                    what = {"fraction": "swap", "cartridge": "cartridge", "end": "end"}[ch.kind]
                    nxt_text = f"{colrun.fmt_when(nxt[0], now)} ({what})"
                cells = [
                    col.label(),
                    col.channel,
                    col.fractions[row["frac"]].name,
                    row.get("cart_id") or colrun.cart_letter(row["cartridge"]),
                    colrun.fmt_when(row["start_t"], now),
                    f"{_small(item['in_cartridge_ml'])} of {run.limit_ml:.0f}",
                    _small(item["bv"]),
                    nxt_text,
                ]
            for c, value in enumerate(cells):
                table.setItem(r, c, _item(value))
            if row is not None and item["in_cartridge_ml"] > run.limit_ml:
                table.item(r, 5).setForeground(QColor("#ff6b6b"))

    def _refresh_events(self):
        events = self.run.events[-MAX_EVENTS_SHOWN:]
        key = (id(self.run), len(self.run.events), events[-1][0] if events else None)
        if key == self._events_key:
            return
        self._events_key = key
        self.events_list.clear()
        for t, text in reversed(events):
            self.events_list.addItem(f"{colrun.fmt_stamp(t)}  {text}")

    def _refresh_calendar(self):
        run = self.run
        base = self._base()
        visits = run.visits()
        cols = run.by_id()
        table = self.cal_table
        table.setRowCount(len(visits))
        nights = weekends = cartridges = 0
        for r, v in enumerate(visits):
            t = base + v.time_h * 3600
            flags = colrun.when_flags(t)
            nights += "night" in flags
            weekends += "weekend" in flags
            cartridges += colrun.visit_kind(v) == "Cartridges"
            cells = [
                colrun.fmt_when(t, base),
                f"day {int(v.time_h // 24)}, {colrun.fmt_hours(v.time_h)} h",
                colrun.visit_kind(v),
                ", ".join(flags),
                colrun.visit_text(v, cols),
            ]
            for c, value in enumerate(cells):
                table.setItem(r, c, _item(value))
            if "night" in flags:
                table.item(r, 3).setForeground(QColor("#ff9b6b"))
        if not visits:
            self.cal_summary.setText("No visits planned. Pick a schedule for each column on the Setup page.")
        else:
            what = (
                "still to come"
                if run.start
                else f"if the run starts {datetime.fromtimestamp(base):%a %d %b %H:%M}"
            )
            self.cal_summary.setText(
                f"<b>{len(visits)} visits</b> {what}: {nights} at night, {weekends} at weekends, "
                f"{cartridges} only for cartridge changes (limit {run.limit_ml:.0f} mL per cartridge)."
            )
        table.resizeColumnsToContents()

    def _refresh_log(self, now):
        run = self.run
        rows = run.log_rows(now) if run.start else []
        table = self.log_table
        self._refreshing = True
        try:
            table.setRowCount(len(rows))
            for r, row in enumerate(reversed(rows)):
                index = len(rows) - 1 - r
                for c, key in enumerate(LOG_SHOWN):
                    item = _item(row.get(key, ""), editable=key in LOG_EDITABLE)
                    item.setData(Qt.ItemDataRole.UserRole, index)
                    table.setItem(r, c, item)
        finally:
            self._refreshing = False
        if rows and self._log_fitted != id(run):  # fit the columns once a run has rows
            self._log_fitted = id(run)
            table.resizeColumnsToContents()
            id_col = LOG_SHOWN.index("Cartridge ID")
            table.setColumnWidth(id_col, table.columnWidth(id_col) + 30)  # later IDs can be wider

    # --- helpers --------------------------------------------------------------------------------

    def open_folder(self, name=""):
        folder = self.run.folder
        if not folder or self.opener is None:
            return
        self.opener(os.path.join(folder, name) if name else folder)

    def _warn(self, title, text):
        self.host.log_error(f"{title}: {text}")
        # A remote command (remote_ui.py) gets the warning in its answer: no box pops up here.
        if self.remote_sink is None and QApplication.platformName() != "offscreen":
            QMessageBox.warning(self, title, text)

    def close_question(self):
        """What to ask before the app closes while a run is going, or "" to close freely."""
        if not self.active():
            return ""
        st = self.status()
        if st is not None and st.remote:
            return (
                f"The column run “{self.run.name}” is going and the pump is in remote mode: closing "
                "the app stops "
                "the pump, and every column with it, until the app is open again.\n\nClose anyway?"
            )
        return (
            f"The column run “{self.run.name}” is going. The pump keeps running, but nothing watches "
            "it: no swap "
            "warnings and no alarms until the app is open again.\n\nClose anyway?"
        )


def _next_monday_8(now):
    """Next Monday 08:00 (the plan's start), for the calendar of a new set-up."""
    dt = datetime.fromtimestamp(now)
    days = (7 - dt.weekday()) % 7 or 7
    start = dt.replace(hour=8, minute=0, second=0, microsecond=0) + timedelta(days=days)
    return start.timestamp()
