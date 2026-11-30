#!/usr/bin/env python3
"""
Multiseat Control Dashboard  (Windows 10/11)
=============================================
Companion utility for a 2-user multiseat workstation built with ASTER
Multiseat (or similar).  It does NOT create seats itself - ASTER owns the
workplace/HID assignment.  This tool helps you verify and maintain the setup:

  * Display & Audio Verifier  - active monitors, connector type (if the driver
    reports it), resolution, extended-vs-duplicate check, HDMI default audio.
  * USB Input Mapper          - keyboards / mice with VID:PID and instance IDs,
    plus a station label you assign to each device.
  * Sessions & Launcher       - per-user CPU/RAM, launch ASTER, custom apps,
    run-at-login, and "Reset Displays & Audio".
  * Setup Guide               - wiring and configuration notes.

Dependencies: Python 3.9+ (tkinter is bundled), psutil.
Optional:     NirSoft SoundVolumeView.exe for audio endpoint control.
"""
from __future__ import annotations

import csv
import ctypes
import json
import logging
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    import psutil
except ImportError:  # handled gracefully in the UI
    psutil = None

IS_WIN = sys.platform == "win32"
APP_NAME = "MultiseatDashboard"
APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
LOG_FILE = APP_DIR / "dashboard.log"
CONFIG_FILE = APP_DIR / "config.json"
NO_WINDOW = 0x08000000 if IS_WIN else 0

DEFAULT_CONFIG = {
    "soundvolumeview_path": "",
    "aster_path": "",
    "auto_launch_aster": False,
    "station_users": {"station1": "", "station2": ""},
    "input_assignments": {},
    "monitor_roles": {},
    "custom_apps": [{"name": "Notepad", "command": "notepad.exe"}],
}

# WMI VideoOutputTechnology values
CONNECTOR_NAMES = {
    -2: "Unknown", -1: "Other", 0: "VGA", 1: "S-Video", 2: "Composite",
    3: "Component", 4: "DVI", 5: "HDMI", 6: "LVDS", 8: "D-Jpn", 9: "SDI",
    10: "DisplayPort", 11: "DisplayPort (embedded)", 12: "UDI", 13: "UDI (embedded)",
    14: "SDTV dongle", 15: "Miracast", 2147483648: "Internal",
}

HDMI_RE = re.compile(
    r"hdmi|display audio|nvidia high definition|amd high definition|"
    r"amd streaming|intel.*display audio", re.I)

log = logging.getLogger(APP_NAME)


# --------------------------------------------------------------------------
# Config / logging helpers
# --------------------------------------------------------------------------
def setup_logging() -> None:
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            for key, val in data.items():
                if isinstance(val, dict) and isinstance(cfg.get(key), dict):
                    cfg[key].update(val)
                else:
                    cfg[key] = val
    except (OSError, ValueError) as exc:
        log.warning("Could not read config: %s", exc)
    return cfg


def save_config(cfg: dict) -> None:
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except OSError as exc:
        log.error("Could not save config: %s", exc)


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin()) if IS_WIN else False
    except Exception:
        return False


def run_ps(script: str, timeout: int = 25) -> str:
    """Run a PowerShell snippet and return stdout ('' on failure)."""
    if not IS_WIN:
        return ""
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", script],
            capture_output=True, text=True, timeout=timeout,
            creationflags=NO_WINDOW, errors="replace")
        if res.returncode != 0:
            log.warning("PowerShell error: %s", res.stderr.strip()[:300])
        return res.stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("PowerShell failed: %s", exc)
        return ""


def ps_json(script: str) -> list:
    out = run_ps(script)
    if not out:
        return []
    try:
        data = json.loads(out)
    except ValueError:
        log.warning("Bad JSON from PowerShell: %s", out[:200])
        return []
    return data if isinstance(data, list) else [data]


# --------------------------------------------------------------------------
# Displays
# --------------------------------------------------------------------------
class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]


class DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
                ("dmDisplayOrientation", wintypes.DWORD),
                ("dmDisplayFixedOutput", wintypes.DWORD),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
                ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
                ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
                ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
                ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
                ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
                ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD)]


ATTACHED_TO_DESKTOP = 0x1
ENUM_CURRENT_SETTINGS = -1


def get_connector_map() -> dict:
    """Map monitor hardware key (e.g. 'DELA0A1') -> list of (connector, friendly name)."""
    script = (
        "$ids=@{}; Get-CimInstance -Namespace root\\wmi -ClassName WmiMonitorID | ForEach-Object { "
        "$ids[$_.InstanceName] = (($_.UserFriendlyName | Where-Object {$_ -ne 0} | "
        "ForEach-Object {[char]$_}) -join '') }; "
        "Get-CimInstance -Namespace root\\wmi -ClassName WmiMonitorConnectionParams | "
        "ForEach-Object { [pscustomobject]@{Instance=$_.InstanceName; "
        "Tech=[int64]$_.VideoOutputTechnology; Name=$ids[$_.InstanceName]} } | "
        "ConvertTo-Json -Compress")
    result: dict = {}
    for row in ps_json(script):
        try:
            key = str(row["Instance"]).split("\\")[1].upper()
        except (KeyError, IndexError):
            continue
        tech = CONNECTOR_NAMES.get(int(row.get("Tech", -2)), "Unknown")
        result.setdefault(key, []).append((tech, row.get("Name") or ""))
    return result


def get_displays() -> list[dict]:
    """Return one dict per display attached to the desktop."""
    if not IS_WIN:
        return []
    user32 = ctypes.windll.user32
    connectors = get_connector_map()
    displays: list[dict] = []
    i = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        i += 1
        if not dd.StateFlags & ATTACHED_TO_DESKTOP:
            continue
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(dm)
        ok = user32.EnumDisplaySettingsW(dd.DeviceName, ENUM_CURRENT_SETTINGS, ctypes.byref(dm))
        mon = DISPLAY_DEVICEW()
        mon.cb = ctypes.sizeof(mon)
        mon_name, mon_key = "Unknown monitor", ""
        if user32.EnumDisplayDevicesW(dd.DeviceName, 0, ctypes.byref(mon), 0):
            mon_name = mon.DeviceString
            parts = mon.DeviceID.split("\\")
            mon_key = parts[1].upper() if len(parts) > 1 else ""
        connector, friendly = "Not reported", ""
        if mon_key in connectors and connectors[mon_key]:
            connector, friendly = connectors[mon_key].pop(0)
        displays.append({
            "device": dd.DeviceName, "adapter": dd.DeviceString,
            "monitor": friendly or mon_name, "connector": connector,
            "width": dm.dmPelsWidth if ok else 0, "height": dm.dmPelsHeight if ok else 0,
            "hz": dm.dmDisplayFrequency if ok else 0,
            "x": dm.dmPositionX if ok else 0, "y": dm.dmPositionY if ok else 0,
        })
    return displays


def classify_mode(displays: list[dict]) -> tuple[str, str]:
    """Return (status, message) for the extended-mode check."""
    if not displays:
        return "bad", "No active displays detected."
    if len(displays) == 1:
        return "bad", "Only one display is active. Check the cable, then use Reset Displays & Audio."
    positions = {(d["x"], d["y"]) for d in displays}
    if len(positions) < len(displays):
        return "bad", "Displays are DUPLICATED. Press Reset Displays & Audio to extend them."
    return "ok", f"{len(displays)} displays active in Extended mode."


def reset_displays() -> str:
    if not IS_WIN:
        return "Windows only."
    exe = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "DisplaySwitch.exe"
    try:
        subprocess.run([str(exe), "/extend"], timeout=15, creationflags=NO_WINDOW)
        return "Requested Extend mode."
    except (OSError, subprocess.SubprocessError) as exc:
        return f"Display reset failed: {exc}"


# --------------------------------------------------------------------------
# Audio (via NirSoft SoundVolumeView)
# --------------------------------------------------------------------------
def sv_run(exe: str, *args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW, errors="replace")


def list_playback(exe: str) -> list[dict]:
    """List active/disabled playback endpoints using SoundVolumeView."""
    fd, tmp = tempfile.mkstemp(suffix=".csv")
    os.close(fd)
    try:
        sv_run(exe, "/scomma", tmp)
        rows = []
        with open(tmp, newline="", encoding="utf-8-sig", errors="replace") as fh:
            for r in csv.DictReader(fh):
                if (r.get("Type") or "").strip().lower() != "device":
                    continue
                if (r.get("Direction") or "").strip().lower() != "render":
                    continue
                name = (r.get("Name") or "").strip()
                dev = (r.get("Device Name") or "").strip()
                rows.append({
                    "name": name, "device": dev, "label": f"{name} ({dev})" if dev else name,
                    "id": (r.get("Command-Line Friendly ID") or "").strip(),
                    "state": (r.get("Device State") or "").strip(),
                    "default": bool((r.get("Default") or "").strip()),
                    "is_hdmi": bool(HDMI_RE.search(f"{name} {dev}")),
                })
        return rows
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def pick_hdmi(rows: list[dict], preferred_id: str = "") -> dict | None:
    active = [r for r in rows if r["state"].lower() == "active"]
    if preferred_id:
        for r in rows:
            if r["id"] == preferred_id:
                return r
    for r in active:
        if r["is_hdmi"]:
            return r
    return None


# --------------------------------------------------------------------------
# Input devices
# --------------------------------------------------------------------------
def get_inputs() -> list[dict]:
    script = ("Get-PnpDevice -PresentOnly -Class Keyboard,Mouse -ErrorAction SilentlyContinue | "
              "Select-Object Class,FriendlyName,InstanceId,Status | ConvertTo-Json -Compress")
    items = []
    for row in ps_json(script):
        iid = str(row.get("InstanceId") or "")
        m = re.search(r"VID_([0-9A-F]{4}).*?PID_([0-9A-F]{4})", iid, re.I)
        bus = "USB/HID" if m or iid.upper().startswith("HID\\") or iid.upper().startswith("USB\\") else \
            ("PS/2 or internal" if iid.upper().startswith("ACPI") else "Other")
        items.append({
            "kind": row.get("Class") or "", "name": row.get("FriendlyName") or "Unnamed device",
            "id": iid, "vidpid": f"{m.group(1).upper()}:{m.group(2).upper()}" if m else "-",
            "bus": bus, "status": row.get("Status") or "",
        })
    items.sort(key=lambda d: (d["kind"], d["id"]))
    return items


# --------------------------------------------------------------------------
# Per-user resource monitor
# --------------------------------------------------------------------------
SYSTEM_USER_PREFIXES = ("NT AUTHORITY", "NT SERVICE", "Window Manager", "Font Driver Host",
                        "NT VIRTUAL MACHINE", "")


class UsageMonitor(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.users: dict[str, dict] = {}
        self.total_cpu = 0.0
        self.total_mem = 0.0
        self.running = True
        self._procs: dict[int, "psutil.Process"] = {}

    def run(self) -> None:
        if psutil is None:
            return
        psutil.cpu_percent(None)
        ncpu = psutil.cpu_count() or 1
        while self.running:
            try:
                users: dict[str, dict] = {}
                seen = set()
                for p in psutil.process_iter(["pid", "username", "memory_info"]):
                    pid = p.info["pid"]
                    seen.add(pid)
                    proc = self._procs.get(pid)
                    if proc is None:
                        proc = self._procs[pid] = p
                        proc.cpu_percent(None)
                        cpu = 0.0
                    else:
                        try:
                            cpu = proc.cpu_percent(None) / ncpu
                        except psutil.Error:
                            continue
                    user = p.info.get("username") or ""
                    if user.startswith(SYSTEM_USER_PREFIXES[:-1]) or not user:
                        continue
                    mem = (p.info.get("memory_info").rss if p.info.get("memory_info") else 0)
                    u = users.setdefault(user, {"cpu": 0.0, "mem": 0, "procs": 0})
                    u["cpu"] += cpu
                    u["mem"] += mem
                    u["procs"] += 1
                for pid in list(self._procs):
                    if pid not in seen:
                        del self._procs[pid]
                with self.lock:
                    self.users = users
                    self.total_cpu = psutil.cpu_percent(None)
                    self.total_mem = psutil.virtual_memory().percent
            except Exception as exc:  # keep the monitor alive
                log.warning("Usage monitor error: %s", exc)
            time.sleep(2.0)

    def snapshot(self) -> tuple[dict, float, float]:
        with self.lock:
            return dict(self.users), self.total_cpu, self.total_mem


# --------------------------------------------------------------------------
# Autostart (per-user Run key)
# --------------------------------------------------------------------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_enabled() -> bool:
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(enable: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enable:
            exe = Path(sys.executable)
            pyw = exe.with_name("pythonw.exe")
            runner = pyw if pyw.exists() else exe
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ,
                              f'"{runner}" "{Path(__file__).resolve()}"')
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
class Tooltip:
    def __init__(self, widget: tk.Widget, text: str) -> None:
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, _event=None) -> None:
        if self.tip:
            return
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=self.text, justify="left", wraplength=360, background="#fffbe6",
                 relief="solid", borderwidth=1, padx=8, pady=5,
                 font=("Segoe UI", 9)).pack()

    def hide(self, _event=None) -> None:
        if self.tip:
            self.tip.destroy()
            self.tip = None


SETUP_GUIDE = """\
WIRING CHECKLIST
  1. Plug BOTH monitors into the graphics card (or both into the motherboard
     outputs). Mixing a card output and a motherboard output often fails.
  2. HDMI monitor  = Station 1.   VGA monitor = Station 2.
  3. Keyboard 1 + Mouse 1 into USB ports/hub A; Keyboard 2 + Mouse 2 into a
     different USB port/hub B. Use powered hubs and label every device.
  4. Do not use cheap USB "sharing" splitters - they do not give independent
     devices.
  5. One Ethernet cable is enough; both Windows users share the connection.

WHAT THIS DASHBOARD CAN AND CANNOT DO
  * It verifies displays, sets HDMI as the default audio device, lists
    keyboards/mice and monitors CPU/RAM per Windows user.
  * Creating the two independent sessions and binding each keyboard/mouse to
    a monitor is done by ASTER Multiseat (Workplace configuration). Windows
    itself cannot do this.

SETUP ORDER
  1. Install graphics drivers. Settings > System > Display > "Extend".
  2. Install ASTER and create Workplace 1 (HDMI + Keyboard 1 + Mouse 1) and
     Workplace 2 (VGA + Keyboard 2 + Mouse 2). Create one Windows account per
     user. Enable ASTER's automatic start.
  3. Download NirSoft SoundVolumeView.exe, then use the Displays & Audio tab
     to browse to it and press "Set HDMI as default".
  4. Run this dashboard in each user's session (Sessions tab > Run at login).

TROUBLESHOOTING
  * Second monitor black / duplicated: press Reset Displays & Audio.
  * Connector shows "Not reported": the driver or an adapter hides it. Set
    the role manually (double-click a monitor row).
  * Audio on the wrong device: some apps override the Windows default.
    Disable unwanted outputs (needs Administrator) and check ASTER's
    sound-device assignment.
  * Both users cannot play audio: some drivers allow only one session per
    endpoint; test with your exact hardware.
"""


class Dashboard(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Multiseat Control Dashboard")
        self.geometry("1000x680")
        self.minsize(900, 600)
        self.cfg = load_config()
        self.q: queue.Queue = queue.Queue()
        self.monitor = UsageMonitor()
        self._displays: list[dict] = []
        self._audio_rows: list[dict] = []
        self._inputs: list[dict] = []
        self._build_style()
        self._build_ui()
        self.after(100, self._poll_queue)
        self.after(500, self.refresh_all)
        self.after(2000, self._update_usage)
        self.monitor.start()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if self.cfg.get("auto_launch_aster"):
            self.after(1500, self.launch_aster)
        if not IS_WIN:
            messagebox.showwarning("Windows only", "This tool is designed for Windows 10/11. "
                                   "Most features will be unavailable on this system.")
        if psutil is None:
            self.log_msg("psutil is not installed: CPU/RAM monitoring disabled "
                         "(pip install psutil).", "warn")

    # ---- infrastructure --------------------------------------------------
    def _build_style(self) -> None:
        style = ttk.Style(self)
        for theme in ("vista", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("TNotebook.Tab", padding=(14, 6), font=("Segoe UI", 10))
        style.configure("Header.TLabel", font=("Segoe UI", 15, "bold"))
        style.configure("Big.TButton", font=("Segoe UI", 10, "bold"), padding=8)
        style.configure("Treeview", rowheight=26, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

    def run_bg(self, work, done) -> None:
        """Run work() off the UI thread; call done(result) on the UI thread."""
        def target():
            try:
                self.q.put((done, work(), None))
            except Exception as exc:  # noqa: BLE001
                log.exception("Background task failed")
                self.q.put((done, None, exc))
        threading.Thread(target=target, daemon=True).start()

    def _poll_queue(self) -> None:
        try:
            while True:
                done, result, exc = self.q.get_nowait()
                if exc is not None:
                    self.log_msg(f"Error: {exc}", "error")
                else:
                    done(result)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def log_msg(self, msg: str, level: str = "info") -> None:
        getattr(log, "error" if level == "error" else "warning" if level == "warn" else "info")(msg)
        if hasattr(self, "log_box"):
            self.log_box.configure(state="normal")
            stamp = time.strftime("%H:%M:%S")
            self.log_box.insert("end", f"[{stamp}] {msg}\n", level)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        if hasattr(self, "status_var"):
            self.status_var.set(msg)

    def _on_close(self) -> None:
        self.monitor.running = False
        save_config(self.cfg)
        self.destroy()

    # ---- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        top = ttk.Frame(self, padding=(14, 10))
        top.pack(fill="x")
        ttk.Label(top, text="Multiseat Control Dashboard", style="Header.TLabel").pack(side="left")
        self.admin_lbl = ttk.Label(top, text="Administrator" if is_admin() else "Standard user",
                                   foreground="#1b7a2f" if is_admin() else "#8a6d00")
        self.admin_lbl.pack(side="left", padx=14)
        Tooltip(self.admin_lbl, "Some actions (disabling audio endpoints) require running the "
                                "dashboard as Administrator.")
        btn = ttk.Button(top, text="Reset Displays & Audio", style="Big.TButton",
                         command=self.reset_all)
        btn.pack(side="right")
        Tooltip(btn, "Use after an unplugged or flickering cable: forces Extend mode, then "
                     "re-applies HDMI as the default audio device.")
        ref = ttk.Button(top, text="Refresh", command=self.refresh_all)
        ref.pack(side="right", padx=8)

        badges = ttk.Frame(self, padding=(14, 0))
        badges.pack(fill="x")
        self.badge_display = ttk.Label(badges, text="Displays: checking...")
        self.badge_audio = ttk.Label(badges, text="Audio: checking...")
        self.badge_inputs = ttk.Label(badges, text="Inputs: checking...")
        for b in (self.badge_display, self.badge_audio, self.badge_inputs):
            b.pack(side="left", padx=(0, 24), pady=(0, 6))

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=10, pady=4)
        self._tab_displays_audio()
        self._tab_inputs()
        self._tab_sessions()
        self._tab_guide()
        self._tab_log()

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(self, textvariable=self.status_var, relief="sunken", anchor="w",
                  padding=(8, 3)).pack(fill="x", side="bottom")

    def _tree(self, parent, cols: list[tuple[str, int]], height: int = 6) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, pady=4)
        tree = ttk.Treeview(frame, columns=[c for c, _ in cols], show="headings", height=height)
        for name, width in cols:
            tree.heading(name, text=name)
            tree.column(name, width=width, anchor="w")
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return tree

    # ---- tab: displays & audio ------------------------------------------
    def _tab_displays_audio(self) -> None:
        tab = ttk.Frame(self.nb, padding=12)
        self.nb.add(tab, text="Displays & Audio")

        ttk.Label(tab, text="Displays", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.disp_tree = self._tree(tab, [("Display", 110), ("Monitor", 190), ("Connector", 100),
                                          ("Resolution", 140), ("Position", 90),
                                          ("Station role", 170)], 4)
        self.disp_tree.bind("<Double-1>", self._set_monitor_role)
        self.disp_msg = ttk.Label(tab, text="")
        self.disp_msg.pack(anchor="w")
        tip = ttk.Label(tab, text="Tip: double-click a display to set its station role manually "
                                  "(wiring help: hover here)", foreground="#555")
        tip.pack(anchor="w")
        Tooltip(tip, "HDMI = Station 1, VGA = Station 2. If the connector says 'Not reported', "
                     "unplug one monitor and press Refresh to see which one disappears.")

        ttk.Separator(tab).pack(fill="x", pady=10)
        ttk.Label(tab, text="Audio playback", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=4)
        self.sv_var = tk.StringVar(value=self.cfg.get("soundvolumeview_path", ""))
        ttk.Label(row, text="SoundVolumeView.exe:").pack(side="left")
        ent = ttk.Entry(row, textvariable=self.sv_var, width=55)
        ent.pack(side="left", padx=6)
        Tooltip(ent, "Free tool from nirsoft.net. Needed for listing outputs and setting the "
                     "default device.")
        ttk.Button(row, text="Browse...", command=self._browse_sv).pack(side="left")
        self.aud_tree = self._tree(tab, [("Playback endpoint", 420), ("Default", 80),
                                         ("State", 100), ("HDMI?", 70)], 5)
        row2 = ttk.Frame(tab)
        row2.pack(fill="x", pady=4)
        b1 = ttk.Button(row2, text="Set HDMI as default", style="Big.TButton",
                        command=self.set_hdmi_default)
        b1.pack(side="left")
        Tooltip(b1, "Sets the selected row (or the detected HDMI endpoint) as default for "
                    "playback, multimedia and communications.")
        b2 = ttk.Button(row2, text="Disable non-HDMI outputs", command=self.disable_others)
        b2.pack(side="left", padx=8)
        Tooltip(b2, "Stops audio leaking to analog jacks. Requires Administrator. "
                    "Reverse with 'Re-enable all outputs'.")
        ttk.Button(row2, text="Re-enable all outputs", command=self.enable_all).pack(side="left")
        self.aud_msg = ttk.Label(tab, text="")
        self.aud_msg.pack(anchor="w")

    def _browse_sv(self) -> None:
        path = filedialog.askopenfilename(title="Select SoundVolumeView.exe",
                                          filetypes=[("Executable", "*.exe"), ("All", "*.*")])
        if path:
            self.sv_var.set(path)
            self.cfg["soundvolumeview_path"] = path
            save_config(self.cfg)
            self.refresh_audio()

    def _sv_exe(self) -> str | None:
        path = self.sv_var.get().strip().strip('"')
        if path and Path(path).is_file():
            self.cfg["soundvolumeview_path"] = path
            return path
        return None

    def _set_monitor_role(self, _event=None) -> None:
        sel = self.disp_tree.selection()
        if not sel:
            return
        dev = self.disp_tree.item(sel[0], "values")[0]
        win = tk.Toplevel(self)
        win.title("Set station role")
        win.transient(self)
        win.resizable(False, False)
        var = tk.StringVar(value=self.cfg["monitor_roles"].get(dev, "Station 1 (HDMI)"))
        ttk.Label(win, text=f"Role for {dev}:", padding=10).pack()
        for opt in ("Station 1 (HDMI)", "Station 2 (VGA)", "Unassigned"):
            ttk.Radiobutton(win, text=opt, variable=var, value=opt).pack(anchor="w", padx=20)

        def ok():
            self.cfg["monitor_roles"][dev] = var.get()
            save_config(self.cfg)
            win.destroy()
            self.refresh_displays()
        ttk.Button(win, text="Save", command=ok).pack(pady=10)

    # ---- tab: inputs -----------------------------------------------------
    def _tab_inputs(self) -> None:
        tab = ttk.Frame(self.nb, padding=12)
        self.nb.add(tab, text="USB Inputs")
        ttk.Label(tab, text="Keyboards and mice", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        ttk.Label(tab, text="Double-click a device to label which station it belongs to. "
                            "The label is a note for you - ASTER does the real assignment.",
                  foreground="#555").pack(anchor="w")
        self.in_tree = self._tree(tab, [("Type", 80), ("Name", 230), ("VID:PID", 90),
                                        ("Bus", 110), ("Station label", 120),
                                        ("Instance ID", 340)], 12)
        self.in_tree.bind("<Double-1>", self._label_input)
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Button(row, text="Rescan", command=self.refresh_inputs).pack(side="left")
        hint = ttk.Label(row, text="How to identify a device", foreground="#0b5cad",
                         cursor="hand2")
        hint.pack(side="left", padx=14)
        Tooltip(hint, "Unplug one keyboard or mouse, press Rescan, and note which entry "
                      "vanishes. Plug it back in and label it. Expect 4 USB devices (more if "
                      "keyboards expose several HID interfaces).")
        self.in_msg = ttk.Label(tab, text="")
        self.in_msg.pack(anchor="w", pady=4)

    def _label_input(self, _event=None) -> None:
        sel = self.in_tree.selection()
        if not sel:
            return
        iid = self.in_tree.item(sel[0], "values")[5]
        cur = self.cfg["input_assignments"].get(iid, "")
        nxt = {"": "Station 1", "Station 1": "Station 2", "Station 2": ""}.get(cur, "Station 1")
        if nxt:
            self.cfg["input_assignments"][iid] = nxt
        else:
            self.cfg["input_assignments"].pop(iid, None)
        save_config(self.cfg)
        self._fill_inputs()

    # ---- tab: sessions & launcher ---------------------------------------
    def _tab_sessions(self) -> None:
        tab = ttk.Frame(self.nb, padding=12)
        self.nb.add(tab, text="Sessions & Launcher")
        ttk.Label(tab, text="Resource use per Windows user",
                  font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.cpu_var = tk.StringVar(value="System CPU: - | RAM: -")
        ttk.Label(tab, textvariable=self.cpu_var).pack(anchor="w")
        self.use_tree = self._tree(tab, [("User", 240), ("Station", 100), ("CPU %", 80),
                                         ("RAM (MB)", 100), ("Processes", 90)], 5)

        users = ttk.LabelFrame(tab, text="Which Windows account is which station?", padding=8)
        users.pack(fill="x", pady=6)
        self.u1 = tk.StringVar(value=self.cfg["station_users"].get("station1", ""))
        self.u2 = tk.StringVar(value=self.cfg["station_users"].get("station2", ""))
        ttk.Label(users, text="Station 1 user:").grid(row=0, column=0, sticky="w")
        ttk.Entry(users, textvariable=self.u1, width=28).grid(row=0, column=1, padx=6)
        ttk.Label(users, text="Station 2 user:").grid(row=0, column=2, sticky="w", padx=(16, 0))
        ttk.Entry(users, textvariable=self.u2, width=28).grid(row=0, column=3, padx=6)
        ttk.Button(users, text="Save", command=self._save_users).grid(row=0, column=4, padx=6)
        Tooltip(users, "Enter the names as shown in the table above, e.g. PCNAME\\alice.")

        launch = ttk.LabelFrame(tab, text="Launcher", padding=8)
        launch.pack(fill="x", pady=4)
        self.aster_var = tk.StringVar(value=self.cfg.get("aster_path", ""))
        ttk.Label(launch, text="ASTER executable:").grid(row=0, column=0, sticky="w")
        ttk.Entry(launch, textvariable=self.aster_var, width=52).grid(row=0, column=1, padx=6)
        ttk.Button(launch, text="Browse...", command=self._browse_aster).grid(row=0, column=2)
        ttk.Button(launch, text="Launch ASTER", command=self.launch_aster).grid(
            row=0, column=3, padx=6)
        self.auto_aster = tk.BooleanVar(value=self.cfg.get("auto_launch_aster", False))
        ttk.Checkbutton(launch, text="Launch ASTER when this dashboard starts",
                        variable=self.auto_aster, command=self._save_flags).grid(
            row=1, column=1, sticky="w", pady=4)
        self.auto_login = tk.BooleanVar(value=autostart_enabled())
        cb = ttk.Checkbutton(launch, text="Run this dashboard at login (current Windows user)",
                             variable=self.auto_login, command=self._toggle_autostart)
        cb.grid(row=2, column=1, sticky="w")
        Tooltip(cb, "Adds a per-user startup entry. Enable it once in each user's account so both "
                    "stations start cleanly at boot.")
        apps = ttk.Frame(launch)
        apps.grid(row=3, column=0, columnspan=4, sticky="w", pady=6)
        ttk.Label(apps, text="Quick apps (edit config.json to change):").pack(side="left")
        for app in self.cfg.get("custom_apps", []):
            ttk.Button(apps, text=app.get("name", "App"),
                       command=lambda c=app.get("command", ""): self.launch_command(c)).pack(
                side="left", padx=4)
        ttk.Label(tab, text="Note: apps launch inside the Windows session that runs this "
                            "dashboard.", foreground="#555").pack(anchor="w")

    def _save_users(self) -> None:
        self.cfg["station_users"] = {"station1": self.u1.get().strip(),
                                     "station2": self.u2.get().strip()}
        save_config(self.cfg)
        self.log_msg("Saved station users.")

    def _save_flags(self) -> None:
        self.cfg["auto_launch_aster"] = bool(self.auto_aster.get())
        self.cfg["aster_path"] = self.aster_var.get().strip()
        save_config(self.cfg)

    def _browse_aster(self) -> None:
        path = filedialog.askopenfilename(title="Select ASTER executable",
                                          filetypes=[("Executable", "*.exe"), ("All", "*.*")])
        if path:
            self.aster_var.set(path)
            self._save_flags()

    def _toggle_autostart(self) -> None:
        try:
            set_autostart(bool(self.auto_login.get()))
            self.log_msg("Run-at-login " + ("enabled." if self.auto_login.get() else "disabled."))
        except Exception as exc:  # noqa: BLE001
            self.auto_login.set(not self.auto_login.get())
            messagebox.showerror("Autostart", f"Could not change startup entry:\n{exc}")

    def launch_aster(self) -> None:
        path = self.aster_var.get().strip().strip('"')
        if not path or not Path(path).is_file():
            self.log_msg("ASTER path not set. Browse to the ASTER executable first.", "warn")
            return
        if psutil is not None:
            name = Path(path).name.lower()
            if any((p.info.get("name") or "").lower() == name
                   for p in psutil.process_iter(["name"])):
                self.log_msg("ASTER is already running.")
                return
        self._save_flags()
        self.launch_command(f'"{path}"')

    def launch_command(self, command: str) -> None:
        if not command:
            return
        try:
            subprocess.Popen(command, shell=True)
            self.log_msg(f"Launched: {command}")
        except OSError as exc:
            self.log_msg(f"Launch failed: {exc}", "error")

    # ---- tab: guide / log -------------------------------------------------
    def _tab_guide(self) -> None:
        tab = ttk.Frame(self.nb, padding=8)
        self.nb.add(tab, text="Setup Guide")
        box = tk.Text(tab, wrap="word", font=("Consolas", 10), padx=10, pady=8)
        box.insert("1.0", SETUP_GUIDE)
        box.configure(state="disabled")
        box.pack(fill="both", expand=True)

    def _tab_log(self) -> None:
        tab = ttk.Frame(self.nb, padding=8)
        self.nb.add(tab, text="Log")
        self.log_box = tk.Text(tab, wrap="word", font=("Consolas", 9), state="disabled")
        self.log_box.tag_configure("error", foreground="#b00020")
        self.log_box.tag_configure("warn", foreground="#8a6d00")
        self.log_box.pack(fill="both", expand=True)
        ttk.Label(tab, text=f"Log file: {LOG_FILE}", foreground="#555").pack(anchor="w")

    # ---- refresh logic -----------------------------------------------------
    def refresh_all(self) -> None:
        self.refresh_displays()
        self.refresh_audio()
        self.refresh_inputs()

    def refresh_displays(self) -> None:
        self.badge_display.configure(text="Displays: checking...", foreground="#555")
        self.run_bg(get_displays, self._fill_displays)

    def _fill_displays(self, displays: list[dict]) -> None:
        self._displays = displays
        self.disp_tree.delete(*self.disp_tree.get_children())
        for d in displays:
            role = self.cfg["monitor_roles"].get(d["device"])
            if not role:
                role = {"HDMI": "Station 1 (HDMI)", "VGA": "Station 2 (VGA)"}.get(
                    d["connector"], "Unconfirmed - double-click")
            self.disp_tree.insert("", "end", values=(
                d["device"].replace("\\\\.\\", ""), d["monitor"], d["connector"],
                f'{d["width"]}x{d["height"]} @ {d["hz"]} Hz', f'{d["x"]},{d["y"]}', role))
        status, msg = classify_mode(displays)
        low = [d for d in displays if d["width"] and d["width"] < 1024]
        if low:
            msg += " A display is below 1024 px wide - check the cable/adapter."
        self.disp_msg.configure(text=msg, foreground="#1b7a2f" if status == "ok" else "#b00020")
        self.badge_display.configure(
            text=f"Displays: {'OK' if status == 'ok' else 'ATTENTION'} ({len(displays)})",
            foreground="#1b7a2f" if status == "ok" else "#b00020")
        self.log_msg(msg, "info" if status == "ok" else "warn")

    def refresh_audio(self) -> None:
        exe = self._sv_exe()
        if not exe:
            self.aud_tree.delete(*self.aud_tree.get_children())
            self.aud_msg.configure(text="Select SoundVolumeView.exe to manage audio.",
                                   foreground="#8a6d00")
            self.badge_audio.configure(text="Audio: SoundVolumeView needed", foreground="#8a6d00")
            return
        self.run_bg(lambda: list_playback(exe), self._fill_audio)

    def _fill_audio(self, rows: list[dict]) -> None:
        self._audio_rows = rows
        self.aud_tree.delete(*self.aud_tree.get_children())
        for r in rows:
            self.aud_tree.insert("", "end", iid=r["id"] or r["label"], values=(
                r["label"], "Yes" if r["default"] else "", r["state"],
                "HDMI" if r["is_hdmi"] else ""))
        hdmi = pick_hdmi(rows)
        if not hdmi:
            self.aud_msg.configure(text="No active HDMI audio endpoint found. Check the HDMI "
                                        "cable/monitor speakers and press Refresh.",
                                   foreground="#b00020")
            self.badge_audio.configure(text="Audio: no HDMI endpoint", foreground="#b00020")
        elif hdmi["default"]:
            self.aud_msg.configure(text=f"Default output is HDMI: {hdmi['label']}",
                                   foreground="#1b7a2f")
            self.badge_audio.configure(text="Audio: HDMI is default", foreground="#1b7a2f")
        else:
            self.aud_msg.configure(text="HDMI exists but is not the default. Press "
                                        "'Set HDMI as default'.", foreground="#8a6d00")
            self.badge_audio.configure(text="Audio: HDMI not default", foreground="#8a6d00")

    def refresh_inputs(self) -> None:
        self.run_bg(get_inputs, self._on_inputs)

    def _on_inputs(self, items: list[dict]) -> None:
        self._inputs = items
        self._fill_inputs()

    def _fill_inputs(self) -> None:
        self.in_tree.delete(*self.in_tree.get_children())
        usb = 0
        for d in self._inputs:
            if d["bus"] == "USB/HID":
                usb += 1
            self.in_tree.insert("", "end", values=(
                d["kind"], d["name"], d["vidpid"], d["bus"],
                self.cfg["input_assignments"].get(d["id"], ""), d["id"]))
        self.in_msg.configure(text=f"{len(self._inputs)} entries, {usb} USB/HID.")
        ok = usb >= 4
        self.badge_inputs.configure(
            text=f"Inputs: {usb} USB/HID entries", foreground="#1b7a2f" if ok else "#8a6d00")

    # ---- audio actions ----------------------------------------------------
    def _selected_audio(self) -> dict | None:
        sel = self.aud_tree.selection()
        if sel:
            for r in self._audio_rows:
                if (r["id"] or r["label"]) == sel[0]:
                    return r
        return pick_hdmi(self._audio_rows)

    def set_hdmi_default(self) -> None:
        exe = self._sv_exe()
        if not exe:
            messagebox.showinfo("SoundVolumeView", "Browse to SoundVolumeView.exe first.")
            return
        target = self._selected_audio()
        if not target or not target["id"]:
            messagebox.showwarning("Audio", "No HDMI audio endpoint was found.")
            return

        def work():
            res = sv_run(exe, "/SetDefault", target["id"], "all")
            time.sleep(0.8)
            return res.returncode, list_playback(exe)

        def done(result):
            _code, rows = result
            self._fill_audio(rows)
            hdmi = next((r for r in rows if r["id"] == target["id"]), None)
            if hdmi and hdmi["default"]:
                self.log_msg(f"Default audio set to {target['label']}.")
            else:
                self.log_msg("Could not confirm the default change. Try running as "
                             "Administrator.", "warn")
        self.run_bg(work, done)

    def disable_others(self) -> None:
        exe = self._sv_exe()
        target = self._selected_audio()
        if not exe or not target:
            messagebox.showinfo("Audio", "Need SoundVolumeView and an HDMI endpoint first.")
            return
        if not is_admin():
            messagebox.showwarning("Administrator required",
                                   "Disabling audio endpoints needs Administrator rights. "
                                   "Restart the dashboard with 'Run as administrator'.")
            return
        others = [r for r in self._audio_rows
                  if r["id"] and r["id"] != target["id"] and r["state"].lower() == "active"]
        if not others:
            self.log_msg("No other active outputs to disable.")
            return
        names = "\n".join(r["label"] for r in others)
        if not messagebox.askyesno("Disable outputs", f"Disable these outputs?\n\n{names}"):
            return

        def work():
            for r in others:
                sv_run(exe, "/Disable", r["id"])
            sv_run(exe, "/SetDefault", target["id"], "all")
            time.sleep(0.8)
            return list_playback(exe)
        self.run_bg(work, self._after_audio_change)

    def enable_all(self) -> None:
        exe = self._sv_exe()
        if not exe:
            return
        if not is_admin():
            messagebox.showwarning("Administrator required",
                                   "Re-enabling endpoints needs Administrator rights.")
            return

        def work():
            for r in self._audio_rows:
                if r["id"] and r["state"].lower() != "active":
                    sv_run(exe, "/Enable", r["id"])
            time.sleep(0.8)
            return list_playback(exe)
        self.run_bg(work, self._after_audio_change)

    def _after_audio_change(self, rows: list[dict]) -> None:
        self._fill_audio(rows)
        self.log_msg("Audio endpoints updated.")

    # ---- reset ------------------------------------------------------------
    def reset_all(self) -> None:
        self.log_msg("Resetting displays and audio...")
        exe = self._sv_exe()

        def work():
            msg = reset_displays()
            time.sleep(4)
            displays = get_displays()
            audio = None
            if exe:
                rows = list_playback(exe)
                hdmi = pick_hdmi(rows)
                if hdmi and hdmi["id"]:
                    sv_run(exe, "/SetDefault", hdmi["id"], "all")
                    time.sleep(0.8)
                audio = list_playback(exe)
            return msg, displays, audio

        def done(result):
            msg, displays, audio = result
            self.log_msg(msg)
            self._fill_displays(displays)
            if audio is not None:
                self._fill_audio(audio)
        self.run_bg(work, done)

    # ---- periodic usage update -------------------------------------------
    def _update_usage(self) -> None:
        users, cpu, mem = self.monitor.snapshot()
        self.cpu_var.set(f"System CPU: {cpu:.0f}%  |  RAM in use: {mem:.0f}%"
                         if psutil else "psutil not installed - monitoring disabled.")
        s1 = self.cfg["station_users"].get("station1", "").lower()
        s2 = self.cfg["station_users"].get("station2", "").lower()
        self.use_tree.delete(*self.use_tree.get_children())
        for user, v in sorted(users.items(), key=lambda kv: -kv[1]["cpu"]):
            low = user.lower()
            station = "Station 1" if s1 and low == s1 else "Station 2" if s2 and low == s2 else ""
            self.use_tree.insert("", "end", values=(user, station, f'{v["cpu"]:.1f}',
                                                    f'{v["mem"] / 1048576:.0f}', v["procs"]))
        self.after(2000, self._update_usage)


def main() -> None:
    setup_logging()
    try:
        app = Dashboard()
        app.mainloop()
    except Exception:  # noqa: BLE001
        log.exception("Fatal error")
        raise


if __name__ == "__main__":
    main()
