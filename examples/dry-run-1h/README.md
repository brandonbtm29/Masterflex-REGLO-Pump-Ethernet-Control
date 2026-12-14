# One-hour dry run (four columns, DI water)

A rehearsal of a column run, compressed into an hour: the same kinds of visits as the first run's
plan, five to fifteen minutes apart, to try every part of a column run with DI water before the
real run.

| File | What it is |
|---|---|
| `dry_run_carbons.csv` | Columns 1 and 2: C01 0-5 min, C02 5-20 (two cartridges), C03 20-30, C04 30-60 (two) |
| `dry_run_iPP_gel.csv` | Column 3: P01 to P05, five minutes each, then P05 20-30 min |
| `dry_run_sPS_gel.csv` | Column 4: S01 0-5 min, S02 5-15 (two cartridges), S03 15-20, S04 20-30 |
| `dry_run_swaps.csv` | The swap list: the cartridge changes at 10 and 45 min, and every swap |

Visits fall at 5, 10, 15, 20, 30, 45 and 60 min after time zero. The gels end at 30 min, the
carbons at 60 min, and the run ends by itself after the last swap.

## Set-up

1. Connect, **Enable Remote**, Continuous mode, 0.40 mL/min (the plan's flow), **Apply Parameters**, **Start**.
2. Setup (left side, under Column run): run name `Dry run`, Run ID `DRY1`. **Load plan CSVs…** and pick all four
   files in this folder. Columns 1 and 2 on `dry_run_carbons`, 3 on `dry_run_iPP_gel`, 4 on
   `dry_run_sPS_gel` (channels 1 to 4, 0.40 mL/min, 3.93 mL).
3. Warn **2 min** before, resume a swap after **2 min**, staffed hours **0 to 24**. Switch on the
   bottle masses and, if you use them, the Discord alerts (**Send test alert**).
4. Calendar should show seven visits.

## During the hour (minutes after time zero)

| When | What to do | What the app should do |
|---|---|---|
| Start | **Start run…**, inlet line volume 0.8 mL, the empty bottles' masses | "time zero in 2 min" |
| 3 | Look at the bar | "Swap due at", the cartridge IDs to put on; Discord |
| 5 | **Start swap**, **Done**, weigh four bottles, **Save masses** | Pump pauses and runs again |
| 10 | Same; empty bottle 3 after weighing and type its new mass | Two cartridge changes (S02B, C02B) |
| 15 | **Start swap** and don't press Done | Resumes by itself at 17 min, alarm sound, Discord ping |
| 20 | A normal swap, all four columns | |
| 23 | Open the pump head, close it, **Resume pump** | Red alarm at once, Discord ping; never restarts by itself |
| 26 | **Pause for…** "Tighten a fitting", touch a fitting, **Resume** | No alarm |
| 30 | Swap: the gels end (take lines 3 and 4 out or clamp them) | Columns 3 and 4 finished |
| 34 | Close the app (Close anyway), wait 1 to 2 min, open it again | Says how long nobody watched; starts the pump again |
| 40 | Pull the pump's network cable for about 40 s, plug it back | "No answer" alarm after 20 s; pump started again |
| 45 | Swap: the carbons' cartridge change (C04B) | |
| 50 | Calendar → **Add swap…** at time zero + 55 min, columns 1 and 2 | Visits at 55 and 60 min |
| 55 | Swap: C04a to C04b | |
| 60 | Last swap, weigh the last two bottles, stop the pump | The run ends by itself |

Afterwards, open `fraction_log.csv` from Column log: 24 rows with IDs `DRY1-…`, and each
cartridge's bottle volume close to its estimated volume.
