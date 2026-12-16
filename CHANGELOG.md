# Changelog

All notable changes to Masterflex REGLO Pump Control. The format follows
[Keep a Changelog](https://keepachangelog.com/), and versions follow
[Semantic Versioning](https://semver.org/): new features bump the middle number, fixes bump
the last, and changes that break existing settings or workflows bump the first.

## [Unreleased]

## [2.7.0] - 2026-12-15

For swaps that happened at another time than the buttons were pressed.

### Added
- **Fix swap time…** (Column log): click a cartridge that went on in a swap and set when the old
  cartridges really came off and the new ones went on. Both rows change, for every column in that
  swap or only the ones ticked, and each gets a note with the times first recorded. Logged as an
  edit with who did it. The pump counter at each end stays as it was read.
- **Swapped earlier…** in the swap bar, beside Start swap: the cartridges were changed without
  pressing Start swap and Done. Type when, and the visit is recorded as done at those times without
  touching the pump. If anything doesn't fit, nothing changes.
- Both work from a paired computer with Sharing set to control (`run.fix_swap_time`,
  `run.swapped_earlier`).

## [2.6.0] - 2026-12-14

### Added
- **Metadata tokens can be ticked or unticked**: only ticked tokens are stamped on the run log's
  START and END rows. Unticked ones keep their value for later. Saved per computer
  (`metadata_tokens_off`).

### Changed
- The computer-to-computer part is now called **Sharing** (⚙ Settings → Sharing), so "Remote" only
  means the pump's own Remote Mode. The event log says "From MacBook: Stop the pump." and the top
  bar "Watching: MacBook". The settings keys (`remote_access`, `remote_port`) are unchanged.
- A new install starts without a Flow rate token: every log row has the setpoint in its Flow Rate
  column already.

## [2.5.0] - 2026-12-14

One window for every computer: pick which computer's pump it shows.

### Added
- **Pump** box in the top bar: *This computer*, or a paired computer. Picked, the whole window
  (Control, Event log, run history, Run, Setup, Calendar, Column log) shows that computer's pump
  and column run, in the same layout, and its buttons act there. Settings and Notes stay this
  computer's own. The window opens on the computer it showed last time. *Pair another
  computer…* in the same box pairs with a code. This replaces the separate Remote window.
- From another computer: Apply Parameters (all the boxes, unit and mode too), Enable/Disable
  Remote, Reset volume and batch, Start run, End run, New run, and the Calendar's Move, Drop and
  Add swap, and notes and bottle masses typed in the Column log. Set-up stays view-only there.
- The link to the other computer keeps trying by itself (after 1, 2, 3, 5, 10, then every 15 s,
  and at once after this computer wakes from sleep) and catches up on the log. When nothing has
  come for 10 s, the readouts fade and an orange banner says how long and why.

### Changed
- **Enable Remote** never changes what the pump is doing. On a pump running from its touchscreen it
  asks which way the pump turns, then keeps it running at its own flow rate and unit under the
  app's control; on a stopped pump it makes sure the app isn't asking it to run first.
- In Local Mode the app puts the flow unit and direction into what it sends at once (the pump
  ignores them there). Before, after connecting to a running pump they waited until it stopped,
  so switching it to Remote Mode meanwhile could stop it, run it far too fast or reverse it.
- From another computer only Start, Stop, the mode switch, Reset volume and the run steps ask
  "Are you sure?"; parameters and direction go straight through.
- The status labels in the top bar are spread across it, in three columns.
- Other computers get the run and the run history only when they change.

## [2.4.0] - 2026-12-13

The layout, second round.

### Changed
- **Control** is one section with the connection, mode and direction, and parameters (each can be
  folded); 2.3.0's Connect, Controls and Parameters open it.
- The **run history** is under the readouts, with the log buttons and Auto-Log; the **event log**
  is the Event log section.
- **Settings** is a section below Notes instead of a separate window, with an **Alerts** tab for
  the phone alerts (moved from the column run's Setup). The top bar's button always says
  **⚙ Settings**, and opens and closes it.
- The pump's status (connection, status OK, running, mode, tube), who is watching and the version
  are along the top beside Start and Remote; there is no status bar along the bottom.
- **Notes**: the metadata tokens come first and take the room, with the notes under them.
- The window's minimum width now fits the top bar and the panel as the theme draws them.

## [2.3.0] - 2026-12-13

The layout release: one window with its sections down the left, as in Balance Streamer.

### Changed
- **Sections down the left** instead of the Pump and Scheduler tabs: Connect, Controls,
  Parameters, Run log and Notes for the pump, then Run, Setup, Calendar and Column log for a
  column run. A section opens in a panel beside the readouts and the event log; clicking it again
  (or ×) closes the panel. The panel keeps a width for the pump's sections and one for the column
  run's, and the app opens with the section that was open last time (Run while a column run is
  going, at first).
- The readouts and the event log are always on screen; the run history moved to Run log, with the
  log file buttons and Auto-Log.
- A dot on **Run** while a swap is due or a column run's alarm is on.
- Readout tiles switch to two across and smaller text sooner, so they fit beside a wide panel.

### Fixed
- The swap bar's text no longer sits in a dark box on the dark theme.

## [2.2.0] - 2026-12-13

The remote release: watch and control the pump from your other computers, phone alerts through
ntfy with a morning summary and a heartbeat, and the C2612 v15 plan loaded as it is.

### Added
- **Remote** (⚙ Settings → Remote, and **Remote…** in the Connection box): another computer's
  copy of the app connects to the pump computer's app over Tailscale, shows its pump, alarms,
  swap bar, columns, run events and event log, and (when that computer allows control) sends
  Start, Stop, flow, direction, a swap's Start, Done and Cancel, Swap now, Pause for…, Resume
  pump, Silence alarm and bottle masses. The pump's computer does each through its own buttons
  and logs it with the other computer's name; it stays the only one talking to the pump. Off by
  default; pairing with a 6-digit code; listens on the Tailscale address only. See SECURITY.md.
- **ntfy phone alerts** beside Discord (Setup page): the same events with priorities (a swap not
  done and a stop are the loudest), a run sheet link to open on tap, **Make a topic**, and alerts
  kept while the network is down and sent late. **Send test alert** goes to both.
- **Morning summary** at 07:00 (or when the app opens before 10:00): the day's visits, to ntfy
  and Discord. If it hasn't arrived by 07:15, the app or the PC is down.
- **Heartbeat**: the app pings a Healthchecks.io check every 5 minutes while it's open.
- **Who is on duty**: alerts start with the name from `Settings/duty_rota.csv` (start, end, name).
- **Plans with one row per cartridge** (`v15_cartridges.csv`): **Load plan CSVs…** gives each
  column its schedule, the plan's cartridge IDs, and its back-ups in "Put on"; it says when a
  planned cartridge takes more than the cartridge limit.

### Changed
- A fraction that takes one cartridge has no letter in its ID (`C2612-3-P05`, as on the v15
  labels); fractions with more keep A, B, C.
- The pump address box no longer shows a made-up address as its placeholder.
- A warning from a remote command is sent back to the other computer instead of opening a box on
  the pump's computer.

## [2.1.0] - 2026-12-09

The plan-v6 release: the Scheduler follows the first run's plan files as they are now (three
schedules and a swap list), and adds what the run's SOP asks of the app: the SOP's cartridge IDs,
outflow bottle masses at every swap, pauses that aren't swaps, and phone alerts.

### Added
- **Load plan CSVs…** loads the schedule CSVs and the swap list (`fraction_plan_swaps.csv`)
  together. The swap list's cartridge changes are used as they are, and its swaps are checked
  against the schedules (a list from another run of `fraction_plan.py` is reported). Schedules
  can give times in minutes (`start_min`, `end_min`) and a `cartridges` count per fraction.
- **Cartridge IDs** as the SOP labels them (`C2612-3-P05A`) from a new **Run ID**, shown in the
  swap bar ("Put on: …"), the calendar and the fraction log. A cartridge keeps the ID it went on
  with if its fraction is renamed later.
- **Outflow bottle masses** after each swap, typed in the swap bar (and the mass after emptying):
  the fraction log gets each cartridge's volume from its bottle, corrected for the minutes the
  pump ran between the cartridge's end and the weighing. Masses can also be typed in the log.
- **Pause for…**: a planned pause that isn't a swap (tightening a fitting, clearing an air
  bubble, moving the inlet lines to another container), logged, with no alarm, and resumed by itself after 5 min.
- **Phone alerts (Discord)** on the Setup page: swap due soon, due, and a reminder every 15 min
  while it isn't done; a stop that isn't a swap; Done not pressed; the alarm clearing; the run
  starting, a column finishing and the run ending. Only the person or role you set is pinged.
  The webhook URL is kept in `secrets.json`. **Send test alert** checks it.
- **Time zero ahead**: up to two hours, from the inlet line's volume and the flow, as the SOP sets it.
- `examples/dry-run-1h/`: a one-hour, four-column dry run (schedules and a swap list in minutes).

### Changed
- **Cartridge changes follow the SOP** when there's no swap list: the fraction is split evenly
  over the cartridges it needs and each change goes at the swap time nearest the split, instead
  of as late as possible. For the first run's plan this gives the plan's 31 pauses exactly. The
  staffed hours keep changes off the night where a fraction can take up to two more cartridges.
- The cartridge limit is 1,000 mL by default (the SOP's 1 L per cartridge), was 250 mL.
- New set-ups number their columns 1 to 4, as the SOP does.

## [2.0.0] - 2026-12-08

The column-run release: a Scheduler tab that plans and follows a run of several columns on one
pump for days or weeks, with cartridge swaps, a fraction log and an alarm for every stop that
isn't a swap. Before the first long run, do the bench test in `docs/column-run-bench-test.md`.

### Added
- **Scheduler tab for column runs**: several columns on one pump for days or weeks, each with its
  own fraction schedule loaded from CSV.
  - A calendar of every visit before and during the run, with nights and weekends flagged.
    Fractions that would put more than the cartridge limit (250 mL by default) through one
    cartridge get cartridge changes inside them, at visits already planned where possible and
    otherwise no later than the end of the staffed hours (08:00 to 20:00 by default).
  - An orange swap bar above the tabs: a warning 15 min before each visit and again when it's
    due (sound and taskbar flash), **Start swap** (pauses the pump in remote mode) and **Done**.
    If Done isn't pressed within 5 min, the pump runs again by itself and the log says so.
  - An alarm for every stop that isn't a swap (head open, fault, no answer, pump stopped), with
    a sound every 15 s, **Silence** and **Resume pump**. An open head is never resumed.
  - A fraction log, one row per cartridge per column, with times, minutes paused, estimated
    volume, the pump's volume counter, bed volumes, who swapped and notes, saved as
    `fraction_log.csv` with `events.jsonl`, `calendar.csv` and `run.json` in
    `Data/Column runs/<run>/`.
  - The run survives closing the app and restarting the computer, and reports how long nobody
    was watching. In remote mode the pump is started again after a link drop or an app restart
    (a Setup option).
  - Swaps can be moved, dropped or added during the run.
- **`sim` as the pump address** connects to a pretend pump, to try the app without one.
- `docs/column-run-bench-test.md`: what to test on the pump before a long run.

### Changed
- While a column run is going, the app refuses to change the mode, direction or flow unit, and
  won't update or restart. It asks before closing or disconnecting.

## [1.4.1] - 2026-11-21

### Changed
- The data folder is now the app's own SyncThing folder, `~/SyncThing/MasterFlex Pump`, instead of
  `MasterFlex Pump` inside the shared `~/SyncThing/UAkron Playground` folder (retired in November 2026).
  A computer that has only the old folder keeps using it until SyncThing brings the new one.
  `UAKRON_DATA_DIR` (the folder that holds the app's data folder) now defaults to `~/SyncThing`.

### Fixed
- **The pump now gets the flow unit and direction the app shows.** They were only sent when
  you changed them, so after every start the pump was sent unit code 0 and clockwise, whatever
  the screen said (mL/min and counter-clockwise by default). Now both are sent as soon as the
  pump answers after connecting. If the pump is already running from its touchscreen, the app
  waits until it stops, so connecting never reverses or rescales a running pump.
  **After updating, check a short run:** if you had set up the tubing for the direction the pump
  actually turned, it may now turn the other way. Pick the direction you want in the app.


## [1.4.0] - 2026-11-04

A reworked window: safer controls, all the readouts on screen at once, and a layout that works
on a laptop and at the window's minimum size. Tested with a simulated pump; try a short run on
the pump before relying on it for an experiment.

### Added
- **A red warning banner** across the top when the pump head is open, the pump reports a fault
  (Status OK: NO) or the pump stops answering.
- **Esc stops the pump** (and any Time/Volume program) at any time.
- **Whole-program estimate** in Time and Volume mode, updated as you type: how long each
  dispense takes (Volume) or how much it pumps (Time), and the whole program with its pauses.
- **Remembered between sessions**: Auto-Log Runs (it was off again at every start), which
  sections you closed, and where you put the dividers between the panels.
- Right-click a dashboard tile to move it earlier or later.

### Changed
- **Pump controls are greyed out until you're connected** (Start, Enable Remote, the Reset
  buttons). Start without a connection says so instead of logging "Command: START". Apply
  Parameters still checks the values and says they're sent when you connect.
- **Changing the mode, direction or flow unit while the pump runs asks first.** Say no and the
  old choice comes back with the pump still running. When the pump is stopped, nothing is asked.
- **Reset Vol asks first, and isn't allowed during a run** (the run's logged volume is counted
  from that counter).
- **Start / Stop is the first and largest button.**
- **The readouts are tiles in a grid** (three across, two when narrow), so flow, volume, run
  time, RPM and batch all show without scrolling. Reset sits beside its value.
- **New layout**: the left panel is resizable instead of a fixed 450 px, the run history and
  event log sit side by side, notes and tokens share one row, and the status indicators are in
  the window's status bar. The large "MasterFlex Controller" heading is gone, and the pump
  address and Search button share a row, so the left panel fits a 768 px screen.
- **Run history is a table** (Date/Time, Event, Mode, Flow, In CSV, Details). Rows not yet in
  run_log.csv are grey italics instead of red, which looked like an error.
- **The event log shows the time** on every line, and the mode by name ("Mode set to: Time").
- **Parameter boxes take numbers only**, and labels carry their units ("Dispense Volume (mL)",
  "On Time (s)", "Batch Total (0 = repeat)").
- **Direction is a Clockwise / Counter-clockwise choice** instead of a "Direction (CCW)" checkbox.
- Removing a metadata token asks first and names the value that would be lost.
- Settings window: no longer floats over other apps; Max Drive RPM is saved as you change it (no
  Save Settings button) and says what it's for; the duplicate Open CSV Log button is gone.
- The search button reads "🔍 Search"; the ⚙ button's tooltip says Settings.

### Fixed
- At 800 × 600 (the smallest the window goes) the panels overlapped and cut off text.
- Messages containing `<` or `&` could garble the event log.


## [1.3.0] - 2026-10-28

### Added
- **Only one copy at a time.** Two copies of the app controlling the same pump would both send
  it commands every 100 ms, so one could keep starting the pump while the other stops it.
  Opening the app while it's already open now brings the open window to the front instead.
  Restart, Update and Restart, and changing the settings folder hand over to the new copy
  cleanly.
- **Open Log Folder and Copy Diagnostics** in ⚙ → App. Copy Diagnostics copies the version,
  system details, the app's folders, whether the pump is connected, the pump model (if Search
  Network found it) and the end of the error log, ready to paste into a GitHub issue or an
  email. The pump's IP address, its network name and the computer's name are left out.
- **Check for updates when the app starts**: a new option in ⚙ → App (on by default). Turn it
  off and the app only checks when you click Check for Updates.
- **The window remembers its size and position** (and whether it was maximized) on each
  computer. This is kept in `window_state.json` in the app's folder, not in the synced
  settings, so a laptop and a lab PC each keep their own.

### Changed
- **The launchers set the app up the first time.** Double-click `Launch_Windows.bat` or
  `Launch_Mac.command` on a new computer and it creates the `.venv` and installs what the app
  needs (a minute or two), then starts the app. If something goes wrong, the window stays open
  and says what happened. The `Setup_*` scripts are now only needed to repair or reinstall.
- **Updates reinstall the app's packages when a release changes `pyproject.toml` too**, not
  only `requirements.txt`, and install them the same way the Setup scripts do.

### Fixed
- **The error log keeps older errors.** The pump library wrote a line for every message to the
  pump (about 40 a second), so the log only reached back about ten minutes and Copy
  Diagnostics showed nothing but those lines. They're left out now; the library's warnings and
  errors still go in.
- **A failed update always goes back to the version you had.** Before, if installing the new
  packages took more than 15 minutes or couldn't start, the app was left half-updated and the
  Check for Updates button stayed greyed out. Now any failure after the download puts the app
  back as it was, says why, and the button works again. Git also no longer waits for a sign-in
  window that can't appear.
- **Changing the settings folder no longer restarts the app while the pump is running** or a
  Time/Volume program is in progress (restarting would stop it). The app says so instead, like
  Update does; stop the pump, then close and reopen the app.

## [1.2.0] - 2026-10-17

Shows when it's out of date, keeps its desktop icon current, runs without a console window,
logs errors, and measures Time/Volume dispenses more accurately.

### Added
- **Version shown bottom right.** It turns orange with "Update available: vX" when GitHub has a
  newer release (checked at launch and daily), and the event log mentions it once. Click it to
  open ⚙ → App.
- **Desktop icon made for you**: the first time the app runs on a computer it adds a
  "Masterflex Pump" icon with the pump logo, and refreshes it when the icon image, the app's
  folder or its Python changes (for example after an update). Delete it and it stays deleted;
  ⚙ → App adds it back.
- **Error log**: errors, with tracebacks (also from background threads), go to `logs/masterflex_pump.log`
  in the data folder. An unexpected error is shown in a dialog and the app keeps running instead of closing,
  so a running program isn't cut off.
- `Setup_Windows.bat` / `Setup_Mac.command`: one double-click creates the `.venv` and installs everything.
- Dependabot keeps the GitHub Actions and Python dependencies up to date.

### Changed
- **No console or Terminal window.** The Windows launcher starts the app without a console; the
  Mac launcher starts it and closes its Terminal window. The desktop icons never open one. If
  packages are missing, the launchers say so and point to the Setup scripts.

### Fixed
- **Time and Volume dispenses ran over by up to one extra poll interval** (about 0.1 s of flow,
  more on Windows and on slow machines). Each dispense was counted from the first status reading
  that showed the pump running, so whatever it pumped between the run command and that reading
  wasn't counted. Dispenses are now measured from the run command; the only overshoot left is
  that a stop can only be sent at a poll (at most one poll interval of flow).
- **The automatic connect at launch could disconnect you**: if you clicked Connect within the
  first 2 seconds, the timer then toggled the connection off again, stopping the pump and any
  running program. It now only connects, and does nothing if you're already connected.
- The end-to-end dispensing test failed intermittently on Windows and macOS CI because of both
  bugs above (and a pump address saved by an earlier test). It now checks each dispense against
  the measured poll gaps instead of a fixed limit.

## [1.1.0] - 2026-10-15

Safer pump control, working Time mode, one-click updates and a desktop icon. These changes
were tested with a simulated pump (including real threads); check a short Time and Volume
run on your pump before relying on them for an experiment.

### Fixed
- **Time mode works.** It used to run until stopped; now it runs for On Time seconds.
- **Off/Interval and Batch Total are honoured** in Time and Volume modes: dispense, pause,
  repeat (Batch Total 0 = until stopped). The Batch tile shows progress, e.g. "2/5".
- **Communication problems are reported.** If the pump stops answering or rejects a command,
  the event log says so once, the status bar shows "No response from pump", and the app logs
  again when the pump is back. The dashboard no longer acts on stale data in the meantime.
- **Stops don't depend on the window.** Time/Volume programs run in the communication thread,
  so a busy or frozen window can't delay a stop.
- **Disconnect and closing the app stop a running pump** first, and log the end of the run
  (before, no END row was written).
- **A program won't restart a pump you stopped on its touchscreen**, and gives up with a
  message if the pump doesn't start within 5 s (e.g. not in remote mode).
- **Connecting no longer freezes the window** while a missing pump times out, including the
  automatic connect at launch.
- **RPM tile** showed the flow number; it now estimates speed from the pump's own maximum
  flow, and is labelled "RPM (est.)".
- **"Calc. Time"** was always labelled "min", even for /hr, /s and /day units. It's replaced by
  **Run Time** (and "Last Run" when stopped), plus the time left in a dispense.
- **Run log columns no longer shift** when metadata tokens are added, removed or reordered;
  older files with extra values keep them as "Extra" columns.
- **Deleting runs** asks first, keeps the previous backup file as `.bak`, and no longer reverses
  the backup file's order.
- **Settings** are saved in one step, and an unreadable settings file is kept and reported
  instead of silently replaced with defaults.
- "System & Hardware" showed as "System_Hardware".

### Added
- **⚙ → App tab**: **Check for Updates** (updates a git clone to the latest GitHub release,
  reinstalls dependencies if needed, then restarts) and a **desktop icon** button: a
  "Masterflex Pump" app on macOS, a shortcut on Windows, a menu entry on Linux.
- Head-open warning in the status bar.
- `masterflex-reglo` command after `pip install -e .`.
- macOS (`.icns`) and multi-size Windows (`.ico`) icons in `assets/`; built apps include them.

### Changed
- Time and Volume modes refuse to start with an On Time or volume of 0 (Volume mode with 0
  used to run until stopped). Apply refuses flows of 0 or below, flows outside the pump's
  calibrated range, and negative times, volumes or batch counts.
- **The Restart buttons are gone** (top bar and Settings). The app still restarts itself after
  an update or a settings-folder change.
- The Remote Mode label is light blue, readable on the dark theme.
- `build_app.py` no longer runs pip by itself; install with `pip install -e ".[build]"`.
- Code split into `protocol.py`, `dispense.py`, `runlog.py`, `updates.py` and `shortcuts.py`,
  each with tests. Importing `pump_gui` no longer changes directory or creates folders.

## [1.0.0] - 2026-10-14

First tracked release. The app has been in lab use since June 2026; this release adds
documentation, tests and CI around it without changing what it does.
Earlier versions were co-developed with Google Gemini in Antigravity; development continues
with Claude (Anthropic).

### Features in this release
- Connect to a REGLO pump with Advanced Connectivity over EtherNet/IP by IP address or network
  search, with the identity handshake skipped and the 100 ms watchdog kept fed.
- Live dashboard (flow rate, cumulative volume, estimated time and RPM, batch, status, remote
  mode, tube size) with tiles you can reorder.
- Continuous and Volume modes; Volume mode stops the pump in software at the target volume and
  shows an estimated run time.
- Run history with Auto-Log to CSV, manual save/delete of runs, experiment notes and custom
  metadata tokens in every log row.
- Settings remembered between sessions, with an optional shared settings folder.
- Firmware USB helper, collapsible panels, icon or text buttons, and Windows/macOS launchers.

### Added
- README rewritten for newcomers: screenshot, features, setup per OS, file locations,
  configuration, how the protocol works, limitations, development and release steps, and how
  the app was built.
- `pump_config.example.json`, `SECURITY.md`, `.gitattributes` and this changelog.
- `pyproject.toml` with minimum dependency versions and a single version number
  (`pump_gui.__version__`).
- Headless tests and GitHub Actions CI (Windows, Linux and macOS; Python 3.11–3.13) with a
  full-history secret scan.
- `scripts/make_screenshot.py` to regenerate the README screenshot with sample data.

### Changed
- Code formatted and linted with ruff (no behaviour change).
- Old screenshots that showed real experiment details were replaced.

### Known issues
- Time mode likely runs continuously, Off/Interval and Batch Total are ignored, and
  communication errors are not logged (all fixed in the next release).
