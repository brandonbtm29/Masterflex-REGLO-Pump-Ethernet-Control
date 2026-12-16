"""The window side of remote access (remote_api.py has the network side, with no Qt).

On the pump's computer:
- ``RemoteHost`` starts and stops the server as Settings > Sharing says, answers ``/state`` with a
  snapshot of what the window shows (``snapshot``), and does ``/command`` actions (``execute``) on
  the window's own thread, through the same methods its buttons call. Every remote action is
  written in that computer's event log with the other computer's name.
- ``RemoteSettingsBox`` is the Settings > Sharing tab: who may watch or control, Pair a computer,
  the paired computers.

On the other computer, the main window itself shows the pump's computer (remote_view.py): pick it
in the Pump box at the top.
"""

import collections
import hashlib
import json
import os
import platform
import threading
import time

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import protocol as proto
import remote_api
import remote_view
import scheduler_tab

LOG_KEPT = 500  # event-log lines the pump's computer keeps for other computers
HISTORY_SENT = 200  # run-history rows sent to another computer
STATE_TIMEOUT_S = 5.0
COMMAND_TIMEOUT_S = 20.0  # Apply stops and restarts the pump, which takes a moment
RETRY_LISTEN_MS = 30000  # try again this often while Tailscale isn't up
ACCESS_LABELS = {
    "off": "Off",
    "watch": "Other computers can watch",
    "control": "Other computers can watch and control",
}
COMMANDS = {
    "pump.start": "Start the pump",
    "pump.stop": "Stop the pump",
    "pump.flow": "Set the flow rate",
    "pump.params": "Apply the parameters",
    "pump.direction": "Set the direction",
    "pump.remote": "Switch the pump's mode",
    "pump.reset_volume": "Reset the volume",
    "pump.reset_batch": "Reset the batch",
    "run.start": "Start the column run",
    "run.end": "End the column run",
    "run.new_setup": "Set up a new column run",
    "run.move_swap": "Move a swap",
    "run.drop_swap": "Drop a swap",
    "run.add_swap": "Add a swap",
    "run.log_edit": "Edit the fraction log",
    "run.fix_swap_time": "Fix a swap's time",
    "run.swapped_earlier": "Record a swap done earlier",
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


class CommandError(Exception):
    """A remote command that can't be done, with the reason in plain words."""


# --- the pump's computer -------------------------------------------------------------------------


def _shown(widget):
    return not widget.isHidden()


def _key(data):
    """A short fingerprint of ``data``: the other computer sends it back, so unchanged parts
    aren't sent again."""
    body = json.dumps(data, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def snapshot(gui, log_lines, version="", known=None):
    """What the pump's computer shows, as plain data (built on the window's thread). ``known``:
    the run and history fingerprints the other computer already has."""
    known = known or {}
    st = gui.pump_status()
    flow_limits = getattr(gui, "_flow_limits", None)
    pump = {
        "connected": bool(gui.connected),
        "link_ok": bool(gui.link_ok),
        "status": gui.status_label.text(),
        "running_text": gui.running_indicator.text(),
        "running": bool(gui.pump_running),
        "moving": bool(st and st.moving),
        "remote": bool(st and st.remote) if st else gui.remote_indicator.text() == "Remote Mode",
        "mode": gui.remote_indicator.text(),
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
        "pump_alarm": gui._pump_alarm,
        "start_stop": gui.start_stop_btn.text(),
        "flow_text": f"{st.flow:.4f} {proto.FLOW_UNITS.get(st.unit_code, '')}".strip() if st else "",
        "limits_text": gui.flow_limits_label.text(),
        "flow_range": list(flow_limits) if flow_limits else None,
        "busy": gui.busy_reason(),
        "params": remote_view.params_now(gui),
        # 2.4 names, for a 2.4 copy that's still looking
        "flow_box": gui.flow_entry.text(),
        "unit": gui.unit_menu.currentText(),
        "ccw": gui.dir_ccw_radio.isChecked(),
        "limits": gui.flow_limits_label.text().replace("\n", " "),
        "program": gui.mode_group.checkedId(),
    }
    return {
        "app": "masterflex_pump",
        "version": version,
        "computer": remote_api.clean_name(platform.node()),
        "time": time.time(),
        "pump": pump,
        "run": _run_state(gui.scheduler, known.get("run", "")),
        "history": _history_state(gui, known.get("hist", "")),
        "log": log_lines,
    }


LIGHT = ("last_seen", "last_counter", "last_running")  # change every reading: always sent


def _run_state(sched, known=""):
    """The column run as the other computer's Scheduler pages need it: the run itself (only when
    it changed since ``known``) and what the pump's computer works out as it watches."""
    run = sched.run
    data = run.to_dict()
    light = {k: data.pop(k, None) for k in LIGHT}
    events = [[t, text] for t, text in run.events[-scheduler_tab.MAX_EVENTS_SHOWN :]]
    key = _key([data, events])
    out = {
        "key": key,
        "light": light,
        "problem": list(run._problem) if run._problem else None,
        "stopped_since": run._stopped_since,
        "active": sched.active(),
        "read_only": bool(getattr(run, "read_only", False)),
        "alarm": sched.alarm_text,
        "silenced": bool(sched.alarm_text) and sched.alarm_text == sched._alarm_silenced,
        "who_items": sched._who_items(),
        "who_last": sched._config().get("column_run_last_who", ""),
    }
    if key != known:
        out["dict"] = data
        out["events"] = events
    return out


def _history_state(gui, known=""):
    """The newest rows of the run history, with whether each is in run_log.csv."""
    rows = []
    table = gui.run_table
    for i in range(min(table.rowCount(), HISTORY_SENT)):
        item = table.item(i, 0)
        rows.append(
            [item.data(Qt.ItemDataRole.UserRole) or {}, item.data(Qt.ItemDataRole.UserRole + 1) or "no"]
        )
    rev = _key(rows)
    out = {"rev": rev, "count": table.rowCount()}
    if rev != known:
        out["rows"] = rows
    return out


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


def _text(args, key, limit=80):
    return " ".join(str(args.get(key) or "").split())[:limit]


def _params(gui, args):
    """pump.params: the Parameters boxes as another computer sent them, then Apply."""
    unit = str(args.get("unit") or gui.unit_menu.currentText())
    if gui.unit_menu.findText(unit) < 0:
        raise CommandError(f"Unknown flow unit: {unit}.")
    try:
        program = int(args.get("program", gui.mode_group.checkedId()))
    except (TypeError, ValueError):
        raise CommandError("Unknown mode.") from None
    if program not in (0, 1, 2):
        raise CommandError("Unknown mode.")
    changes = []
    if unit != gui.unit_menu.currentText():
        changes.append("flow unit")
    if program != gui.mode_group.checkedId():
        changes.append("mode")
    if changes:
        busy = gui.busy_reason()
        if busy:
            raise CommandError(f"The {' and '.join(changes)} weren't changed: {busy} Stop it first.")
    for key, entry in (
        ("flow", gui.flow_entry),
        ("volume", gui.volume_entry),
        ("on_time", gui.on_time_entry),
        ("off_time", gui.off_time_entry),
        ("batch", gui.batch_entry),
    ):
        if key in args:
            entry.setText(_text(args, key, 20))
    if unit != gui.unit_menu.currentText():
        gui.unit_menu.setCurrentText(unit)  # runs cmd_update_unit
    if program != gui.mode_group.checkedId():
        gui.mode_group.button(program).setChecked(True)
        gui.cmd_update_mode()
    if "ccw" in args and bool(args["ccw"]) != gui.dir_ccw_radio.isChecked():
        _direction(gui, bool(args["ccw"]))
    return gui.cmd_apply_params() is not None


def _direction(gui, ccw):
    if ccw == gui.dir_ccw_radio.isChecked():
        return True
    busy = gui.busy_reason()
    if busy:
        raise CommandError(f"Direction not changed: {busy} Stop it first.")
    (gui.dir_ccw_radio if ccw else gui.dir_cw_radio).setChecked(True)  # runs cmd_update_direction
    return gui.dir_ccw_radio.isChecked() == ccw


def _mode_switch(gui, args):
    """pump.remote: Enable / Disable Remote, without changing what the pump is doing."""
    st = gui.pump_status()
    if st is None:
        raise CommandError("The pump isn't answering.")
    on = bool(args.get("on"))
    if on == st.remote:
        return True
    if on and st.moving:
        if "ccw" not in args:
            raise CommandError("The pump is running: say which way it turns before switching.")
        problem = gui.take_over(st, bool(args["ccw"]))
        if problem:
            raise CommandError(problem)
    elif on:
        with gui.ctrl_lock:
            gui.dispense.cancel()
            proto.set_bit(gui.output_data, proto.RUN, False)
    gui._trigger_falling_edge(proto.TOGGLE_REMOTE, "Command: TOGGLE REMOTE CONTROL")
    return True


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
    if command == "pump.params":
        return _params(gui, args)
    if command == "pump.direction":
        return _direction(gui, bool(args.get("ccw")))
    if command == "pump.remote":
        return _mode_switch(gui, args)
    if command == "pump.reset_volume":
        busy = gui.busy_reason()
        if busy:
            raise CommandError(f"Volume not reset: {busy} Stop it first.")
        gui.cmd_reset_cumulative()
        return True
    if command == "pump.reset_batch":
        gui.cmd_reset_batch()
        return True
    if command == "alarm.silence":
        sched.silence()
        return True
    if command == "run.start":
        t0 = None if args.get("t0") in (None, "") else _number(args, "t0", 0.0, 1e11)
        bottles = args.get("bottles") if isinstance(args.get("bottles"), dict) else None
        if bottles is not None:
            bottles = {
                str(k): (None if v in (None, "") else _number({"m": v}, "m", 0.0, MAX_MASS_G))
                for k, v in bottles.items()
            }
        problem = sched.begin_run(t0, _who(args), bottles)
        if problem:
            raise CommandError(problem)
        return True
    if command == "run.new_setup":
        if run.status != "ended":
            raise CommandError("The last run hasn't ended.")
        sched.new_setup()
        return True
    if (
        command.startswith("run.")
        and not sched.active()
        and command not in ("run.save_bottles", "run.skip_bottles")
    ):
        raise CommandError("No column run is going on the pump's computer.")
    if command == "run.end":
        sched.end_run()
        return run.status == "ended"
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
        reason = _text(args, "reason")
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
    if command == "run.move_swap":
        columns = [str(c) for c in args.get("columns") or []]
        if not columns:
            raise CommandError("No columns sent.")
        return sched.move_hours(columns, _number(args, "old_h", -1e6, 1e6), _number(args, "new_h", -1e6, 1e6))
    if command == "run.drop_swap":
        pairs = args.get("changes")
        if not isinstance(pairs, list) or not pairs:
            raise CommandError("No swap sent.")
        try:
            pairs = [(str(c), int(f)) for c, f in pairs]
        except (TypeError, ValueError):
            raise CommandError("No swap sent.") from None
        return sched.drop_fractions(pairs)
    if command == "run.add_swap":
        columns = [str(c) for c in args.get("columns") or []]
        if not columns:
            raise CommandError("No columns sent.")
        return sched.add_swap(_number(args, "epoch", 0.0, 1e11), columns)
    if command == "run.fix_swap_time":
        try:
            index = int(args.get("index"))
        except (TypeError, ValueError):
            raise CommandError("No row sent.") from None
        columns = [str(c) for c in args.get("columns") or []] or None
        off_t, on_t = _number(args, "off", 0.0, 1e11), _number(args, "on", 0.0, 1e11)
        return sched.fix_swap_time(index, off_t, on_t, columns, _who(args))
    if command == "run.swapped_earlier":
        if run.swap or run.hold:
            raise CommandError("A swap or a pause is already going.")
        return sched.swapped_earlier(
            _number(args, "off", 0.0, 1e11), _number(args, "on", 0.0, 1e11), _who(args)
        )
    if command == "run.log_edit":
        try:
            index = int(args.get("index"))
        except (TypeError, ValueError):
            raise CommandError("No row sent.") from None
        return sched.edit_log(index, str(args.get("key") or ""), str(args.get("text") or "")[:500])
    raise CommandError(f"Unknown command: {command}.")


def execute(gui, sched, who, command, args, sink):
    """Do ``command`` for paired computer ``who``; ``sink`` collects what the window says meanwhile."""
    label = COMMANDS.get(command, command)
    gui.log_msg(f"From {who}: {label}.")
    del sink[:]  # only what the command itself says
    try:
        ok = bool(_do(gui, sched, command, args))
    except CommandError as e:
        sink.append(str(e))
        gui.log_error(f"From {who}: {e}")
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
        text = f"Watching: {', '.join(names)}" if names else ""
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

    def _check_showing_own(self):
        view = getattr(self.gui, "view", None)
        if view is not None and view.remote:
            raise RuntimeError(f"it's showing {view.name}'s pump at the moment, not its own")

    def get_state(self, since, known=None):
        def work():
            self._check_showing_own()
            return snapshot(self.gui, self.log_since(since), self.version, known)

        return self._call(work, STATE_TIMEOUT_S)

    def run_command(self, who, command, args):
        def work():
            self._check_showing_own()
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
                "On the other computer, open the app, pick <b>Pair another computer…</b> in the Pump box at "
                "the top, type this computer's Tailscale name, then this code:"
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
    """Settings > Sharing."""

    def __init__(self, host, parent=None):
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
        other = QLabel(
            "To watch or control another computer's pump from here, pick that computer in the <b>Pump</b> "
            "box at the top of the window (pair it there first)."
        )
        other.setWordWrap(True)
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
