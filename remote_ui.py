"""The window side of remote access (remote_api.py has the network side, with no Qt).

On the pump's computer:
- ``RemoteHost`` starts and stops the server as Settings > Remote says, answers ``/state`` with a
  snapshot of what the window shows (``snapshot``), and does ``/command`` actions (``execute``) on
  the window's own thread, through the same methods its buttons call. Every remote action is
  written in that computer's event log with the other computer's name.
- ``RemoteSettingsBox`` is the Settings > Remote tab: who may watch or control, Pair a computer,
  the paired computers.

On the other computer:
- ``RemoteWindow`` connects to the pump's computer, shows its pump, its column run and its log,
  and sends commands after asking "Are you sure?" for anything that changes what the pump does.
"""

import collections
import html
import os
import platform
import threading
import time

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QDoubleValidator
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import protocol as proto
import remote_api
import scheduler_tab

LOG_KEPT = 500  # event-log lines the pump's computer keeps for other computers
LOG_SHOWN = 500
STATE_TIMEOUT_S = 5.0
COMMAND_TIMEOUT_S = 20.0  # Apply stops and restarts the pump, which takes a moment
POLL_MS = 1000
RETRY_LISTEN_MS = 30000  # try again this often while Tailscale isn't up
STALE_S = 5.0  # the other computer's screen is called out of date after this long
ACCESS_LABELS = {
    "off": "Off",
    "watch": "Other computers can watch",
    "control": "Other computers can watch and control",
}
COMMANDS = {
    "pump.start": "Start the pump",
    "pump.stop": "Stop the pump",
    "pump.flow": "Set the flow rate",
    "pump.direction": "Set the direction",
    "run.start_swap": "Start the swap",
    "run.done": "Swap done",
    "run.cancel_swap": "Cancel the swap",
    "run.hold": "Pause the pump",
    "run.end_hold": "End the pause",
    "run.resume_pump": "Resume the pump",
    "run.save_bottles": "Save the bottle masses",
    "run.skip_bottles": "Skip the bottle masses",
    "alarm.silence": "Silence the alarm",
}
MAX_MASS_G = 100000.0
ALARM_STYLE = (
    "QLabel { background-color: #dc3545; color: white; font-weight: bold; border-radius: 4px; "
    "padding: 6px 10px; }"
)
BAR_STYLE = "QFrame#remoteBar { background-color: #5a3a10; border: 2px solid #e67e22; border-radius: 6px; }"
BAR_DUE_STYLE = (
    "QFrame#remoteBar { background-color: #7a1f1f; border: 2px solid #ff6b6b; border-radius: 6px; }"
)


class CommandError(Exception):
    """A remote command that can't be done, with the reason in plain words."""


# --- the pump's computer -------------------------------------------------------------------------


def _shown(widget):
    return widget is not None and not widget.isHidden()


def _table_rows(table):
    rows = []
    for r in range(table.rowCount()):
        cells = []
        for c in range(table.columnCount()):
            item = table.item(r, c)
            cells.append(item.text() if item else "")
        rows.append(cells)
    return rows


def _headers(table):
    return [
        table.horizontalHeaderItem(c).text() if table.horizontalHeaderItem(c) else ""
        for c in range(table.columnCount())
    ]


def snapshot(gui, log_lines, version=""):
    """What the pump's computer shows, as plain data (built on the window's thread)."""
    pump = {
        "connected": bool(gui.connected),
        "link_ok": bool(gui.link_ok),
        "status": gui.status_label.text(),
        "running_text": gui.running_indicator.text(),
        "running": bool(gui.pump_running),
        "mode": gui.remote_indicator.text(),
        "remote": gui.remote_indicator.text() == "Remote Mode",
        "health": gui.lbl_mon_status.text(),
        "tube": gui.tube_indicator.text(),
        "tiles": [
            label.text()
            for label in (
                gui.lbl_mon_flow,
                gui.lbl_mon_vol,
                gui.lbl_mon_calctime,
                gui.lbl_mon_rpm,
                gui.lbl_mon_batch,
            )
        ],
        "alarm": gui.alarm_banner.text() if _shown(gui.alarm_banner) else "",
        "flow_box": gui.flow_entry.text(),
        "unit": gui.unit_menu.currentText(),
        "ccw": gui.dir_ccw_radio.isChecked(),
        "limits": gui.flow_limits_label.text().replace("\n", " "),
        "busy": gui.busy_reason(),
        "program": gui.mode_group.checkedId(),
    }
    return {
        "app": "masterflex_pump",
        "version": version,
        "computer": remote_api.clean_name(platform.node()),
        "time": time.time(),
        "pump": pump,
        "run": _run_snapshot(gui.scheduler),
        "log": log_lines,
    }


def _run_snapshot(sched):
    if not sched.isVisible():  # the Run page is kept up to date only while it's on screen
        sched.refresh(light=True)
    run = sched.run
    bar = sched.bar
    bar_data = None
    if _shown(bar):
        bottles = []
        if _shown(bar.bottles) and bar._bottle_columns:
            bottles = [[cid, label] for cid, label in bar._bottle_columns]
        bar_data = {
            "html": bar.label.text(),
            "due": sched._bar_state == "due",
            "state": sched._bar_state or "",
            "start": _shown(bar.start_btn),
            "done": _shown(bar.done_btn),
            "done_text": bar.done_btn.text(),
            "cancel": _shown(bar.cancel_btn),
            "who": _shown(bar.who),
            "bottles": bottles,
        }
    return {
        "name": run.name,
        "status": run.status,
        "active": sched.active(),
        "status_html": sched.status_label.text(),
        "next_html": sched.next_label.text(),
        "bar": bar_data,
        "swap": bool(run.swap),
        "hold": bool(run.hold),
        "headers": _headers(sched.now_table),
        "rows": _table_rows(sched.now_table),
        "events": [sched.events_list.item(i).text() for i in range(min(sched.events_list.count(), 60))],
        "alarm": sched.alarm_text,
        "silenced": bool(sched.alarm_text) and sched.alarm_text == sched._alarm_silenced,
        "can": {
            "swap_now": sched.swap_now_btn.isEnabled() and _shown(sched.swap_now_btn),
            "hold": sched.hold_btn.isEnabled(),
            "resume": _shown(sched.resume_btn),
            "silence": _shown(sched.silence_btn),
        },
        "who_items": sched._who_items(),
        "who_last": sched._config().get("column_run_last_who", ""),
        "hold_reasons": list(scheduler_tab.HOLD_REASONS),
    }


def _number(args, key, low=None, high=None):
    try:
        value = float(args.get(key))
    except (TypeError, ValueError):
        raise CommandError(f"{key}: not a number.") from None
    if value != value or value in (float("inf"), float("-inf")):
        raise CommandError(f"{key}: not a number.")
    if (low is not None and value < low) or (high is not None and value > high):
        raise CommandError(f"{key}: {value:g} is out of range.")
    return value


def _who(args):
    who = str(args.get("who") or "").strip()
    return remote_api.clean_name(who) if who else ""


def _do(gui, sched, command, args):
    """Do one command with the window's own methods. Returns True if it did what was asked."""
    run = sched.run
    if command.startswith("pump.") and not gui.connected:
        raise CommandError("The pump's computer isn't connected to the pump.")
    if command == "pump.start":
        gui.cmd_start()
        return proto.get_bit(gui.output_data, proto.RUN)
    if command == "pump.stop":
        gui.cmd_stop()
        return not proto.get_bit(gui.output_data, proto.RUN)
    if command == "pump.flow":
        flow = _number(args, "flow", 0.0, 1e6)
        if flow <= 0:
            raise CommandError("The flow rate must be above 0.")
        gui.flow_entry.setText(f"{flow:g}")
        return gui.cmd_apply_params() is not None
    if command == "pump.direction":
        ccw = bool(args.get("ccw"))
        if ccw == gui.dir_ccw_radio.isChecked():
            return True
        busy = gui.busy_reason()
        if busy:
            raise CommandError(f"Direction not changed: {busy} Stop it first.")
        (gui.dir_ccw_radio if ccw else gui.dir_cw_radio).setChecked(True)  # runs cmd_update_direction
        return gui.dir_ccw_radio.isChecked() == ccw
    if (
        command.startswith("run.")
        and not sched.active()
        and command not in ("run.save_bottles", "run.skip_bottles")
    ):
        raise CommandError("No column run is going on the pump's computer.")
    if command == "run.start_swap":
        if run.swap or run.hold:
            raise CommandError("A swap or a pause is already going.")
        sched.start_swap(_who(args))
        return bool(run.swap)
    if command == "run.done":
        if not run.swap:
            raise CommandError("No swap is going.")
        sched.done_swap()
        return not run.swap
    if command == "run.cancel_swap":
        if not run.swap:
            raise CommandError("No swap is going.")
        sched.cancel_swap()
        return not run.swap
    if command == "run.hold":
        reason = " ".join(str(args.get("reason") or "").split())[:80]
        if not reason:
            raise CommandError("Say what the pause is for.")
        sched.start_hold(reason, _who(args))
        return bool(run.hold)
    if command == "run.end_hold":
        if not run.hold:
            raise CommandError("The pump isn't paused.")
        sched.end_hold()
        return not run.hold
    if command == "run.resume_pump":
        sched.cmd_resume_pump()
        return proto.get_bit(gui.output_data, proto.RUN)
    if command == "run.save_bottles":
        if not run.weigh:
            raise CommandError("No bottle masses are waiting.")
        values, raw = {}, args.get("values")
        if not isinstance(raw, dict):
            raise CommandError("No masses sent.")
        for cid in run.weigh["columns"]:
            pair = raw.get(cid)
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise CommandError(f"Column {cid}: no mass sent.")
            mass = _number({"mass": pair[0]}, "mass", 0.0, MAX_MASS_G)
            emptied = (
                None if pair[1] in (None, "") else _number({"emptied": pair[1]}, "emptied", 0.0, MAX_MASS_G)
            )
            values[cid] = (mass, emptied)
        return bool(sched.save_bottles(values))
    if command == "run.skip_bottles":
        if not run.weigh:
            raise CommandError("No bottle masses are waiting.")
        sched.skip_bottles()
        return not run.weigh
    if command == "alarm.silence":
        sched.silence()
        return True
    raise CommandError(f"Unknown command: {command}.")


def execute(gui, sched, who, command, args, sink):
    """Do ``command`` for paired computer ``who``; ``sink`` collects what the window says meanwhile."""
    label = COMMANDS.get(command, command)
    gui.log_msg(f"Remote ({who}): {label}.")
    del sink[:]  # only what the command itself says
    try:
        ok = bool(_do(gui, sched, command, args))
    except CommandError as e:
        sink.append(str(e))
        gui.log_error(f"Remote ({who}): {e}")
        ok = False
    return {"ok": ok, "messages": list(sink)}


class _Bridge(QObject):
    job = pyqtSignal(object)


class RemoteHost(QObject):
    """The pump's computer's side. ``gui`` is the main window (it calls ``note_log``)."""

    status_changed = pyqtSignal(str)
    watchers_changed = pyqtSignal(str)

    def __init__(self, gui, app_dir, version=""):
        super().__init__(gui)
        self.gui = gui
        self.version = version
        self._watchers_text = ""
        self.paired = remote_api.PairedComputers(os.path.join(app_dir, remote_api.PAIRED_FILE))
        self.pairing = remote_api.Pairing()
        self.server = None
        self.status = "Off."
        self._log = collections.deque(maxlen=LOG_KEPT)
        self._seq = 0
        self._sink = None
        self._bridge = _Bridge()
        self._bridge.job.connect(self._run_job, Qt.ConnectionType.QueuedConnection)
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self.apply_settings)
        self.bind_host = None  # tests listen on 127.0.0.1 instead of the Tailscale address
        self._watch_timer = QTimer(self)
        self._watch_timer.timeout.connect(self._check_watchers)
        self._watch_timer.start(2000)

    # settings
    def access(self):
        mode = self.gui.config_data.get("remote_access", "off")
        return mode if mode in remote_api.ACCESS_MODES else "off"

    def port(self):
        try:
            port = int(self.gui.config_data.get("remote_port", remote_api.DEFAULT_PORT))
        except (TypeError, ValueError):
            return remote_api.DEFAULT_PORT
        return port if 1024 <= port <= 65535 else remote_api.DEFAULT_PORT

    def set_access(self, mode):
        self.gui.config_data["remote_access"] = mode if mode in remote_api.ACCESS_MODES else "off"
        self.gui.save_all_settings()
        self.apply_settings()

    def apply_settings(self):
        """Listen (or stop) as the settings say."""
        self._retry.stop()
        mode = self.access()
        if mode == "off":
            self.stop()
            self._set_status("Off: no other computer can connect.")
            return
        host = self.bind_host or remote_api.tailscale_address()
        if not host:
            self.stop()
            self._set_status(
                "Waiting for Tailscale: it isn't running on this computer. Trying again shortly."
            )
            self._retry.start(RETRY_LISTEN_MS)
            return
        if self.server and self.server.address and self.server.address[0] == host:
            self._set_status(self._listening_text(mode))
            return
        self.stop()
        server = remote_api.Server(
            self.paired,
            self.pairing,
            self.get_state,
            self.run_command,
            self.access,
            platform.node(),
            event=lambda text: self.gui.log_msg(text),
        )
        try:
            server.start(host, self.port())
        except OSError as e:
            self._set_status(
                f"Couldn't listen on {host}:{self.port()} ({e.strerror or e}). Trying again shortly."
            )
            self._retry.start(RETRY_LISTEN_MS)
            return
        self.server = server
        self._set_status(self._listening_text(mode))

    def _listening_text(self, mode):
        host, port = self.server.address
        what = "watch and control" if mode == "control" else "watch"
        return f"On: paired computers can {what} this pump at {host}:{port} (Tailscale)."

    def stop(self):
        server, self.server = self.server, None
        if server:
            server.stop()

    def close(self):
        self._retry.stop()
        self._watch_timer.stop()
        self.stop()

    def _set_status(self, text):
        self.status = text
        self.status_changed.emit(text)

    def watchers(self):
        return self.server.watchers() if self.server else []

    def _check_watchers(self):
        # Every 30 s: if Tailscale came back with another address, listen on the new one.
        self._ticks = getattr(self, "_ticks", 0) + 1
        if self._ticks % 15 == 0 and self.access() != "off" and self.bind_host is None:
            if not self.server or self.server.address[0] != remote_api.tailscale_address():
                self.apply_settings()
        names = self.watchers()
        text = f"Remote: {', '.join(names)}" if names else ""
        if text != self._watchers_text:
            self._watchers_text = text
            self.watchers_changed.emit(text)

    # the event log, for other computers
    def note_log(self, text, error=False):
        self._seq += 1
        line = f"{time.strftime('%H:%M:%S')}  {'Error: ' if error else ''}{text}"
        self._log.append((self._seq, line, bool(error)))
        if self._sink is not None:
            self._sink.append(("Error: " if error else "") + str(text))

    def log_since(self, since):
        if since > self._seq:  # the app restarted: send it all again
            since = 0
        return [[seq, line, err] for seq, line, err in self._log if seq > since]

    # called from the server's threads
    def _call(self, fn, timeout):
        job = {"fn": fn, "done": threading.Event(), "result": None, "error": None}
        self._bridge.job.emit(job)
        if not job["done"].wait(timeout):
            raise TimeoutError("timed out")
        if job["error"] is not None:
            raise job["error"]
        return job["result"]

    def _run_job(self, job):
        try:
            job["result"] = job["fn"]()
        except Exception as e:  # handed back to the server thread, which answers 503
            job["error"] = e
        finally:
            job["done"].set()

    def get_state(self, since):
        return self._call(lambda: snapshot(self.gui, self.log_since(since), self.version), STATE_TIMEOUT_S)

    def run_command(self, who, command, args):
        def work():
            sink = []
            self._sink = sink
            self.gui.scheduler.remote_sink = sink
            try:
                return execute(self.gui, self.gui.scheduler, who, command, args, sink)
            finally:
                self._sink = None
                self.gui.scheduler.remote_sink = None

        return self._call(work, COMMAND_TIMEOUT_S)


class PairCodeDialog(QDialog):
    """Shows the pairing code until it's used or runs out."""

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.setWindowTitle("Pair a computer")
        layout = QVBoxLayout(self)
        code = host.pairing.open()
        self.code_label = QLabel(
            f"<span style='font-size:28px; font-weight:bold;'>{code[:3]} {code[3:]}</span>"
        )
        self.code_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(
            QLabel(
                "On the other computer, open the app, press <b>Remote…</b>, type this computer's Tailscale "
                "name and press <b>Pair…</b>, then type this code:"
            )
        )
        layout.addWidget(self.code_label)
        self.left = QLabel()
        layout.addWidget(self.left)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        layout.addWidget(close)
        self._names = {c["name"] for c in host.paired.list()}
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(500)
        self._tick()

    def _tick(self):
        names = {c["name"] for c in self.host.paired.list()}
        new = names - self._names
        if new:
            self.timer.stop()
            self.left.setText(f"Paired: {', '.join(sorted(new))}.")
            self.code_label.setText("✓")
            QTimer.singleShot(1500, self.accept)
            return
        left = self.host.pairing.seconds_left()
        if left <= 0:
            self.timer.stop()
            self.code_label.setText("—")
            self.left.setText("The code ran out. Close this and press Pair a computer again.")
            return
        self.left.setText(f"Works for {left // 60}:{left % 60:02d} more, for one computer.")

    def done(self, result):
        self.timer.stop()
        self.host.pairing.close()
        super().done(result)


class RemoteSettingsBox(QWidget):
    """Settings > Remote."""

    def __init__(self, host, open_client=None, parent=None):
        super().__init__(parent)
        self.host = host
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Let your other computers watch this pump, and control it if you allow that, from their own "
            "copy of the app over Tailscale. This computer stays the one connected to the pump."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        row = QHBoxLayout()
        row.addWidget(QLabel("Access:"))
        self.mode = QComboBox()
        for mode in remote_api.ACCESS_MODES:
            self.mode.addItem(ACCESS_LABELS[mode], mode)
        self.mode.setCurrentIndex(max(0, self.mode.findData(host.access())))
        self.mode.currentIndexChanged.connect(lambda *_: host.set_access(self.mode.currentData()))
        row.addWidget(self.mode, 1)
        layout.addLayout(row)
        self.status = QLabel(host.status)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: grey;")
        host.status_changed.connect(self.status.setText)
        layout.addWidget(self.status)
        pair_row = QHBoxLayout()
        self.pair_btn = QPushButton("Pair a computer…")
        self.pair_btn.clicked.connect(self.cmd_pair)
        pair_row.addWidget(self.pair_btn)
        self.unpair_btn = QPushButton("Unpair")
        self.unpair_btn.clicked.connect(self.cmd_unpair)
        pair_row.addWidget(self.unpair_btn)
        pair_row.addStretch()
        layout.addLayout(pair_row)
        layout.addWidget(QLabel("Paired computers:"))
        self.paired = QListWidget()
        self.paired.setMaximumHeight(110)
        layout.addWidget(self.paired)
        if open_client is not None:
            other = QPushButton("Watch another computer's pump…")
            other.setToolTip("Connect this app to the app on the computer that's cabled to the pump")
            other.clicked.connect(open_client)
            layout.addWidget(other)
        note = QLabel(
            "Only computers on your tailnet can connect, and only after pairing with a code shown here. "
            "Every remote action is written in this computer's event log."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: grey;")
        layout.addWidget(note)
        layout.addStretch()
        self.fill()

    def fill(self):
        self.paired.clear()
        for c in self.host.paired.list():
            self.paired.addItem(f"{c['name']}  (paired {c['added']})")
            self.paired.item(self.paired.count() - 1).setData(Qt.ItemDataRole.UserRole, c["name"])
        self.pair_btn.setEnabled(self.host.access() != "off")
        self.unpair_btn.setEnabled(self.paired.count() > 0)

    def cmd_pair(self):
        if self.host.access() == "off":
            return
        PairCodeDialog(self.host, self).exec()
        self.fill()

    def cmd_unpair(self):
        item = self.paired.currentItem()
        if item is None:
            return
        self.host.paired.remove(item.data(Qt.ItemDataRole.UserRole))
        self.fill()


# --- the other computer ------------------------------------------------------------------------


class _ClientSignals(QObject):
    state = pyqtSignal(object, int)
    failed = pyqtSignal(str, object, int)
    command_done = pyqtSignal(str, object, str)


def _rich(label):
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setWordWrap(True)
    return label


class RemoteWindow(QWidget):
    """Watch (and control) the pump of another computer's app."""

    def __init__(self, config, credentials, save_config=None, parent=None, make_client=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Masterflex Pump: Remote")
        self.resize(980, 760)
        self.config = config
        self.credentials = credentials
        self.save_config = save_config or (lambda: None)
        self.make_client = make_client or remote_api.Client
        self.client = None
        self.state = None
        self._since = 0
        self._generation = 0
        self._busy = False
        self._last_ok = 0.0
        self._bottle_edits = {}
        self._bottle_key = None
        self.signals = _ClientSignals()
        self.signals.state.connect(self._on_state)
        self.signals.failed.connect(self._on_failed)
        self.signals.command_done.connect(self._on_command_done)
        self._build()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self._show_state(None)

    # layout
    def _build(self):
        outer = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Pump's computer:"))
        self.address = QLineEdit(self.config.get("remote_address", ""))
        self.address.setPlaceholderText("Tailscale name, e.g. lab-pc")
        self.address.returnPressed.connect(self.cmd_connect)
        top.addWidget(self.address, 1)
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self.cmd_toggle)
        top.addWidget(self.connect_btn)
        self.pair_btn = QPushButton("Pair…")
        self.pair_btn.setToolTip(
            "Type the code shown on the pump's computer (Settings > Remote > Pair a computer)"
        )
        self.pair_btn.clicked.connect(self.cmd_pair)
        top.addWidget(self.pair_btn)
        outer.addLayout(top)
        self.conn_label = QLabel()
        self.conn_label.setWordWrap(True)
        outer.addWidget(self.conn_label)
        self.alarm = QLabel()
        self.alarm.setStyleSheet(ALARM_STYLE)
        self.alarm.setWordWrap(True)
        self.alarm.hide()
        outer.addWidget(self.alarm)

        # the swap bar
        self.bar = QFrame()
        self.bar.setObjectName("remoteBar")
        self.bar.setStyleSheet(BAR_STYLE)
        bar_layout = QVBoxLayout(self.bar)
        bar_row = QHBoxLayout()
        self.bar_label = _rich(QLabel())
        bar_row.addWidget(self.bar_label, 1)
        self.who = QComboBox()
        self.who.setEditable(True)
        self.who.setMinimumWidth(110)
        self.who.lineEdit().setPlaceholderText("Your name")
        bar_row.addWidget(self.who)
        self.start_swap_btn = QPushButton("Start swap")
        self.start_swap_btn.clicked.connect(self.cmd_start_swap)
        bar_row.addWidget(self.start_swap_btn)
        self.done_btn = QPushButton("Done")
        self.done_btn.clicked.connect(self.cmd_done)
        bar_row.addWidget(self.done_btn)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.cmd_cancel_swap)
        bar_row.addWidget(self.cancel_btn)
        bar_layout.addLayout(bar_row)
        self.bottles = QWidget()
        self.bottle_grid = QGridLayout(self.bottles)
        self.bottle_grid.setContentsMargins(0, 0, 0, 0)
        self.save_bottles_btn = QPushButton("Save masses")
        self.save_bottles_btn.clicked.connect(self.cmd_save_bottles)
        self.skip_bottles_btn = QPushButton("Skip")
        self.skip_bottles_btn.clicked.connect(self.cmd_skip_bottles)
        bar_layout.addWidget(self.bottles)
        outer.addWidget(self.bar)

        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        outer.addWidget(split, 1)

        upper = QWidget()
        upper_layout = QHBoxLayout(upper)
        upper_layout.setContentsMargins(0, 0, 0, 0)
        # the pump
        pump_box = QGroupBox("Pump")
        pump = QGridLayout(pump_box)
        self.pump_status = QLabel()
        self.pump_status.setWordWrap(True)
        pump.addWidget(self.pump_status, 0, 0, 1, 5)
        self.tiles = []
        for i in range(5):
            tile = QLabel("—")
            tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tile.setFrameShape(QFrame.Shape.StyledPanel)
            tile.setMinimumHeight(48)
            pump.addWidget(tile, 1, i)
            self.tiles.append(tile)
        self.start_btn = QPushButton("Start")
        self.start_btn.setStyleSheet(
            "QPushButton { background-color: #28a745; color: white; font-weight: bold; }"
        )
        self.start_btn.clicked.connect(lambda: self.cmd_pump("pump.start", "Start the pump"))
        pump.addWidget(self.start_btn, 2, 0)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setStyleSheet(
            "QPushButton { background-color: #dc3545; color: white; font-weight: bold; }"
        )
        self.stop_btn.clicked.connect(lambda: self.cmd_pump("pump.stop", "Stop the pump"))
        pump.addWidget(self.stop_btn, 2, 1)
        self.flow = QLineEdit()
        validator = QDoubleValidator(0.0, 1e6, 4, self.flow)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.flow.setValidator(validator)
        self.flow.setPlaceholderText("flow")
        pump.addWidget(self.flow, 2, 2)
        self.flow_btn = QPushButton("Set flow")
        self.flow_btn.clicked.connect(self.cmd_flow)
        pump.addWidget(self.flow_btn, 2, 3)
        self.flow_unit = QLabel()
        pump.addWidget(self.flow_unit, 2, 4)
        self.dir_group = QButtonGroup(self)
        self.cw = QRadioButton("Clockwise")
        self.ccw = QRadioButton("Counter-clockwise")
        self.dir_group.addButton(self.cw)
        self.dir_group.addButton(self.ccw)
        pump.addWidget(self.cw, 3, 0)
        pump.addWidget(self.ccw, 3, 1)
        self.dir_btn = QPushButton("Set direction")
        self.dir_btn.clicked.connect(self.cmd_direction)
        pump.addWidget(self.dir_btn, 3, 2)
        self.limits = QLabel()
        self.limits.setStyleSheet("color: grey;")
        pump.addWidget(self.limits, 3, 3, 1, 2)
        upper_layout.addWidget(pump_box, 3)
        # the run
        run_box = QGroupBox("Column run")
        run = QVBoxLayout(run_box)
        self.run_status = _rich(QLabel())
        run.addWidget(self.run_status)
        self.next_label = _rich(QLabel())
        run.addWidget(self.next_label)
        buttons = QHBoxLayout()
        self.swap_now_btn = QPushButton("Swap now…")
        self.swap_now_btn.clicked.connect(self.cmd_swap_now)
        buttons.addWidget(self.swap_now_btn)
        self.hold_reason = QComboBox()
        self.hold_reason.setEditable(True)
        self.hold_reason.setMinimumWidth(150)
        buttons.addWidget(self.hold_reason)
        self.hold_btn = QPushButton("Pause for…")
        self.hold_btn.clicked.connect(self.cmd_hold)
        buttons.addWidget(self.hold_btn)
        self.resume_btn = QPushButton("Resume pump")
        self.resume_btn.clicked.connect(self.cmd_resume)
        buttons.addWidget(self.resume_btn)
        self.silence_btn = QPushButton("Silence alarm")
        self.silence_btn.clicked.connect(lambda: self.send("alarm.silence"))
        buttons.addWidget(self.silence_btn)
        buttons.addStretch()
        run.addLayout(buttons)
        upper_layout.addWidget(run_box, 4)
        split.addWidget(upper)

        self.now_table = QTableWidget(0, 0)
        self.now_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.now_table.verticalHeader().setVisible(False)
        self.now_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.now_table.horizontalHeader().setStretchLastSection(True)
        split.addWidget(self.now_table)
        lower = QSplitter(Qt.Orientation.Horizontal)
        events_box = QWidget()
        events_layout = QVBoxLayout(events_box)
        events_layout.setContentsMargins(0, 0, 0, 0)
        events_layout.addWidget(QLabel("<b>Run events</b> (newest first)"))
        self.events = QListWidget()
        events_layout.addWidget(self.events, 1)
        lower.addWidget(events_box)
        log_box = QWidget()
        log_layout = QVBoxLayout(log_box)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.addWidget(QLabel("<b>Its event log</b> (newest last)"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(LOG_SHOWN)
        log_layout.addWidget(self.log, 1)
        lower.addWidget(log_box)
        split.addWidget(lower)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 2)
        self.result_label = QLabel()
        self.result_label.setWordWrap(True)
        outer.addWidget(self.result_label)

    # connecting
    def _target(self):
        host, port = remote_api.split_address(self.address.text())
        return host, port

    def cmd_toggle(self):
        if self.client:
            self.disconnect()
        else:
            self.cmd_connect()

    def cmd_connect(self):
        try:
            host, port = self._target()
        except remote_api.RemoteError as e:
            self.conn_label.setText(f"<span style='color:#ff6b6b;'>{html.escape(str(e))}</span>")
            return
        self.config["remote_address"] = self.address.text().strip()
        self.save_config()
        token = self.credentials.get(host, port)
        if not token:
            self.conn_label.setText(
                f"This computer isn't paired with {html.escape(host)} yet: press <b>Pair…</b> and type "
                "the code shown on it (Settings > Remote > Pair a computer)."
            )
            return
        self._generation += 1
        self.client = self.make_client(host, port, token)
        self._since = 0
        self.log.clear()
        self.connect_btn.setText("Disconnect")
        self.address.setEnabled(False)
        self.conn_label.setText(f"Connecting to {html.escape(host)}…")
        self.timer.start(POLL_MS)
        self.poll()

    def disconnect(self):
        self.timer.stop()
        self._generation += 1
        self.client = None
        self._busy = False
        self.connect_btn.setText("Connect")
        self.address.setEnabled(True)
        self.conn_label.setText("Not connected.")
        self._show_state(None)

    def cmd_pair(self):
        try:
            host, port = self._target()
        except remote_api.RemoteError as e:
            self.conn_label.setText(f"<span style='color:#ff6b6b;'>{html.escape(str(e))}</span>")
            return
        code, ok = QInputDialog.getText(
            self,
            "Pair with the pump's computer",
            f"The 6-digit code shown on {host} (Settings > Remote > Pair a computer):",
        )
        if not ok or not code.strip():
            return
        name = self.config.get("remote_name") or platform.node()
        try:
            token, computer = self.make_client(host, port).pair(code.replace(" ", ""), name)
        except remote_api.RemoteError as e:
            self.conn_label.setText(f"<span style='color:#ff6b6b;'>Not paired: {html.escape(str(e))}</span>")
            return
        self.credentials.set(host, port, token, computer)
        self.conn_label.setText(f"Paired with {html.escape(computer or host)}.")
        if self.client:
            self.disconnect()
        self.cmd_connect()

    # polling (a thread per request, so a slow network never freezes this window)
    def poll(self):
        if not self.client or self._busy:
            return
        self._busy = True
        client, since, gen = self.client, self._since, self._generation

        def work():
            try:
                state = client.state(since)
            except remote_api.RemoteError as e:
                self.signals.failed.emit(str(e), e.status, gen)
                return
            self.signals.state.emit(state, gen)

        threading.Thread(target=work, daemon=True).start()

    def _on_state(self, state, gen):
        if gen != self._generation:
            return
        self._busy = False
        self._last_ok = time.time()
        lines = state.get("log") or []
        if lines and int(lines[0][0]) <= self._since:  # the app there restarted: its log starts again
            self.log.clear()
            self._since = 0
        for seq, line, error in lines:
            self.log.appendHtml(
                f"<span style='color:#ff6b6b;'>{html.escape(line)}</span>" if error else html.escape(line)
            )
            self._since = max(self._since, int(seq))
        self.state = state
        self._show_state(state)

    def _on_failed(self, message, status, gen):
        if gen != self._generation:
            return
        self._busy = False
        stale = time.time() - self._last_ok if self._last_ok else None
        text = html.escape(message)
        if status == 401:
            text += " Press <b>Pair…</b> to pair again."
            self.timer.stop()
        if stale is not None and stale > STALE_S:
            text += f" Last update {int(stale)} s ago: what's below may be out of date."
        self.conn_label.setText(f"<span style='color:#ff6b6b;'>{text}</span>")
        if status == 401:
            self._show_state(None)

    # showing
    def _show_state(self, state):
        control = bool(state) and state.get("access") == "control"
        pump = (state or {}).get("pump") or {}
        run = (state or {}).get("run") or {}
        if state:
            access = "watch and control" if control else "watch only"
            computer, version = html.escape(state.get("computer", "")), html.escape(state.get("version", ""))
            when = time.strftime("%H:%M:%S", time.localtime(state.get("time", time.time())))
            self.conn_label.setText(
                f"Connected to <b>{computer}</b> (app {version}, {access}). Updated {when}."
            )
        # pump
        if pump:
            bits = [
                pump.get("status", ""),
                pump.get("running_text", ""),
                pump.get("mode", ""),
                pump.get("health", ""),
            ]
            self.pump_status.setText("  ·  ".join(b for b in bits if b))
        else:
            self.pump_status.setText("")
        for tile, text in zip(self.tiles, pump.get("tiles") or ["—"] * 5, strict=False):
            tile.setText(text)
        alarm = pump.get("alarm") or ""
        self.alarm.setText(alarm)
        self.alarm.setVisible(bool(alarm))
        if pump and not self.flow.hasFocus() and not self.flow.text():
            self.flow.setText(pump.get("flow_box", ""))
        self.flow_unit.setText(pump.get("unit", ""))
        self.limits.setText(pump.get("limits", ""))
        if pump and not self.dir_btn.hasFocus():
            if self._dir_shown != pump.get("ccw"):
                self._dir_shown = pump.get("ccw")
                (self.ccw if pump.get("ccw") else self.cw).setChecked(True)
        pump_ok = control and bool(pump.get("connected"))
        for w in (self.start_btn, self.stop_btn, self.flow_btn, self.dir_btn):
            w.setEnabled(pump_ok)
        self.dir_btn.setEnabled(pump_ok and not pump.get("busy"))
        # run
        self.run_status.setText(run.get("status_html", ""))
        self.next_label.setText(run.get("next_html", ""))
        can = run.get("can") or {}
        self.swap_now_btn.setEnabled(control and bool(can.get("swap_now")))
        self.hold_btn.setEnabled(control and bool(can.get("hold")))
        self.hold_reason.setEnabled(control and bool(can.get("hold")))
        self.resume_btn.setVisible(bool(can.get("resume")))
        self.resume_btn.setEnabled(control)
        self.silence_btn.setVisible(bool(can.get("silence")))
        self.silence_btn.setEnabled(control)
        reasons = run.get("hold_reasons") or []
        if reasons and self.hold_reason.count() == 0:
            self.hold_reason.addItems(reasons)
        self._fill_who(run)
        self._show_bar(run.get("bar"), control)
        self._fill_table(run.get("headers") or [], run.get("rows") or [])
        events = run.get("events") or []
        if [self.events.item(i).text() for i in range(self.events.count())] != events:
            self.events.clear()
            self.events.addItems(events)

    _dir_shown = None

    def _fill_who(self, run):
        items = run.get("who_items") or []
        if self.who.property("items") != items:
            current = self.who.currentText() or run.get("who_last", "")
            self.who.clear()
            self.who.addItems(items)
            self.who.setProperty("items", items)
            self.who.setCurrentText(current)

    def _show_bar(self, bar, control):
        if not bar:
            self.bar.hide()
            return
        self.bar.show()
        self.bar.setStyleSheet(BAR_DUE_STYLE if bar.get("due") else BAR_STYLE)
        self.bar_label.setText(bar.get("html", ""))
        self.who.setVisible(bool(bar.get("who")))
        self.start_swap_btn.setVisible(bool(bar.get("start")))
        self.done_btn.setVisible(bool(bar.get("done")))
        self.done_btn.setText(bar.get("done_text") or "Done")
        self.cancel_btn.setVisible(bool(bar.get("cancel")))
        for w in (
            self.start_swap_btn,
            self.done_btn,
            self.cancel_btn,
            self.save_bottles_btn,
            self.skip_bottles_btn,
        ):
            w.setEnabled(control)
        self._set_bottles(bar.get("bottles") or [])

    def _set_bottles(self, columns):
        key = tuple(tuple(c) for c in columns)
        self.bottles.setVisible(bool(columns))
        if key == self._bottle_key:
            return
        self._bottle_key = key
        grid = self.bottle_grid
        while grid.count():
            item = grid.takeAt(0)
            w = item.widget()
            if w is not None and w not in (self.save_bottles_btn, self.skip_bottles_btn):
                w.deleteLater()
        self._bottle_edits = {}
        if not columns:
            return
        grid.addWidget(QLabel("Column"), 0, 0)
        grid.addWidget(QLabel("Bottle (g)"), 1, 0)
        grid.addWidget(QLabel("Emptied to (g)"), 2, 0)
        for n, (cid, label) in enumerate(columns, start=1):
            grid.addWidget(QLabel(f"<b>{html.escape(str(label))}</b>"), 0, n)
            mass, emptied = QLineEdit(), QLineEdit()
            for box in (mass, emptied):
                box.setValidator(QDoubleValidator(0.0, MAX_MASS_G, 3, box))
                box.setMaximumWidth(110)
            mass.setPlaceholderText("g")
            emptied.setPlaceholderText("if emptied")
            grid.addWidget(mass, 1, n)
            grid.addWidget(emptied, 2, n)
            self._bottle_edits[cid] = (mass, emptied)
        n = len(columns) + 1
        grid.addWidget(self.save_bottles_btn, 1, n)
        grid.addWidget(self.skip_bottles_btn, 2, n)
        grid.setColumnStretch(n + 1, 1)

    def _fill_table(self, headers, rows):
        table = self.now_table
        if table.columnCount() != len(headers):
            table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setRowCount(len(rows))
        for r, cells in enumerate(rows):
            for c, text in enumerate(cells[: len(headers)]):
                item = table.item(r, c)
                if item is None:
                    item = QTableWidgetItem()
                    table.setItem(r, c, item)
                if item.text() != text:
                    item.setText(text)
                if " of " in text and c == 5:
                    try:
                        used, limit = (float(x) for x in text.split(" of "))
                        item.setForeground(QColor("#ff6b6b") if used > limit else QColor())
                    except ValueError:
                        pass

    # commands
    def _sure(self, title, text):
        box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=self)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _where(self):
        return (self.state or {}).get("computer") or "the pump's computer"

    def send(self, command, **args):
        """Send ``command`` in the background; the answer shows under the window."""
        if not self.client:
            return
        client = self.client
        self.result_label.setText(f"Sending: {COMMANDS.get(command, command)}…")

        def work():
            try:
                reply = client.command(command, **args)
            except remote_api.RemoteError as e:
                self.signals.command_done.emit(command, None, str(e))
                return
            self.signals.command_done.emit(command, reply, "")

        threading.Thread(target=work, daemon=True).start()

    def _on_command_done(self, command, reply, error):
        label = COMMANDS.get(command, command)
        if error:
            self.result_label.setText(
                f"<span style='color:#ff6b6b;'>{html.escape(label)}: not done. {html.escape(error)}</span>"
            )
            return
        messages = " ".join(m for m in (reply.get("messages") or []) if m)
        if reply.get("ok"):
            self.result_label.setText(f"{html.escape(label)}: done. {html.escape(messages)}")
        else:
            self.result_label.setText(
                f"<span style='color:#ff6b6b;'>{html.escape(label)}: not done. {html.escape(messages)}</span>"
            )
        self.poll()

    def cmd_pump(self, command, label):
        if self._sure(label, f"{label} on {self._where()}?"):
            self.send(command)

    def cmd_flow(self):
        try:
            flow = float(self.flow.text())
        except ValueError:
            self.result_label.setText("Type a flow rate first.")
            return
        unit = ((self.state or {}).get("pump") or {}).get("unit", "")
        running = ((self.state or {}).get("pump") or {}).get("running")
        extra = " The pump stops for a moment while it changes." if running else ""
        if self._sure(
            "Set the flow rate", f"Set the flow rate on {self._where()} to {flow:g} {unit}?{extra}"
        ):
            self.send("pump.flow", flow=flow)

    def cmd_direction(self):
        ccw = self.ccw.isChecked()
        name = "counter-clockwise" if ccw else "clockwise"
        if self._sure("Set the direction", f"Turn the pump on {self._where()} {name}?"):
            self.send("pump.direction", ccw=ccw)

    def cmd_start_swap(self):
        self.send("run.start_swap", who=self.who.currentText())

    def cmd_swap_now(self):
        if self._sure("Swap now?", f"Start the next visit's swap on {self._where()} now, before it's due?"):
            self.send("run.start_swap", who=self.who.currentText())

    def cmd_done(self):
        run = (self.state or {}).get("run") or {}
        self.send("run.end_hold" if run.get("hold") else "run.done")

    def cmd_cancel_swap(self):
        if self._sure(
            "Cancel the swap?", "Nothing was changed: run the pump again with the same cartridges?"
        ):
            self.send("run.cancel_swap")

    def cmd_hold(self):
        reason = self.hold_reason.currentText().strip()
        if not reason:
            self.result_label.setText("Say what the pause is for.")
            return
        if self._sure("Pause the pump?", f"Pause the pump on {self._where()} for: {reason}?"):
            self.send("run.hold", reason=reason, who=self.who.currentText())

    def cmd_resume(self):
        if self._sure("Resume the pump?", f"Run the pump on {self._where()} again?"):
            self.send("run.resume_pump")

    def cmd_save_bottles(self):
        values, missing = {}, []
        for cid, (mass, emptied) in self._bottle_edits.items():
            m, e = mass.text().replace(",", ".").strip(), emptied.text().replace(",", ".").strip()
            if not m:
                missing.append(cid)
            values[cid] = [m, e or None]
        if missing:
            self.result_label.setText(
                "Type a mass for every bottle (or press Skip): " + ", ".join(missing) + "."
            )
            return
        self.send("run.save_bottles", values=values)
        for mass, emptied in self._bottle_edits.values():
            mass.clear()
            emptied.clear()

    def cmd_skip_bottles(self):
        self.send("run.skip_bottles")

    def closeEvent(self, event):
        self.disconnect()
        super().closeEvent(event)
