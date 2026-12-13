# Masterflex REGLO Pump Controller

PyQt6 GUI that controls a Masterflex REGLO digital pump over EtherNet/IP using `pycomm3`. Part of the UAkron lab app family (shared conventions in `../CLAUDE.md` when the repos are cloned side by side). GitHub: `brandonbtm29/Masterflex-REGLO-Pump-Ethernet-Control`.

Machine-specific notes (clone paths, machine names) go in `CLAUDE.local.md`, which is gitignored. Never put personal paths, machine names or emails in this file: the repo is public.

## Run / build / check
- `python -m venv .venv`, then `pip install -e ".[dev]"` (or `pip install -r requirements.txt` to just run it)
- Run: `python pump_gui.py`, or the `Launch_Windows.bat` / `Launch_Mac.command` launchers (they use `.venv`, and create it the first time like the `Setup_*` repair scripts). Build: `python build_app.py` → `dist/`
- Before committing: `ruff check . && ruff format --check . && pytest` (tests run headless with `QT_QPA_PLATFORM=offscreen`; no pump needed)
- Version lives only in `pump_gui.py` (`__version__`). Release steps are in README "Development"; update `CHANGELOG.md`.

## Read README.md "How it works" before changing comms code
- `PumpDriver` subclasses `pycomm3.LogixDriver` and overrides `_initialize_driver` with `pass`. The pump crashes if the normal identity/tag-list handshake runs.
- 100 ms watchdog: in Remote Control mode the full 28-byte output array must be re-sent about every 100 ms (`poll_pump_data` thread), or the motor stops.
- Use raw CIP assembly messaging (class 0x04, attribute 0x03): instance **100** = 56-byte input (read), instance **112** = 28-byte output (write). Tag writes are not supported. Byte maps are in the README.

## Code map
- `pump_gui.py` (~2,500 lines): `TileGrid` (dashboard tiles), `SettingsDialog` (tabs Hardware / App / Firmware / Documentation), `MasterflexPumpGUI(QMainWindow)`, `main()`. Importing it has no side effects; `main()` makes folders and `chdir`s.
- Comms thread: `poll_pump_data` → `_poll_once` = `_read_input`, `_send_setup_if_pending` (after a connect: the screen's flow unit and direction, once the pump isn't moving), `_run_program` (ticks the Time/Volume program), `_send_output`. Failures go through `_report_comm` → `link_state_signal`. `output_data` and `self.dispense` are shared with the UI thread under `ctrl_lock`; always change output bits with `proto.set_bit` inside that lock. Connect runs in a thread (`connect_result_signal`); `disconnect()` sends Stop and logs END first.
- Column runs: `colrun.py` (no Qt: schedules from CSV, `plan_changes` = fraction swaps + cartridge changes worked in whole minutes, `Run` = state, swaps, pauses, edits, fraction log, save/load) and `scheduler_tab.py` (`SchedulerTab`: Run / Setup / Calendar / Log pages, the `SwapBar` the main window puts above its `tabs`, a 1 s `tick()` that feeds the pump status to `Run.observe`). Tests drive it with a fake clock (`tab.clock`). The run lives in `Data/Column runs/<run>/`; `config_data["column_run_active"]` points at it and `["column_run_draft"]` holds the set-up before Start. `simpump.py` is the pretend pump that the address `sim` connects to. Cartridge changes: `_planned_points` (the swap list's `Fraction.changes`, else the SOP's even split at the nearest swap time of day) then `_fill` (the limit's backstop). `discord_notify.py` sends the alerts (stdlib `urllib`, webhook in `secrets.json`); `examples/dry-run-1h/` is the one-hour rehearsal, simulated end to end in `test_the_one_hour_dry_run`.
- `busy_reason()` (a column run going, the pump running or a Time/Volume program active) blocks Check for Updates and every restart: `cmd_restart_app` refuses while it's set. `main()` calls `quiet_chatty_loggers()` after `crash_log.setup()`: pycomm3 logs each generic message at INFO (~40 lines/s), so it's held at WARNING.
- `protocol.py` byte maps and unit helpers; `dispense.py` Time/Volume programs (the drive always stays in continuous mode, byte 4 = 0, because it locks up when switched over EtherNet/IP); `runlog.py` CSV logs keyed by column name; `updates.py` GitHub releases + git fast-forward; `shortcuts.py` desktop icon per OS; `settings_location.py` is shared (identical copy in every UAkron repo, excluded from ruff).
- Also shared byte-for-byte (never edit them here): `crash_log.py`, `single_instance.py` (one copy at a time; `main()` takes the lock, `cmd_restart_app` releases it before relaunching) and `diagnostics.py` (⚙ → App → Open Log Folder / Copy Diagnostics; `pump_gui.hide_network_details` strips the pump's address and host names on top of its redaction). Window geometry goes in the gitignored, machine-local `window_state.json` in the app folder, not the settings folder.
- UI rules: pump controls are greyed out while disconnected (`update_control_states`); a change that stops the pump while it's busy goes through `busy_change_ok` (asks via `_confirm`); urgent problems go in the red `alarm_banner` (`refresh_alarm`). Tests: the window fixture's `_confirm` fails the test, so a test that expects a question must replace it.
- Icons in `assets/` (`pump.png` window, `pump.ico` Windows, `pump.icns` macOS). Tests use `FakePump` and the `connected` fixture from `tests/conftest.py`; no pump needed.

## Where code and data live
- **Code** (this repo) is cloned outside SyncThing and syncs through GitHub only.
- **Instrument data** stays in the SyncThing data folder, `~/SyncThing/MasterFlex Pump/` by default. Never copy data into the repo, and never commit the settings files listed below.
- **How it works:** at startup the app `chdir`s into its data folder (`DATA_DIR`, override with `UAKRON_APP_DATA_DIR` or `UAKRON_DATA_DIR`). Every relative data path therefore resolves inside SyncThing. Run logs are `Data/run_log.csv` and `Data/run_log_backup.csv` there (`RUN_LOG`, `RUN_LOG_BACKUP`). Files that ship with the code (the icon) must be loaded via `script_dir`, never by bare relative name.
- **Settings folder:** `pump_config.json` is read from `CONFIG_DIR`, resolved by `settings_location.py`. Default: this repo folder (gitignored), so a fresh clone starts from the app's defaults. The per-machine pointer `settings_location.json` (gitignored), set from the app's "Settings Folder" box, can move it; a relative path is relative to the data folder (e.g. `Settings`). `UAKRON_SETTINGS_DIR` overrides the pointer. `pump_config.example.json` documents the keys.
- Tests and `scripts/make_screenshot.py` point both env vars at a temp folder so they never touch real data or settings.

## Commits
One concern per commit. End every commit with a `Co-Authored-By:` trailer for the assistant that did the work. Use the GitHub noreply address as the author email (set per repo).
