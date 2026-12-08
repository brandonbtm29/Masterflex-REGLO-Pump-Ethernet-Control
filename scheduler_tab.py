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
from datetime import datetime, timedelta

from PyQt6.QtCore import QDateTime, Qt, QTimer
from PyQt6.QtGui import QColor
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
import protocol as proto

log = logging.getLogger("masterflex_pump")

TICK_MS = 1000
SAVE_EVERY_S = 60  # the run is saved at least this often (and whenever something happens)
ALARM_REPEAT_S = 15  # an alarm sounds again this often until it's silenced
OVERDUE_REPEAT_S = 600  # an overdue visit flashes and sounds again this often
DONE_GRACE_S = 60  # after Done in local mode, this long to start the pump before it's an alarm
MAX_EVENTS_SHOWN = 300
PAGES = ("Run", "Setup", "Calendar", "Log")

BAR_STYLE = (
    "QFrame#swapBar { background: #8a4b00; border: 1px solid #F0A030; border-radius: 4px; }"
    "QFrame#swapBar QLabel { color: white; font-size: 14px; }"
)
BAR_DUE_STYLE = (
    "QFrame#swapBar { background: #b85c00; border: 2px solid #FFC060; border-radius: 4px; }"
    "QFrame#swapBar QLabel { color: white; font-size: 15px; font-weight: bold; }"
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
    "Fraction",
    "Cartridge",
    "Start",
    "End",
    "Hours",
    "Paused (min)",
    "Est. volume (mL)",
    "Pump counter change",
    "Bed volumes at end",
    "Placed by",
    "Removed by",
    "Status",
    "Notes",
]


def default_columns():
    return [colrun.Column(f"CR{i}", "", i) for i in range(1, 5)]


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
    """The orange bar: what's due, who's swapping, Start swap / Done / Cancel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("swapBar")
        self.setStyleSheet(BAR_STYLE)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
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
        self.done_btn = QPushButton("Done")
        self.done_btn.setStyleSheet(BIG_BUTTON)
        layout.addWidget(self.done_btn)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setToolTip("Nothing was changed: run the pump again and keep the same cartridges")
        layout.addWidget(self.cancel_btn)
        self.hide()


class StartRunDialog(QDialog):
    """When time zero was (now, or a little earlier) and who started it."""

    def __init__(self, parent, now, summary, who_items):
        super().__init__(parent)
        self.setWindowTitle("Start the column run")
        layout = QVBoxLayout(self)
        text = QLabel(summary)
        text.setWordWrap(True)
        layout.addWidget(text)
        form = QFormLayout()
        self.when = QDateTimeEdit(_qdt(now))
        self.when.setDisplayFormat("ddd d MMM yyyy HH:mm")
        self.when.setMaximumDateTime(_qdt(now))
        self.when.setMinimumDateTime(_qdt(now - 24 * 3600))
        self.when.setToolTip(
            "Time zero: when influent reached the columns. Set it back if you started earlier."
        )
        form.addRow("Time zero:", self.when)
        self.who = QComboBox()
        self.who.setEditable(True)
        self.who.addItems(who_items)
        form.addRow("Started by:", self.who)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Start run")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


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
        self.bar = SwapBar()
        self.bar.start_btn.clicked.connect(lambda: self.start_swap())
        self.bar.done_btn.clicked.connect(lambda: self.done_swap())
        self.bar.cancel_btn.clicked.connect(lambda: self.cancel_swap())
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
        form.addWidget(self.name_edit, 0, 1, 1, 3)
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
            "Most a cartridge takes. Longer fractions get cartridge changes inside them."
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
            "Cartridge changes the app adds go no later than the end of these hours, so nobody has to come "
            "at night. 0 to 24 turns this off. Swaps from the schedule CSV are never moved."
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
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        layout.addLayout(form)

        sched_row = QHBoxLayout()
        sched_row.addWidget(QLabel("<b>Schedules</b>"))
        self.schedules_label = QLabel()
        self.schedules_label.setWordWrap(True)
        sched_row.addWidget(self.schedules_label, 1)
        self.load_csv_btn = QPushButton("Load schedule CSV…")
        self.load_csv_btn.setToolTip(
            "A CSV with a fraction column and its start and end in hours after the start "
            "(start_h, end_h), or one elapsed column like 12-24. A volume column is kept for the record."
        )
        self.load_csv_btn.clicked.connect(lambda: self.cmd_load_schedule())
        sched_row.addWidget(self.load_csv_btn)
        layout.addLayout(sched_row)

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
        layout.addStretch()
        return scroll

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
                "One row per cartridge per column. Double-click Notes to type a note. The whole log is in "
                "fraction_log.csv in the run folder, with the pump counter at both ends of each cartridge."
            )
        )
        self.log_table = _table(LOG_SHOWN)
        self.log_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.log_table.itemChanged.connect(self._note_edited)
        layout.addWidget(self.log_table, 1)
        buttons = QHBoxLayout()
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
        run = colrun.Run(f"Column run {datetime.now():%Y-%m-%d}", default_columns(), computer=self.computer)
        run.planned_start = _next_monday_8(self.clock())
        return run

    def active(self):
        """True while a run is going (on this computer)."""
        return (
            self.run is not None
            and self.run.status == "running"
            and not getattr(self.run, "read_only", False)
        )

    def _save(self, run=None):
        run = run or self.run
        if getattr(run, "read_only", False):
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
        people = [p.strip() for p in (self._config().get("column_run_people") or "").split(",") if p.strip()]
        last = self._config().get("column_run_last_who", "")
        if last and last not in people:
            people.insert(0, last)
        return people

    # --- the run: start, swaps, end ----------------------------------------------------------

    def begin_run(self, t0=None, who=""):
        """Start the run now (time zero ``t0``, by default now). Returns "" or why not."""
        run = self.run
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
        run.begin(now, st.cum_volume if st else None, who=who, t0=t0)
        folder = self._new_folder(run.name)
        run.folder = folder
        self._config()["column_run_active"] = os.path.relpath(folder, self.runs_dir)
        self._config().pop("column_run_draft", None)
        self.host.save_all_settings()
        self._save()
        self.host.log_msg(f"Column run “{run.name}” started. Its record is in {folder}.")
        self.refresh()
        return ""

    def cmd_start_run(self):
        run = self.run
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
        dialog = StartRunDialog(self, now, "\n\n".join(lines), self._who_items())
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        t0 = float(dialog.when.dateTime().toSecsSinceEpoch())
        problem = self.begin_run(t0 if abs(t0 - now) > 60 else None, dialog.who.currentText().strip())
        if problem:
            self._warn("Start run", problem)

    def end_run(self, stop_pump=False):
        run = self.run
        if run.status != "running":
            return
        run.end(self.clock(), self._counter())
        if stop_pump:
            self._set_run_bit(False)
        self._save()
        self._config().pop("column_run_active", None)
        self.host.save_all_settings()
        self.host.log_msg(f"Column run “{run.name}” ended.")
        self._set_alarm("")
        self.refresh()

    def cmd_end_run(self):
        if not self.active():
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
        )
        run.planned_start = _next_monday_8(self.clock())
        self.run = run
        self._save()
        self._fill_setup()
        self.refresh()

    def start_swap(self, who=None):
        run = self.run
        if not self.active() or run.swap:
            return
        now = self.clock()
        who = (self.bar.who.currentText() if who is None else who).strip()
        st = self.status()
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
        self.refresh()

    def done_swap(self, auto=False):
        run = self.run
        if not self.active() or not run.swap:
            return
        now = self.clock()
        st = self.status()
        app_paused = run.swap.get("app_paused")
        run.finish_swap(now, self._counter(st), auto=auto)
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
        self._save()
        self.refresh()

    def cancel_swap(self):
        run = self.run
        if not self.active() or not run.swap:
            return
        app_paused = run.swap.get("app_paused")
        run.cancel_swap(self.clock())
        if app_paused:
            self._set_run_bit(True)
        self.host.log_msg("Swap cancelled: nothing was changed.")
        self._save()
        self.refresh()

    def cmd_swap_now(self):
        visit = self.run.next_visit() if self.active() else None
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

    def silence(self):
        self._alarm_silenced = self.alarm_text
        self.refresh()

    # --- the clock ----------------------------------------------------------------------------

    def tick(self, now=None):
        """Every second: feed the pump's status to the run, resume a long swap, sound alarms,
        save, and refresh the bar and the pages."""
        now = self.clock() if now is None else now
        run = self.run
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
        alarm = run.alarm(now)
        if alarm and now < self._done_grace_until and run.problem() == "stopped":
            alarm = ""
        if not host.connected:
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
        if not run.auto_restart or run.swap or st.moving or not st.remote or not st.ok or st.head_open:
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

    # --- the swap bar -------------------------------------------------------------------------

    def _update_bar(self, now):
        bar = self.bar
        run = self.run
        if not self.active():
            bar.hide()
            self._bar_state = None
            return
        cols = run.by_id()
        if run.swap:
            swap = run.swap
            changes = [colrun.Change(**c) for c in swap["changes"]]
            text = colrun.visit_text(colrun.Visit(changes[0].time_h, changes), cols, sep="<br>• ")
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
            bar.label.setText(f"<b>Swap in progress</b> ({took})<br>• {text}<br>{how}")
            state = "swap"
        else:
            visit, due, state = run.visit_due(now)
            if state not in ("soon", "due"):
                bar.hide()
                self._bar_state = state
                return
            text = colrun.visit_text(visit, cols, sep="<br>• ")
            if state == "due":
                late = now - due
                lateness = f", {colrun.fmt_duration(late)} late" if late >= 60 else ""
                head = f"<b>Swap due now</b> ({colrun.fmt_when(due)}{lateness})"
            else:
                head = f"<b>Swap due at {colrun.fmt_when(due)}</b> (in {colrun.fmt_duration(due - now)})"
            bar.label.setText(f"{head}<br>• {text}")
        swapping = state == "swap"
        bar.start_btn.setVisible(not swapping)
        bar.done_btn.setVisible(swapping)
        bar.cancel_btn.setVisible(swapping)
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
                self.host.log_msg(
                    "Column run: " + ("a swap is due now." if state == "due" else "a swap is due soon.")
                )
            self._bar_state = state
        elif state == "due" and now - self._bar_sounded >= OVERDUE_REPEAT_S:
            play("warn")
            QApplication.alert(self.window(), 0)
            self._bar_sounded = now

    # --- set-up page ----------------------------------------------------------------------------

    def _fill_setup(self):
        run = self.run
        self._refreshing = True
        try:
            self.name_edit.setText(run.name)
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
            self.load_csv_btn,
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
        ):
            w.setEnabled(live)
        if run.status == "running":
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

    def _setup_changed(self):
        if self._refreshing:
            return
        run = self.run
        if getattr(run, "read_only", False) or run.status == "ended":
            return
        if run.status == "setup":
            run.name = self.name_edit.text().strip() or run.name
            run.planned_start = float(self.planned_edit.dateTime().toSecsSinceEpoch())
        run.limit_ml = self.limit_spin.value()
        first, last = self.staffed_from.value(), self.staffed_to.value()
        run.staffed = None if (first <= 0 and last >= 24) or first >= last else (first, last)
        run.warn_min = self.warn_spin.value()
        run.resume_min = self.resume_spin.value()
        run.auto_restart = self.restart_box.isChecked()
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

    def cmd_load_schedule(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Load a fraction schedule", "", "CSV files (*.csv);;All files (*)"
        )
        if not path:
            return
        try:
            fractions = colrun.load_schedule(path)
        except (OSError, UnicodeDecodeError, colrun.ScheduleError) as e:
            self._warn("Load schedule", str(e))
            return
        name = os.path.splitext(os.path.basename(path))[0]
        self.add_schedule(name, fractions)
        self.host.log_msg(
            f"Loaded schedule {name}: {len(fractions)} fractions, {colrun.fmt_hours(fractions[-1].end_h)} h."
        )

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
        try:
            for ch in sorted(cols, key=lambda c: c.column):
                self.run.merge(self.clock(), ch.column, ch.fraction)
        except colrun.EditError as e:
            self._warn("Drop swap", str(e))
        self._save()
        self.refresh()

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
        hours = (epoch - self._base()) / 3600.0
        try:
            for cid in column_ids:
                self.run.split(self.clock(), cid, hours)
        except colrun.EditError as e:
            self._warn("Add swap", str(e))
        self._save()
        self.refresh()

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

    # --- log notes ------------------------------------------------------------------------------

    def _note_edited(self, item):
        if self._refreshing or item.column() != LOG_SHOWN.index("Notes"):
            return
        index = item.data(Qt.ItemDataRole.UserRole)
        if index is None or not (0 <= index < len(self.run.rows)):
            return
        self.run.rows[index]["notes"] = item.text().strip()
        self._save()

    # --- refreshing -----------------------------------------------------------------------------

    def refresh(self, now=None, light=False):
        now = self.clock() if now is None else now
        run = self.run
        if run.status == "running":
            elapsed = colrun.fmt_duration(now - run.start)
            alarm = " <span style='color:#ff6b6b;'>⚠ alarm</span>" if self.alarm_text else ""
            self.status_label.setText(f"<b>{html.escape(run.name)}</b>: running for {elapsed}{alarm}")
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
        running = self.active()
        self.start_run_btn.setVisible(run.status != "running")
        self.start_run_btn.setText("Start run…" if run.status == "setup" else "New run…")
        self.swap_now_btn.setEnabled(running and not run.swap and run.next_visit() is not None)
        self.end_run_btn.setEnabled(running)
        self.silence_btn.setVisible(bool(self.alarm_text) and self.alarm_text != self._alarm_silenced)
        self.resume_btn.setVisible(running and run.problem() in ("stopped", "head", "fault") and not run.swap)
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
                cells = [col.label(), col.channel, "finished", "", "", "", f"{item['bv']:.0f}", ""]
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
                    row["cartridge"],
                    colrun.fmt_when(row["start_t"], now),
                    f"{item['in_cartridge_ml']:.0f} of {run.limit_ml:.0f}",
                    f"{item['bv']:.0f}",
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
                    item = _item(row.get(key, ""), editable=key == "Notes")
                    if key == "Notes":
                        item.setData(Qt.ItemDataRole.UserRole, index)
                    table.setItem(r, c, item)
        finally:
            self._refreshing = False

    # --- helpers --------------------------------------------------------------------------------

    def open_folder(self, name=""):
        folder = self.run.folder
        if not folder or self.opener is None:
            return
        self.opener(os.path.join(folder, name) if name else folder)

    def _warn(self, title, text):
        self.host.log_error(f"{title}: {text}")
        if QApplication.platformName() != "offscreen":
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
