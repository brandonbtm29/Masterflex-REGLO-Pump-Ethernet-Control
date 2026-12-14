"""The main window showing another computer's pump (remote_api.py has the network side, remote_ui.py
the pump computer's side).

Pick a computer in the Pump box at the top of the window: the window then shows that computer's pump,
its column run, its event log and its run history in the same layout, and its buttons act there.
Settings and Notes stay this computer's own. Pick "This computer" to go back.

- ``RemoteLink`` asks the other computer for its state every second, in a thread, and never gives
  up: after a failure it tries again after 1, 2, 3, 5, 10, then every 15 s, and at once after this
  computer wakes from sleep. Nothing heard for 10 s and the window says so (greyed readouts and a
  banner), so old numbers never look live.
- ``RemoteView`` puts that state into the window's own widgets and sends the window's commands to the
  other computer (Start and Stop, the mode switch and run steps ask first; parameters and direction
  go straight through).
"""

import collections
import html
import platform
import threading
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGraphicsOpacityEffect,
    QLabel,
    QLineEdit,
    QMessageBox,
    QRadioButton,
    QVBoxLayout,
)

import remote_api

POLL_S = 1.0  # how often the state is asked for while all is well
BACKOFF_S = (1, 2, 3, 5, 10, 15)  # waits after 1, 2, 3... failures in a row (then 15 s)
STALE_S = 10.0  # nothing heard for this long: the window says what it shows may be out of date
SLEEP_JUMP_S = 5.0  # the clock moved this much between two ticks: the computer slept; ask at once
TICK_MS = 250
COMMAND_TIMEOUT = 25.0  # Apply stops and restarts the pump there, which takes a moment
NOTE_S = 15.0  # how long a command's answer stays in the banner
LOCAL = "local"
PAIR_ITEM = "pair"
MAX_TEXT = 300
LOG_SHOWN = 500  # lines of the other computer's event log shown

STYLE_GREEN = "color: green; font-weight: bold;"
STYLE_RED = "color: red; font-weight: bold;"
STYLE_GREY = "color: grey; font-weight: bold;"
STYLE_BLUE = "color: #4da3ff; font-weight: bold;"
BANNER_STYLE = "QLabel { background-color: #173a5e; color: white; border-radius: 4px; padding: 5px 10px; }"
BANNER_STALE_STYLE = (
    "QLabel { background-color: #6b4a12; color: white; border-radius: 4px; padding: 5px 10px; }"
)


def _plain(text, limit=MAX_TEXT):
    """Text from the other computer, for a label: no markup, not too long."""
    text = str(text if text is not None else "")
    return text.replace("<", "‹").replace(">", "›")[:limit]


def choices(credentials):
    """The paired computers as (label, host, port, token), one per pairing: several addresses saved
    for one pairing share its token, and the shortest name stands for them."""
    groups = {}
    for key, item in credentials.servers().items():
        token = item.get("token", "")
        try:
            host, port = remote_api.split_address(key)
        except remote_api.RemoteError:
            continue
        if token:
            groups.setdefault(token, []).append((host, port, item.get("computer", "")))
    out = []
    for token, entries in groups.items():
        names = [e for e in entries if not remote_api.is_ip(e[0])]
        host, port, computer = min(names or entries, key=lambda e: (len(e[0]), e[0]))
        label = host.split(".")[0] if names else (computer or host)
        out.append((label, host, port, token))
    return sorted(out, key=lambda c: c[0].lower())


class _Idle:
    """Stands for the RemoteView before the window has made it."""

    remote = False
    name = ""


IDLE = _Idle()


# --- asking ---------------------------------------------------------------------------------------


class TakeOverDialog(QDialog):
    """Enable Remote on a pump that's running from its touchscreen: which way is it turning?"""

    def __init__(self, parent, flow_text, ccw, where=""):
        super().__init__(parent)
        self.setWindowTitle("Keep the pump running in Remote Mode")
        layout = QVBoxLayout(self)
        whose = f"{html.escape(where)}'s pump" if where else "The pump"
        text = QLabel(
            f"{whose} is running at <b>{html.escape(flow_text)}</b>. In Remote Mode it keeps running at that "
            "rate, under the app's control.<br><br>Which way is it turning? Check the arrow on the pump's "
            "screen: the wrong choice reverses it."
        )
        text.setWordWrap(True)
        layout.addWidget(text)
        self.cw = QRadioButton("Clockwise")
        self.ccw = QRadioButton("Counter-clockwise")
        (self.ccw if ccw else self.cw).setChecked(True)
        layout.addWidget(self.cw)
        layout.addWidget(self.ccw)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Switch to Remote Mode", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def ask_take_over(parent, flow_text, ccw, where=""):
    """True for counter-clockwise, False for clockwise, None to stay in Local Mode."""
    dialog = TakeOverDialog(parent, flow_text, ccw, where)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.ccw.isChecked()


class PairDialog(QDialog):
    """Pair with another computer's app: its Tailscale name and the code it shows."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Pair with another computer")
        layout = QVBoxLayout(self)
        intro = QLabel(
            "On the computer that's cabled to the pump: Settings > Sharing, allow other computers, then "
            "<b>Pair a computer…</b>. Type its Tailscale name and the code it shows."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.address = QLineEdit()
        self.address.setPlaceholderText("e.g. lab-pc")
        form.addRow("Computer:", self.address)
        self.code = QLineEdit()
        self.code.setPlaceholderText("6 digits")
        form.addRow("Code:", self.code)
        layout.addLayout(form)
        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setStyleSheet("color: #ff6b6b;")
        layout.addWidget(self.result)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Pair", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


# --- the link -------------------------------------------------------------------------------------


class _Signals(QObject):
    got = pyqtSignal(object, int)
    failed = pyqtSignal(str, object, int)
    done = pyqtSignal(object, int)


class RemoteLink(QObject):
    """Keeps asking one computer for its state; sends commands to it."""

    state = pyqtSignal(object)  # the state, with its run and history filled in from the cache
    health = pyqtSignal(str, str)  # "connecting" | "ok" | "retrying" | "stale" | "unpaired", text
    reply = pyqtSignal(str, bool, object)  # command, ok, messages

    def __init__(self, parent=None, make_client=remote_api.Client, clock=time.time):
        super().__init__(parent)
        self.make_client = make_client
        self.clock = clock
        self.client = None
        self.name = ""
        self._gen = 0
        self._busy = False
        self._signals = _Signals()
        self._signals.got.connect(self._got)
        self._signals.failed.connect(self._failed)
        self._signals.done.connect(self._done)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self._reset()

    def _reset(self):
        self._since = 0
        self._run_key = ""
        self._run_cache = None
        self._hist_rev = ""
        self._hist_cache = None
        self._fails = 0
        self._next = 0.0
        self._last_ok = 0.0
        self._last_tick = 0.0
        self._started = self.clock()
        self._stale_shown = None
        self.last_error = ""

    @property
    def active(self):
        return self.client is not None

    def start(self, host, port, token, name):
        self.stop()
        self.name = name
        self.host, self.port, self.token = host, port, token
        self.client = self.make_client(host, port, token)
        self._reset()
        self.health.emit("connecting", f"Connecting to {name}…")
        self.timer.start(TICK_MS)
        self._tick()

    def stop(self):
        self.timer.stop()
        self._gen += 1
        self.client = None
        self._busy = False

    def poll_now(self):
        self._next = 0.0
        self._tick()

    def age(self):
        """Seconds since the last answer (since connecting, before the first)."""
        return self.clock() - (self._last_ok or self._started)

    def _tick(self):
        if self.client is None:
            return
        now = self.clock()
        if self._last_tick and abs(now - self._last_tick) > SLEEP_JUMP_S:
            self._next = now  # this computer slept (or its clock moved): ask straight away
        self._last_tick = now
        age = now - (self._last_ok or self._started)
        if age > STALE_S:
            shown = int(age)
            if shown != self._stale_shown:
                self._stale_shown = shown
                why = f" ({self.last_error})" if self.last_error else ""
                self.health.emit(
                    "stale",
                    f"Nothing from {self.name} for {_ago(age)}{why}. Reconnecting… "
                    "What you see may be out of date.",
                )
        if self._busy or now < self._next:
            return
        self._busy = True
        gen, client = self._gen, self.client
        query = (self._since, self._run_key, self._hist_rev)
        threading.Thread(target=self._ask, args=(client, query, gen), daemon=True).start()

    def _ask(self, client, query, gen):
        try:
            state = client.state(*query)
        except remote_api.RemoteError as e:
            self._signals.failed.emit(str(e), e.status, gen)
            return
        except Exception as e:  # never let the polling thread die silently
            self._signals.failed.emit(str(e) or type(e).__name__, None, gen)
            return
        self._signals.got.emit(state, gen)

    def _got(self, state, gen):
        if gen != self._gen:
            return
        self._busy = False
        now = self.clock()
        was_down = self._fails > 0 or self._stale_shown is not None or not self._last_ok
        self._fails = 0
        self._last_ok = now
        self._next = now + POLL_S
        self._stale_shown = None
        self.last_error = ""
        if not isinstance(state, dict):
            return
        lines = [
            line for line in (state.get("log") or []) if isinstance(line, (list, tuple)) and len(line) == 3
        ]
        reset = (
            bool(lines) and int(lines[0][0]) <= self._since
        )  # the app there restarted: its log starts again
        if reset:
            self._since = 0
        for seq, _line, _error in lines:
            self._since = max(self._since, int(seq))
        state["log"] = lines
        state["log_reset"] = reset
        run = state.get("run")
        if isinstance(run, dict) and "key" in run:
            if isinstance(run.get("dict"), dict):
                self._run_cache = (run["dict"], run.get("events") or [])
                self._run_key = str(run["key"])
                run["changed"] = True
            elif self._run_cache is not None and run["key"] == self._run_key:
                run["dict"], run["events"] = self._run_cache
                run["changed"] = False
            else:  # an answer for a run this side hasn't got: ask for all of it next time
                self._run_key = ""
                state["run"] = None
        hist = state.get("history")
        if isinstance(hist, dict) and "rev" in hist:
            if isinstance(hist.get("rows"), list):
                self._hist_cache = hist["rows"]
                self._hist_rev = str(hist["rev"])
                hist["changed"] = True
            elif self._hist_cache is not None and hist["rev"] == self._hist_rev:
                hist["rows"] = self._hist_cache
                hist["changed"] = False
            else:
                self._hist_rev = ""
                state["history"] = None
        if was_down:
            self.health.emit("ok", f"Connected to {self.name}.")
        self.state.emit(state)

    def _failed(self, message, status, gen):
        if gen != self._gen:
            return
        self._busy = False
        self.last_error = message
        if status == 401:
            self.timer.stop()
            self.health.emit(
                "unpaired",
                f"{self.name} doesn't know this computer any more ({message}). Pick “Pair another "
                "computer…” in the Pump box to pair again.",
            )
            return
        self._fails += 1
        wait = BACKOFF_S[min(self._fails - 1, len(BACKOFF_S) - 1)]
        self._next = self.clock() + wait
        self.health.emit("retrying", f"{message} Trying again in {wait} s.")

    def send(self, command, args=None, on_done=None):
        """Send a command; ``reply`` (and ``on_done(ok)``) follow. False if not connected."""
        if self.client is None:
            return False
        gen = self._gen
        client = self.make_client(self.host, self.port, self.token, timeout=COMMAND_TIMEOUT)

        def work():
            try:
                answer = client.command(command, **(args or {}))
                ok, messages = bool(answer.get("ok")), [str(m) for m in answer.get("messages") or []]
            except remote_api.RemoteError as e:
                ok, messages = False, [str(e)]
            except Exception as e:  # reported like any other failure
                ok, messages = False, [str(e) or type(e).__name__]
            self._signals.done.emit((command, ok, messages, on_done), gen)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _done(self, payload, gen):
        command, ok, messages, on_done = payload
        if gen != self._gen:
            return
        self.reply.emit(command, ok, messages)
        if on_done is not None:
            on_done(ok)
        self.poll_now()


def _ago(seconds):
    seconds = int(seconds)
    return f"{seconds} s" if seconds < 120 else f"{seconds // 60} min"


# --- the window showing the other computer ------------------------------------------------------------


class RemoteView(QObject):
    """Shows another computer's pump in ``gui`` (the main window) and sends its commands there."""

    def __init__(self, gui, credentials, link=None):
        super().__init__(gui)
        self.gui = gui
        self.credentials = credentials
        self.link = link or RemoteLink(self)
        self.link.state.connect(self._on_state)
        self.link.health.connect(self._on_health)
        self.link.reply.connect(self._on_reply)
        self.choice = None  # (label, host, port, token) while showing another computer
        self.state = None
        self.pump = {}
        self._dirty = False
        self._saved = None  # this computer's parameter boxes, put back on leaving
        self._health = ("", "")
        self._note = ("", 0.0, False)  # a command's answer: text, until, error
        self._note_timer = QTimer(self)
        self._note_timer.setSingleShot(True)
        self._note_timer.timeout.connect(self._show_banner)
        self._picker_busy = False
        self._log_lines = collections.deque(maxlen=LOG_SHOWN)

    # --- what's shown ----------------------------------------------------------------------------

    @property
    def remote(self):
        return self.choice is not None

    @property
    def name(self):
        return self.choice[0] if self.choice else ""

    def control(self):
        return self.remote and bool(self.state) and self.state.get("access") == "control"

    def choices(self):
        return choices(self.credentials)

    def fill_picker(self):
        picker = self.gui.pc_picker
        self._picker_busy = True
        try:
            picker.clear()
            picker.addItem("This computer", LOCAL)
            for label, host, port, token in self.choices():
                picker.addItem(label, (label, host, port, token))
            picker.addItem("Pair another computer…", PAIR_ITEM)
            metrics = picker.fontMetrics()
            widest = max(metrics.horizontalAdvance(picker.itemText(i)) for i in range(picker.count()))
            picker.setMinimumWidth(min(280, widest + 48))
            index = 0
            if self.choice:
                for i in range(picker.count()):
                    data = picker.itemData(i)
                    if isinstance(data, tuple) and data[3] == self.choice[3]:
                        index = i
            picker.setCurrentIndex(index)
        finally:
            self._picker_busy = False

    def picked(self, index):
        """The Pump box changed."""
        if self._picker_busy:
            return
        data = self.gui.pc_picker.itemData(index)
        if data == PAIR_ITEM:
            self.fill_picker()  # back to what's shown while the dialog is open
            self.cmd_pair()
            return
        if data == LOCAL:
            self.show_local()
        elif isinstance(data, tuple):
            if not self.show(data):
                self.fill_picker()

    def why_not_leave_local(self):
        """Why this window can't show another computer now, or ""."""
        gui = self.gui
        if gui.connected:
            return (
                "This computer is connected to a pump. Disconnect it first (Connection box): this window "
                "shows one pump at a time."
            )
        if gui.scheduler.active():
            return "A column run is going on this computer. End it before showing another computer's pump."
        return ""

    def show(self, choice):
        """Show (and drive) the computer ``choice`` names. False if this computer can't leave its own."""
        choice = tuple(choice)
        if self.choice and self.choice[3] == choice[3]:
            return True
        why = self.why_not_leave_local()
        if why:
            self._tell("Pump", why)
            return False
        gui = self.gui
        if not self.remote:
            self._saved = params_now(gui)
        self.choice = choice
        self.state = None
        self.pump = {}
        self._dirty = False
        self._health = ("", "")
        self._log_lines.clear()
        gui.config_data["remote_view"] = remote_api.address_key(choice[1], choice[2])
        gui.save_all_settings()
        gui.show_remote_layout(choice[0])
        gui.scheduler.mirror_begin(self, choice[0])
        self.link.start(choice[1], choice[2], choice[3], choice[0])
        self.fill_picker()
        self.update_controls()
        return True

    def show_local(self):
        if not self.remote:
            return
        gui = self.gui
        self.link.stop()
        self.choice = None
        self.state = None
        self.pump = {}
        self._dirty = False
        self._health = ("", "")
        self._note = ("", 0.0, False)
        gui.config_data["remote_view"] = ""
        gui.save_all_settings()
        gui.scheduler.mirror_end()
        self._grey(False)
        if self._saved is not None:
            put_params(gui, self._saved)
            self._saved = None
        gui.show_local_layout()
        self.fill_picker()

    def restore(self):
        """At start-up: show the computer shown last time, if it's still paired."""
        key = self.gui.config_data.get("remote_view") or ""
        if not key:
            return False
        for choice in self.choices():
            if remote_api.address_key(choice[1], choice[2]) == key:
                return self.show(choice)
        self.gui.config_data["remote_view"] = ""
        return False

    def cmd_pair(self):
        dialog = PairDialog(self.gui)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                host, port = remote_api.split_address(dialog.address.text())
                name = self.gui.config_data.get("remote_name") or platform.node()
                token, computer = remote_api.Client(host, port).pair(
                    dialog.code.text().replace(" ", ""), name
                )
            except remote_api.RemoteError as e:
                dialog.result.setText(f"Not paired: {e}")
                continue
            self.credentials.set(host, port, token, computer)
            for choice in self.choices():
                if choice[3] == token:
                    if self.show(choice):
                        return
            self.fill_picker()
            return

    # --- the state ---------------------------------------------------------------------------------

    def _on_state(self, state):
        if not self.remote:
            return
        self.state = state
        gui = self.gui
        pump = state.get("pump") if isinstance(state.get("pump"), dict) else {}
        self.pump = pump
        old = "params" not in pump
        if state.get("log") or state.get("log_reset"):
            self._apply_log(state.get("log") or [], state.get("log_reset"))
        self._apply_pump(pump)
        run = state.get("run")
        if isinstance(run, dict) and isinstance(run.get("dict"), dict):
            gui.scheduler.mirror_update(run, pump)
        hist = state.get("history")
        if isinstance(hist, dict) and hist.get("changed"):
            self._apply_history(hist.get("rows") or [])
        if old:
            version = _plain(state.get("version") or "an older version", 20)
            self._health = (
                "old",
                f"{self.name} runs {version}: update the app there to see its column run and history here.",
            )
        self.update_controls()
        gui.refresh_alarm()
        self._show_banner()

    def _apply_pump(self, pump):
        gui = self.gui
        connected = bool(pump.get("connected"))
        answering = connected and bool(pump.get("link_ok"))
        gui.status_label.setText(_plain(pump.get("status") or "Status: -", 60))
        gui.status_label.setStyleSheet(STYLE_GREEN if answering else STYLE_RED)
        health = _plain(pump.get("health") or "Status OK: -", 60)
        gui.lbl_mon_status.setText(health)
        gui.lbl_mon_status.setStyleSheet(
            STYLE_GREEN if "YES" in health else STYLE_RED if "NO" in health else "font-weight: bold;"
        )
        running = bool(pump.get("running"))
        gui.running_indicator.setText(_plain(pump.get("running_text") or "● Stopped", 40))
        gui.running_indicator.setStyleSheet(
            (STYLE_GREEN if running else STYLE_RED) if answering else STYLE_GREY
        )
        remote = bool(pump.get("remote"))
        gui.remote_indicator.setText("Remote Mode" if remote else "Local Mode")
        gui.remote_indicator.setStyleSheet(
            (STYLE_BLUE if remote else STYLE_GREEN) if answering else STYLE_GREY
        )
        gui.remote_btn.setText("Disable Remote" if remote else "Enable Remote")
        gui.tube_indicator.setText(_plain(pump.get("tube") or "Tube: --", 40))
        start_stop = str(pump.get("start_stop") or "Start / Run")
        gui.show_start_stop(start_stop == "Stop / Pause")
        tiles = pump.get("tiles") or []
        labels = (gui.lbl_mon_flow, gui.lbl_mon_vol, gui.lbl_mon_calctime, gui.lbl_mon_rpm, gui.lbl_mon_batch)
        for label, text in zip(labels, tiles, strict=False):
            label.setText(_plain(text, 60))
        if pump.get("limits_text"):
            gui.flow_limits_label.setText(_plain(pump["limits_text"], 80))
        rng = pump.get("flow_range")
        if isinstance(rng, (list, tuple)) and len(rng) == 2:
            try:
                low, high = int(float(rng[0]) * 100), int(float(rng[1]) * 100)
            except (TypeError, ValueError, OverflowError):
                low = high = 0
            if high > low and (gui.flow_slider.minimum(), gui.flow_slider.maximum()) != (low, high):
                gui.flow_slider.blockSignals(True)
                gui.flow_slider.setRange(low, high)
                gui.flow_slider.blockSignals(False)
        params = pump.get("params")
        if isinstance(params, dict) and not self._dirty:
            put_params(gui, params)
        self._grey(self._stale())

    def _apply_log(self, lines, reset):
        """The other computer's event log, newest first, as this computer's own looks."""
        if reset:
            self._log_lines.clear()
        for _seq, line, error in lines:
            stamp, _, rest = str(line).partition("  ")
            if not rest:
                stamp, rest = "", str(line)
            self._log_lines.append((stamp, rest, bool(error)))
        parts = []
        for stamp, text, error in reversed(self._log_lines):
            body = html.escape(text)
            if error:
                body = f"<span style='color:#ff6b6b;'>{body}</span>"
            parts.append(f"<span style='color:#9a9a9a;'>{html.escape(stamp)}</span>&nbsp; {body}")
        box = self.gui.remote_console
        box.setHtml("<br>".join(parts))
        box.moveCursor(box.textCursor().MoveOperation.Start)

    def _apply_history(self, rows):
        gui = self.gui
        table = gui.run_table
        table.setUpdatesEnabled(False)
        table.setRowCount(0)
        for item in reversed(rows):
            if not (isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], dict)):
                continue
            row = {str(k): _plain(v, 500) for k, v in item[0].items() if v is not None}
            gui._add_history_item(row, item[1] != "no")
            if item[1] == "later":
                gui._mark_saved(0, "later")
        table.setUpdatesEnabled(True)
        table.scrollToTop()

    def _stale(self):
        return self.remote and self.link.age() > STALE_S

    def _grey(self, on):
        """Old numbers never look live: the readouts fade while nothing new comes."""
        for widget in (self.gui.tiles, self.gui.status_strip):
            widget.setEnabled(not on)
            if on and widget.graphicsEffect() is None:
                effect = QGraphicsOpacityEffect(widget)
                effect.setOpacity(0.35)
                widget.setGraphicsEffect(effect)
            elif not on and widget.graphicsEffect() is not None:
                widget.setGraphicsEffect(None)

    # --- the banner under the top bar ----------------------------------------------------------------

    def _on_health(self, kind, text):
        self._health = (kind, text)
        self._grey(self._stale())
        self.update_controls()
        self._show_banner()

    def _on_reply(self, command, ok, messages):
        label = COMMAND_LABELS.get(command, command)
        if ok:
            if command == "pump.params":
                self._dirty = False
                self.gui.apply_params_btn.setText("Apply Parameters")
            text = f"{label}: done on {self.name}." + (" " + " ".join(messages) if messages else "")
        else:
            text = f"{label}: not done. " + (" ".join(messages) or "No reason given.")
        self._note = (_plain(text, 400), time.monotonic() + NOTE_S, not ok)
        self._note_timer.start(int(NOTE_S * 1000) + 50)
        self._show_banner()

    def _show_banner(self):
        gui = self.gui
        banner = gui.view_banner
        if not self.remote:
            banner.hide()
            return
        kind, health = self._health
        stale = self._stale()
        access = (self.state or {}).get("access")
        parts = [f"Showing <b>{html.escape(self.name)}</b>'s pump and column run."]
        if access == "watch":
            parts.append("It allows watching only.")
        elif access == "control":
            parts.append("Commands from here go to it.")
        if stale and kind != "unpaired":
            why = f" ({self.link.last_error})" if self.link.last_error else ""
            parts.append(
                html.escape(
                    f"Nothing from {self.name} for {_ago(self.link.age())}{why}. Reconnecting… "
                    "What you see may be out of date."
                )
            )
        elif kind in ("connecting", "retrying", "unpaired", "old") and health:
            parts.append(html.escape(health))
        text, until, error = self._note
        if text and time.monotonic() < until:
            color = "#ffb3b3" if error else "#c8f7c5"
            parts.append(f"<span style='color:{color};'>{html.escape(text)}</span>")
        banner.setText(" ".join(parts))
        banner.setStyleSheet(BANNER_STALE_STYLE if stale or kind == "unpaired" else BANNER_STYLE)
        banner.show()

    def alarm_text(self, run_alarm):
        """What the window's red banner says while it shows another computer."""
        if run_alarm:
            return f"⚠ Column run: {run_alarm}"
        pump = self.pump
        if not pump:
            return ""
        if not pump.get("connected"):
            return f"⚠ {self.name} isn't connected to its pump."
        if not pump.get("link_ok"):
            return f"⚠ {self.name} gets no response from its pump. In remote mode the pump stops by itself."
        return _plain(pump.get("pump_alarm") or "", 200)

    def update_controls(self):
        """Enable what can be sent to the other computer now."""
        gui = self.gui
        if not self.remote:
            return
        can = self.control() and bool(self.pump.get("connected")) and not self._stale()
        for widget in (gui.start_stop_btn, gui.remote_btn, gui.reset_vol_btn, gui.reset_batch_btn):
            widget.setEnabled(can)
        for widget in params_widgets(gui) + [gui.flow_slider]:
            widget.setEnabled(self.control())
        gui.apply_params_btn.setEnabled(self.control() and not self._stale())
        tip = (
            ""
            if can
            else (
                f"{self.name} allows watching only."
                if self.state and not self.control()
                else f"Waiting for {self.name}."
            )
        )
        gui.start_stop_btn.setToolTip(tip or f"Starts or stops {self.name}'s pump.")
        gui.remote_btn.setToolTip(tip or f"Switches {self.name}'s pump between its touchscreen and its app.")

    # --- commands ------------------------------------------------------------------------------------

    def send(self, command, args=None, on_done=None, sure=None):
        """Send ``command`` to the computer shown. ``sure``: (title, text) to ask first."""
        if not self.remote:
            return False
        if sure and not self.gui._confirm(*sure):
            return False
        if not self.link.send(command, args or {}, on_done):
            return False
        self._note = (
            f"{COMMAND_LABELS.get(command, command)}: sent to {self.name}…",
            time.monotonic() + NOTE_S,
            False,
        )
        self._show_banner()
        return True

    def start_stop(self):
        if self.pump.get("start_stop") == "Stop / Pause":
            self.stop()
        else:
            self.send("pump.start", sure=("Start the pump?", f"Start {self.name}'s pump?"))

    def stop(self):
        run = (self.state or {}).get("run") or {}
        extra = (
            " A column run is going there: this stops every column."
            if (run.get("dict") or {}).get("status") == "running"
            else ""
        )
        self.send("pump.stop", sure=("Stop the pump?", f"Stop {self.name}'s pump?{extra}"))

    def toggle_remote(self):
        pump = self.pump
        if not pump.get("connected"):
            return
        if pump.get("remote"):
            self.send(
                "pump.remote",
                {"on": False},
                sure=(
                    "Switch to Local Mode?",
                    f"Switch {self.name}'s pump to Local Mode? It then follows its own screen, and its app "
                    "can't pause it for swaps.",
                ),
            )
            return
        if pump.get("moving"):
            flow = _plain(pump.get("flow_text") or "", 40)
            ccw = self.gui._ask_take_over(flow, bool((pump.get("params") or {}).get("ccw", True)), self.name)
            if ccw is None:
                return
            self.send("pump.remote", {"on": True, "ccw": ccw})
            return
        self.send(
            "pump.remote",
            {"on": True},
            sure=("Switch to Remote Mode?", f"Switch {self.name}'s pump to Remote Mode? It stays stopped."),
        )

    def apply_params(self):
        self.send("pump.params", params_now(self.gui))

    def set_direction(self, ccw):
        self.send("pump.direction", {"ccw": bool(ccw)})

    def reset_volume(self):
        self.send(
            "pump.reset_volume",
            sure=("Reset volume", f"Reset {self.name}'s pump's cumulative volume to 0?"),
        )

    def reset_batch(self):
        self.send("pump.reset_batch")

    def mark_dirty(self, *_):
        if self.remote and not self._dirty:
            self._dirty = True
            self.gui.apply_params_btn.setText("Apply Parameters (not sent yet)")

    def _tell(self, title, text):
        if hasattr(self.gui, "_tell"):
            self.gui._tell(title, text)
        else:
            QMessageBox.information(self.gui, title, text)


COMMAND_LABELS = {
    "pump.start": "Start",
    "pump.stop": "Stop",
    "pump.flow": "Flow rate",
    "pump.params": "Parameters",
    "pump.direction": "Direction",
    "pump.remote": "Mode switch",
    "pump.reset_volume": "Reset volume",
    "pump.reset_batch": "Reset batch",
    "run.start": "Start run",
    "run.end": "End run",
    "run.new_setup": "New run",
    "run.start_swap": "Start swap",
    "run.done": "Swap done",
    "run.cancel_swap": "Cancel swap",
    "run.hold": "Pause",
    "run.end_hold": "End pause",
    "run.resume_pump": "Resume pump",
    "run.save_bottles": "Bottle masses",
    "run.skip_bottles": "Skip bottle masses",
    "run.move_swap": "Move swap",
    "run.drop_swap": "Drop swap",
    "run.add_swap": "Add swap",
    "run.log_edit": "Fraction log",
    "alarm.silence": "Silence alarm",
}


# --- the parameter boxes --------------------------------------------------------------------------


def params_widgets(gui):
    return [
        gui.flow_entry,
        gui.unit_menu,
        gui.mode_radio0,
        gui.mode_radio1,
        gui.mode_radio2,
        gui.dir_cw_radio,
        gui.dir_ccw_radio,
        gui.volume_entry,
        gui.on_time_entry,
        gui.off_time_entry,
        gui.batch_entry,
    ]


def params_now(gui):
    return {
        "flow": gui.flow_entry.text(),
        "unit": gui.unit_menu.currentText(),
        "program": gui.mode_group.checkedId(),
        "volume": gui.volume_entry.text(),
        "on_time": gui.on_time_entry.text(),
        "off_time": gui.off_time_entry.text(),
        "batch": gui.batch_entry.text(),
        "ccw": gui.dir_ccw_radio.isChecked(),
    }


def put_params(gui, params):
    """Fill the parameter boxes without sending anything (and without touching the Notes tokens)."""
    widgets = params_widgets(gui)
    for w in widgets:
        w.blockSignals(True)
    try:
        for key, entry in (
            ("flow", gui.flow_entry),
            ("volume", gui.volume_entry),
            ("on_time", gui.on_time_entry),
            ("off_time", gui.off_time_entry),
            ("batch", gui.batch_entry),
        ):
            text = _plain(params.get(key, entry.text()), 20)
            if entry.text() != text and not entry.hasFocus():
                entry.setText(text)
        unit = str(params.get("unit") or "")
        if unit and gui.unit_menu.findText(unit) >= 0:
            gui.unit_menu.setCurrentText(unit)
            gui._unit_text = unit
        program = params.get("program")
        if program in (0, 1, 2):
            gui.mode_group.button(program).setChecked(True)
            gui._mode_id = program
        ccw = bool(params.get("ccw", gui.dir_ccw_radio.isChecked()))
        (gui.dir_ccw_radio if ccw else gui.dir_cw_radio).setChecked(True)
        gui._direction_ccw = ccw
    finally:
        for w in widgets:
            w.blockSignals(False)
    gui.update_parameter_visibility()
    gui.update_est_time()
