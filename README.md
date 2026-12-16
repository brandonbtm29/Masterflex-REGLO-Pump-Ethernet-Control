# Masterflex REGLO Pump Control

[![CI](https://github.com/brandonbtm29/Masterflex-REGLO-Pump-Ethernet-Control/actions/workflows/ci.yml/badge.svg)](https://github.com/brandonbtm29/Masterflex-REGLO-Pump-Ethernet-Control/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/brandonbtm29/Masterflex-REGLO-Pump-Ethernet-Control)](https://github.com/brandonbtm29/Masterflex-REGLO-Pump-Ethernet-Control/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Run a Masterflex REGLO peristaltic pump from your computer over Ethernet.**

A desktop app (Windows, macOS, Linux) that connects to a Masterflex REGLO Digital pump drive
with Advanced Connectivity over EtherNet/IP. Set the flow rate, run continuously or dispense a
set volume, watch flow and volume live, and keep a log of every run with your own notes.

![The app connected to a pump during a volume run (sample data)](docs/screenshot.png)

## Why

The REGLO's touchscreen is fine for one-off runs, but a lab experiment needs repeatable
settings, a record of what ran when, and the pump controlled from the same computer as the
rest of the setup. The pump speaks EtherNet/IP, an industrial protocol, and it has a few quirks
that stop normal EtherNet/IP tools from working with it. This app handles those quirks.

It was written for flow-through column experiments in a polymer engineering lab, but works for
any REGLO with Advanced Connectivity (models 78018-10, 78018-12, 78018-40 and similar).

## Features

- **One window, sections down the left** (as in Balance Streamer): Control, Event log, Notes and
  Settings, then Run, Setup, Calendar and Column log for a column run. Click a section to open it
  beside the readouts; click it again (or ×) to close it. Start/Stop, the pump's status, alarms and
  the swap bar stay along the top, and the readouts and the run history are always on screen.
- **Connect by IP or search the network**: type the pump's address, or let the app find it.
- **Live dashboard**: flow rate, cumulative volume, run time (and time left in a dispense),
  estimated RPM and batch progress as tiles that all fit on screen, plus run state, remote/local
  mode and tube size, updated 10 times a second. Right-click a tile to move it.
- **Warnings you can't miss**: a red banner when the pump head is open, the pump reports a
  fault, or the pump stops answering.
- **Continuous, Time and Volume modes**: Time and Volume modes dispense for a set time or
  volume, pause for an interval, and repeat a set number of times (or until you stop them).
  Before you start, the app shows how long each dispense and the whole program will take (or,
  in Time mode, how much each dispense pumps).
- **Flow units**: all 16 units the drive supports (mL/min, µL/hr, L/day, RPM, % and more). The
  slider and Apply are limited to the pump's calibrated minimum and maximum, and impossible
  values (0 or negative) are refused with a message.
- **Direction, remote mode, and reset** of cumulative volume and batch count from the app.
  Changing the mode, direction or flow unit while the pump runs asks first, and the pump
  controls are greyed out until you're connected. **Esc** stops the pump at any time.
- **Run log**: every start and finish (time, mode, flow, volume dispensed, duration) goes into
  a run history table. With Auto-Log on, runs are also written to a CSV file; otherwise you pick
  which runs to save (the table shows which rows are in the CSV). Columns stay lined up when you add or remove metadata fields.
- **Safe stops**: Disconnect or closing the app stops a running pump first and logs the end of
  the run. A program that sees the pump stopped from its touchscreen gives up instead of
  restarting it later.
- **Experiment notes and metadata tokens**: free-text notes plus named fields (column, material,
  bed length, run number, or anything you add) that are written into each log row. Untick a
  token to keep its value without stamping it on the rows.
- **Remembers your settings** between sessions, and can keep them in a synced folder so several
  computers share them.
- **Column runs**: several columns on one pump for days or weeks, each with
  its own fraction schedule (from CSV). It plans every visit (cartridge changes included, kept
  to staffed hours), warns before each swap, pauses the pump for it, keeps a fraction log, and
  sounds an alarm for any stop that isn't a swap. See [Column runs](#column-runs).
- **Sharing**: show the pump, its column run and its log in your other computers' copies of
  the app over Tailscale (pick the computer in the **Pump** box), and control it if you allow that. The computer cabled to the pump stays the only
  one talking to it. See [Watching and controlling from another computer](#watching-and-controlling-from-another-computer).
- **Firmware helper**: copies a firmware file you downloaded onto a USB drive and shows the
  update steps for the pump.
- **Knows when it's out of date**: the version is shown top right and turns orange when a
  newer release is on GitHub (checked at start-up and daily; you can turn that off in ⚙ → App).
  **One-click updates** in ⚙ → App.
- **Only one copy at a time**: opening the app again brings the open window to the front instead
  of starting a second copy, so two copies can never send commands to the same pump.
- **Remembers its window**: size, position, whether it was maximized and where you put the
  dividers between the panels, per computer; and which sections you closed.
- **Desktop icon** with the pump logo (a Mac app, a Windows shortcut, a Linux menu entry),
  added the first time the app runs and kept up to date. It starts the app with no console or
  Terminal window.
- **Double-click launchers** for Windows and macOS that set the app up the first time.
- **Bug reports in one paste**: ⚙ → App → **Copy Diagnostics** copies the version, system details
  and the end of the error log (without the pump's address); **Open Log Folder** shows the log.

## Quick start

**Easiest:** download or clone the app, then double-click `Launch_Windows.bat` (Windows) or
`Launch_Mac.command` (macOS). The first time, it sets itself up: it creates the `.venv` folder and
installs everything the app needs (this takes a minute or two, in a window you can watch), then
starts the app. After that it just starts the app. If something goes wrong, the window stays open
and says what happened.

`Setup_Windows.bat` / `Setup_Mac.command` are for **repair or reinstall**: run one if the app
stops starting, for example after a Python upgrade. The manual steps follow.

You need Python 3.11 or newer and the pump on the same network as your computer.

```bash
git clone https://github.com/brandonbtm29/Masterflex-REGLO-Pump-Ethernet-Control.git
cd Masterflex-REGLO-Pump-Ethernet-Control
python -m venv .venv
```

Then install and run. On **Windows**:

```bat
.venv\Scripts\python -m pip install -r requirements.txt
Launch_Windows.bat
```

On **macOS / Linux**:

```bash
.venv/bin/python -m pip install -r requirements.txt
./Launch_Mac.command        # or: .venv/bin/python pump_gui.py
```

The first time it runs, the app puts a **Masterflex Pump** icon on your desktop; use that from
then on (on a Mac you can drag it into the Dock). The launchers still work too: they start the
app and close their console/Terminal window. On a Mac, the first time, macOS may ask whether
Terminal may control Terminal; that only lets the launcher close its own window.

In the app: enter the pump's IP address (or click the search button), click **Connect**, then
**Enable Remote**. Set the flow rate and mode, click **Apply Parameters**, then **Start / Run**.

## Using it

The sections down the left open in the panel beside the readouts and the run history: **Control**
(the connection, mode and direction, and parameters), **Event log**, **Notes** (metadata tokens,
then notes), **Settings** (Hardware, App, Sharing, Alerts, Firmware, Documentation; also the
**⚙ Settings** button), and the column run's **Run**, **Setup**, **Calendar** and **Column log**.
The panel remembers its width for each group, and the app opens with the section that was open
last time. The pump's status (connection, status OK, running, local or remote mode, tube) is along
the top beside Start and Enable Remote. A dot on **Run** means a swap is due or a column run's alarm is on.

| Control | What it does |
|---|---|
| 🔍 Search | Looks for EtherNet/IP devices on the local network and fills in the pump's address |
| Connect / Disconnect | Opens or closes the EtherNet/IP connection |
| Enable / Disable Remote | Switches the pump between touchscreen (local) and computer (remote) control |
| Start / Run, Stop / Pause (top left) | Starts or pauses the pump (or a Time/Volume program, including its pauses). Start also applies the current parameters. **Esc** stops the pump at any time |
| Direction | Clockwise or Counter-clockwise. Changing it while the pump runs asks first, then stops the pump |
| Mode | Continuous runs until stopped. Time runs for On Time seconds, Volume until the Dispense Volume is pumped; both then pause for Off/Interval seconds and repeat Batch Total times (0 = until stopped). Changing it while the pump runs asks first |
| Apply Parameters | Sends flow rate, volume, times and batch count to the pump (when not connected, it checks them and they're sent when you connect) |
| 🔄 on the tiles | Resets cumulative volume (asks first; not during a run) or batch count |
| Right-click a tile | Moves it earlier or later |
| Save Selected / Delete Selected | Writes chosen runs from the history table to the CSV log, or removes them from the history and `run_log_backup.csv` (after asking; the previous file is kept as `.bak`). The In CSV column shows which rows are in the CSV |
| Tick next to a token | Stamps it on every START and END row, or (unticked) keeps it off the log |
| − next to a token | Removes that metadata field (after asking) |
| Open Log Folder / Open Log File | Opens the data folder or the CSV log |
| ⚙ → Hardware | Maximum drive RPM (for the RPM estimate; saved as you change it), icon buttons, the settings folder |
| ⚙ → App | Version, **Check for Updates**, **Check for updates when the app starts** (on by default), a button to add the desktop icon again, **Open Log Folder** (the error log) and **Copy Diagnostics** |
| Version (top right) | Turns orange when a newer release exists; click it to get to Check for Updates |
| ⚙ → Firmware | Copies a firmware file onto a USB drive and shows the pump's update steps |

## Column runs

For a run of several packed columns fed by this pump, one channel each, for days or weeks, with
an SPE cartridge (or a bottle) on each outlet that someone swaps on a schedule. All channels
share one motor, so every swap pauses every column. To try it without a pump, type `sim` as the
pump address.

1. **Setup.** Name the run and give it a **Run ID** (`C2612`: it starts every cartridge ID,
   `C2612-3-P05` = run C2612, column 3, fraction P05; a fraction that takes more than one
   cartridge adds A, B, C: `C2612-1-C02B`). **Load plan CSVs…** and pick either a plan with one
   row per cartridge, or the schedule CSVs and the swap list together:
   - a **plan with one row per cartridge** (`v15_cartridges.csv`: `column`, `sample`,
     `cartridge_id`, `on_h`, `off_h`, and optionally `mL`, `media`, `back_up`) gives each column
     its schedule (picked for the column with that ID), the cartridges' own IDs, and the back-ups
     that go on behind a cartridge (named in "Put on"). Its cartridge changes are all there is: the
     SOP's rule adds none, and the app says so if a planned cartridge takes more than the limit;
   - a **schedule** has a row per fraction with its name and its start and end after time zero:
     `fraction,start_h,end_h` (or `start_min,end_min`, or one `Elapsed (h)` column like `12–24`),
     optionally `vol_mL` and `cartridges` (how many the fraction takes);
   - the **swap list** (`fraction_plan_swaps.csv`: `hour` or `minute`, and `actions` like
     `iPP P01->P02; both carbons C02A->C02B (cartridge change)`) gives the times of the cartridge
     changes inside long fractions, and its swaps are checked against the schedules.

   Then give each column its pump channel, material, flow (mL/min), bed volume (mL) and schedule.
   Without a swap list, cartridge changes follow the SOP: a fraction is split evenly over the
   cartridges it needs (its `cartridges` count, or enough that none takes more than the
   **cartridge limit**, 1,000 mL by default) and each change goes at the swap time nearest the
   split. The **staffed hours** keep those changes off the night where they can (a fraction may
   take up to two more cartridges for it; 0 to 24 turns this off). Set when to warn, and set up
   the **phone alerts** (below).
2. **Calendar.** Every visit, with the columns due and nights or weekends flagged. Move,
   drop or add swaps here, before or during the run.
3. **Start run…** (Run) when the influent reaches the columns. Time zero can be set back up
   to a day, or ahead up to two hours: type the **inlet line volume** and time zero becomes now
   plus that volume divided by the flow. Type each outflow bottle's empty mass if you weighed it.
   Starting the run doesn't start or stop the pump. The pump must be in Continuous mode.
4. **Swaps.** The orange bar along the top warns before a visit (15 min by default) and again
   when it's due, with a sound, the taskbar flashing and a Discord alert; it lists the cartridge
   IDs to put on. Pick your name, press **Start swap** (in remote mode the app pauses the pump;
   in local mode, pause it at the touchscreen), change the cartridges, press **Done**. If Done
   isn't pressed within 5 min, the app runs the pump again by itself (remote mode), notes it in
   the log and pings Discord. Then **weigh the outflow bottles** and type their masses in the bar
   (and the mass after emptying, if you emptied one): the log turns the mass gain into each
   cartridge's volume, corrected for the minutes the pump ran before the weighing.
   Cartridges already changed without pressing the buttons? Press **Swapped earlier…** in the bar
   and type when the old ones came off and the new ones went on: the log takes those times and the
   pump isn't touched.
5. **Pause for…** (Run) pauses the pump for something that isn't a swap (moving the inlet
   lines to another container, tightening a fitting): logged, no alarm, **Resume** in the bar, and it
   resumes by itself after the same 5 min.
6. **Stops that aren't swaps** (head opened, a fault, no answer, or the pump just stopped) put a
   red message along the top with a sound every 15 s and a Discord alert, plus **Silence** and
   **Resume pump**. An open head is never resumed by the app. In remote mode the app starts the
   pump again by itself after the link drops and comes back, or after the app restarts (a Setup
   option).
7. **Column log.** One row per cartridge per column: its ID, fraction, start and end, minutes
   paused, estimated volume, the outflow bottle's mass at both ends and the volume from it, the
   pump's volume counter at both ends, cumulative bed volumes, who put it on and took it off,
   and notes. Double-click a note or a bottle mass to type it. If Start swap or Done was pressed
   late, click a cartridge that went on in that swap and press **Fix swap time…**: the old
   cartridges' end and the new ones' start move to the times you type (for all the columns in that
   swap, or only the ones you tick), with a note on both rows. The pump counter stays as it was read.

**Phone alerts** (⚙ Settings → Alerts) go to Discord, to ntfy, or both: swap due soon (priority 3 on
ntfy), due (4), a reminder every 15 min while it isn't done (5), a stop that isn't a swap (5), Done
not pressed, the alarm clearing, a column finishing, the run starting or ending, and at 07:00 a
**summary of the day's visits** (2). The summary is also a sign of life: if it hasn't arrived by
07:15, the app or the lab PC is down.
- **ntfy**: press **Make a topic** (a long random name: anyone who knows it can read the alerts),
  then on each phone install the free ntfy app (App Store or Google Play), add that topic on
  ntfy.sh and allow notifications. No account. Messages carry only times, column numbers and
  cartridge IDs. A **run sheet link** opens when an alert is tapped. An alert that can't be sent
  (network down) is kept and sent when the network is back, marked "Sent late".
- **Discord**: a channel's webhook URL, and optionally who to ping.
- **Heartbeat**: a [Healthchecks.io](https://healthchecks.io) check's ping URL. The app pings it
  every 5 minutes while it's open; if the pings stop, Healthchecks.io alerts you by itself.
- **Who is on duty**: if `Settings/duty_rota.csv` in the data folder has `start,end,name` rows
  (`2026-12-16 08:00,2026-12-17 08:00,Sam`), each alert starts with the name of whoever is on.
- The webhook, the topic and the ping URL are kept in `secrets.json`, never in the repo or the
  logs. **Send test alert** sends to each one that's set up.

To rehearse a run, `examples/dry-run-1h/` has a one-hour, four-column plan in minutes (three
schedules and a swap list) to load and follow with DI water; its README has the steps.

Everything is saved in `Data/Column runs/<run name>/` in the data folder as it happens:
`run.json` (the state), `events.jsonl` (every swap, stop and edit), `fraction_log.csv` and
`calendar.csv`. The app can be closed or the computer restarted: the run carries on from the same
record, and Run says how long nobody was watching. While a run is going, the app won't
change the mode, direction or flow unit, update itself or restart, and it asks before closing or
disconnecting.

Before the first long run, do the [bench test](docs/column-run-bench-test.md): it tells you
whether to run the pump in local mode (the app watches) or remote mode (the app drives), and what
the volume counter counts.

## Watching and controlling from another computer

The computer cabled to the pump runs the app as usual. Your other computers (a laptop at home,
a desktop in the office) can show that computer's pump in their own window over
[Tailscale](https://tailscale.com): the same layout, with that computer's readouts and alarms,
event log, run history and column run, and, if you allow it, the buttons act there. That computer
does each command through its own buttons and writes it in its event log with the other
computer's name, so nothing is ever sent to the pump from two places.

1. **On the pump's computer**: ⚙ Settings → **Sharing** → Access: **Other computers can watch**,
   or **…watch and control**. It listens on its Tailscale address only (port 8651). Press **Pair
   a computer…**: it shows a 6-digit code for 10 minutes. (On Windows, allow the app through the
   firewall for Tailscale's addresses the first time.)
2. **On the other computer**: in the **Pump** box at the top, pick **Pair another computer…**, type
   the pump computer's Tailscale name (`lab-pc`) and the code. Pairing is once per computer;
   **Unpair** on the pump's computer takes it back.
3. Pick that computer in the **Pump** box: the window shows it (a blue banner says so) until you
   pick **This computer** again, and opens on it next time. Settings and Notes stay this
   computer's own; the column run's Setup is view-only (change it on the pump's computer).
4. Start, Stop, Enable/Disable Remote, Reset volume and the run steps (Start swap, Done, Cancel,
   Resume pump, End pause, skip the bottle masses) ask "Are you sure?" first. Parameters and
   direction go straight through. The answer from the pump's computer shows in the banner.

If the other computer stops answering (asleep, the app closed, Tailscale down), the window keeps
trying by itself; after 10 s without news the readouts fade and the banner turns orange and says
how long it's been. A window connected to its own pump, or running a column run itself, stays on
it: disconnect or end the run first.

The pump computer's top bar shows which computers are watching. Don't press **Connect** on
the pump itself from a second computer: only one app may talk to the pump (see
[Limitations](#limitations)). See [SECURITY.md](SECURITY.md) for how pairing and the tokens work.

### Enable Remote on a running pump

**Enable Remote** never changes what the pump is doing. If the pump is running from its touchscreen,
the app asks which way it's turning (check the arrow on the pump's screen), then takes it over at
its own flow rate and unit, so it keeps running in Remote Mode. A stopped pump stays stopped.

## Where files go

The app keeps your **data** apart from the code:

- **Error log**: errors, with tracebacks (also from background threads), go to `logs/masterflex_pump.log` in the data folder. An unexpected error is shown in a dialog and the app keeps running instead of closing. A hard crash (e.g. in a driver) leaves a `.fatal.log` next to it.
  The log also has the app's own notes (start-up, updates) and pycomm3's warnings and errors,
  but not pycomm3's routine line for every message to the pump (about 40 a second), so older
  errors aren't pushed out. It keeps three files of 1 MB.
- **Data folder**: `~/SyncThing/MasterFlex Pump` by default (it's created if
  missing). Run logs go in its `Data/` folder: `run_log.csv` (runs you chose to save) and
  `run_log_backup.csv` (every run). To use a different folder, set the environment variable
  `UAKRON_APP_DATA_DIR` to the folder, or `UAKRON_DATA_DIR` to a parent folder (the app then
  uses `MasterFlex Pump` inside it).
- **Settings**: `pump_config.json`, next to the app by default. It's saved in one step, so a
  crash can't leave half a file; if it ever can't be read, the app keeps a copy
  (`pump_config.json.unreadable-<time>`), starts from defaults and says so in the event log. In ⚙ → **Settings Folder** you
  can move it, for example into a synced folder so several computers share the same settings.
  The app then offers to restart, but not while the pump is running or a Time/Volume program is
  in progress (restarting would stop it): stop the pump, then close and reopen the app.
  That choice is stored per computer in `settings_location.json`. The environment variable
  `UAKRON_SETTINGS_DIR` overrides it.
- **Window size and position**: `window_state.json` in the app's folder. It belongs to this
  computer, so it never moves to the synced settings folder (a laptop and a lab PC have different
  screens).

Neither settings nor logs are committed to git.

## Configuration

The app writes `pump_config.json` itself; you don't need to edit it.
[`pump_config.example.json`](pump_config.example.json) shows every key:

| Key | Meaning |
|---|---|
| `ip` | Last pump address |
| `max_rpm` | Maximum drive RPM, used to estimate RPM from flow (default 160) |
| `mode` | 0 = Continuous, 1 = Time, 2 = Volume |
| `direction` | `CW` or `CCW` |
| `unit` | Flow unit, e.g. `mL/min` |
| `flow`, `vol`, `on_time`, `off_time`, `batch` | Last parameter values |
| `notes` | Experiment notes box |
| `auto_log` | Auto-Log Runs ticked (default `false`) |
| `collapsed_sections` | Titles of the sections you closed |
| `use_icons` | Icon buttons instead of text |
| `check_updates_on_start` | Ask GitHub for a newer release at start-up and daily (default `true`) |
| `monitor_order` | Order of the dashboard tiles (right-click a tile to move it) |
| `metadata_tokens` | Metadata fields and their values, in order |
| `metadata_tokens_off` | The tokens that are unticked (kept, not written to the log) |
| `remote_access` | `off` (default), `watch` or `control`: what paired computers may do (⚙ → Sharing) |
| `remote_port` | Port the pump's computer listens on, on its Tailscale address (default 8651) |
| `remote_view` | The computer this window showed last (`name:port`), or empty for this computer's own pump |
| `column_run_ntfy` | ntfy alerts: `enabled`, `click` (run sheet link), `events`, `heartbeat` |

## How it works

`pump_gui.py` is a PyQt6 app. It uses [`pycomm3`](https://github.com/ottowayi/pycomm3) to
send EtherNet/IP explicit messages. A background thread reads the pump's status, runs any
Time/Volume program, and re-sends its control block every 100 ms; the window refreshes from
the latest status on its own 100 ms timer, so a busy window can't delay a stop.

| File | What's in it |
|---|---|
| `pump_gui.py` | The window, connection handling and the comms thread |
| `protocol.py` | The byte maps below: decoding status, packing commands, unit helpers |
| `dispense.py` | Time/Volume programs (dispense, pause, repeat) |
| `runlog.py` | Run log CSV files that keep their columns aligned |
| `updates.py` | Checking GitHub releases and updating a git clone |
| `shortcuts.py` | The desktop icon for macOS, Windows and Linux |
| `settings_location.py` | Where settings live (shared with other lab apps) |
| `single_instance.py` | Only one copy at a time (shared with other lab apps) |
| `diagnostics.py` | Open Log Folder and Copy Diagnostics (shared with other lab apps) |
| `colrun.py` | Column runs: schedules, the visit plan, swaps, stops and the fraction log (no Qt) |
| `scheduler_tab.py` | The column run's sections (Run, Setup, Calendar, Column log) and the swap bar |
| `rail.py` | The sections down the left of the window |
| `simpump.py` | The pretend pump that the address `sim` connects to |
| `discord_notify.py` | Column-run alerts to a Discord webhook (from the Jebao app, on `urllib`) |
| `examples/dry-run-1h/` | A one-hour, four-column dry run to load and follow |

Three things about the REGLO make this different from talking to a PLC:

1. **No normal handshake.** The pump drops the connection if a client asks for its identity
   object or tag list, which `pycomm3`'s `LogixDriver` does when it connects. The app uses a
   small subclass, `PumpDriver`, that skips that step (`_initialize_driver` does nothing).
2. **100 ms watchdog.** In remote mode the pump stops its motor if it doesn't get a control
   packet every few hundred milliseconds. The background thread sends the full 28-byte output
   block every 100 ms while connected.
3. **No tags, only assemblies.** You can't write to a named tag like `Output.Run`. The app
   reads and writes raw CIP assembly objects (class `0x04`, attribute `0x03`):
   instance **100** is the 56-byte input (read), instance **112** the 28-byte output (write).

### Input assembly (instance 100, 56 bytes, read)

| Byte offset | Type | Meaning |
|---|---|---|
| 0–3 | INT32 | Status. Bit 0: status OK, bit 1: pump running, bit 2: dispense running, bit 4: head open, bit 7: remote mode active |
| 4 | BYTE | Dispense mode (0 = continuous, 1 = time, 2 = volume) |
| 5 | BYTE | Tube size code (the Masterflex manual's Table 4 is missing; the app's table is `TUBE_CODES_MM` in `protocol.py`) |
| 6 | BYTE | Flow unit code (Table 3, below) |
| 8–11 | FLOAT | Cumulative volume |
| 24–27 | INT32 | Current batch count |
| 32–35 | FLOAT | Minimum flow rate |
| 36–39 | FLOAT | Current flow rate |
| 40–43 | FLOAT | Maximum flow rate |

### Output assembly (instance 112, 28 bytes, write)

| Byte offset | Type | Meaning |
|---|---|---|
| 0 | BYTE | Control. Bit 0: run (1) / pause (0). Bit 1: stop/reset dispense, bit 2: toggle remote mode, bit 3: clear cumulative volume (these three act on a 1-to-0 transition). Bit 6: direction (1 = CCW, 0 = CW) |
| 4 | BYTE | Dispense mode (0 = continuous, 1 = time, 2 = volume) |
| 6 | BYTE | Flow unit code (0–15, Table 3) |
| 8–11 | FLOAT | Flow rate |
| 12–15 | FLOAT | Dispense volume |
| 16–19 | FLOAT | Dispense on / run time (s) |
| 20–23 | FLOAT | Dispense off / pause time (s) |
| 24–27 | INT32 | Batch total (0 = repeat forever) |

### Flow unit codes (Table 3)

`0: L/S, 1: mL/min, 2: mL/hr, 3: L/min, 4: L/hr, 5: L/day, 6: uL/min, 7: uL/hr, 8: gal/min,
9: gal/hr, 10: gal/day, 11: oz/min, 12: oz/hr, 13: cum/hr, 14: RPM, 15: %`

## Limitations

- **Time and Volume modes are run by the app, not the pump.** The drive didn't reliably accept
  dispense settings over EtherNet/IP, so the app keeps the drive in continuous mode and starts
  and pauses it itself ([`dispense.py`](dispense.py)). It checks every 100 ms, so each dispense
  can run up to about 0.1 s longer than set, and the app must stay open and connected for the
  program to stop. In remote mode the pump also stops on its own if the app goes quiet.
- **If the pump stops answering**, the status along the top shows "No response from pump", the event log
  says why, and the app keeps retrying. It logs again when the pump is back.
- **RPM is an estimate.** The pump doesn't report its speed; the app scales the flow by the
  pump's maximum flow for the fitted tube, reached at the Max Drive RPM set in ⚙ → Hardware.
- **Updates come from GitHub releases** and only work for a git clone with no hand-edited
  files. If a release changes the packages the app needs (`requirements.txt` or
  `pyproject.toml`), the update installs them the same way Setup does. If that install fails,
  can't start or takes more than 15 minutes, the app goes back to the version it had and says
  why. Git never waits for a sign-in it can't show (the app has no console). A built app
  (`.exe`/`.app`) links to the releases page instead.
- **No console window** means errors can't be printed; they go to `logs/masterflex_pump.log` in
  the data folder (and a dialog). ⚙ → App → **Open Log Folder** opens it, and **Copy
  Diagnostics** copies what's needed for a bug report (paste it into a GitHub issue or an
  email). If the app won't open at all, run `Launch_Windows.bat` / `Launch_Mac.command`: they
  check the packages first and say what's missing; `Setup_Windows.bat` / `Setup_Mac.command`
  reinstall them.
- **Nothing happens when you open it?** It's probably already open: only one copy runs at a time,
  and opening it again brings that window forward (it may be minimized or on another desktop).
- **One app per pump.** In remote mode the app re-sends the whole command block every 100 ms, so
  a second app connected to the same pump (on another computer) would fight it and stop the
  pump. To use the pump from another computer, pick the pump's computer in the **Pump** box (that
  computer's app talks to the pump's computer, not to the pump) or use a remote desktop.
- **Sharing needs Tailscale** on both computers, and the pump computer's app open; an alert or a
  command can't reach a computer that's off or asleep.
- **USB is for firmware only.** The REGLO's USB port can't control the pump, and the older
  `masterflex-serial` library for L/S and I/P pumps doesn't work with this series.
- **No security on the pump.** Anyone on the same network can control it. Keep it on a lab
  network you trust (see [SECURITY.md](SECURITY.md)).
- The default data folder assumes a SyncThing layout; set `UAKRON_APP_DATA_DIR` if you don't
  use one.

## Development

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"     # Windows: .venv\Scripts\python ...
pytest                                          # headless, no pump needed
ruff check . && ruff format --check .
python scripts/make_screenshot.py               # regenerate docs/screenshot.png
```

Build a standalone app (`.exe` on Windows, `.app` on macOS, a folder on Linux) into `dist/`:

```bash
pip install -e ".[build]"
python build_app.py
```

**Releasing:** the app's **Check for Updates** offers the newest GitHub *release*, so publish
one for every version people should get. Bump `__version__` in `pump_gui.py` (the only place it lives), move the
"Unreleased" notes in [CHANGELOG.md](CHANGELOG.md) under the new version and date, run the
checks above, then commit, tag (`git tag -a vX.Y.Z -m "Masterflex REGLO Pump Control X.Y.Z"`),
push the commit and the tag, and create the GitHub release from that changelog section with
`gh release create vX.Y.Z --verify-tag`.

## How this was built

Masterflex REGLO Pump Control is written and maintained by Brandon T. McReynolds with the help
of AI coding assistants. Versions before October 2026 were co-developed with Google Gemini in
Antigravity. Later versions were co-developed with Claude (Anthropic); those commits list Claude
as a co-author. Brandon directs the work, reviews and tests the changes, and is responsible for
the project.

## License

[MIT](LICENSE) © 2026 Brandon T. McReynolds. Not affiliated with or endorsed by Masterflex.
