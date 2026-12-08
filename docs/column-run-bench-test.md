# Column run: bench test before day 0

A long column run depends on two things the app can't know by itself: what the REGLO does when
the app or the network goes away, and what its volume counter really counts. Test them once,
with the tubing in a beaker of water (not on the columns), before the run starts. It takes about
an hour and a half, most of it waiting.

Set-up for every step: the app open on the computer that will run the column run, connected to
the pump, **Continuous** mode, flow **0.25 mL/min** (Pump tab → Apply Parameters).

To try the Scheduler first without the pump, type `sim` as the pump address: a pretend pump
answers like the REGLO.

## 1. Can the app watch the pump in local mode?

1. Press **Disable Remote** (or switch to local mode at the touchscreen). Start the pump at its
   touchscreen.
2. Does the app's status bar say *Pump Running*, and does **Cum. Volume** go up?
3. Stop it at the touchscreen. Does the app show *Pump Stopped* within a second or two?

If yes, the app can be the watcher while the pump runs by itself.

## 2. What a dropped link does

Unplug the pump's Ethernet cable for 1 s, then 10 s, then 5 min (plug it back in between).
Do it twice: once in local mode (pump started at the touchscreen), once in remote mode (started
from the app).

| | Local mode | Remote mode |
|---|---|---|
| Pump keeps running during a 1 s drop? | | |
| ... a 10 s drop? | | |
| ... a 5 min drop? | | |
| After the cable is back, does it run again without anyone touching it? | | |
| How long until the app says *Communication restored*? | | |

The app (2.0) starts the pump again by itself in remote mode when the link comes back during a
column run (Setup → *start the pump again by itself*). Check that this happens.

## 3. Switching mode while it runs

1. With the pump running in remote mode, press **Disable Remote**. Does the motor keep running?
2. With the pump running in local mode (from the touchscreen), press **Enable Remote**. Does it keep
   running, or stop until the app sends Start?

## 4. The volume counter

1. Put one channel's outlet in a tared, covered beaker on a balance. Run 30 min.
2. Compare the app's **Cum. Volume** change with the mass collected (÷ 0.998 g/mL).
   - About the same: the counter counts **one channel**.
   - About 4 times more: it counts **all channels** (and the fraction log's counter change is
     for the whole head).
3. Pause 5 min (Stop), then run again. Does the counter carry on from where it was?
4. Switch the pump off at the switch for a minute, then on. Does the counter keep its value or go to 0?

## 5. Power cut

With the pump running (remote mode, then local mode), switch it off at the wall for a minute,
then on again. Does it start running by itself? (The app reports the gap either way.)

## 6. Head open

Start a test column run (Scheduler → Setup, any schedule; End run afterwards). While the pump
runs, open the head.

- The status bar says *head open* and the red banner says the head is open, with a sound.
- **Resume pump** refuses while it's open, and a swap never resumes by itself while it's open.

## 7. Closing the app during a run

With the test run going:

1. Remote mode: close the app (it asks first). The pump stops. Reopen it: it reconnects, starts the
   pump again, and the Run page says how long the app was closed.
2. Local mode: close the app. The pump keeps running. Reopen: the Run page says the counter
   moved as expected, so the pump kept running.

## 8. A swap

Still in the test run: set time zero back (Start run → *Time zero*) so a swap is due within a few
minutes, or use **Swap now**.

1. The orange bar appears 15 min before (or at once), with a sound and the taskbar flashing.
2. **Start swap** pauses the pump (remote mode). All channels stop.
3. **Done** runs it again. The Log page has the new cartridges.
4. Start another swap and don't press Done: after 5 min the pump runs again by itself, and the log
   says so.

## 9. The computer

- [ ] Sleep off while plugged in (Settings → System → Power). The screen may turn off.
- [ ] Windows Update paused, or its active hours cover the run (a restart in the night closes the app).
- [ ] The app starts with Windows: put its desktop shortcut in the Startup folder (Win+R →
      `shell:startup`). After a restart the run carries on from disk.
- [ ] A fixed address for the pump (a DHCP reservation), so the saved address keeps working.
- [ ] Sound on and loud enough to hear from the bench.
- [ ] Syncthing running, so the run's folder (Data/Column runs/) is backed up on another computer.

## Then decide

- **Local mode** if the pump keeps running through a dropped link (step 2) and the app can see it
  (step 1). The app watches and alarms; swaps are paused at the touchscreen.
- **Remote mode** if not, with *start the pump again by itself* on. Step 2 says how long a drop
  stops the columns.
