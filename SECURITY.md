# Security policy

## Reporting a vulnerability

Please **don't** open a public issue for security problems. Use GitHub's
"Report a vulnerability" button (Security tab → Advisories) to report privately.
I'll reply within a week.

## Security model

This is a desktop app for a lab bench. It listens on no ports unless you switch on **Sharing**
(below).

- **EtherNet/IP has no authentication.** Anyone who can reach the pump's IP address can
  start, stop or reconfigure it, with this app or any other EtherNet/IP tool. Keep the pump
  on an isolated lab network or a direct cable, never on a network you don't control.
- **Network search** sends a standard EtherNet/IP "List Identity" broadcast on the local
  network and, if no device names itself as a pump, assumes the first device that answers
  is the pump. Check the address before you connect on a shared network.
- **Firmware helper** only copies a file you choose onto a USB drive you choose. It does
  not download or verify firmware; get firmware from Masterflex only.
- **Local files**: settings (`pump_config.json`) and run logs (`Data/run_log*.csv`) are plain
  files on your computer. Run logs can contain your experiment notes and metadata, so treat
  them like lab notebook data. None of them are committed to this repository.

- **Sharing (off by default)** lets your other computers watch the pump, and control it if you
  allow that, from their own copy of the app (`remote_api.py`, `remote_ui.py`, `remote_view.py`).
  - **Where it listens:** only on the computer's Tailscale address (100.x.y.z), port 8651, and it
    refuses any connection that isn't from a Tailscale address or the computer itself. Never
    forward or expose that port to the internet. Traffic is plain HTTP inside the tailnet, which
    Tailscale encrypts.
  - **Pairing:** every request needs `Authorization: Bearer <token>`. A computer gets its own
    256-bit token by sending the 6-digit code shown on the pump's computer (Settings → Sharing →
    Pair a computer), which works for 10 minutes and 5 tries, one computer at a time; wrong codes
    are slowed down. The pump's computer keeps only each token's SHA-256 hash, in
    `paired_computers.json` in its app folder (gitignored, never synced, readable only by you);
    **Unpair** stops a token at once. The other computer keeps its token in
    `remote_credentials.json` in its own app folder (also gitignored and never synced).
  - **Watch or control:** with "watch" every command is refused (403). With "control" a paired
    computer can do what the listed buttons do on the pump's computer, nothing else: no settings,
    files, updates or code. Each command is checked (numbers, ranges, the run's state) and done
    through the same methods as the buttons, and logged with the computer's name. That includes
    editing a running column run's swaps and fraction-log notes, and starting or ending a run; a
    run's set-up can't be changed from another computer. Requests are at most 64 KB and logged
    without the token. Text from the other computer is shown as plain text, never as markup.
  - **What it sends:** the pump's readouts and parameters, the event log, the newest 200 rows of
    the run history (with their metadata tokens and notes) and the column run, to paired computers
    only.
- **Phone alerts** send times, column numbers and cartridge IDs to Discord and ntfy. Anyone who
  knows an ntfy topic can read it, so the app makes long random topics. The webhook, topic and
  heartbeat URL live in `secrets.json` (gitignored) and are blanked from error messages.

Things that count as security issues here: the app sending commands you didn't ask for,
writing outside its data and settings folders, or exposing anything to the network beyond
the pump connection, the discovery broadcast, the alerts and the Sharing server described above.
