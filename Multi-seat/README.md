# Multiseat Control Dashboard

A Windows 10/11 desktop utility that helps verify and maintain a 2-user multiseat PC
(HDMI = Station 1, VGA = Station 2) built with **ASTER Multiseat**.

**Scope:** ASTER creates the two independent sessions and binds each keyboard/mouse/monitor
to a workplace. This dashboard verifies the setup, fixes audio and displays, and monitors load.
It has not been tested against your hardware yet.

## Install

1. Install Python 3.9+ from python.org (tick "Add python.exe to PATH"; keep tcl/tk selected).
2. In PowerShell, inside this folder:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python multiseat_dashboard.py
```

3. Optional but recommended: download **SoundVolumeView** from nirsoft.net, unzip it, and
   browse to `SoundVolumeView.exe` on the *Displays & Audio* tab.

Run as Administrator if you want to disable non-HDMI audio outputs.

## Features

| Tab | What it does |
|-----|--------------|
| Displays & Audio | Lists active monitors, connector (when the driver reports it), resolution, Extended-vs-Duplicate check; lists playback endpoints, sets HDMI as default, optionally disables other outputs |
| USB Inputs | Lists keyboards/mice with VID:PID and instance ID; label each with a station (double-click) |
| Sessions & Launcher | CPU/RAM per Windows user, launch ASTER, quick apps, run dashboard at login |
| Setup Guide | Wiring and configuration notes |
| Log | Events; file at `%APPDATA%\MultiseatDashboard\dashboard.log` |

**Reset Displays & Audio** (top right): forces Extend mode via `DisplaySwitch.exe /extend`,
then re-applies HDMI as the default audio device.

## Setup order

1. Install GPU drivers, set both displays to Extend.
2. Install ASTER; create Workplace 1 (HDMI + Keyboard 1 + Mouse 1) and Workplace 2
   (VGA + Keyboard 2 + Mouse 2), one Windows account each; enable ASTER auto-start.
3. Run the dashboard in each user's session; enable "Run at login" in each account.
4. Set the ASTER path and the two station usernames on the Sessions tab.

## Known limits

- The connector type comes from WMI. Adapters or drivers may report it wrongly or not at all;
  double-click a display to set its role manually.
- The default audio device is per Windows session. Test both users; some drivers allow only
  one session per endpoint, and some apps override the default.
- Apps launched here run in the session that runs the dashboard.
- Config is stored in `%APPDATA%\MultiseatDashboard\config.json` (see the example file).
