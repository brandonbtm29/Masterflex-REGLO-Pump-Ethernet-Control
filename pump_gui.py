"""Masterflex REGLO pump controller: a PyQt6 GUI that drives the pump over EtherNet/IP."""

__version__ = "2.7.0"

import os
import sys

# --- Code vs data -----------------------------------------------------------
# Code lives in a git clone; data (run logs) lives in the app's own SyncThing folder:
# ~/SyncThing/MasterFlex Pump by default (see default_data_dir). Override with
# UAKRON_APP_DATA_DIR (this app's folder) or UAKRON_DATA_DIR (the parent folder).
# Importing this module only works out these paths; main() creates folders and
# changes into the data folder.
script_dir = os.path.dirname(os.path.abspath(__file__))
DATA_FOLDER_NAME = "MasterFlex Pump"
OLD_SYNC_FOLDER = "UAkron Playground"  # the SyncThing folder all the lab apps shared before Nov 2026


def default_data_dir(home=None):
    """``~/SyncThing/MasterFlex Pump``: the app's own SyncThing folder. A computer that doesn't have it
    yet but still has the data in the old shared folder (``~/SyncThing/UAkron Playground/...``)
    keeps using that one until SyncThing brings the new one."""
    sync = os.path.join(home or os.path.expanduser("~"), "SyncThing")
    new = os.path.join(sync, DATA_FOLDER_NAME)
    old = os.path.join(sync, OLD_SYNC_FOLDER, DATA_FOLDER_NAME)
    return old if not os.path.isdir(new) and os.path.isdir(old) else new


DATA_DIR = os.environ.get("UAKRON_APP_DATA_DIR") or (
    os.path.join(os.environ["UAKRON_DATA_DIR"], DATA_FOLDER_NAME)
    if os.environ.get("UAKRON_DATA_DIR")
    else default_data_dir()
)
# Settings live in the app folder by default, gitignored. The "Settings Folder" option
# (settings_location.py) can point them at a synced folder instead, e.g. "Settings"
# inside the data folder.
if script_dir not in sys.path:
    sys.path.insert(0, script_dir)
import crash_log
import diagnostics
import dispense
import protocol as proto
import rail
import remote_api
import remote_ui
import remote_view
import runlog
import scheduler_tab
import settings_location
import shortcuts
import simpump
import single_instance
import updates

APP_DIR = settings_location.app_folder(script_dir)
CONFIG_DIR = settings_location.resolve(APP_DIR, DATA_DIR)
SETTINGS_FILES = ["pump_config.json", "secrets.json"]
# Window size and position: this computer only, so it stays in the app folder (gitignored)
# even when the settings above are in a synced folder.
WINDOW_STATE_FILE = os.path.join(APP_DIR, "window_state.json")
# Run logs are data: kept in Data/ inside the pump's data folder.
LOG_DIR = os.path.join(DATA_DIR, "Data")
RUN_LOG = os.path.join(LOG_DIR, "run_log.csv")
RUN_LOG_BACKUP = os.path.join(LOG_DIR, "run_log_backup.csv")
COLUMN_RUNS_DIR = os.path.join(LOG_DIR, "Column runs")  # one folder per column run (scheduler_tab.py)
SIMULATOR_NAMES = ("sim", "simulator")  # pump addresses that connect to simpump.SimulatedPump
ASSETS = os.path.join(script_dir, "assets")
APP_NAME = "Masterflex REGLO Pump Control"
DEFAULT_TOKENS = ("Column Name", "Material", "Bed length", "Run #")  # a new install's metadata tokens

import html
import json
import logging
import platform
import re
import shutil
import struct
import subprocess
import threading
import time
import webbrowser

from PyQt6.QtCore import QByteArray, QEvent, QLocale, QObject, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDoubleValidator,
    QFont,
    QFontMetrics,
    QIcon,
    QIntValidator,
    QKeySequence,
    QShortcut,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

# isort: split
# Import qdarktheme after PyQt6 so it picks up the same Qt binding.
import qdarktheme

try:
    from pycomm3 import CIPDriver, LogixDriver

    # Minimal EtherNet/IP driver bypassing strict identity handshakes
    class PumpDriver(LogixDriver):
        def _initialize_driver(self, *args, **kwargs):
            # Bypass strict Rockwell PLC identity checks that crash on Masterflex pumps
            pass

        def get_plc_info(self) -> dict:
            return {"product_name": "Unknown Masterflex Pump"}

    PYCOMM3_AVAILABLE = True
except ImportError:
    PYCOMM3_AVAILABLE = False

MASTERFLEX_ORANGE = "#F04E23"
VERSION_STYLE_CURRENT = "QPushButton { color: grey; border: none; padding: 0 4px; }"
VERSION_STYLE_OLD = (
    f"QPushButton {{ color: white; background-color: {MASTERFLEX_ORANGE}; font-weight: bold; "
    "border: none; border-radius: 3px; padding: 2px 8px; }"
)
GREEN, RED, BLUE = "#28a745", "#dc3545", "#007bff"
ALARM_STYLE = (
    f"QLabel {{ background-color: {RED}; color: white; font-weight: bold; font-size: 14px; "
    "border-radius: 4px; padding: 8px 12px; }"
)
MODE_NAMES = ["Continuous", "Time", "Volume"]
RIGHT_PANEL_MIN = 350
MIN_WINDOW_WIDTH = 800  # px the readouts and logs need beside the left panel
HISTORY_COLUMNS = ["Date/Time", "Event", "Mode", "Flow", "In CSV", "Details"]
FLOW_UNITS = proto.FLOW_UNITS
TUBE_CODES_MM = proto.TUBE_CODES_MM
log = logging.getLogger("masterflex_pump")


def number_validator(parent):
    """Accept plain decimal numbers (0 or more) with a dot, whatever the computer's locale."""
    validator = QDoubleValidator(0.0, 1e9, 6, parent)
    validator.setNotation(QDoubleValidator.Notation.StandardNotation)
    validator.setLocale(QLocale.c())
    return validator


def _duration(seconds):
    """'0.5 s' for short times, else '1:15' / '1:02:05'."""
    return f"{seconds:.1f} s" if seconds < 10 else dispense.format_seconds(seconds)


def program_estimate(mode, unit, *, flow, volume, on_time, off_time, batch):
    """The Parameters box's estimate line, from the text in its boxes. Time mode: the volume each
    dispense pumps. Volume mode: how long each dispense takes. Both: the whole program."""
    try:
        flow, volume, on_time = float(flow), float(volume), float(on_time)
        off_time, batch = float(off_time or 0), int(batch or 0)
    except ValueError:
        return "Est. Time: --"
    per = proto.unit_seconds(unit)  # None for RPM and %: no volume per second to work from
    if mode == dispense.TIME:
        each = on_time
        if per and flow > 0:
            amount = f"≈ {flow * on_time / per:.4g} {proto.volume_unit(unit)} per dispense"
        else:
            amount = f"{_duration(each)} per dispense"
    elif mode == dispense.VOLUME:
        if not per or flow <= 0 or volume <= 0:
            return "Est. Time: --" if per else "Est. Time: can't estimate for RPM or %"
        each = volume / flow * per
        amount = f"Est. Time: {_duration(each)} per dispense"
    else:
        return ""
    if batch <= 0:
        return f"{amount}\nRepeats until stopped."
    if batch == 1:
        return amount
    total = batch * each + (batch - 1) * max(off_time, 0)
    return f"{amount}\nWhole program ({batch} dispenses, {batch - 1} pauses): ≈ {_duration(total)}"


def button_style(color, *, big=False):
    """A coloured button that still looks greyed out when it's disabled."""
    size = " font-size: 16px; padding: 8px 22px;" if big else ""
    return (
        f"QPushButton {{ background-color: {color}; color: white; font-weight: bold;{size} }}"
        "QPushButton:disabled { background-color: #3a3a3a; color: #808080; }"
    )


# pycomm3 logs every message it sends at INFO ("Sending generic message", "... completed"): about
# 40 lines a second while connected, which fills the 3 x 1 MB error log in about ten minutes and
# pushes real errors out of it. Its warnings and errors still go to the log. Its own loggers
# (pycomm3.cip_driver.CIPDriver, pycomm3.cip_driver, ...) don't set a level, so they take this one.
CHATTY_LOGGERS = ("pycomm3",)


def quiet_chatty_loggers():
    """Keep libraries' routine INFO messages out of the error log. main() calls this right after
    crash_log.setup(); the app's own INFO messages still go in."""
    for name in CHATTY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


# Copy Diagnostics leaves out the pump's address and other network names (they're private).
HIDDEN = "[hidden]"
_IPV4 = re.compile(r"(?<!\d)(?<!\d\.)(?:\d{1,3}\.){3}\d{1,3}(?!\d)(?!\.\d)")  # not part of a longer number


def hide_network_details(text, names=()):
    """Replace IP addresses and the given host or computer names in ``text`` with [hidden]."""
    for name in sorted({str(n).strip() for n in names if n and str(n).strip()}, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", HIDDEN, text, flags=re.IGNORECASE)
    return _IPV4.sub(HIDDEN, text)


def open_path(path):
    """Open a file or folder with the computer's default app."""
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def _flow_text(st):
    """The flow rate a status reports, in the pump's own unit."""
    return f"{st.flow:.4f} {proto.FLOW_UNITS.get(st.unit_code, '')}".strip()


class CollapsibleBox(QWidget):
    """A section with a title bar that opens and closes it. ``plain``: no title bar, always open
    (a section that has the rail panel's title instead)."""

    def __init__(self, title="", parent=None, expanded=True, plain=False):
        super().__init__(parent)
        self.plain = plain
        expanded = expanded or plain
        self.toggle_button = QToolButton(checkable=True, checked=expanded)
        self.title_text = title
        self.toggle_button.setStyleSheet(
            "QToolButton { border: none; font-weight: bold; text-align: left; padding: 5px; background-color: #333; color: white; border-radius: 3px; margin-bottom: 2px; } QToolButton:hover { background-color: #444; }"
        )
        self.toggle_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.toggle_button.clicked.connect(self.on_toggle)
        self.toggled_by_user = None  # set by the window: called with (title, expanded) to save it

        self.content_area = QWidget()
        self.content_area.setVisible(expanded)
        self.on_toggle(expanded)

        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(0)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.addWidget(self.toggle_button)
        main_layout.addWidget(self.content_area)
        if plain:
            self.toggle_button.hide()

    def on_toggle(self, checked):
        title = self.title_text.replace("&", "&&")  # a single & would become a keyboard shortcut
        self.toggle_button.setText(f"▼ {title}" if checked else f"▶ {title}")
        self.content_area.setVisible(checked)
        if self.toggled_by_user:
            self.toggled_by_user(self.title_text, checked)

    def set_expanded(self, expanded):
        """Open or close it from code (e.g. as it was last time), without saving."""
        self.toggle_button.setChecked(expanded)
        callback, self.toggled_by_user = self.toggled_by_user, None
        self.on_toggle(expanded)
        self.toggled_by_user = callback


class TileGrid(QWidget):
    """The live readouts as tiles in a grid, so they all show without scrolling: three across,
    or two when the window is narrow. Right-click a tile to move it; the order is saved."""

    def __init__(self, on_reorder, parent=None):
        super().__init__(parent)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.tiles = {}  # key -> the tile's frame
        self.order = []
        self.columns = 3
        self.font_pt = 0
        self._on_reorder = on_reorder
        self._set_font(16)

    def _set_font(self, points):
        """Tile text (QLabels marked tile=true) shrinks when the tiles get narrow."""
        if points != self.font_pt:
            self.font_pt = points
            self.setStyleSheet(
                f"QFrame#tile {{ border: 1px solid #444; border-radius: 6px; }}"
                f'QLabel[tile="true"] {{ color: {MASTERFLEX_ORANGE}; font-weight: bold; '
                f"font-size: {points}pt; }}"
            )

    def add(self, key, widget):
        frame = QFrame(self)  # a parent now, or isHidden() is True until it's laid out
        frame.setObjectName("tile")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(widget)
        frame.setToolTip("Right-click to move this tile.")
        frame.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        frame.customContextMenuRequested.connect(lambda pos, k=key: self._menu(k, frame.mapToGlobal(pos)))
        self.tiles[key] = frame
        self.order.append(key)

    def set_order(self, order):
        """Show the tiles in this order (unknown keys are ignored, missing ones go last)."""
        known = [key for key in order if key in self.tiles]
        self.order = list(dict.fromkeys(known + [key for key in self.order if key not in known]))
        self.relayout()

    def set_tile_visible(self, key, visible):
        self.tiles[key].setVisible(visible)
        self.relayout()

    def shown(self):
        """Keys of the tiles on screen, in order."""
        return [key for key in self.order if not self.tiles[key].isHidden()]

    def relayout(self):
        for frame in self.tiles.values():
            self.grid.removeWidget(frame)
        for i, key in enumerate(self.shown()):
            self.grid.addWidget(self.tiles[key], i // self.columns, i % self.columns)
        for column in range(3):
            self.grid.setColumnStretch(column, 1 if column < self.columns else 0)

    def resizeEvent(self, event):
        width = event.size().width()
        columns = 3 if width >= 640 else 2
        if columns != self.columns:
            self.columns = columns
            self.relayout()
        each = width / self.columns
        self._set_font(16 if each >= 240 else 13 if each >= 195 else 11 if each >= 160 else 9)
        super().resizeEvent(event)

    def move_tile(self, key, step):
        i = self.order.index(key)
        j = i + step
        if 0 <= j < len(self.order):
            self.order[i], self.order[j] = self.order[j], self.order[i]
            self.relayout()
            self._on_reorder(list(self.order))

    def _menu(self, key, where):
        menu = QMenu(self)
        i = self.order.index(key)
        earlier = menu.addAction("Move earlier")
        earlier.setEnabled(i > 0)
        later = menu.addAction("Move later")
        later.setEnabled(i < len(self.order) - 1)
        chosen = menu.exec(where)
        if chosen is earlier:
            self.move_tile(key, -1)
        elif chosen is later:
            self.move_tile(key, 1)


class SignalManager(QObject):
    log_msg_signal = pyqtSignal(str)
    log_error_signal = pyqtSignal(str)
    discovery_found_signal = pyqtSignal(str)
    discovery_failed_signal = pyqtSignal(str)
    link_state_signal = pyqtSignal(bool, str)  # (ok, error) when pump communication fails or recovers
    connect_result_signal = pyqtSignal(object, str)  # (driver or None, error) from the connect thread
    update_check_signal = pyqtSignal(object, str)  # (Release or None, error) from the update check
    desktop_icon_signal = pyqtSignal(object, str, str)  # (record, message, error) from ensure_desktop_icon


class DialogSignals(QObject):
    update_checked = pyqtSignal(object, str)  # (Release or None, error)
    update_done = pyqtSignal(bool, str)  # (ok, message)


class SettingsPanel(QWidget):
    """The Settings section (the rail's Settings): hardware, the app and its updates, remote
    access, phone alerts, firmware and documentation, as tabs. Everything takes effect (and is
    saved) straight away: no Save button."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.main = parent

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.tabview = QTabWidget()
        layout.addWidget(self.tabview)

        # Hardware Tab
        hw_tab = QWidget()
        hw_layout = QGridLayout(hw_tab)

        # Everything on this tab takes effect (and is saved) straight away: no Save button.
        hw_layout.addWidget(QLabel("Max Drive RPM:"), 0, 0)
        self.rpm_spin = QDoubleSpinBox()
        self.rpm_spin.setRange(1, 1000)
        self.rpm_spin.setDecimals(0)
        self.rpm_spin.setValue(parent.hardware_max_rpm)
        self.rpm_spin.setKeyboardTracking(False)  # save when you press Enter or leave the box
        self.rpm_spin.valueChanged.connect(parent.save_settings)
        hw_layout.addWidget(self.rpm_spin, 0, 1)
        rpm_help = QLabel(
            "The drive's speed at its maximum flow. Only used to estimate the RPM tile "
            "(the pump doesn't report its speed)."
        )
        rpm_help.setWordWrap(True)
        rpm_help.setStyleSheet("color: grey;")
        hw_layout.addWidget(rpm_help, 1, 0, 1, 2)

        self.use_icons_checkbox = QCheckBox("Use Icons for Buttons")
        self.use_icons_checkbox.setChecked(parent.config_data.get("use_icons", True))
        self.use_icons_checkbox.toggled.connect(self.on_toggle_icons)
        hw_layout.addWidget(self.use_icons_checkbox, 3, 0, 1, 2)

        hw_layout.addWidget(
            settings_location.settings_folder_box(
                APP_DIR,
                DATA_DIR,
                SETTINGS_FILES,
                save_cb=parent.save_all_settings,
                restart_cb=parent.cmd_restart_app,
            ),
            4,
            0,
            1,
            2,
        )
        hw_layout.setRowStretch(hw_layout.rowCount(), 1)  # keep the rows together at the top
        self.tabview.addTab(hw_tab, "Hardware")

        # App Tab: version, updates, desktop icon
        self.bridge = DialogSignals(self)
        self.bridge.update_checked.connect(self.on_update_checked)
        self.bridge.update_done.connect(self.on_update_done)
        app_tab = QWidget()
        app_layout = QVBoxLayout(app_tab)
        app_layout.addWidget(QLabel(f"<b>{APP_NAME}</b><br>Version {__version__}"))

        self.update_btn = QPushButton("Check for Updates")
        self.update_btn.setStyleSheet(
            f"background-color: {MASTERFLEX_ORANGE}; color: white; font-weight: bold;"
        )
        self.update_btn.clicked.connect(self.on_check_updates)
        app_layout.addWidget(self.update_btn)
        self.update_status = QLabel("Checks GitHub for a newer release. Updating restarts the app.")
        self.update_status.setWordWrap(True)
        self.update_status.setStyleSheet("color: grey;")
        app_layout.addWidget(self.update_status)
        self.check_on_start_cb = QCheckBox("Check for updates when the app starts")
        self.check_on_start_cb.setToolTip(
            "Asks GitHub for the latest release at start-up and once a day. If there is one, the "
            "version (bottom right) turns orange. Nothing is installed until you choose to update."
        )
        self.check_on_start_cb.setChecked(parent.check_updates_on_start())
        self.check_on_start_cb.toggled.connect(parent.set_check_updates_on_start)
        app_layout.addWidget(self.check_on_start_cb)

        self.shortcut_btn = QPushButton(shortcuts.button_label())
        self.shortcut_btn.clicked.connect(self.on_create_shortcut)
        app_layout.addWidget(self.shortcut_btn)
        self.shortcut_status = QLabel(
            "The app adds an icon with the pump logo to your desktop the first time it runs on a "
            "computer, and keeps it up to date. Use this button to add it again if you deleted it."
        )
        self.shortcut_status.setWordWrap(True)
        self.shortcut_status.setStyleSheet("color: grey;")
        self.shortcut_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        app_layout.addWidget(self.shortcut_status)

        # For bug reports: the error log, and a summary to paste into an issue or email.
        diag_row = QHBoxLayout()
        self.log_folder_btn = QPushButton("Open Log Folder")
        self.log_folder_btn.setToolTip("Opens the folder with the app's error log (masterflex_pump.log).")
        self.log_folder_btn.clicked.connect(self.on_open_log_folder)
        diag_row.addWidget(self.log_folder_btn)
        self.copy_diag_btn = QPushButton("Copy Diagnostics")
        self.copy_diag_btn.setToolTip(
            "Copies the app version, system details, folders and the end of the error log, "
            "for a bug report. The pump's address is left out."
        )
        self.copy_diag_btn.clicked.connect(self.on_copy_diagnostics)
        diag_row.addWidget(self.copy_diag_btn)
        app_layout.addLayout(diag_row)
        self.diag_status = QLabel(
            "Something not working? Copy Diagnostics and paste it into a GitHub issue or an email."
        )
        self.diag_status.setWordWrap(True)
        self.diag_status.setStyleSheet("color: grey;")
        app_layout.addWidget(self.diag_status)
        app_layout.addStretch()
        self.tabview.addTab(app_tab, "App")

        # Sharing tab: other computers watching or controlling this pump over Tailscale (remote_ui.py)
        if getattr(parent, "remote", None) is not None:
            self.remote_box = remote_ui.RemoteSettingsBox(parent.remote)
            self.tabview.addTab(self.remote_box, "Sharing")

        # Alerts tab: the column run's phone alerts (Discord, ntfy, heartbeat), from the Scheduler.
        alerts = getattr(getattr(parent, "scheduler", None), "alerts_box", None)
        if alerts is not None:
            alerts_tab = QScrollArea()
            alerts_tab.setWidgetResizable(True)
            alerts_tab.setFrameShape(QScrollArea.Shape.NoFrame)
            inner = QWidget()
            inner_layout = QVBoxLayout(inner)
            inner_layout.addWidget(alerts)
            inner_layout.addStretch()
            alerts_tab.setWidget(inner)
            self.tabview.addTab(alerts_tab, "Alerts")

        # Firmware Tab
        fw_tab = QWidget()
        fw_layout = QVBoxLayout(fw_tab)

        lbl_title = QLabel("<b>Masterflex Firmware Update Utility</b>")
        lbl_desc = QLabel("Format a USB drive with the latest firmware to update your REGLO.")
        lbl_desc.setStyleSheet("color: grey;")

        fw_layout.addWidget(lbl_title)
        fw_layout.addWidget(lbl_desc)

        check_btn = QPushButton("1. Check for Latest Firmware")
        check_btn.clicked.connect(
            lambda: webbrowser.open("https://www.masterflex.com/support/firmware-updates")
        )
        fw_layout.addWidget(check_btn)

        create_drive_btn = QPushButton("2. Create Update USB Drive")
        create_drive_btn.setStyleSheet(
            f"background-color: {MASTERFLEX_ORANGE}; color: white; font-weight: bold;"
        )
        create_drive_btn.clicked.connect(self.on_create_update_drive)
        fw_layout.addWidget(create_drive_btn)

        fw_layout.addStretch()
        self.tabview.addTab(fw_tab, "Firmware")

        # Documentation Tab
        doc_tab = QWidget()
        doc_layout = QVBoxLayout(doc_tab)
        doc_text = (
            "Supported Models:\n"
            "• Masterflex REGLO Digital Pump Drive with Advanced Connectivity\n"
            "  (Models 78018-10, 78018-12, 78018-40, etc.)\n\n"
            "Connection Protocol: EtherNet/IP\n\n"
            "Unsupported Interfaces:\n"
            "• The REGLO USB Type-A port is exclusively for Firmware Updates.\n"
            "• It does NOT support RS-232 serial control over USB.\n"
            "• The generic masterflex-serial library for older L/S and I/P pumps "
            "is incompatible with the REGLO Advanced Connectivity series."
        )
        doc_lbl = QLabel(doc_text)
        doc_lbl.setWordWrap(True)
        doc_layout.addWidget(doc_lbl)
        doc_layout.addStretch()
        self.tabview.addTab(doc_tab, "Documentation")

    # --- Updates ----------------------------------------------------------------------

    def on_check_updates(self):
        self.update_btn.setEnabled(False)
        self.update_status.setText("Checking GitHub...")

        def work():
            try:
                self.bridge.update_checked.emit(updates.latest_release(__version__), "")
            except LookupError as e:
                self.bridge.update_checked.emit(None, str(e))

        threading.Thread(target=work, daemon=True).start()

    def on_update_checked(self, release, error):
        self.update_btn.setEnabled(True)
        if release is None:
            self.update_status.setText(error)
            return
        if not updates.is_newer(release.version, __version__):
            self.update_status.setText(f"You have the latest version ({__version__}).")
            return
        reason = updates.can_update(script_dir)
        if reason:
            self.update_status.setText(f"Version {release.version} is available. {reason}")
            if self.confirm(
                "Update available",
                f"Version {release.version} is available.\n\n{reason}\n\nOpen the releases page?",
            ):
                webbrowser.open(release.url)
            return
        main = self.main
        if main.busy_reason():
            self.update_status.setText(f"Version {release.version} is available. Stop the pump, then update.")
            return
        notes = release.notes.strip()
        if len(notes) > 1500:
            notes = notes[:1500] + "..."
        question = (
            f"Version {release.version} is available (you have {__version__}).\n\n"
            "Update now? The app will restart and reconnect from scratch."
        )
        if notes:
            question += f"\n\nWhat's new:\n{notes}"
        if not self.confirm("Update available", question):
            self.update_status.setText(f"Version {release.version} is available.")
            return
        self.update_btn.setEnabled(False)
        self.update_status.setText(f"Updating to {release.version}...")

        def work():
            try:
                ok, message = updates.update_to(script_dir, release.tag)
            except Exception as e:  # update_to doesn't raise, but the button must come back regardless
                log.exception("Update to %s failed", release.tag)
                ok, message = False, f"The update stopped with an error: {e}"
            self.bridge.update_done.emit(ok, message)

        threading.Thread(target=work, daemon=True).start()

    def on_update_done(self, ok, message):
        self.update_btn.setEnabled(True)
        self.update_status.setText(message)
        if not ok:
            QMessageBox.warning(self, "Update", message)
            return
        main = self.main
        busy = main.busy_reason()
        if busy:  # e.g. started from the pump's touchscreen while the update ran
            text = f"{message}\n\n{busy} Stop it, then close and reopen the app to start the new version."
            self.update_status.setText(text)
            QMessageBox.information(self, "Update", text)
            return
        QMessageBox.information(self, "Update", f"{message}\n\nThe app will restart now.")
        main.cmd_restart_app()

    def confirm(self, title, text):
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    # --- Diagnostics --------------------------------------------------------------------

    def on_open_log_folder(self):
        try:
            diagnostics.open_folder(diagnostics.log_folder(crash_log.log_path()))
        except OSError as e:
            self.diag_status.setText(f"Couldn't open the log folder: {e}")

    def on_copy_diagnostics(self):
        QApplication.clipboard().setText(self.main.diagnostics_text())
        self.diag_status.setText("Diagnostics copied. Paste them into a GitHub issue or an email.")

    # --- Desktop icon -------------------------------------------------------------------

    def on_create_shortcut(self):
        try:
            path = shortcuts.create(script_dir, ASSETS)
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            self.shortcut_status.setText(f"Couldn't create it: {e}")
            return
        self.main.record_desktop_icon({"path": path, "stamp": shortcuts.stamp(script_dir, ASSETS)})
        tip = " Drag it into the Dock to keep it there." if sys.platform == "darwin" else ""
        self.shortcut_status.setText(f"Created {path}.{tip}")
        self.main.log_msg(f"Desktop icon created: {path}")

    def on_toggle_icons(self, checked):
        self.main.config_data["use_icons"] = checked
        self.main.save_all_settings()
        self.main.update_button_styles()

    def on_create_update_drive(self):
        firmware_path, _ = QFileDialog.getOpenFileName(self, "Select Masterflex Firmware Update File")
        if not firmware_path:
            return

        usb_path = QFileDialog.getExistingDirectory(self, "Select Target USB Flash Drive")
        if not usb_path:
            return

        try:
            filename = os.path.basename(firmware_path)
            dest = os.path.join(usb_path, filename)
            shutil.copy2(firmware_path, dest)
            self.main.log_msg(f"Firmware copied successfully to {dest}")

            QMessageBox.information(
                self,
                "Update Instructions",
                "USB Drive Created Successfully!\n\n"
                "Please follow these exact steps on your physical pump:\n"
                "1. Insert the USB drive into the pump drive's back USB port.\n"
                "2. Tap SETTINGS from any of the mode screens on the touchscreen.\n"
                "3. Tap DEVICE INFORMATION.\n"
                "4. Tap CHECK FOR UPDATES and follow the onscreen prompts.",
            )
        except Exception as e:
            self.main.log_error(f"Failed to copy firmware: {e}")
            QMessageBox.critical(self, "Error", f"Failed to create update drive: {e}")


class MasterflexPumpGUI(QMainWindow):
    def __init__(self):
        super().__init__()

        self.setWindowTitle("Masterflex REGLO Pump Control")
        self.resize(1000, 750)
        self.setMinimumSize(MIN_WINDOW_WIDTH, 600)

        # Connection State
        self.plc = None
        self.plc_lock = threading.Lock()
        self.connected = False
        self.polling = False
        self.link_ok = True  # False while the pump isn't answering (see _report_comm)
        self._comm_lock = threading.Lock()
        self._connecting = False
        self._closing = False
        # Guards output_data and the dispense program, which the UI and the comms thread share.
        self.ctrl_lock = threading.RLock()

        # Run tracking (updated by the dashboard)
        self.pump_running = False
        self.run_log_active = False
        self._last_cum_vol = 0.0
        self._run_start_time = self._run_start_vol = 0.0
        self._last_run_seconds = 0.0
        self._flow_limits = None  # (min, max) the pump reports for the current unit

        # Data arrays
        self.output_data = bytearray(proto.OUTPUT_SIZE)
        self.input_data = bytearray(proto.INPUT_SIZE)

        # Time/Volume programs run in software; the drive itself stays in continuous mode.
        self.dispense = dispense.DispenseController()
        self.pump_model = ""  # product name reported by Search Network, for Copy Diagnostics
        self.layout_file = None  # where to remember the window's size and position (set by main())

        # Settings
        self.config_file = os.path.join(CONFIG_DIR, "pump_config.json")
        self.config_data = {}
        self.hardware_max_rpm = 160.0
        self.load_settings()
        # Secrets (the Discord webhook) live in their own file beside the settings: never
        # committed (.gitignore), never logged.
        self.secrets_file = os.path.join(CONFIG_DIR, "secrets.json")
        self.secrets_data = self.load_secrets()

        self.signals = SignalManager()
        self.signals.log_msg_signal.connect(self.log_msg_ui)
        self.signals.log_error_signal.connect(self.log_error_ui)
        self.signals.discovery_found_signal.connect(self.set_ip_entry)
        self.signals.discovery_failed_signal.connect(self.reset_discover_btn)
        self.signals.link_state_signal.connect(self.on_link_state)
        self.signals.connect_result_signal.connect(self.on_connect_result)
        self.signals.update_check_signal.connect(self.on_update_check)
        self.signals.desktop_icon_signal.connect(self.on_desktop_icon)

        # Who is on duty, for the alerts (written from the lab's roster; see ntfy_notify.Rota).
        self.duty_rota_path = os.path.join(DATA_DIR, "Settings", "duty_rota.csv")
        # Other computers watching or controlling this pump over Tailscale (Settings > Sharing).
        # Made before the window so it keeps the event log from the first line.
        self.remote = remote_ui.RemoteHost(self, APP_DIR, __version__)
        self.view = remote_view.IDLE  # becomes a RemoteView at the end of setup_ui
        self.setup_ui()
        self.remote.watchers_changed.connect(self.remote_watchers_label.setText)
        QTimer.singleShot(0, self.remote.apply_settings)

        # Update timer for UI
        self.timer = QTimer()
        self.timer.timeout.connect(self.update_dashboard)
        self.timer.start(100)  # 100 ms

        if not PYCOMM3_AVAILABLE:
            self.log_error("pycomm3 missing! Please run: pip install pycomm3")
        if self._settings_problem:
            self.log_error(self._settings_problem)

    def load_settings(self):
        """Read pump_config.json. If it can't be read, keep a copy and say so (after the window
        is up) instead of silently starting over and then overwriting it."""
        self._settings_problem = ""
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("it doesn't contain settings")
                self.config_data = data
            except (OSError, ValueError) as e:
                kept = f"{self.config_file}.unreadable-{time.strftime('%Y%m%d-%H%M%S')}"
                try:
                    shutil.copy2(self.config_file, kept)
                    where = f" The old file was kept as {os.path.basename(kept)}."
                except OSError:
                    where = ""
                self._settings_problem = (
                    f"Couldn't read the settings file ({e}). Started from defaults.{where}"
                )
        try:
            self.hardware_max_rpm = float(self.config_data.get("max_rpm", 160.0))
        except (TypeError, ValueError):
            self.hardware_max_rpm = 160.0

    def load_secrets(self):
        try:
            with open(self.secrets_file, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_secrets(self):
        tmp = self.secrets_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.secrets_data, f, indent=1)
            os.replace(tmp, self.secrets_file)
        except OSError as e:
            self.log_error(f"Couldn't save secrets.json: {e.strerror or type(e).__name__}.")

    def setup_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        main_layout = QVBoxLayout(central_widget)

        # ---- TOP BAR ----
        top_bar_layout = self.top_bar_layout = QHBoxLayout()
        top_bar_layout.setContentsMargins(5, 5, 5, 5)
        main_layout.addLayout(top_bar_layout)

        # Start / Stop is the most important control: big, first, and Esc always stops.
        self.start_stop_btn = QPushButton("Start / Run")
        self.start_stop_btn.setStyleSheet(button_style(GREEN, big=True))
        self.start_stop_btn.setMinimumWidth(190)
        self.start_stop_btn.setToolTip("Starts the pump, or stops it. Esc stops it at any time.")
        self.start_stop_btn.clicked.connect(self.cmd_toggle_start_stop)
        top_bar_layout.addWidget(self.start_stop_btn)

        self.remote_btn = QPushButton("Enable Remote")
        self.remote_btn.setStyleSheet(button_style(BLUE))
        self.remote_btn.setToolTip("Switches the pump between touchscreen and computer control.")
        self.remote_btn.clicked.connect(self.cmd_remote_toggle)
        top_bar_layout.addWidget(self.remote_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        # The pump's state in two lines of labels beside the buttons (filled in with the readouts,
        # below); then, on the right, who is watching, the version and Settings.
        self.status_strip = QWidget()
        self.status_grid = QGridLayout(self.status_strip)
        self.status_grid.setContentsMargins(14, 0, 8, 0)
        self.status_grid.setHorizontalSpacing(18)
        self.status_grid.setVerticalSpacing(1)
        top_bar_layout.addWidget(self.status_strip, 1)  # takes the room, so the labels spread out
        self.top_right = QHBoxLayout()
        top_bar_layout.addLayout(self.top_right)

        self.settings_btn = QPushButton("⚙ Settings")
        self.settings_btn.clicked.connect(lambda: self.cmd_open_settings(toggle=True))
        self.top_right.addWidget(self.settings_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        self.stop_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.stop_shortcut.activated.connect(self.cmd_stop)

        # While the window shows another computer's pump (remote_view.py): whose, and how the link is.
        self.view_banner = QLabel()
        self.view_banner.setTextFormat(Qt.TextFormat.RichText)
        self.view_banner.setWordWrap(True)
        self.view_banner.hide()
        main_layout.addWidget(self.view_banner)

        # Problems that need attention now (head open, pump fault, no answer): hidden when all is well.
        self.alarm_banner = QLabel()
        self.alarm_banner.setStyleSheet(ALARM_STYLE)
        self.alarm_banner.setWordWrap(True)
        self.alarm_banner.hide()
        alarm_row = QHBoxLayout()
        alarm_row.setContentsMargins(0, 0, 0, 0)
        alarm_row.addWidget(self.alarm_banner, 1)
        # Shown with a column run's alarm (a stop that isn't a swap): see scheduler_tab.py.
        self.alarm_silence_btn = QPushButton("Silence")
        self.alarm_silence_btn.setToolTip(
            "Stop the alarm sound (the message stays until the problem is fixed)"
        )
        self.alarm_silence_btn.clicked.connect(lambda: self.scheduler.silence())
        self.alarm_silence_btn.hide()
        alarm_row.addWidget(self.alarm_silence_btn)
        self.alarm_resume_btn = QPushButton("Resume pump")
        self.alarm_resume_btn.clicked.connect(lambda: self.scheduler.cmd_resume_pump())
        self.alarm_resume_btn.hide()
        alarm_row.addWidget(self.alarm_resume_btn)
        main_layout.addLayout(alarm_row)
        self._pump_alarm = ""  # from the pump's status (head open, fault); set by update_dashboard
        swap_bar_index = main_layout.count()  # the Scheduler's swap bar goes here, above the tabs

        # ---- BODY: the section rail down the left, the open section's panel beside it, then the
        # readouts and the event log (rail.py, as in Balance Streamer). Splitter, not fixed widths,
        # so the window still works at its minimum size.
        body = QHBoxLayout()
        body.setSpacing(0)
        main_layout.addLayout(body, 1)
        self.rail = rail.SectionRail()
        self.rail.clicked.connect(self._rail_clicked)
        body.addWidget(self.rail)
        self.body_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.body_splitter.setChildrenCollapsible(False)
        body.addWidget(self.body_splitter, 1)
        self.panel = QFrame()
        self.panel.setObjectName("sectionPanel")
        panel_layout = QVBoxLayout(self.panel)
        panel_layout.setContentsMargins(4, 0, 6, 0)
        panel_header = QHBoxLayout()
        self.panel_title = QLabel()
        title_font = self.panel_title.font()
        title_font.setBold(True)
        title_font.setPointSizeF(title_font.pointSizeF() * 1.15)
        self.panel_title.setFont(title_font)
        panel_header.addWidget(self.panel_title)
        panel_header.addStretch()
        self.panel_close_btn = QToolButton()
        self.panel_close_btn.setText("×")
        self.panel_close_btn.setAutoRaise(True)
        self.panel_close_btn.setToolTip("Close the panel; click a section on the left to open it again")
        self.panel_close_btn.clicked.connect(lambda: self.open_section(None))
        panel_header.addWidget(self.panel_close_btn)
        panel_layout.addLayout(panel_header)
        self.section_stack = QStackedWidget()
        panel_layout.addWidget(self.section_stack, 1)
        self.body_splitter.addWidget(self.panel)
        self.body_splitter.splitterMoved.connect(lambda *_: self._remember_panel_width())
        self.open_section_key = None
        self._panel_widths = {}  # rail group -> the panel's width last time one of its sections was open
        self._section_pages = {}
        self._section_layouts = {}
        self._make_section_page("control", scroll=True)
        self._make_section_page("events", scroll=False)
        self._make_section_page("notes", scroll=False)

        # 1. Connection
        conn_group = CollapsibleBox("Connection")
        conn_layout = QGridLayout(conn_group.content_area)

        conn_layout.addWidget(QLabel("Pump IP:"), 0, 0)
        self.ip_entry = QLineEdit()
        self.ip_entry.setPlaceholderText("Pump's address: press Search Network")
        conn_layout.addWidget(self.ip_entry, 0, 1)

        self.discover_btn = QPushButton("Search Network")
        self.discover_btn.clicked.connect(self.cmd_discover)
        conn_layout.addWidget(self.discover_btn, 0, 2)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setStyleSheet(button_style(MASTERFLEX_ORANGE))
        self.connect_btn.clicked.connect(self.toggle_connection)
        conn_layout.addWidget(self.connect_btn, 1, 0, 1, 3)
        # Shown while the window shows another computer's pump (remote_view.py).
        self.conn_note = QLabel()
        self.conn_note.setWordWrap(True)
        self.conn_note.setStyleSheet("color: #4da3ff;")
        self.conn_note.hide()
        conn_layout.addWidget(self.conn_note, 2, 0, 1, 3)
        conn_layout.setColumnStretch(1, 1)

        self._section_layouts["control"].addWidget(conn_group)

        # 2. Controls Frame
        controls_group = CollapsibleBox("Mode and Direction")
        controls_layout = QVBoxLayout(controls_group.content_area)

        self.mode_group = QButtonGroup(self)
        self.mode_radio0 = QRadioButton("Continuous")
        self.mode_radio1 = QRadioButton("Time")
        self.mode_radio2 = QRadioButton("Volume")

        self.mode_radio0.setChecked(True)
        self.mode_group.addButton(self.mode_radio0, 0)
        self.mode_group.addButton(self.mode_radio1, 1)
        self.mode_group.addButton(self.mode_radio2, 2)

        self.mode_group.idClicked.connect(self.cmd_update_mode)

        mode_row = QHBoxLayout()
        mode_label = QLabel("Mode:")
        mode_label.setMinimumWidth(70)
        mode_row.addWidget(mode_label)
        for radio in (self.mode_radio0, self.mode_radio1, self.mode_radio2):
            mode_row.addWidget(radio)
        mode_row.addStretch()
        controls_layout.addLayout(mode_row)

        # Direction as two choices, so it's clear which way it turns either way.
        self.dir_group = QButtonGroup(self)
        self.dir_cw_radio = QRadioButton("Clockwise")
        self.dir_ccw_radio = QRadioButton("Counter-clockwise")
        self.dir_group.addButton(self.dir_cw_radio)
        self.dir_group.addButton(self.dir_ccw_radio)
        self.dir_ccw_radio.setChecked(True)
        self.dir_ccw_radio.toggled.connect(self.cmd_update_direction)
        dir_row = QHBoxLayout()
        dir_label = QLabel("Direction:")
        dir_label.setMinimumWidth(70)
        dir_row.addWidget(dir_label)
        dir_row.addWidget(self.dir_cw_radio)
        dir_row.addWidget(self.dir_ccw_radio)
        dir_row.addStretch()
        controls_layout.addLayout(dir_row)

        self._section_layouts["control"].addWidget(controls_group)

        # 3. Parameter Settings Frame
        params_group = CollapsibleBox("Parameters")
        self.params_layout = QGridLayout(params_group.content_area)

        self.flow_limits_label = QLabel("Calibrated Limits:\nMin: -- | Max: --")
        self.flow_limits_label.setStyleSheet("color: grey;")
        self.params_layout.addWidget(self.flow_limits_label, 0, 0, 1, 2)

        self.unit_menu = QComboBox()
        self.unit_menu.addItems(list(FLOW_UNITS.values()))
        self.unit_menu.setCurrentText("mL/min")
        self.unit_menu.currentTextChanged.connect(self.cmd_update_unit)
        self.flow_entry = QLineEdit("0.0")
        self.flow_entry.textChanged.connect(self._sync_flow_rate_token)
        self.flow_slider = QSlider(Qt.Orientation.Horizontal)
        self.flow_slider.setRange(0, 100)
        self.flow_slider.valueChanged.connect(self.flow_slider_event)

        self.on_time_entry = QLineEdit("0.0")
        self.off_time_entry = QLineEdit("0.0")
        self.volume_entry = QLineEdit("0.0")
        self.batch_entry = QLineEdit("1")
        # Only numbers can be typed (no letters, no minus sign); Apply still checks the limits.
        for entry in (self.flow_entry, self.on_time_entry, self.off_time_entry, self.volume_entry):
            entry.setValidator(number_validator(entry))
        self.batch_entry.setValidator(QIntValidator(0, 1_000_000, self.batch_entry))
        self.batch_entry.setToolTip("How many dispenses. 0 = repeat until stopped.")
        self.off_time_entry.setToolTip("Pause between dispenses, in seconds.")

        self.lbl_est_time = QLabel("Est. Time: --")
        self.lbl_est_time.setStyleSheet("color: grey; font-weight: bold;")
        self.lbl_est_time.setWordWrap(True)
        for entry in (
            self.volume_entry,
            self.flow_entry,
            self.on_time_entry,
            self.off_time_entry,
            self.batch_entry,
        ):
            entry.textChanged.connect(self.update_est_time)
        self.unit_menu.currentTextChanged.connect(self.update_est_time)

        self.apply_params_btn = QPushButton("Apply Parameters")
        self.apply_params_btn.setStyleSheet(button_style(MASTERFLEX_ORANGE))
        self.apply_params_btn.clicked.connect(self.cmd_apply_params)

        self._section_layouts["control"].addWidget(params_group)
        self._section_layouts["control"].addStretch()

        # ---- RIGHT PANEL ----
        right_widget = QWidget()
        right_panel = QVBoxLayout(right_widget)
        right_panel.setContentsMargins(6, 0, 0, 0)
        right_widget.setMinimumWidth(RIGHT_PANEL_MIN)
        self.body_splitter.addWidget(right_widget)
        self.body_splitter.setStretchFactor(0, 0)
        self.body_splitter.setStretchFactor(1, 1)
        self.main_view = right_widget

        # 1. Real-Time Monitor: tiles in a grid, all visible at once.
        monitor_group = CollapsibleBox("Real-Time Feedback", plain=True)
        monitor_layout = QVBoxLayout(monitor_group.content_area)
        monitor_layout.setContentsMargins(0, 4, 0, 4)
        self.tiles = TileGrid(self.save_monitor_order)

        def tile_label(text):
            label = QLabel(text)
            label.setProperty("tile", True)  # styled (and sized) by TileGrid
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            return label

        def with_button(label, button):
            """The tile's value with its small Reset button beside it, so every tile is one height."""
            widget = QWidget()
            layout = QHBoxLayout(widget)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(4)
            layout.addWidget(label, 1)
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
            return widget

        self.lbl_mon_flow = tile_label("Flow Rate\n0.0000")
        self.lbl_mon_vol = tile_label("Cum. Volume\n0.0000")
        self.reset_vol_btn = QPushButton("Reset Vol")
        self.reset_vol_btn.clicked.connect(self.cmd_reset_vol)
        self.lbl_mon_calctime = tile_label("Run Time\n0:00")
        self.lbl_mon_batch = tile_label("Batch\n0")
        self.reset_batch_btn = QPushButton("Reset Batch")
        self.reset_batch_btn.clicked.connect(self.cmd_reset_batch)
        self.lbl_mon_rpm = tile_label("RPM (est.)\n0.0")

        self.monitor_items = {
            "flow": self.lbl_mon_flow,
            "vol": with_button(self.lbl_mon_vol, self.reset_vol_btn),
            "calc_time": self.lbl_mon_calctime,
            "rpm": self.lbl_mon_rpm,
            "batch": with_button(self.lbl_mon_batch, self.reset_batch_btn),
        }
        default_order = list(self.monitor_items)
        for key, widget in self.monitor_items.items():
            self.tiles.add(key, widget)
        saved_order = self.config_data.get("monitor_order")
        self.tiles.set_order(saved_order if isinstance(saved_order, list) else default_order)
        monitor_layout.addWidget(self.tiles)
        right_panel.addWidget(monitor_group)

        # 2. Run history (under the readouts) and the event log (the Event log section).
        history_box = QWidget()
        history_layout = QVBoxLayout(history_box)
        history_layout.setContentsMargins(0, 0, 0, 0)
        history_layout.addWidget(QLabel("<b>Dispense Run History</b>"))

        # A table, newest first: one column per field instead of one long line per run.
        self.run_table = QTableWidget(0, len(HISTORY_COLUMNS))
        self.run_table.setHorizontalHeaderLabels(HISTORY_COLUMNS)
        self.run_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.run_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.run_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.run_table.setWordWrap(False)
        self.run_table.verticalHeader().setVisible(False)
        self.run_table.horizontalHeader().setStretchLastSection(True)
        for column, width in enumerate((140, 55, 85, 105, 70)):
            self.run_table.setColumnWidth(column, width)
        self.run_table.horizontalHeaderItem(4).setToolTip(
            "Whether the row is in run_log.csv. Turn on Auto-Log Runs, or select rows and click "
            "Save Selected Logs. Every row is always in run_log_backup.csv."
        )
        history_layout.addWidget(self.run_table, 1)

        logs_btn_layout = QHBoxLayout()
        history_layout.addLayout(logs_btn_layout)

        self.btn_save_selected_logs = QPushButton("Save Selected Logs")
        self.btn_save_selected_logs.clicked.connect(self.cmd_save_selected_logs)
        logs_btn_layout.addWidget(self.btn_save_selected_logs)

        self.btn_delete_selected_logs = QPushButton("Delete Selected")
        self.btn_delete_selected_logs.clicked.connect(self.cmd_delete_selected_logs)
        logs_btn_layout.addWidget(self.btn_delete_selected_logs)

        events_box = QWidget()
        events_layout = QVBoxLayout(events_box)
        events_layout.setContentsMargins(0, 0, 0, 0)
        self.console_textbox = QTextEdit()
        self.console_textbox.setReadOnly(True)
        events_layout.addWidget(self.console_textbox, 1)
        # The other computer's event log, in the same place, while the window shows its pump.
        self.remote_console = QTextEdit()
        self.remote_console.setReadOnly(True)
        self.remote_console.hide()
        events_layout.addWidget(self.remote_console, 1)
        self.log_msg_ui("Ready. Enter Target and Connect.")

        right_panel.addWidget(history_box, 1)
        self._section_layouts["events"].addWidget(events_box, 1)

        # 3. Metadata tokens and notes (the Notes section); the run log's file buttons and
        # Auto-Log go under the run history.
        notes_group = CollapsibleBox("Experimental Notes", plain=True)
        notes_layout = QVBoxLayout(notes_group.content_area)
        notes_layout.setContentsMargins(0, 0, 0, 0)

        notes_controls = QHBoxLayout()
        self.open_log_btn = QPushButton("Open Log Folder")
        self.open_log_btn.clicked.connect(self.cmd_open_log_folder)
        notes_controls.addWidget(self.open_log_btn)

        self.open_log_file_btn = QPushButton("Open Log File")
        self.open_log_file_btn.clicked.connect(self.cmd_open_log_file)
        notes_controls.addWidget(self.open_log_file_btn)

        self.auto_log_cb = QCheckBox("Auto-Log Runs")
        self.auto_log_cb.setToolTip("Write every START and END row to run_log.csv as it happens.")
        self.auto_log_cb.setChecked(bool(self.config_data.get("auto_log", False)))
        self.auto_log_cb.toggled.connect(lambda _: self.save_all_settings())
        notes_controls.addWidget(self.auto_log_cb)
        notes_controls.addStretch()
        history_layout.addLayout(notes_controls)

        self.notes_entry = QTextEdit()
        self.notes_entry.setPlaceholderText("Notes for the next runs (saved with each START row)")
        self.notes_entry.setMinimumHeight(110)
        self.notes_entry.setMaximumHeight(200)

        # Metadata Tokens
        self.gb_tokens = CollapsibleBox("Metadata Tokens", expanded=True)
        self.tokens_outer_layout = QVBoxLayout(self.gb_tokens.content_area)
        self.tokens_outer_layout.setContentsMargins(0, 0, 0, 0)

        self.tokens_list = QListWidget()
        self.tokens_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.tokens_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tokens_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tokens_list.setMinimumHeight(120)
        self.tokens_list.setStyleSheet(
            "QListWidget::item { border-bottom: 1px solid #444; padding: 2px; } QListWidget::item:selected { background: transparent; color: inherit; border-bottom: 1px solid #444; } QListWidget { border: none; background: transparent; }"
        )

        hint = QLabel("Ticked tokens are stamped on every START and END row of the run log.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: grey;")
        self.tokens_outer_layout.addWidget(hint)
        self.tokens_outer_layout.addWidget(self.tokens_list)

        self.btn_add_tab_token = QPushButton("+ Add Token")
        self.btn_add_tab_token.clicked.connect(self.request_add_custom_token)
        self.tokens_outer_layout.addWidget(self.btn_add_tab_token)

        self.token_inputs = {}
        self.token_checks = {}  # ticked: the token is stamped on every log row
        # Tokens first, taking the room; the notes below them.
        notes_layout.addWidget(self.gb_tokens, 1)
        notes_layout.addWidget(QLabel("<b>Notes</b>"))
        notes_layout.addWidget(self.notes_entry)

        # Load tokens from config or inject defaults. (No Flow rate token: every row has the setpoint
        # in its Flow Rate column already, and a typed copy goes stale.)
        saved_tokens = self.config_data.get("metadata_tokens", {})
        if not saved_tokens:
            saved_tokens = dict.fromkeys(DEFAULT_TOKENS, "")
        not_saved = set(self.config_data.get("metadata_tokens_off") or [])
        for name, val in saved_tokens.items():
            self.add_custom_token_ui(name, val, save=name not in not_saved)

        self._section_layouts["notes"].addWidget(notes_group, 1)

        # 4. The pump's state along the top (status_strip), version on the right.
        self.status_label = QLabel("Status: Disconnected")
        self.status_label.setStyleSheet("color: red; font-weight: bold;")
        self.lbl_mon_status = QLabel("Status OK: -")
        self.lbl_mon_status.setStyleSheet("font-weight: bold;")
        self.running_indicator = QLabel("● Stopped")
        self.running_indicator.setStyleSheet("color: grey; font-weight: bold;")
        self.remote_indicator = QLabel("Local Mode")
        self.remote_indicator.setStyleSheet("color: grey; font-weight: bold;")
        self.tube_indicator = QLabel("Tube: --")
        self.tube_indicator.setStyleSheet("color: grey; font-weight: bold;")
        # Two lines in three columns, spread across the bar: the link, the pump, the tube. Each
        # column is at least as wide as its longest text (so nothing is cut off when the text
        # changes) and shares the rest of the bar with the others.
        columns = (
            (self.status_label, self.lbl_mon_status),
            (self.running_indicator, self.remote_indicator),
            (self.tube_indicator,),
        )
        longest = (
            ("Status: No response from pump", "Status OK: YES (head open)"),
            ("● Pump Running", "Remote Mode"),
            ("Tube Code 18 (1.52 mm ID)",),
        )
        small = QFont(self.font())
        small.setPixelSize(12)
        bold = QFont(small)
        bold.setBold(True)
        self.status_grid.setRowStretch(0, 1)
        self.status_grid.setRowStretch(3, 1)
        for col, (labels, texts) in enumerate(zip(columns, longest, strict=True)):
            width = max(QFontMetrics(bold).horizontalAdvance(t) for t in texts) + 8
            for row, label in enumerate(labels):
                label.setFont(small)
                label.setMinimumWidth(width)
                self.status_grid.addWidget(label, row + 1, col)
            self.status_grid.setColumnStretch(col, 1)

        # Which paired computers are watching this pump right now (remote_ui.py).
        self.remote_watchers_label = QLabel("")
        self.remote_watchers_label.setStyleSheet("color: #4da3ff; font-weight: bold;")
        self.remote_watchers_label.setToolTip("Paired computers watching this pump (Settings > Sharing)")
        self.top_right.insertWidget(0, self.remote_watchers_label, alignment=Qt.AlignmentFlag.AlignVCenter)

        # Version, top right. Turns orange when GitHub has a newer release (see start_update_check).
        self.version_btn = QPushButton(f"v{__version__}")
        self.version_btn.setFlat(True)
        self.version_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.version_btn.setToolTip("Version of this app. Click for updates.")
        self.version_btn.setStyleSheet(VERSION_STYLE_CURRENT)
        self.version_btn.clicked.connect(lambda: self.cmd_open_settings(tab="App"))
        self.top_right.insertWidget(1, self.version_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        # Which computer's pump the window shows: this one, or a paired one (remote_view.py).
        self.pc_label = QLabel("Pump:")
        self.pc_picker = QComboBox()
        self.pc_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.pc_picker.setToolTip(
            "Which computer's pump this window shows and controls: this computer's own, or another "
            "computer's that's paired over Tailscale"
        )
        self.top_right.insertWidget(0, self.pc_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.top_right.insertWidget(1, self.pc_picker, alignment=Qt.AlignmentFlag.AlignVCenter)

        self.apply_loaded_settings()
        self.log_msg("Application started. Ready to connect.")

        # Auto-connect after 2 seconds if IP exists. connect() (not toggle_connection) so that
        # if you already clicked Connect in those 2 seconds, this doesn't disconnect you again.
        if self.ip_entry.text():
            QTimer.singleShot(2000, self._auto_connect)
        self.update_parameter_visibility()
        self.load_run_logs()
        # To put the old choice back if a change is cancelled:
        self._mode_id = self.mode_group.checkedId()
        self._unit_text = self.unit_menu.currentText()
        self._direction_ccw = self.dir_ccw_radio.isChecked()
        # Set when connecting: send the screen's flow unit and direction at the first reading.
        self._setup_pending = False
        self._setup_waiting_told = False
        # Sections open or closed as they were last time.
        collapsed = set(self.config_data.get("collapsed_sections") or [])
        for box in self.findChildren(CollapsibleBox):
            if box.plain:
                continue
            if box.title_text in collapsed:
                box.set_expanded(False)
            box.toggled_by_user = self._section_toggled
        self._fit_minimums()
        self.update_control_states()
        # Column runs (scheduler_tab.py): its swap bar goes above everything, and its pages are the
        # rail's Column run sections, in the same panel.
        self.scheduler = scheduler_tab.SchedulerTab(self, COLUMN_RUNS_DIR, opener=open_path)
        main_layout.insertWidget(swap_bar_index, self.scheduler.bar)
        for button in self.scheduler.page_buttons:
            button.hide()
        self.section_stack.addWidget(self.scheduler)
        for key in rail.COLUMN_PAGES:
            self._section_pages[key] = self.scheduler
        self.scheduler.page_hook = self._scheduler_page_shown
        # Settings: a section too (with the Scheduler's phone alerts on its Alerts tab).
        self.settings_panel = SettingsPanel(self)
        self.section_stack.addWidget(self.settings_panel)
        self._section_pages["settings"] = self.settings_panel
        self.open_section("run" if self.scheduler.active() else rail.DEFAULT_SECTION)
        # Another computer's pump in this window (remote_view.py), as it was last time.
        self.view = remote_view.RemoteView(
            self, remote_api.Credentials(os.path.join(APP_DIR, remote_api.CREDENTIALS_FILE))
        )
        self.view.fill_picker()
        self.pc_picker.activated.connect(self.view.picked)
        for entry in (
            self.flow_entry,
            self.volume_entry,
            self.on_time_entry,
            self.off_time_entry,
            self.batch_entry,
        ):
            entry.textEdited.connect(self.view.mark_dirty)
        self.unit_menu.activated.connect(self.view.mark_dirty)
        self.mode_group.idClicked.connect(self.view.mark_dirty)
        self.flow_slider.sliderMoved.connect(self.view.mark_dirty)
        self.view.restore()
        # A dot on Run while a swap is due or a column run's alarm is on.
        self._rail_timer = QTimer(self)
        self._rail_timer.timeout.connect(self._update_rail)
        self._rail_timer.start(1000)

    # --- The section rail and its panel (rail.py) ------------------------------------------

    def _fit_minimums(self):
        """The pump's sections never scroll sideways, so the panel is at least as wide as they
        need; and the window is never narrower than the top bar, or the rail, that panel and the
        readouts side by side (bigger fonts, display scaling or the theme make them wider)."""
        bar = self._section_pages["control"].verticalScrollBar().sizeHint().width()
        widths = [
            page.widget().minimumSizeHint().width()
            for page in self._section_pages.values()
            if isinstance(page, QScrollArea)
        ]
        self.panel.setMinimumWidth(max(widths) + bar + 12)
        body = self.rail.width() + self.panel.minimumWidth() + RIGHT_PANEL_MIN + 40
        top = self.top_bar_layout.minimumSize().width() + 20
        self.setMinimumWidth(max(MIN_WINDOW_WIDTH, body, top))

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_minimums()  # the theme and fonts are final once the window is shown

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange) and hasattr(self, "rail"):
            self._fit_minimums()

    def _make_section_page(self, key, scroll=True):
        """A page of the panel for one of the pump's sections; ``scroll`` for a tall form."""
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 0, 0)
        if scroll:
            page = QScrollArea()
            page.setWidgetResizable(True)
            page.setFrameShape(QScrollArea.Shape.NoFrame)
            page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            page.setWidget(inner)
        else:
            page = inner
        self.section_stack.addWidget(page)
        self._section_pages[key] = page
        self._section_layouts[key] = layout

    def _rail_clicked(self, key):
        """A rail button: open its section, or close the panel if it's the one open."""
        self.open_section(None if key == self.open_section_key else key)

    def open_section(self, key):
        """Show section ``key`` in the panel (None: close the panel)."""
        if key is not None and not rail.known(key):
            key = rail.section_key(key) or rail.DEFAULT_SECTION
        self._remember_panel_width()
        old_group = rail.group(self.open_section_key) if self.open_section_key else None
        self.open_section_key = key
        self.rail.set_open(key)
        if key is None:
            self.panel.hide()
            return
        self.section_stack.setCurrentWidget(self._section_pages[key])
        self.panel_title.setText(rail.title(key))
        page = rail.COLUMN_PAGES.get(key)
        if page is not None and self.scheduler.pages.currentIndex() != page:
            self.scheduler.show_page(page)
        was_hidden = self.panel.isHidden()
        self.panel.show()
        if was_hidden or old_group != rail.group(key):
            self._apply_panel_width(rail.group(key))

    def _scheduler_page_shown(self, index):
        """The Scheduler showed one of its pages (from code): open its section to match."""
        key = next(k for k, i in rail.COLUMN_PAGES.items() if i == index)
        if key != self.open_section_key:
            self.open_section(key)

    def _remember_panel_width(self):
        if self.open_section_key and not self.panel.isHidden():
            width = self.body_splitter.sizes()[0]
            if width > 0:
                self._panel_widths[rail.group(self.open_section_key)] = width

    def _apply_panel_width(self, group):
        """The panel as wide as it was last time for this group: by default narrow for the
        pump's sections, and most of the window for the column run's tables."""
        total = sum(self.body_splitter.sizes())
        if total <= 0:
            total = max(600, self.width() - self.rail.width() - 20)
        default = {"column": int(total * 0.62), "app": 560}.get(group, 400)
        want = self._panel_widths.get(group) or default
        want = max(self.panel.minimumWidth(), min(want, total - RIGHT_PANEL_MIN))
        self.body_splitter.setSizes([want, max(RIGHT_PANEL_MIN, total - want)])

    def _update_rail(self):
        sched = getattr(self, "scheduler", None)
        if sched is None:
            return
        due = sched._bar_state in ("soon", "due") or bool(sched.run.swap)
        alarm = bool(sched.alarm_text)
        tip = "A column run alarm" if alarm else ("A swap is due" if due else "")
        self.rail.set_attention("run", alarm or due, tip)

    def _section_toggled(self, title, expanded):
        collapsed = set(self.config_data.get("collapsed_sections") or [])
        (collapsed.discard if expanded else collapsed.add)(title)
        self.config_data["collapsed_sections"] = sorted(collapsed)
        self.save_all_settings()

    def update_control_states(self):
        """Grey out the controls that need the pump while there's no connection, so nothing
        looks like it was sent when it wasn't. (Apply Parameters still works: it checks the
        values, and they're sent when you connect.)"""
        view = getattr(self, "view", None)
        if view is not None and view.remote:
            view.update_controls()
            return
        for widget in (self.start_stop_btn, self.remote_btn, self.reset_vol_btn, self.reset_batch_btn):
            widget.setEnabled(self.connected)
        tip = "" if self.connected else "Connect to the pump first."
        self.remote_btn.setToolTip(tip or "Switches the pump between touchscreen and computer control.")
        self.start_stop_btn.setToolTip(tip or "Starts the pump, or stops it. Esc stops it at any time.")

    def refresh_alarm(self):
        """Show the most urgent problem in the red banner, or hide it. A column run's alarm (a
        stop that isn't a swap) comes first, with Silence and Resume pump beside it."""
        sched = getattr(self, "scheduler", None)
        run_alarm = sched.alarm_text if sched else ""
        if sched is not None:
            self.alarm_silence_btn.setVisible(bool(run_alarm) and run_alarm != sched._alarm_silenced)
            problem = sched.run.problem() if sched._live() else None
            self.alarm_resume_btn.setVisible(bool(run_alarm) and problem in ("stopped", "fault", "head"))
        view = getattr(self, "view", None)
        if view is not None and view.remote:
            text = view.alarm_text(run_alarm)
        elif run_alarm:
            text = f"⚠ Column run: {run_alarm}"
        elif not self.connected:
            text = ""
        elif not self.link_ok:
            text = "⚠ No response from the pump. Retrying… In remote mode the pump stops by itself."
        else:
            text = self._pump_alarm
        self.alarm_banner.setText(text)
        self.alarm_banner.setVisible(bool(text))

    def busy_change_ok(self, what):
        """Changing ``what`` stops the pump. If it's running (or a program is), ask first.
        True to go ahead (and the pump has been stopped), False to leave things as they were.
        Never during a column run: stopping would stop every column."""
        sched = getattr(self, "scheduler", None)
        if sched is not None and sched.active():
            self.log_error(
                f"The {what} wasn't changed: a column run is going. End it on the Scheduler tab first."
            )
            return False
        busy = self.busy_reason()
        if not busy or not self.connected:
            return True
        if not self._confirm(
            "Stop the pump?",
            f"{busy} Changing the {what} stops the pump first.\n\nStop it and change the {what}?",
        ):
            self.log_msg(f"Kept the {what}: the pump is still running.")
            return False
        self._safe_stop()
        return True

    def update_parameter_visibility(self):
        # Clear layout safely
        while self.params_layout.count() > 1:  # keep flow limits
            item = self.params_layout.takeAt(1)
            if item.widget():
                item.widget().setParent(None)

        mode = self.mode_group.checkedId()

        # Base parameters always visible
        self.params_layout.addWidget(QLabel("Flow Units:"), 1, 0)
        self.params_layout.addWidget(self.unit_menu, 1, 1)
        self.params_layout.addWidget(QLabel("Flow Rate:"), 2, 0)
        self.params_layout.addWidget(self.flow_entry, 2, 1)
        self.params_layout.addWidget(self.flow_slider, 3, 0, 1, 2)

        if mode in (1, 2):  # Time or Volume: dispense, pause, repeat
            if mode == 1:
                self.params_layout.addWidget(QLabel("On Time (s):"), 4, 0)
                self.params_layout.addWidget(self.on_time_entry, 5, 0)
            else:
                vol_unit = proto.volume_unit(self.unit_menu.currentText())
                self.params_layout.addWidget(QLabel(f"Dispense Volume ({vol_unit}):"), 4, 0)
                self.params_layout.addWidget(self.volume_entry, 5, 0)
            self.params_layout.addWidget(QLabel("Off/Interval (s):"), 4, 1)
            self.params_layout.addWidget(self.off_time_entry, 5, 1)
            self.params_layout.addWidget(QLabel("Batch Total (0 = repeat):"), 6, 0, 1, 2)
            self.params_layout.addWidget(self.batch_entry, 7, 0)
            self.params_layout.addWidget(self.lbl_est_time, 8, 0, 1, 2)
            self.params_layout.addWidget(self.apply_params_btn, 9, 0, 1, 2)
            self.update_est_time()
        else:  # Continuous
            self.params_layout.addWidget(self.apply_params_btn, 4, 0, 1, 2)

        self.tiles.set_tile_visible("batch", mode in (1, 2))

    def apply_loaded_settings(self):
        if "ip" in self.config_data:
            self.ip_entry.setText(self.config_data["ip"])
        if "mode" in self.config_data:
            mode_id = self.config_data["mode"]
            if mode_id == 0:
                self.mode_radio0.setChecked(True)
            elif mode_id == 1:
                self.mode_radio1.setChecked(True)
            elif mode_id == 2:
                self.mode_radio2.setChecked(True)
        if "direction" in self.config_data:
            ccw = self.config_data["direction"] == "CCW"
            (self.dir_ccw_radio if ccw else self.dir_cw_radio).setChecked(True)
        if "unit" in self.config_data:
            self.unit_menu.setCurrentText(self.config_data["unit"])

        if "flow" in self.config_data:
            self.flow_entry.setText(self.config_data["flow"])
        if "vol" in self.config_data:
            self.volume_entry.setText(self.config_data["vol"])
        if "on_time" in self.config_data:
            self.on_time_entry.setText(self.config_data["on_time"])
        if "off_time" in self.config_data:
            self.off_time_entry.setText(self.config_data["off_time"])
        if "batch" in self.config_data:
            self.batch_entry.setText(self.config_data["batch"])
        if "notes" in self.config_data:
            self.notes_entry.setPlainText(self.config_data["notes"])
        self.update_button_styles()

    def save_all_settings(self):
        self.config_data["max_rpm"] = self.hardware_max_rpm
        self.config_data["ip"] = self.ip_entry.text()
        self.config_data["mode"] = self.mode_group.checkedId()
        self.config_data["direction"] = "CCW" if self.dir_ccw_radio.isChecked() else "CW"
        self.config_data["unit"] = self.unit_menu.currentText()
        self.config_data["flow"] = self.flow_entry.text()
        self.config_data["vol"] = self.volume_entry.text()
        self.config_data["on_time"] = self.on_time_entry.text()
        self.config_data["off_time"] = self.off_time_entry.text()
        self.config_data["batch"] = self.batch_entry.text()
        self.config_data["notes"] = self.notes_entry.toPlainText()
        self.config_data["auto_log"] = self.auto_log_cb.isChecked()

        if hasattr(self, "token_inputs") and hasattr(self, "get_token_order"):
            self.config_data["metadata_tokens"] = {
                k: self.token_inputs[k].text() for k in self.get_token_order() if k in self.token_inputs
            }
            self.config_data["metadata_tokens_off"] = [
                k
                for k in self.get_token_order()
                if k in self.token_checks and not self.token_checks[k].isChecked()
            ]

        # Write a temp file and swap it in, so a crash mid-save can't leave a broken file.
        tmp = self.config_file + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.config_file) or ".", exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.config_data, f, indent=2)
            os.replace(tmp, self.config_file)
        except (OSError, TypeError, ValueError) as e:
            self.log_error(f"Couldn't save settings: {e}")

    def save_monitor_order(self, order):
        self.config_data["monitor_order"] = list(order)
        self.save_all_settings()

    def request_add_custom_token(self):
        name, ok = QInputDialog.getText(self, "Add Custom Token", "Token Name:")
        if ok and name.strip():
            name = name.strip()
            if name in self.token_inputs:
                QMessageBox.warning(self, "Warning", "Token already exists!")
                return
            if name.casefold() in {col.casefold() for col in runlog.FIXED}:
                QMessageBox.warning(
                    self, "Warning", f"'{name}' is already a run log column. Pick another name."
                )
                return
            self.add_custom_token_ui(name, "")

    def _sync_flow_rate_token(self, text):
        if hasattr(self, "token_inputs"):
            for name, ent in self.token_inputs.items():
                if name.lower() == "flow rate":
                    ent.setText(text)

    def add_custom_token_ui(self, name, value, save=True):
        """One token: a tick (stamp it on every log row or not), its name, its value, and −."""
        ent = QLineEdit(value)
        if name.lower() == "flow rate":
            ent.setEnabled(False)
            if not value:
                ent.setText(self.flow_entry.text())

        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)

        ent.setCursorPosition(0)  # a long value shows its start
        ent.setToolTip(value)
        ent.textChanged.connect(ent.setToolTip)
        check = QCheckBox()
        check.setChecked(save)
        check.setToolTip(
            f"Ticked: every START and END row in the run log gets a {name} column with this value"
        )
        row_layout.addWidget(check)
        lbl = QLabel(name + ":")
        lbl.setMinimumWidth(80)
        row_layout.addWidget(lbl)
        row_layout.addWidget(ent)

        def shown(on, label=lbl):
            label.setStyleSheet("" if on else "color: grey;")

        shown(save)
        check.toggled.connect(shown)
        check.toggled.connect(lambda _on: self.save_all_settings())

        btn_del = QPushButton("−")
        btn_del.setFixedWidth(24)
        btn_del.setToolTip(f"Remove the {name} token")
        btn_del.clicked.connect(lambda _, n=name: self.cmd_remove_token(n))
        row_layout.addWidget(btn_del)

        item = QListWidgetItem(self.tokens_list)
        item.setSizeHint(QSize(0, 40))
        item.setData(Qt.ItemDataRole.UserRole, name)

        self.tokens_list.addItem(item)
        self.tokens_list.setItemWidget(item, row_widget)
        self.token_inputs[name] = ent
        self.token_checks[name] = check

    def cmd_remove_token(self, name):
        """The token's − button: asks first, since the value is lost and new log rows lose the column."""
        value = self.token_inputs[name].text().strip() if name in self.token_inputs else ""
        text = f"Remove the '{name}' token? New log rows won't have this column."
        if value:
            text += f"\n\nIts value ({value}) will be lost."
        if self._confirm("Remove token", text):
            self.remove_custom_token(name)
            self.save_all_settings()

    def remove_custom_token(self, name):
        if name in self.token_inputs:
            for i in range(self.tokens_list.count()):
                item = self.tokens_list.item(i)
                if item.data(Qt.ItemDataRole.UserRole) == name:
                    self.tokens_list.takeItem(i)
                    break
            self.token_inputs.pop(name)
            self.token_checks.pop(name, None)

    def get_token_order(self):
        order = []
        for i in range(self.tokens_list.count()):
            item = self.tokens_list.item(i)
            order.append(item.data(Qt.ItemDataRole.UserRole))
        return order

    def closeEvent(self, event):
        question = self.scheduler.close_question() if hasattr(self, "scheduler") else ""
        if question and not self._confirm("Close the app?", question):
            event.ignore()
            return
        if hasattr(self, "scheduler"):
            self.scheduler.timer.stop()
            if self.scheduler.active():
                self.scheduler.run.touch(time.time())
                self.scheduler._save()
            self.scheduler.close_alerts(2.0)  # send what's queued (a run-ended alert) first
        self._closing = True
        if getattr(self, "remote", None) is not None:
            self.remote.close()
        if getattr(self, "view", None) is not None:
            self.view.link.stop()
        self.save_layout()
        self.save_all_settings()
        self.disconnect(reason="closed")
        event.accept()

    def save_settings(self, max_rpm):
        try:
            self.hardware_max_rpm = float(max_rpm)
            self.save_all_settings()
            self.log_msg(f"Max drive RPM set to {self.hardware_max_rpm:g}.")
        except ValueError:
            self.log_error("Invalid Max RPM value.")

    def cmd_open_settings(self, tab=None, toggle=False):
        """Open the Settings section (on ``tab``); ``toggle``: close it if it's open."""
        if toggle and self.open_section_key == "settings":
            self.open_section(None)
            return
        self.open_section("settings")
        if tab:
            panel = self.settings_panel
            for i in range(panel.tabview.count()):
                if panel.tabview.tabText(i) == tab:
                    panel.tabview.setCurrentIndex(i)

    # --- Version check and desktop icon (started by main(), both in the background) ------

    def start_update_check(self):
        """Ask GitHub for the latest release now, and again every day while the app is open."""

        def work():
            try:
                self.signals.update_check_signal.emit(updates.latest_release(__version__), "")
            except LookupError as e:
                self.signals.update_check_signal.emit(None, str(e))

        threading.Thread(target=work, daemon=True).start()
        if not hasattr(self, "_update_timer"):
            self._update_timer = QTimer(self)
            self._update_timer.timeout.connect(self.start_update_check)
            self._update_timer.start(24 * 3600 * 1000)

    def on_update_check(self, release, error):
        checked = time.strftime("%H:%M")
        if release is not None and updates.is_newer(release.version, __version__):
            self.latest_release = release
            self.version_btn.setText(f"v{__version__}  ·  Update available: v{release.version}")
            self.version_btn.setStyleSheet(VERSION_STYLE_OLD)
            self.version_btn.setToolTip(
                f"This is version {__version__}; {release.version} is available. "
                "Click, then Check for Updates."
            )
            if getattr(self, "_announced", None) != release.version:
                self._announced = release.version
                self.log_msg(
                    f"Version {release.version} is available: click the version number (bottom right)."
                )
            return
        self.version_btn.setText(f"v{__version__}")
        self.version_btn.setStyleSheet(VERSION_STYLE_CURRENT)
        if release is not None:
            self.version_btn.setToolTip(f"Up to date (checked {checked}). Click for updates.")
        else:
            self.version_btn.setToolTip(f"Couldn't check for updates at {checked}: {error}")

    def _icon_key(self):
        return f"{platform.node()} ({sys.platform})"

    def ensure_desktop_icon(self):
        """Add the desktop icon on first launch on this computer, and refresh it when it's out of
        date (new icon image, moved folder, new .venv). Runs in the background."""
        record = (self.config_data.get("desktop_icons") or {}).get(self._icon_key())

        def work():
            try:
                new, message = shortcuts.ensure(script_dir, ASSETS, record)
                self.signals.desktop_icon_signal.emit(new, message, "")
            except Exception as e:  # never let the icon stop the app from starting
                self.signals.desktop_icon_signal.emit(record, "", str(e))

        threading.Thread(target=work, daemon=True).start()

    def on_desktop_icon(self, record, message, error):
        if error:
            self.log_error(f"Couldn't add or update the desktop icon: {error}")
            return
        if message:
            self.record_desktop_icon(record)
            self.log_msg(message)

    def record_desktop_icon(self, record):
        icons = dict(self.config_data.get("desktop_icons") or {})
        icons[self._icon_key()] = record
        self.config_data["desktop_icons"] = icons
        self.save_all_settings()

    def busy_reason(self):
        """Why restarting or updating now would interrupt something, in plain words; "" if it
        wouldn't. Restarting disconnects, and disconnecting stops the pump and any program."""
        sched = getattr(self, "scheduler", None)
        if sched is not None and sched.active():
            return "A column run is going."
        if self.dispense.active:  # includes the pauses between dispenses, when the pump is still
            return "A Time/Volume program is running."
        if self.pump_running:
            return "The pump is running."
        return ""

    def cmd_restart_app(self):
        """Start a fresh copy of the app and close this one. Every restart comes through here
        (Update and Restart, changing the settings folder), so it refuses while the pump is busy,
        like Check for Updates does. Returns False if it didn't restart."""
        busy = self.busy_reason()
        if busy:
            self.log_msg(f"Didn't restart the app. {busy}")
            QMessageBox.warning(
                QApplication.activeModalWidget() or self,  # in front of the Settings window
                "Restart",
                f"{busy} Restarting now would stop it, so the app didn't restart.\n\n"
                "Stop the pump, then close and reopen the app.",
            )
            return False
        self.save_all_settings()
        self.save_layout()
        self.disconnect(reason="restarted")
        from PyQt6.QtCore import QProcess

        # Let the new copy take the single-instance lock (otherwise it sees this one and quits).
        single_instance.release()
        QProcess.startDetached(*relaunch_command())
        QApplication.quit()
        return True

    # --- Window layout (this computer only) ----------------------------------------------

    def restore_layout(self):
        """Put the window back where it was last time. False if nothing was saved here yet.
        Qt moves a window that would be off-screen (e.g. a monitor was unplugged) back onto one."""
        if not self.layout_file:
            return False
        try:
            with open(self.layout_file, encoding="utf-8") as f:
                state = json.load(f)
            geometry = QByteArray.fromBase64(state["geometry"].encode("ascii"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False
        splitters = state.get("splitters")
        for name, splitter in self._splitters().items():
            try:  # where the dividers between the panels were
                splitter.restoreState(QByteArray.fromBase64(splitters[name].encode("ascii")))
            except (KeyError, TypeError, AttributeError):
                pass
        widths = state.get("panel_widths")
        if isinstance(widths, dict):
            self._panel_widths = {
                g: int(w) for g, w in widths.items() if g in rail.GROUPS and isinstance(w, int)
            }
        restored = bool(self.restoreGeometry(geometry))
        if "section" in state:  # the section open last time (None: the panel was closed)
            section = state["section"]
            self.open_section(rail.section_key(section) if isinstance(section, str) else None)
        return restored

    def _splitters(self):
        return {}  # the panel's width is kept per rail group instead (panel_widths)

    def save_layout(self):
        """Remember the window's size, position and maximized state (on close and restart)."""
        if not self.layout_file or not self.isVisible():
            return
        self._remember_panel_width()
        state = {
            "geometry": bytes(self.saveGeometry().toBase64()).decode("ascii"),
            "splitters": {
                name: bytes(splitter.saveState().toBase64()).decode("ascii")
                for name, splitter in self._splitters().items()
            },
            "section": self.open_section_key,
            "panel_widths": self._panel_widths,
        }
        tmp = self.layout_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
            os.replace(tmp, self.layout_file)
        except OSError as e:  # only a convenience: never stop the app closing over it
            log.warning("Couldn't save the window layout: %s", e)

    # --- Update check at start-up (the App tab's checkbox) -------------------------------

    def check_updates_on_start(self):
        return bool(self.config_data.get("check_updates_on_start", True))

    def set_check_updates_on_start(self, on):
        self.config_data["check_updates_on_start"] = bool(on)
        self.save_all_settings()
        timer = getattr(self, "_update_timer", None)  # the daily re-check, if it was started
        if timer is not None:
            if on:
                timer.start()
            else:
                timer.stop()

    # --- Copy Diagnostics ---------------------------------------------------------------

    def diagnostics_text(self):
        """Text for Copy Diagnostics. Leaves out the pump's address and the computer's name."""
        if self.connected:
            pump = "connected" if self.link_ok else "connected, but not answering"
        else:
            pump = "not connected"
        text = diagnostics.report(
            APP_NAME,
            __version__,
            APP_DIR,
            settings_dir=CONFIG_DIR,
            data_dir=DATA_DIR,
            log_path=crash_log.log_path(),
            extra={
                "Pump": pump,
                "Pump model": self.pump_model or "unknown (Search Network shows it)",
                "pycomm3": getattr(sys.modules.get("pycomm3"), "__version__", "not installed"),
            },
        )
        return hide_network_details(text, [self.ip_entry.text(), self.config_data.get("ip"), platform.node()])

    def update_button_styles(self):
        use_icons = self.config_data.get("use_icons", True)

        if self.discover_btn.isEnabled():  # not while it says "Searching..."
            self.discover_btn.setText("🔍 Search" if use_icons else "Search Network")
        self.discover_btn.setToolTip("Search the network for the pump and fill in its address")

        self.settings_btn.setText("⚙ Settings")
        self.settings_btn.setToolTip(
            "Settings: updates, remote access, phone alerts, firmware and documentation"
        )

        self.reset_vol_btn.setText("🔄" if use_icons else "Reset Vol")
        self.reset_vol_btn.setToolTip("Reset Cumulative Volume" if use_icons else "")

        self.reset_batch_btn.setText("🔄" if use_icons else "Reset Batch")
        self.reset_batch_btn.setToolTip("Reset Batch Count" if use_icons else "")

    def _log_line(self, html_text):
        """Put a line at the top of the event log (newest first), with the time."""
        stamp = time.strftime("%H:%M:%S")
        cursor = self.console_textbox.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.console_textbox.setTextCursor(cursor)
        self.console_textbox.insertHtml(f"<span style='color:#9a9a9a;'>{stamp}</span>&nbsp; {html_text}<br>")
        self.console_textbox.moveCursor(QTextCursor.MoveOperation.Start)

    def log_msg_ui(self, msg):
        self._log_line(html.escape(str(msg)))
        if getattr(self, "remote", None) is not None:
            self.remote.note_log(msg)

    def log_error_ui(self, msg):
        self._log_line(f"<span style='color:#ff6b6b;'>Error: {html.escape(str(msg))}</span>")
        if getattr(self, "remote", None) is not None:
            self.remote.note_log(msg, error=True)

    def log_msg(self, msg):
        self.signals.log_msg_signal.emit(msg)

    def log_error(self, msg):
        self.signals.log_error_signal.emit(msg)

    def set_ip_entry(self, ip):
        self.ip_entry.setText(ip)
        self.log_msg(f"IP address set to {ip}. Click Connect when ready.")

    def reset_discover_btn(self, msg=""):
        if msg:
            self.log_error(msg)
        self.discover_btn.setEnabled(True)
        self.update_button_styles()

    # --- Connecting -------------------------------------------------------------------

    def toggle_connection(self):
        if self.connected:
            sched = getattr(self, "scheduler", None)
            if (
                sched is not None
                and sched.active()
                and not self._confirm(
                    "Disconnect?",
                    "A column run is going. Disconnecting stops the pump (and every column) and nothing watches it "
                    "until you connect again.\n\nDisconnect anyway?",
                )
            ):
                return
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        """Open the connection in a background thread so the window never freezes."""
        if self._connecting or self.connected or self.view.remote:
            return
        target = self.ip_entry.text().strip()
        if not target:
            self.log_error("Please enter a connection target.")
            return
        if not PYCOMM3_AVAILABLE:
            self.log_error("pycomm3 missing! Please run: pip install pycomm3")
            return
        self._connecting = True
        self.connect_btn.setEnabled(False)
        self.connect_btn.setText("Connecting...")
        self.log_msg(f"Connecting to {target}...")
        threading.Thread(target=self._connect_worker, args=(target,), daemon=True).start()

    def _connect_worker(self, target):
        try:
            # "sim" connects to a pretend pump (simpump.py), to try the app without one.
            plc = simpump.SimulatedPump() if target.lower() in SIMULATOR_NAMES else PumpDriver(target)
            plc.open()
        except Exception as e:
            self.signals.connect_result_signal.emit(None, str(e) or type(e).__name__)
            return
        self.signals.connect_result_signal.emit(plc, "")

    def on_connect_result(self, plc, error):
        self._connecting = False
        if self._closing:  # the window closed while connecting: don't start talking to the pump
            if plc is not None:
                plc.close()
            return
        self.connect_btn.setEnabled(True)
        if plc is None:
            self.connect_btn.setText("Connect")
            self.log_error(f"EtherNet/IP Error: {error}")
            return
        self.plc = plc
        self.link_ok = True
        self.connected = True
        self.status_label.setText("Status: Connected (IP)")
        self.status_label.setStyleSheet("color: green; font-weight: bold;")
        self.connect_btn.setText("Disconnect")
        self.update_control_states()
        self.log_msg("EtherNet/IP Connected successfully.")
        with self.ctrl_lock:
            self._setup_pending = True  # sent by the comms thread once the pump has answered
            self._setup_waiting_told = False
        self.polling = True
        threading.Thread(target=self.poll_pump_data, daemon=True).start()

    def disconnect(self, reason="disconnected"):
        """Stop the pump if it's running, log the end of the run, then close the connection."""
        if not self.connected:
            return
        with self.ctrl_lock:
            was_on = proto.get_bit(self.output_data, proto.RUN)
            self.dispense.cancel()
            proto.set_bit(self.output_data, proto.RUN, False)
        if was_on or self.pump_running:
            error = self._send_output()  # tell the pump now, while the link is still open
            if error:
                self.log_error(
                    f"Couldn't send Stop before disconnecting ({error}). "
                    "In remote mode the pump stops by itself."
                )
            else:
                self.log_msg("Stopped the pump before disconnecting.")
        self.polling = False
        self.connected = False
        if self.run_log_active:
            self.run_log_active = False
            self.log_finished_run(self._last_cum_vol, note=f"app {reason} during the run")
        self.pump_running = False
        self.status_label.setText("Status: Disconnected")
        self.status_label.setStyleSheet("color: red; font-weight: bold;")
        self.connect_btn.setText("Connect")
        self.start_stop_btn.setText("Start / Run")
        self.start_stop_btn.setStyleSheet(button_style(GREEN, big=True))
        self._pump_alarm = ""
        self.refresh_alarm()
        self.update_control_states()
        if self.plc:
            try:
                with self.plc_lock:
                    self.plc.close()
            except Exception as e:  # the link may already be gone; nothing else to do
                self.log_msg(f"(Closing the connection reported: {e})")
        self.log_msg("Disconnected.")

    def cmd_discover(self):
        if not PYCOMM3_AVAILABLE:
            self.log_error("pycomm3 missing! Cannot discover.")
            return

        self.log_msg("Searching the network for the Masterflex pump... (please wait)")
        self.discover_btn.setEnabled(False)
        self.discover_btn.setText("Searching...")
        threading.Thread(target=self._run_discovery, daemon=True).start()

    def _run_discovery(self):
        try:
            devices = CIPDriver.discover()
            found_ip = None
            for dev in devices:
                prod_name = dev.get("product_name", "").lower()
                if "reglo" in prod_name or "masterflex" in prod_name or "pump" in prod_name:
                    found_ip = dev.get("ip_address")
                    self.pump_model = str(dev.get("product_name") or "")
                    self.signals.log_msg_signal.emit(
                        f"Found the Masterflex pump ({dev.get('product_name')}) at {found_ip}"
                    )
                    break

            if not found_ip and devices:
                found_ip = devices[0].get("ip_address")
                self.signals.log_msg_signal.emit(
                    f"Found ENIP device at {found_ip} - assuming it is the pump."
                )

            if found_ip:
                self.signals.discovery_found_signal.emit(found_ip)
                self.signals.discovery_failed_signal.emit("")
            else:
                self.signals.discovery_failed_signal.emit("No EtherNet/IP devices discovered.")
        except Exception as e:
            self.signals.discovery_failed_signal.emit(f"Discovery failed: {e}")

    def flow_slider_event(self, value):
        self.flow_entry.setText(f"{value / 100:.2f}")

    def cmd_toggle_start_stop(self):
        if self.view.remote:
            self.view.start_stop()
            return
        if self.pump_running or self.dispense.active:
            self.cmd_stop()
        else:
            self.cmd_start()

    def cmd_start(self):
        if self.view.remote:
            self.view.send("pump.start", sure=("Start the pump?", f"Start {self.view.name}'s pump?"))
            return
        if not self.connected:
            self.log_error("Not started: connect to the pump first.")
            return
        params = self.cmd_apply_params()
        if params is None or not self._arm_dispense(params):
            return
        with self.ctrl_lock:
            proto.set_bit(self.output_data, proto.RUN, True)
        self.write_output_data()
        self.log_msg("Command: START")

    def _arm_dispense(self, params):
        """Set up the software Time/Volume program for the selected mode. False if it can't run."""
        mode = self.mode_group.checkedId()
        with self.ctrl_lock:
            self.dispense.cancel()
            if mode not in (dispense.TIME, dispense.VOLUME):
                return True
            try:
                # Measure from now: the caller sends the run command right after this.
                cum_vol = None
                if self.connected and self.link_ok and len(self.input_data) >= proto.INPUT_SIZE:
                    cum_vol = proto.decode_status(self.input_data).cum_volume
                self.dispense.start(
                    mode,
                    on_time=params["on_time"],
                    volume=params["volume"],
                    off_time=params["off_time"],
                    batch_total=params["batch"],
                    now=time.monotonic(),
                    cum_vol=cum_vol,
                )
            except ValueError as e:
                self.log_error(f"Not started: {e}")
                return False
        what = f"{params['on_time']:g} s" if mode == dispense.TIME else f"{params['volume']:g} per dispense"
        repeats = params["batch"] or "unlimited"
        self.log_msg(f"Program: {what}, {params['off_time']:g} s pause, {repeats} dispense(s).")
        return True

    def cmd_stop(self):
        """Stop the pump and any Time/Volume program (the Stop button and the Esc key)."""
        if self.view.remote:
            self.view.stop()
            return
        if not self.connected:
            return
        with self.ctrl_lock:
            self.dispense.cancel()
            proto.set_bit(self.output_data, proto.RUN, False)
        self.write_output_data()
        self.log_msg("Command: STOP")

    def _safe_stop(self):
        if not self.connected:
            return
        self.cmd_stop()
        for _ in range(15):
            if len(self.input_data) >= proto.INPUT_SIZE and not proto.decode_status(self.input_data).moving:
                break
            time.sleep(0.1)

    def _trigger_falling_edge(self, bit_pos, log_msg):
        # 1-to-0 transition: Set to 1, hold for 500ms, then drop to 0 to trigger falling edge.
        with self.ctrl_lock:
            proto.set_bit(self.output_data, bit_pos, True)
        self.write_output_data()

        def finish_transition():
            if self.connected:
                with self.ctrl_lock:
                    proto.set_bit(self.output_data, bit_pos, False)
                self.write_output_data()
                if log_msg:
                    self.log_msg(log_msg)

        QTimer.singleShot(500, finish_transition)

    def _auto_connect(self):
        if not self.view.remote:
            self.connect()

    def show_start_stop(self, stop):
        """The big button: Stop / Pause while the pump runs, Start / Run otherwise."""
        if stop != (self.start_stop_btn.text() == "Stop / Pause"):
            self.start_stop_btn.setText("Stop / Pause" if stop else "Start / Run")
            self.start_stop_btn.setStyleSheet(button_style(RED if stop else GREEN, big=True))

    def _reset_readouts(self, status_text, style):
        self.status_label.setText(status_text)
        self.status_label.setStyleSheet(style)
        self.lbl_mon_status.setText("Status OK: -")
        self.lbl_mon_status.setStyleSheet("font-weight: bold;")
        self.running_indicator.setText("● Stopped")
        self.running_indicator.setStyleSheet("color: grey; font-weight: bold;")
        self.remote_indicator.setText("Local Mode")
        self.remote_indicator.setStyleSheet("color: grey; font-weight: bold;")
        self.remote_btn.setText("Enable Remote")
        self.tube_indicator.setText("Tube: --")
        self.flow_limits_label.setText("Calibrated Limits:\nMin: -- | Max: --")
        self.show_start_stop(False)
        for label, text in (
            (self.lbl_mon_flow, "Flow Rate\n0.0000"),
            (self.lbl_mon_vol, "Cum. Volume\n0.0000"),
            (self.lbl_mon_calctime, "Run Time\n0:00"),
            (self.lbl_mon_rpm, "RPM (est.)\n0.0"),
            (self.lbl_mon_batch, "Batch\n0"),
        ):
            label.setText(text)
        self.tiles.setEnabled(True)
        self.status_strip.setEnabled(True)

    def show_remote_layout(self, name):
        """The window now shows ``name``'s pump (remote_view.py): the same layout, that computer's
        readouts, event log and run history; this computer's connection controls rest."""
        self.setWindowTitle(f"{APP_NAME}: {name}")
        for widget in (self.ip_entry, self.discover_btn, self.connect_btn):
            widget.setEnabled(False)
        self.conn_note.setText(
            f"This window shows {name}'s pump. To use a pump cabled to this computer, pick "
            "“This computer” in the Pump box at the top."
        )
        self.conn_note.show()
        self.console_textbox.hide()
        self.remote_console.clear()
        self.remote_console.show()
        for widget in (self.btn_save_selected_logs, self.btn_delete_selected_logs):
            widget.setEnabled(False)
        self.run_table.setRowCount(0)
        self._pump_alarm = ""
        self._reset_readouts(f"Status: waiting for {name}", "color: grey; font-weight: bold;")
        self.refresh_alarm()

    def show_local_layout(self):
        """Back to this computer's own pump."""
        self.setWindowTitle(APP_NAME)
        for widget in (self.ip_entry, self.discover_btn, self.connect_btn):
            widget.setEnabled(True)
        self.conn_note.hide()
        self.remote_console.hide()
        self.remote_console.clear()
        self.console_textbox.show()
        for widget in (self.btn_save_selected_logs, self.btn_delete_selected_logs):
            widget.setEnabled(True)
        for widget in remote_view.params_widgets(self) + [self.apply_params_btn, self.flow_slider]:
            widget.setEnabled(True)
        self.apply_params_btn.setText("Apply Parameters")
        self.run_table.setRowCount(0)
        self.load_run_logs()
        self._pump_alarm = ""
        self._reset_readouts("Status: Disconnected", "color: red; font-weight: bold;")
        self.view_banner.hide()
        self.update_control_states()
        self.refresh_alarm()

    def _tell(self, title, text):
        """A message box (tests replace this)."""
        if QApplication.platformName() == "offscreen":
            self.log_error(f"{title}: {text}")
            return
        QMessageBox.information(self, title, text)

    def pump_status(self):
        """The pump's latest status, or None while it isn't answering."""
        if not self.connected or not self.link_ok or len(self.input_data) < proto.INPUT_SIZE:
            return None
        return proto.decode_status(self.input_data)

    def cmd_remote_toggle(self):
        """Enable Remote / Disable Remote. Switching never changes what the pump is doing: a
        running pump is taken over at its own rate (take_over), a stopped one stays stopped."""
        if self.view.remote:
            self.view.toggle_remote()
            return
        if not self.connected:
            return
        st = self.pump_status()
        if st is None:
            self.log_error("The pump isn't answering: switch modes once it is.")
            return
        if not st.remote:
            if st.moving:
                ccw = self._ask_take_over(_flow_text(st), self.dir_ccw_radio.isChecked())
                if ccw is None:
                    self.log_msg("Stayed in Local Mode.")
                    return
                problem = self.take_over(st, ccw)
                if problem:
                    self.log_error(problem)
                    return
            else:
                with self.ctrl_lock:
                    was_on = proto.get_bit(self.output_data, proto.RUN)
                    self.dispense.cancel()
                    proto.set_bit(self.output_data, proto.RUN, False)
                if was_on:
                    self.write_output_data()
        elif self.scheduler.active() and not self._confirm(
            "Switch to Local Mode?",
            "A column run is going. In Local Mode the pump follows its own screen: the app can't pause it "
            "for swaps or start it again after a stop.\n\nSwitch anyway?",
        ):
            return
        self._trigger_falling_edge(proto.TOGGLE_REMOTE, "Command: TOGGLE REMOTE CONTROL")

    def _ask_take_over(self, flow_text, ccw, where=""):
        """Which way the running pump turns, or None to stay in Local Mode (tests replace this)."""
        return remote_view.ask_take_over(self, flow_text, ccw, where)

    def take_over(self, st, ccw):
        """Before Enable Remote on a pump that's running from its touchscreen: put its own unit and
        flow rate, ``ccw`` and Run into the output block, so it keeps going in Remote Mode.
        Returns "" or why not."""
        unit = proto.FLOW_UNITS.get(st.unit_code)
        if unit is None:
            return f"The pump uses a flow unit the app doesn't know (code {st.unit_code}): switch it at the pump."
        if not st.flow > 0:
            return "The pump reports a flow rate of 0: switch it at the pump."
        with self.ctrl_lock:
            self.dispense.cancel()
            self.output_data[4] = proto.CONTINUOUS
            self.output_data[6] = st.unit_code
            proto.set_bit(self.output_data, proto.DIRECTION_CCW, ccw)
            struct.pack_into("<f", self.output_data, 8, st.flow)
            proto.set_bit(self.output_data, proto.RUN, True)
            self._setup_pending = False
        self.unit_menu.blockSignals(True)
        self.unit_menu.setCurrentText(unit)
        self.unit_menu.blockSignals(False)
        self._unit_text = unit
        for radio in (self.dir_cw_radio, self.dir_ccw_radio):
            radio.blockSignals(True)
        (self.dir_ccw_radio if ccw else self.dir_cw_radio).setChecked(True)
        for radio in (self.dir_cw_radio, self.dir_ccw_radio):
            radio.blockSignals(False)
        self._direction_ccw = ccw
        self.mode_radio0.setChecked(True)
        self._mode_id = 0
        self.flow_entry.setText(f"{st.flow:g}")
        self.update_parameter_visibility()
        self.write_output_data()
        way = "counter-clockwise" if ccw else "clockwise"
        self.log_msg(f"Remote Mode: the app keeps the pump running at {st.flow:g} {unit}, {way}.")
        return ""

    def cmd_reset_cumulative(self):
        self._trigger_falling_edge(proto.CLEAR_VOLUME, "Command: RESET CUMULATIVE VOL")

    def cmd_reset_vol(self):
        """The tile's Reset button: asks first, and not during a run (the run's logged volume
        is counted from the pump's counter, so resetting it mid-run would make that wrong)."""
        if self.view.remote:
            self.view.reset_volume()
            return
        busy = self.busy_reason()
        if busy:
            self.log_error(f"Volume not reset. {busy} Stop it first, then reset the volume.")
            return
        if not self._confirm("Reset volume", "Reset the pump's cumulative volume to 0?"):
            return
        self.cmd_reset_cumulative()

    def cmd_reset_batch(self):
        if self.view.remote:
            self.view.reset_batch()
            return
        with self.ctrl_lock:
            if not self.dispense.active:
                self.dispense.cancel()  # show the drive's own count again
        self._trigger_falling_edge(proto.RESET_DISPENSE, "Command: RESET BATCH / DISPENSE")

    def _read_parameters(self):
        """Parse and check the parameter boxes. Returns a dict, or None after logging why not."""
        try:
            params = dict(
                flow=float(self.flow_entry.text()),
                volume=float(self.volume_entry.text()),
                on_time=float(self.on_time_entry.text()),
                off_time=float(self.off_time_entry.text()),
                batch=int(self.batch_entry.text()),
            )
        except ValueError:
            self.log_error("Invalid parameter entered. Check your numbers.")
            return None
        problems = []
        flow = params["flow"]
        if flow <= 0:
            problems.append("Flow rate must be above 0.")
        elif self._flow_limits:
            lo, hi = self._flow_limits
            if not lo - 0.005 <= flow <= hi + 0.005:
                unit = self.unit_menu.currentText()
                problems.append(
                    f"Flow rate {flow:g} is outside the pump's calibrated range ({lo:.2f} to {hi:.2f} {unit})."
                )
        for key, label in (
            ("volume", "Dispense Volume"),
            ("on_time", "On Time"),
            ("off_time", "Off/Interval"),
        ):
            if params[key] < 0:
                problems.append(f"{label} can't be negative.")
        if params["batch"] < 0:
            problems.append("Batch Total can't be negative (0 means repeat until stopped).")
        if problems:
            self.log_error("Parameters not applied. " + " ".join(problems))
            return None
        return params

    def cmd_apply_params(self):
        """Send the parameters to the pump. Returns them as a dict, or None if they're invalid."""
        if self.view.remote:
            self.view.apply_params()
            return None
        params = self._read_parameters()
        if params is None:
            return None

        was_running = self.connected and proto.get_bit(self.output_data, proto.RUN)
        if was_running:
            self._safe_stop()

        # The drive stays in continuous mode; Time and Volume run in software (dispense.py).
        with self.ctrl_lock:
            proto.pack_parameters(
                self.output_data,
                flow=params["flow"],
                volume=params["volume"],
                on_time=params["on_time"],
                off_time=params["off_time"],
                batch=params["batch"],
            )
        self.write_output_data()

        if was_running and self._arm_dispense(params):
            time.sleep(0.1)
            with self.ctrl_lock:
                proto.set_bit(self.output_data, proto.RUN, True)
            self.write_output_data()

        if self.connected:
            self.log_msg("Parameters applied.")
        else:
            self.log_msg("Parameters checked. They're sent to the pump when you connect.")
        return params

    def cmd_open_log_folder(self):
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            open_path(LOG_DIR)
        except Exception as e:
            self.log_error(f"Failed to open folder: {e}")

    def cmd_open_log_file(self):
        if not os.path.exists(RUN_LOG):
            self.log_msg_ui("No run_log.csv found yet.")
            return
        try:
            open_path(RUN_LOG)
        except Exception as e:
            self.log_error(f"Failed to open log file: {e}")

    # --- Run log ----------------------------------------------------------------------
    # Every START/END goes into the history list and run_log_backup.csv; it also goes into
    # run_log.csv when Auto-Log is on, or later with "Save Selected Logs". Rows are dicts
    # (runlog.FIXED columns + one per metadata token), so columns stay aligned in the files.

    def _token_values(self):
        """The ticked tokens, for a log row."""
        values = {}
        for name in self.get_token_order():
            check = self.token_checks.get(name)
            if name in self.token_inputs and (check is None or check.isChecked()):
                column = f"{name} (token)" if name in runlog.FIXED else name
                values[column] = self.token_inputs[name].text()
        return values

    def _add_history_item(self, row, saved):
        """Add a run row to the top of the history table. ``saved``: is it in run_log.csv."""
        self.run_table.insertRow(0)
        values = (
            row.get("Date/Time", ""),
            row.get("Event", ""),
            row.get("Mode", ""),
            row.get("Flow Rate", ""),
            "",
            (row.get("Other Info") or "").replace("; ", " | "),
        )
        for column, value in enumerate(values):
            self.run_table.setItem(0, column, QTableWidgetItem(value))
        self.run_table.item(0, 0).setData(Qt.ItemDataRole.UserRole, row)
        self._mark_saved(0, "yes" if saved else "no")

    def _mark_saved(self, index, state):
        """Show whether row ``index`` is in run_log.csv: 'yes', 'later' (Save Selected) or 'no'.
        Rows that aren't are shown in grey italics (not red: nothing went wrong)."""
        text = {"yes": "Yes", "later": "Yes (saved later)", "no": "No"}[state]
        self.run_table.item(index, 4).setText(text)
        self.run_table.item(index, 0).setData(Qt.ItemDataRole.UserRole + 1, state)
        for column in range(self.run_table.columnCount()):
            item = self.run_table.item(index, column)
            font = item.font()
            font.setItalic(state == "no")
            item.setFont(font)
            item.setForeground(QColor("#9a9a9a") if state == "no" else QColor("white"))

    def history_rows(self):
        """The run rows in the history, newest first."""
        return [
            self.run_table.item(i, 0).data(Qt.ItemDataRole.UserRole) for i in range(self.run_table.rowCount())
        ]

    def _selected_history(self):
        return sorted({index.row() for index in self.run_table.selectionModel().selectedRows()})

    def write_run_log(self, row):
        save = self.auto_log_cb.isChecked()
        self._add_history_item(row, save)
        self.run_table.scrollToTop()
        try:
            runlog.append(RUN_LOG_BACKUP, row)
        except Exception as e:
            self.log_error(f"Failed to write backup CSV: {e}")
        if save:
            try:
                runlog.append(RUN_LOG, row)
            except Exception as e:
                self.log_error(f"Failed to write to CSV: {e}")

    def cmd_save_selected_logs(self):
        selected = self._selected_history()
        if not selected:
            self.log_msg_ui("No logs selected to save.")
            return
        # oldest first (bottom of the table first), so the file stays in time order
        selected.reverse()
        all_rows = self.history_rows()
        rows = [all_rows[i] for i in selected if all_rows[i]]
        try:
            runlog.append(RUN_LOG, rows)
        except Exception as e:
            self.log_error(f"Failed to write selected logs to CSV: {e}")
            return
        for index in selected:
            if self.run_table.item(index, 0).data(Qt.ItemDataRole.UserRole + 1) == "no":
                self._mark_saved(index, "later")
        self.log_msg_ui(f"Saved {len(rows)} selected logs to CSV.")
        self.run_table.clearSelection()

    def _confirm(self, title, text):
        """Ask a yes/no question (tests replace this)."""
        answer = QMessageBox.question(self, title, text)
        return answer == QMessageBox.StandardButton.Yes

    def cmd_delete_selected_logs(self):
        selected = self._selected_history()
        if not selected:
            self.log_msg_ui("No logs selected to delete.")
            return
        if not self._confirm(
            "Delete runs",
            f"Remove {len(selected)} run(s) from the history and from run_log_backup.csv?\n\n"
            "Rows already saved in run_log.csv are kept. The previous backup file is kept as "
            "run_log_backup.csv.bak.",
        ):
            return
        for index in reversed(selected):
            self.run_table.removeRow(index)
        self.rewrite_backup_log()
        self.log_msg_ui(f"Deleted {len(selected)} selected logs.")

    def rewrite_backup_log(self):
        # The list shows newest first; the file is kept oldest first.
        rows = self.history_rows()
        try:
            runlog.rewrite(RUN_LOG_BACKUP, [row for row in reversed(rows) if row])
        except Exception as e:
            self.log_error(f"Failed to rewrite backup CSV: {e}")

    def load_run_logs(self):
        saved = set()
        try:
            saved = {runlog.key(row) for row in runlog.read(RUN_LOG)[1]}
        except Exception as e:
            self.log_error(f"Failed to read run_log.csv: {e}")
        try:
            rows = runlog.read(RUN_LOG_BACKUP)[1]
        except Exception as e:
            self.log_error(f"Failed to load backup logs: {e}")
            return
        self.run_table.setUpdatesEnabled(False)  # one repaint, not one per row
        for row in rows:
            self._add_history_item(row, runlog.key(row) in saved)
        self.run_table.setUpdatesEnabled(True)
        self.run_table.scrollToTop()

    def _run_row(self, event, info):
        mode = self.mode_group.checkedId()
        row = {
            "Date/Time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "Event": event,
            "Mode": MODE_NAMES[mode],
            "Flow Rate": f"{self.flow_entry.text()} {self.unit_menu.currentText()}",
            "Other Info": info,
        }
        row.update(self._token_values())
        return row

    def log_started_run(self):
        notes = self.notes_entry.toPlainText().strip().replace("\n", "; ")
        self.write_run_log(self._run_row("START", f"Notes: {notes}" if notes else ""))

    def log_finished_run(self, final_vol, note=""):
        vol_dispensed = final_vol - self._run_start_vol
        duration_sec = time.time() - (self._run_start_time or time.time())
        self._last_run_seconds = duration_sec
        mins, secs = divmod(int(duration_sec), 60)
        vol_unit = proto.volume_unit(self.unit_menu.currentText())
        info = f"Dispensed: {vol_dispensed:.4f} {vol_unit}; Duration: {mins}m {secs}s"
        if note:
            info += f"; {note}"
        self.write_run_log(self._run_row("END", info))

    def cmd_update_direction(self):
        ccw = self.dir_ccw_radio.isChecked()
        if self.view.remote:
            self.view.set_direction(ccw)
            return
        if not self.busy_change_ok("direction"):
            self.dir_ccw_radio.blockSignals(True)
            (self.dir_cw_radio if ccw else self.dir_ccw_radio).setChecked(True)  # put it back
            self.dir_ccw_radio.blockSignals(False)
            return
        self._direction_ccw = ccw
        with self.ctrl_lock:
            proto.set_bit(self.output_data, proto.DIRECTION_CCW, ccw)
        self.log_msg(f"Direction set to: {'CCW' if ccw else 'CW'}")
        self.write_output_data()

    def cmd_update_unit(self, choice):
        if getattr(self, "view", None) is not None and self.view.remote:
            self._unit_text = choice  # sent with Apply Parameters
            self.update_parameter_visibility()
            self.update_est_time()
            return
        previous = getattr(self, "_unit_text", choice)
        if choice != previous and not self.busy_change_ok("flow unit"):
            self.unit_menu.blockSignals(True)
            self.unit_menu.setCurrentText(previous)
            self.unit_menu.blockSignals(False)
            return
        self._unit_text = choice
        with self.ctrl_lock:
            self.output_data[6] = proto.unit_code(choice)
        self._flow_limits = None  # the pump reports new limits for the new unit
        self.write_output_data()
        self.log_msg(f"Unit updated to: {choice}")
        self.update_parameter_visibility()
        self.update_est_time()

    def update_est_time(self, *args):
        """How long a Time/Volume program takes (or how much a Time dispense pumps), worked out
        from the boxes as you type: each dispense, then the whole program with its pauses."""
        self.lbl_est_time.setText(
            program_estimate(
                self.mode_group.checkedId(),
                self.unit_menu.currentText(),
                flow=self.flow_entry.text(),
                volume=self.volume_entry.text(),
                on_time=self.on_time_entry.text(),
                off_time=self.off_time_entry.text(),
                batch=self.batch_entry.text(),
            )
        )

    def cmd_update_mode(self):
        mode = self.mode_group.checkedId()
        if mode != self._mode_id and not self.busy_change_ok("mode"):
            self.mode_group.button(self._mode_id).setChecked(True)  # put the old choice back
            return
        self._mode_id = mode
        self.update_parameter_visibility()

        # The drive stays in continuous mode; Time and Volume run in software (dispense.py).
        with self.ctrl_lock:
            self.output_data[4] = proto.CONTINUOUS

        if self.connected:
            self.write_output_data()
        self.log_msg(f"Mode set to: {MODE_NAMES[mode]}")

    # --- Pump communication -------------------------------------------------------
    # pycomm3 raises on socket problems but only *reports* CIP errors in the returned
    # Tag, so both are checked. Problems are logged once when they start and once when
    # they clear (see _report_comm), not on every 100 ms cycle.

    def _send_output(self):
        """Write the 28-byte output assembly (instance 112). Returns "" or an error message."""
        with self.ctrl_lock:
            payload = bytes(self.output_data)
        try:
            with self.plc_lock:
                tag = self.plc.generic_message(
                    service=b"\x10",
                    class_code=b"\x04",
                    instance=proto.OUTPUT_INSTANCE,
                    attribute=b"\x03",
                    request_data=payload,
                )
        except Exception as e:
            return f"write failed: {e}"
        error = getattr(tag, "error", None)
        return f"write rejected: {error}" if error else ""

    def _read_input(self):
        """Read the 56-byte input assembly (instance 100). Returns "" or an error message."""
        try:
            with self.plc_lock:
                result = self.plc.generic_message(
                    service=b"\x0e", class_code=b"\x04", instance=proto.INPUT_INSTANCE, attribute=b"\x03"
                )
        except Exception as e:
            return f"read failed: {e}"
        if not result or not result.value:
            return f"read failed: {getattr(result, 'error', None) or 'no data'}"
        if len(result.value) < proto.INPUT_SIZE:
            return f"read returned {len(result.value)} bytes, expected 56"
        self.input_data = result.value
        return ""

    def _report_comm(self, error):
        """Track whether the pump is answering; signal the UI only when that changes."""
        ok = not error
        with self._comm_lock:
            if ok == self.link_ok:
                return
            self.link_ok = ok
        self.signals.link_state_signal.emit(ok, error)

    def on_link_state(self, ok, error):
        if not self.connected:
            return
        if ok:
            self.status_label.setText("Status: Connected (IP)")
            self.status_label.setStyleSheet("color: green; font-weight: bold;")
            self.log_msg("Communication with the pump restored.")
            self.refresh_alarm()
        else:
            self.status_label.setText("Status: No response from pump")
            self.status_label.setStyleSheet("color: red; font-weight: bold;")
            self.log_error(
                f"Lost communication with the pump ({error}). Retrying. "
                "In remote mode the pump stops by itself when it stops hearing from the app."
            )
            self.refresh_alarm()

    def write_output_data(self):
        if not self.connected or not self.plc:
            return
        error = self._send_output()
        if error:
            self._report_comm(error)

    def _run_program(self):
        """Advance a Time/Volume program from the latest status. Runs in the comms thread,
        so starts and stops don't depend on the window being responsive."""
        with self.ctrl_lock:
            if not self.dispense.active:
                return
            st = proto.decode_status(self.input_data)
            want = self.dispense.tick(time.monotonic(), st.cum_volume, st.moving)
            if want is not None:
                proto.set_bit(self.output_data, proto.RUN, want)
            event = self.dispense.take_event()
        if event:
            (self.log_msg if event.startswith("Program finished") else self.log_error)(event)

    def _poll_once(self):
        """One watchdog cycle: read the status, run the program, re-send the full output block."""
        read_error = self._read_input()
        if not read_error:
            self._send_setup_if_pending()
            self._run_program()
        write_error = self._send_output()
        self._report_comm(read_error or write_error)

    def _send_setup_if_pending(self):
        """Comms thread, after connecting: put the flow unit and direction the screen shows into
        the output block, so the pump gets them with the next write. (Before this fix they were
        only sent when you changed them, so after a start the pump got unit code 0 and
        clockwise whatever the screen said.) A pump that's pumping in remote mode isn't rescaled
        or reversed under way: this waits until it stops. In local mode the pump ignores the
        block, so they go in at once; otherwise switching it to Remote Mode later would hand it
        "L/S, clockwise" (Enable Remote also takes over a running pump: see take_over)."""
        with self.ctrl_lock:
            if not self._setup_pending:
                return
            st = proto.decode_status(self.input_data)
            if st.moving and st.remote:
                tell = not self._setup_waiting_told
                self._setup_waiting_told = True
            else:
                unit, ccw = self._unit_text, self._direction_ccw
                self.output_data[6] = proto.unit_code(unit)
                proto.set_bit(self.output_data, proto.DIRECTION_CCW, ccw)
                self._setup_pending = False
                tell = None
        if tell:
            self.log_msg("The pump is running. The app sends its flow unit and direction when it stops.")
        elif tell is None:
            direction = "counter-clockwise" if ccw else "clockwise"
            self.log_msg(f"Sent the flow unit ({unit}) and direction ({direction}) to the pump.")

    def poll_pump_data(self):
        while self.polling and self.connected and self.plc:
            self._poll_once()
            time.sleep(0.1)

    def update_dashboard(self):
        # While the pump isn't answering, input_data is stale: don't act on it.
        if not self.connected or not self.link_ok or len(self.input_data) < proto.INPUT_SIZE:
            return

        st = proto.decode_status(self.input_data)
        status_ok = st.ok
        is_running = st.running
        dispense_running = st.dispensing
        local_mode = not st.remote
        tube_code = st.tube_code
        cum_vol = st.cum_volume
        batch_current = st.batch
        min_flow = st.min_flow
        cur_flow = st.flow
        max_flow = st.max_flow

        try:
            self.flow_limits_label.setText(f"Calibrated Limits:\nMin: {min_flow:.2f} | Max: {max_flow:.2f}")
            if max_flow > min_flow:
                min_val = int(min_flow * 100)
                max_val = int(max_flow * 100)
                if self.flow_slider.minimum() != min_val or self.flow_slider.maximum() != max_val:
                    try:
                        intended_val = float(self.flow_entry.text()) * 100
                    except ValueError:
                        intended_val = self.flow_slider.value()
                    self.flow_slider.blockSignals(True)
                    self.flow_slider.setRange(min_val, max_val)
                    self.flow_slider.setValue(int(intended_val))
                    self.flow_slider.blockSignals(False)
        except (ValueError, OverflowError):  # NaN/inf limits while the pump is starting up
            pass

        status_text = "Status OK: YES" if status_ok else "Status OK: NO"
        if st.head_open:
            status_text += " (head open)"
        self.lbl_mon_status.setText(status_text)
        self.lbl_mon_status.setStyleSheet(
            "color: green; font-weight: bold;" if status_ok else "color: red; font-weight: bold;"
        )
        if st.head_open:
            alarm = "⚠ The pump head is open. Close it before running."
        elif not status_ok:
            alarm = "⚠ The pump reports a problem (Status OK: NO). Check its touchscreen."
        else:
            alarm = ""
        if alarm != self._pump_alarm:
            self._pump_alarm = alarm
            self.refresh_alarm()

        self._last_cum_vol = cum_vol
        if max_flow > min_flow:
            self._flow_limits = (min_flow, max_flow)

        self.show_start_stop(is_running or dispense_running or self.dispense.active)

        if is_running or dispense_running:
            self.pump_running = True
            self.running_indicator.setText("● Pump Running")
            self.running_indicator.setStyleSheet("color: green; font-weight: bold;")
            if not self.run_log_active:
                self.run_log_active = True
                self._run_start_time = time.time()
                self._run_start_vol = cum_vol
                self.log_started_run()
        else:
            self.pump_running = False
            self.running_indicator.setText("● Pump Stopped")
            self.running_indicator.setStyleSheet("color: red; font-weight: bold;")
            if self.run_log_active:
                self.run_log_active = False
                self.log_finished_run(cum_vol)
                # Stopped from the touchscreen while the app still asks it to run: match it.
                # (A running program notices this itself, in _run_program.)
                if self.connected and not self.dispense.active:
                    if proto.get_bit(self.output_data, proto.RUN):
                        QTimer.singleShot(50, self.cmd_stop)

        self.remote_indicator.setText("Local Mode" if local_mode else "Remote Mode")
        self.remote_indicator.setStyleSheet(
            "color: green; font-weight: bold;" if local_mode else "color: #4da3ff; font-weight: bold;"
        )
        self.remote_btn.setText("Enable Remote" if local_mode else "Disable Remote")

        mm_size = TUBE_CODES_MM.get(tube_code, 0)
        if mm_size:
            self.tube_indicator.setText(f"Tube Code {tube_code} ({mm_size} mm ID)")
        else:
            self.tube_indicator.setText(f"Tube Code {tube_code}")

        flow_unit_str = self.unit_menu.currentText()
        vol_unit_str = proto.volume_unit(flow_unit_str)
        self.lbl_mon_flow.setText(f"Flow Rate\n{cur_flow:.4f} {flow_unit_str}")
        self.lbl_mon_vol.setText(f"Cum. Volume\n{cum_vol:.4f} {vol_unit_str}")
        self.lbl_mon_calctime.setText(self._run_time_text(cum_vol, cur_flow, flow_unit_str))

        if self.dispense.state != dispense.IDLE:
            self.lbl_mon_batch.setText(f"Batch\n{self.dispense.progress()}")
        else:
            self.lbl_mon_batch.setText(f"Batch\n{batch_current}")

        est_rpm = proto.estimate_rpm(cur_flow, flow_unit_str, max_flow, self.hardware_max_rpm)
        self.lbl_mon_rpm.setText(f"RPM (est.)\n{est_rpm:.1f}")

    def _run_time_text(self, cum_vol, cur_flow, unit):
        """'Run Time' tile: how long the current run has gone (or the last one went), and how
        long is left of the current Time/Volume dispense when that's known."""
        if self.run_log_active:
            text = "Run Time\n" + dispense.format_seconds(time.time() - self._run_start_time)
        else:
            text = "Last Run\n" + dispense.format_seconds(self._last_run_seconds)
        per = proto.unit_seconds(unit)
        with self.ctrl_lock:
            left = self.dispense.remaining(time.monotonic(), cum_vol, cur_flow / per if per else None)
        if left is not None:
            text += f" ({dispense.format_seconds(left)} left)"
        return text


def relaunch_command():
    """(program, arguments) that start this app again, from source or as a built app."""
    if getattr(sys, "frozen", False):
        return sys.executable, sys.argv[1:]
    return sys.executable, [os.path.abspath(__file__), *sys.argv[1:]]


def _detach_from_terminal():
    """macOS/Linux launchers start the app in the background and close their Terminal window;
    leaving the Terminal's session means closing that window can't take the app with it."""
    if os.environ.pop("REGLO_DETACH", "") and hasattr(os, "setsid"):
        try:
            os.setsid()
        except OSError:
            pass  # already a session leader


def main():
    _detach_from_terminal()
    os.makedirs(LOG_DIR, exist_ok=True)
    crash_log.setup("masterflex_pump", os.path.join(DATA_DIR, "logs"), __version__)  # errors -> logs/
    quiet_chatty_loggers()  # pycomm3's per-message INFO lines would push real errors out of the log
    os.chdir(DATA_DIR)  # relative paths (e.g. in file dialogs) start in the data folder
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    # Only one copy at a time: two copies would both send commands to the same pump.
    guard = single_instance.acquire(APP_NAME)
    if guard is None:  # already running; that copy was asked to come to the front
        return 0
    app.setStyleSheet(qdarktheme.load_stylesheet("dark"))
    app.setWindowIcon(QIcon(os.path.join(ASSETS, "pump.png")))
    window = MasterflexPumpGUI()
    guard.set_window(window)
    window.layout_file = WINDOW_STATE_FILE
    if window.restore_layout():
        window.show()
    else:
        window.showMaximized()  # first start on this computer
    if window.check_updates_on_start():
        QTimer.singleShot(1500, window.start_update_check)
    QTimer.singleShot(2500, window.ensure_desktop_icon)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
