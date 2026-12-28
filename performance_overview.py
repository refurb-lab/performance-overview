"""
System Monitor – CPU / GPU / RAM Auslastung inkl. Temperatur
Windows 10/11 · Python 3.9+

Benötigt:  psutil            (Pflicht)
           pythonnet + LibreHardwareMonitorLib.dll  (für CPU-Temperatur & AMD/Intel-GPUs)
NVIDIA-GPUs werden automatisch über nvidia-smi gelesen (kommt mit dem Treiber).
"""
import os
import sys
import time
import shutil
import socket
import ctypes
import platform
import threading
import subprocess
from collections import deque
import tkinter as tk

try:
    import psutil
except ImportError:
    import tkinter.messagebox as mb
    _r = tk.Tk()
    _r.withdraw()
    mb.showerror("System Monitor",
                 "Das Paket 'psutil' fehlt.\n\nBitte start.bat ausführen oder:\npy -m pip install psutil")
    sys.exit(1)

IS_WIN = sys.platform == "win32"
APP_DIR = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0
# Wird beim automatischen Build auf GitHub ersetzt (Tag v1.2.3 -> "1.2.3", Repo -> "name/repo")
VERSION = "__VERSION__"
GITHUB_REPO = "__GITHUB_REPO__"
if VERSION.startswith("__"):
    VERSION = "0.0.0-dev"
APP_NAME = "Performance Overview"
APP_BY = "by SB"
APP_KEY = "PerformanceOverview"   # Name für Aufgabe, Ordner, Mutex
INTERVAL = 1.0          # Sekunden zwischen Messungen
HISTORY = 60            # Punkte im Verlaufsgraph

# ───────────────────────── Farben & Schrift ─────────────────────────
BG = "#0b0d12"
CARD = "#141821"
CARD_BORDER = "#1f2532"
TRACK = "#222936"
TEXT = "#e8ecf3"
MUTED = "#8a93a6"
DIM = "#596275"
LABEL = "#fb923c"   # Orange: Beschriftungen (CPU, GPU, RAM, FPS, NET)
ICE = "#7dd3fc"     # Kaltblau: Auslastung (Zahlen, Balken, Ringe)
ACCENT = {"cpu": ICE, "gpu": ICE, "ram": ICE, "fps": ICE, "net": ICE}
OK, WARN, HOT = "#34d399", "#fbbf24", "#f87171"
FONT = "Segoe UI" if IS_WIN else "DejaVu Sans"


THEMES = {
    "Dunkel":       dict(BG="#0b0d12", CARD="#141821", CARD_BORDER="#1f2532", TRACK="#222936",
                         TEXT="#e8ecf3", MUTED="#8a93a6", DIM="#596275"),
    "OLED Schwarz": dict(BG="#000000", CARD="#0b0b0e", CARD_BORDER="#1b1c22", TRACK="#1c1e25",
                         TEXT="#f2f4f8", MUTED="#8b93a5", DIM="#575f70"),
    "Mitternacht":  dict(BG="#0a0f1f", CARD="#111a33", CARD_BORDER="#1f2b4c", TRACK="#1c2747",
                         TEXT="#e6ecff", MUTED="#8d9bc2", DIM="#56638a"),
    "Hell":         dict(BG="#eef0f4", CARD="#ffffff", CARD_BORDER="#dde1e8", TRACK="#e3e7ee",
                         TEXT="#111827", MUTED="#5b6475", DIM="#9aa3b2"),
}
TILE_NAMES = {"cpu": "CPU", "gpu": "GPU", "ram": "Arbeitsspeicher", "fps": "FPS", "net": "Netzwerk",
              "disk": "Laufwerke"}
BAR_STYLES = ("Standard", "Glas")
GLASS_TINTS = {"Klar": None, "Hell": 0x22, "Mittel": 0x50, "Dunkel": 0x90}   # None = ganz durchsichtig
BAR_SIZES = {"Klein": 0.78, "Mittel": 0.89, "Normal": 1.0}
BAR_NAMES = {"cpu": "CPU", "gpu": "GPU", "ram": "RAM", "fps": "FPS", "net": "Netzwerk"}
DEFAULTS = {"theme": "Dunkel", "label_color": "#fb923c", "usage_color": "#7dd3fc",
            "top": ["cpu", "gpu", "ram"], "bottom": ["fps", "net", "disk"], "hidden": [],
            "sys_panel": "right", "bar_cols": ["cpu", "gpu", "ram", "fps", "net"], "bar_hidden": [], "bar_size": "Normal",
            "bar_style": "Standard", "bar_tint": "Klar"}


def apply_theme(cfg):
    """Farben aus den Einstellungen übernehmen (vor dem Aufbau der Oberfläche)."""
    global BG, CARD, CARD_BORDER, TRACK, TEXT, MUTED, DIM, LABEL, ICE
    th = THEMES.get(cfg.get("theme"), THEMES["Dunkel"])
    BG, CARD, CARD_BORDER, TRACK = th["BG"], th["CARD"], th["CARD_BORDER"], th["TRACK"]
    TEXT, MUTED, DIM = th["TEXT"], th["MUTED"], th["DIM"]
    LABEL = cfg.get("label_color", DEFAULTS["label_color"])
    ICE = cfg.get("usage_color", DEFAULTS["usage_color"])
    for k in list(ACCENT):
        ACCENT[k] = ICE


def cfg_get(cfg, key):
    v = cfg.get(key)
    return list(DEFAULTS[key]) if v is None and isinstance(DEFAULTS[key], list) else (DEFAULTS[key] if v is None else v)


class NullCard:
    """Platzhalter für ausgeblendete Kacheln (alle Aufrufe tun nichts)."""
    def __getattr__(self, _name):
        return lambda *a, **k: None


def screen_color(points):
    """Mittlere Bildschirmfarbe an einigen Punkten (z. B. Taskleiste neben der Anzeige)."""
    if not IS_WIN:
        return None
    try:
        u32, gdi = ctypes.windll.user32, ctypes.windll.gdi32
        gdi.GetPixel.restype = ctypes.c_uint32
        hdc = u32.GetDC(0)
        cols = []
        for x, y in points:
            c = gdi.GetPixel(hdc, int(x), int(y))
            if c != 0xFFFFFFFF:
                cols.append((c & 255, (c >> 8) & 255, (c >> 16) & 255))
        u32.ReleaseDC(0, hdc)
        if not cols:
            return None
        cols.sort(key=sum)
        r, g, b = cols[len(cols) // 2]  # Median: einzelne Symbole/Ausreisser ignorieren
        return "#%02x%02x%02x" % (r, g, b)
    except Exception:
        return None


def apply_glass(win, tint="#12151c", alpha=0x78):
    """Windows-Milchglas (Acrylic) hinter einem Fenster + runde Ecken (Win11). True bei Erfolg."""
    if not IS_WIN:
        return False
    try:
        win.update_idletasks()
        u32 = ctypes.windll.user32
        hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()

        class ACCENT(ctypes.Structure):
            _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                        ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]

        class WCAD(ctypes.Structure):
            _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p), ("SizeOfData", ctypes.c_size_t)]

        r, g, b = (int(tint[i:i + 2], 16) for i in (1, 3, 5))
        color = (alpha << 24) | (b << 16) | (g << 8) | r          # AABBGGRR
        ok = False
        for state in (4, 3):                                        # 4 = Acrylic, 3 = einfacher Blur
            acc = ACCENT(state, 2, color, 0)
            data = WCAD(19, ctypes.cast(ctypes.pointer(acc), ctypes.c_void_p), ctypes.sizeof(acc))
            if u32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data)):
                ok = True
                break
        pref = ctypes.c_int(2)                                      # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
        return ok
    except Exception:
        return False


def is_dark(c):
    r, g, b = (int(c[i:i + 2], 16) for i in (1, 3, 5))
    return (0.299 * r + 0.587 * g + 0.114 * b) < 128


def blend(c1, c2, a):
    """Mischt Farbe c1 mit c2 (a = Anteil von c1)."""
    x = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    y = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(p * a + q * (1 - a)) for p, q in zip(x, y))


RAM_SKIP = ("limit", "critical", "warning", "high", "low", "threshold", "max", "min", "alarm", "resolution")


def ram_temp_ok(name, value):
    """Echte RAM-Temperatur? (Grenzwerte wie 'High Limit 85 °C' ausfiltern)"""
    n = str(name).lower()
    return not any(w in n for w in RAM_SKIP) and 5 < value < 110


def ram_temp_color(t):
    if t is None:
        return MUTED
    return OK if t < 50 else WARN if t < 60 else HOT


def fmt_rate(b):
    if b is None:
        return "–"
    if b < 1000 * 1024:
        return f"{b / 1024:.0f} KB/s"
    return f"{b / 1024 / 1024:.1f} MB/s"


def temp_color(t):
    if t is None:
        return MUTED
    return OK if t < 65 else WARN if t < 82 else HOT


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ───────────────────────── Hardware-Infos ─────────────────────────
def system_info():
    """Windows-Version und Mainboard (aus der Registry)."""
    os_name, board = platform.platform(terse=True), None
    if IS_WIN:
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
            name = winreg.QueryValueEx(k, "ProductName")[0]
            try:
                disp = winreg.QueryValueEx(k, "DisplayVersion")[0]
            except OSError:
                disp = ""
            build = int(winreg.QueryValueEx(k, "CurrentBuildNumber")[0])
            if build >= 22000:
                name = name.replace("Windows 10", "Windows 11")
            os_name = f"{name} {disp}".strip()
        except Exception:
            pass
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS")
            maker = winreg.QueryValueEx(k, "BaseBoardManufacturer")[0]
            prod = winreg.QueryValueEx(k, "BaseBoardProduct")[0]
            maker = maker.replace("ASUSTeK COMPUTER INC.", "ASUS").replace("Micro-Star International Co., Ltd.", "MSI")
            board = f"{maker} {prod}".strip()
        except Exception:
            pass
    return os_name, board


def cpu_name():
    if IS_WIN:
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                               r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    return platform.processor() or "Prozessor"


def short_name(n):
    if not n:
        return ""
    for junk in ("(R)", "(TM)", "(tm)", " Processor", " CPU", "NVIDIA ", "with Radeon Graphics"):
        n = n.replace(junk, "")
    n = " ".join(n.split())
    return n if len(n) <= 30 else n[:29] + "…"


class LHMReader:
    """Liest Sensoren über LibreHardwareMonitorLib.dll (braucht Adminrechte für CPU-Temp)."""

    def __init__(self, dll):
        try:  # .NET 10-Version (coreclr) oder .NET-Framework-Version (netfx) – was vorhanden ist
            import pythonnet
            for runtime in ("coreclr", "netfx"):
                try:
                    pythonnet.load(runtime)
                    break
                except Exception:
                    continue
        except ImportError:
            pass
        import clr  # pythonnet
        sys.path.append(os.path.dirname(dll))
        clr.AddReference(dll)
        from LibreHardwareMonitor.Hardware import Computer, HardwareType, SensorType
        self.HT, self.ST = HardwareType, SensorType
        self.c = Computer()
        self.c.IsCpuEnabled = True
        self.c.IsGpuEnabled = True
        self.c.IsMemoryEnabled = True
        self.c.Open()

    def close(self):
        try:
            self.c.Close()
        except Exception:
            pass

    def read(self):
        HT, ST = self.HT, self.ST
        out = {"cpu_temp": None, "cpu_clock": None, "gpu": None, "ram_temp": None}
        gpus = []
        for hw in self.c.Hardware:
            hw.Update()
            sensors = list(hw.Sensors)
            for sub in hw.SubHardware:
                sub.Update()
                sensors += list(sub.Sensors)

            if hw.HardwareType == HT.Cpu:
                temps = {s.Name: s.Value for s in sensors if s.SensorType == ST.Temperature and s.Value is not None}
                for key in ("CPU Package", "Core (Tctl/Tdie)", "Core (Tctl)", "Tctl/Tdie", "Core Max", "Core Average"):
                    if key in temps:
                        out["cpu_temp"] = float(temps[key])
                        break
                else:
                    if temps:
                        out["cpu_temp"] = float(max(temps.values()))
                clocks = [float(s.Value) for s in sensors
                          if s.SensorType == ST.Clock and s.Value and "Core #" in str(s.Name)]
                if clocks:
                    out["cpu_clock"] = sum(clocks) / len(clocks)

            elif "Memory" in str(hw.HardwareType):
                t = [float(s.Value) for s in sensors if s.SensorType == ST.Temperature and s.Value is not None
                     and ram_temp_ok(s.Name, float(s.Value))]
                if t:
                    out["ram_temp"] = max([out["ram_temp"] or 0.0] + t)

            elif hw.HardwareType in (HT.GpuNvidia, HT.GpuAmd, HT.GpuIntel):
                g = {"name": str(hw.Name), "load": None, "temp": None, "mem_used": None,
                     "mem_total": None, "clock": None, "power": None,
                     "prio": 0 if hw.HardwareType == HT.GpuIntel else 1}
                for s in sensors:
                    if s.Value is None:
                        continue
                    v, name = float(s.Value), str(s.Name)
                    if s.SensorType == ST.Load and name == "GPU Core":
                        g["load"] = v
                    elif s.SensorType == ST.Temperature and name == "GPU Core":
                        g["temp"] = v
                    elif s.SensorType == ST.Temperature and g["temp"] is None:
                        g["temp"] = v
                    elif s.SensorType == ST.SmallData and name in ("GPU Memory Used", "D3D Dedicated Memory Used"):
                        g["mem_used"] = g["mem_used"] or v
                    elif s.SensorType == ST.SmallData and name == "GPU Memory Total":
                        g["mem_total"] = v
                    elif s.SensorType == ST.Clock and name == "GPU Core":
                        g["clock"] = v
                    elif s.SensorType == ST.Power and name in ("GPU Package", "GPU Power"):
                        g["power"] = v
                gpus.append(g)
        if gpus:
            out["gpu"] = max(gpus, key=lambda g: g["prio"])  # dedizierte GPU bevorzugen
        return out


class LHMWebReader:
    """Liest Sensoren aus dem laufenden LibreHardwareMonitor-Programm
    (Options → Remote Web Server → Run, Port 8085). Braucht kein pythonnet."""
    URL = "http://127.0.0.1:8085/data.json"
    web = True

    def __init__(self):
        self.ok = False

    @staticmethod
    def _val(txt):
        import re
        m = re.search(r"-?\d+(?:[.,]\d+)?", str(txt or ""))
        return float(m.group(0).replace(",", ".")) if m else None

    def close(self):
        pass

    def read(self):
        import json
        import urllib.request
        out = {"cpu_temp": None, "cpu_clock": None, "gpu": None, "ram_temp": None}
        try:
            with urllib.request.urlopen(self.URL, timeout=0.6) as r:
                root = json.loads(r.read().decode("utf-8", "replace"))
            self.ok = True
        except Exception:
            self.ok = False
            return out

        def walk(n):
            yield n
            for c in n.get("Children", []):
                yield from walk(c)

        def groups(hw):
            """{Gruppenname: {Sensor: Wert}} eines Hardware-Knotens."""
            res = {}
            for grp in hw.get("Children", []):
                d = res.setdefault(str(grp.get("Text", "")), {})
                for s in walk(grp):
                    v = self._val(s.get("Value")) if s is not grp else None
                    if v is not None:
                        d[str(s.get("Text", ""))] = v
            return res

        ram_temps = []
        for hw in walk(root):
            icon = str(hw.get("ImageURL", "")).lower()
            text = str(hw.get("Text", ""))
            if "cpu" in icon and out["cpu_temp"] is None:
                g = groups(hw)
                temps = g.get("Temperatures", {})
                for key in ("CPU Package", "Core (Tctl/Tdie)", "Core (Tctl)", "Tctl/Tdie", "Core Max", "Core Average"):
                    if key in temps:
                        out["cpu_temp"] = temps[key]
                        break
                else:
                    if temps:
                        out["cpu_temp"] = max(temps.values())
                clocks = [v for k, v in g.get("Clocks", {}).items() if "Core #" in k]
                if clocks:
                    out["cpu_clock"] = sum(clocks) / len(clocks)
            elif hw.get("Children"):
                temps = groups(hw).get("Temperatures", {})
                is_ram = "ram" in icon or "DIMM" in text or any(k.startswith("DIMM") for k in temps)
                if not is_ram:
                    continue
                dimm = [v for k, v in temps.items() if k.startswith("DIMM") and ram_temp_ok(k, v)]
                ram_temps += dimm or [v for k, v in temps.items() if ram_temp_ok(k, v)]
        if ram_temps:
            out["ram_temp"] = max(ram_temps)
        return out


def open_lhm():
    if not IS_WIN:
        return None, "nur Windows"
    err = "LibreHardwareMonitorLib.dll fehlt"
    for folder in (APP_DIR, os.path.join(APP_DIR, "lhm"), getattr(sys, "_MEIPASS", APP_DIR)):
        dll = os.path.join(folder, "LibreHardwareMonitorLib.dll")
        if os.path.exists(dll):
            try:
                return LHMReader(dll), None
            except Exception as e:  # noqa: BLE001
                err = f"LHM-Fehler: {e.__class__.__name__}"
            break
    return LHMWebReader(), err  # Ausweichweg: laufendes LibreHardwareMonitor-Programm


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class NvidiaSmi:
    FIELDS = "name,utilization.gpu,temperature.gpu,memory.used,memory.total,clocks.gr,power.draw"

    def __init__(self):
        self.exe = shutil.which("nvidia-smi")
        if not self.exe and IS_WIN:
            p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
            if os.path.exists(p):
                self.exe = p

    def read(self):
        if not self.exe:
            return None
        try:
            r = subprocess.run([self.exe, f"--query-gpu={self.FIELDS}", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=3, creationflags=CREATE_NO_WINDOW)
        except Exception:
            return None
        lines = r.stdout.strip().splitlines()
        if r.returncode != 0 or not lines:
            return None
        p = [x.strip() for x in lines[0].split(",")]
        if len(p) < 7:
            return None
        return {"name": p[0], "load": num(p[1]), "temp": num(p[2]), "mem_used": num(p[3]),
                "mem_total": num(p[4]), "clock": num(p[5]), "power": num(p[6])}


class RTSSReader:
    """FPS aus RivaTuner Statistics Server (RTSS, kommt z. B. mit MSI Afterburner).
    Liest dessen geteilten Speicher 'RTSSSharedMemoryV2' – nur lesend."""

    def __init__(self):
        self.ok = False

    def read(self):
        import struct
        if not IS_WIN:
            return None
        k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
        k32.OpenFileMappingW.restype = ctypes.c_void_p
        k32.MapViewOfFile.restype = ctypes.c_void_p
        k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                      ctypes.c_uint32, ctypes.c_size_t]
        k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.OpenFileMappingW(0x0004, False, "RTSSSharedMemoryV2")  # FILE_MAP_READ
        if not h:
            self.ok = False
            return None
        view = k32.MapViewOfFile(h, 0x0004, 0, 0, 0)
        try:
            if not view:
                self.ok = False
                return None
            sig, _ver, e_size, a_off, a_cnt = struct.unpack("<5I", ctypes.string_at(view, 20))
            if sig != 0x52545353 or not e_size:  # 'RTSS'
                self.ok = False
                return None
            self.ok = True
            fg_pid = ctypes.c_ulong()
            u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), ctypes.byref(fg_pid))
            now = k32.GetTickCount()
            best = None
            for i in range(min(a_cnt, 256)):
                raw = ctypes.string_at(view + a_off + i * e_size, 284)
                pid = struct.unpack_from("<I", raw, 0)[0]
                if not pid:
                    continue
                t0, t1, frames = struct.unpack_from("<3I", raw, 268)
                age = (now - t1) & 0xFFFFFFFF
                if t1 <= t0 or 3000 < age < 0x80000000:  # veraltet
                    continue
                fps = 1000.0 * frames / (t1 - t0)
                name = raw[4:264].split(b"\0")[0].decode("mbcs", "replace")
                name = os.path.splitext(os.path.basename(name))[0]
                entry = {"fps": fps, "name": name, "fg": pid == fg_pid.value}
                if entry["fg"]:
                    return entry
                if best is None or fps > best["fps"]:
                    best = entry
            return best
        except Exception:
            return None
        finally:
            if view:
                k32.UnmapViewOfFile(view)
            k32.CloseHandle(h)


LOCAL_DIR = os.path.join(os.environ.get("LOCALAPPDATA", APP_DIR), APP_KEY)
LHM_DIR = os.path.join(LOCAL_DIR, "LibreHardwareMonitor")
INSTALL_DIR = os.path.join(os.environ.get("LOCALAPPDATA", APP_DIR), "Programs", APP_KEY)


def find_lhm_exe():
    """Sucht LibreHardwareMonitor.exe in üblichen Ordnern."""
    import glob
    home = os.path.expanduser("~")
    pats = [os.path.join(LHM_DIR, "LibreHardwareMonitor.exe"),
            os.path.join(LHM_DIR, "*", "LibreHardwareMonitor.exe"),
            os.path.join(APP_DIR, "LibreHardwareMonitor.exe"),
            os.path.join(APP_DIR, "*", "LibreHardwareMonitor.exe"),
            os.path.join(APP_DIR, "*", "*", "LibreHardwareMonitor.exe"),
            os.path.join(home, "Downloads", "LibreHardwareMonitor*", "LibreHardwareMonitor.exe"),
            os.path.join(home, "Downloads", "LibreHardwareMonitor*", "*", "LibreHardwareMonitor.exe"),
            os.path.join(home, "Desktop", "LibreHardwareMonitor*", "LibreHardwareMonitor.exe"),
            os.path.join(home, "Documents", "LibreHardwareMonitor*", "LibreHardwareMonitor.exe"),
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "LibreHardwareMonitor*",
                         "LibreHardwareMonitor.exe"),
            r"C:\LibreHardwareMonitor*\LibreHardwareMonitor.exe"]
    for pat in pats:
        hits = glob.glob(pat)
        if hits:
            return hits[0]
    return None


def launch_lhm():
    """Startet LibreHardwareMonitor mit Adminrechten (UAC-Abfrage), minimiert."""
    exe = find_lhm_exe()
    if not exe or not IS_WIN:
        return False
    try:
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, None, os.path.dirname(exe), 7)
        return r > 32
    except Exception:
        return False


def process_running(name):
    name = name.lower()
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() == name:
                return True
        except Exception:
            pass
    return False


def find_rtss_exe():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            p = os.path.join(base, "RivaTuner Statistics Server", "RTSS.exe")
            if os.path.exists(p):
                return p
    return None


def start_helpers():
    """Startet LibreHardwareMonitor und RTSS, falls sie noch nicht laufen."""
    if not IS_WIN:
        return
    if not process_running("LibreHardwareMonitor.exe"):
        exe = find_lhm_exe()
        if exe:
            try:
                lhm_enable_webserver(exe)   # Webserver sicher eingeschaltet, bevor es startet
            except Exception:
                pass
        launch_lhm()
    if not process_running("RTSS.exe"):
        exe = find_rtss_exe()
        if exe:
            try:
                ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, None, os.path.dirname(exe), 7)
            except Exception:
                pass


def already_running():
    """Verhindert, dass der System Monitor doppelt läuft."""
    if not IS_WIN:
        return False
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    already_running.handle = k32.CreateMutexW(None, False, "Local\\PerformanceOverviewApp")
    return k32.GetLastError() in (183, 5)  # existiert schon / gehört laufender Admin-Instanz


class NVML:
    """NVIDIA-Werte direkt aus dem Treiber (nvml.dll) – viel schneller als nvidia-smi zu starten."""

    def __init__(self):
        self.ok, self.lib, self.h = False, None, None
        if not IS_WIN:
            return
        for p in (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"),
                  os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                               "NVIDIA Corporation", "NVSMI", "nvml.dll")):
            if os.path.exists(p):
                try:
                    self.lib = ctypes.CDLL(p)
                    break
                except OSError:
                    continue
        if not self.lib:
            return
        try:
            if self.lib.nvmlInit_v2() != 0:
                return
            h = ctypes.c_void_p()
            if self.lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(h)) != 0:
                return
            buf = ctypes.create_string_buffer(96)
            self.lib.nvmlDeviceGetName(h, buf, 96)
            self.h, self.name, self.ok = h, buf.value.decode(errors="replace"), True
        except Exception:
            self.ok = False

    def read(self):
        if not self.ok:
            return None

        class UTIL(ctypes.Structure):
            _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

        class MEM(ctypes.Structure):
            _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]

        lib, h = self.lib, self.h
        u, t, m, pw, clk = UTIL(), ctypes.c_uint(), MEM(), ctypes.c_uint(), ctypes.c_uint()
        if lib.nvmlDeviceGetUtilizationRates(h, ctypes.byref(u)) != 0:
            return None
        ok_t = lib.nvmlDeviceGetTemperature(h, 0, ctypes.byref(t)) == 0        # 0 = GPU-Kern
        ok_m = lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(m)) == 0
        ok_p = lib.nvmlDeviceGetPowerUsage(h, ctypes.byref(pw)) == 0            # Milliwatt
        ok_c = lib.nvmlDeviceGetClockInfo(h, 0, ctypes.byref(clk)) == 0         # 0 = Grafiktakt
        return {"name": self.name, "load": float(u.gpu), "temp": float(t.value) if ok_t else None,
                "mem_used": m.used / 1048576 if ok_m else None, "mem_total": m.total / 1048576 if ok_m else None,
                "clock": float(clk.value) if ok_c else None, "power": pw.value / 1000 if ok_p else None}


class Poller(threading.Thread):
    """Fragt eine (evtl. langsame) Quelle in einem eigenen Thread ab und merkt sich den letzten Wert.
    So bremst eine hängende Quelle die anderen Werte nicht aus."""

    def __init__(self, fn, interval):
        super().__init__(daemon=True)
        self.fn, self.interval, self.value, self.stamp = fn, interval, None, 0.0
        self.start()

    def run(self):
        while True:
            t0 = time.time()
            try:
                self.value, self.stamp = self.fn(), time.time()
            except Exception:
                pass
            time.sleep(max(0.05, self.interval - (time.time() - t0)))

    def get(self, max_age=None):
        if max_age is not None and time.time() - self.stamp > max_age:
            return None
        return self.value


class Collector(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.data, self.seq = None, 0
        self.lhm, self.lhm_error = None, "wird geladen…"
        self.nv = NvidiaSmi()
        self.rtss = RTSSReader()
        self.cpu = short_name(cpu_name())
        self.cores = psutil.cpu_count(logical=False) or 0
        self.threads = psutil.cpu_count(logical=True) or 0
        psutil.cpu_percent(None)

    def run(self):
        try:
            start_helpers()
        except Exception:
            pass
        self.lhm, self.lhm_error = open_lhm()
        # langsame Quellen in eigenen Threads
        self.nvml = NVML()
        self.p_lhm = Poller(lambda: self.lhm.read() if self.lhm else {}, INTERVAL)
        self.p_gpu = Poller(lambda: self.nvml.read() if self.nvml.ok else self.nv.read(), INTERVAL)
        self.p_wifi = Poller(self._wifi_query, 10.0)
        misses, launched = 0, False
        while True:
            # LibreHardwareMonitor läuft nicht? -> einmal automatisch starten
            if getattr(self.lhm, "web", False) and self.seq > 0:
                misses = 0 if self.lhm.ok else misses + 1
                if misses >= 3 and not launched:
                    launched = True
                    launch_lhm()
            t0 = time.time()
            try:
                d = self.sample()
                with self.lock:
                    self.data, self.seq = d, self.seq + 1
            except Exception:
                pass
            time.sleep(max(0.1, INTERVAL - (time.time() - t0)))

    def sample(self):
        if hasattr(self, "p_lhm"):
            lh = self.p_lhm.get(max_age=10) or {}
        else:
            lh = self.lhm.read() if self.lhm else {}
        clock = lh.get("cpu_clock")
        if clock is None:
            try:
                f = psutil.cpu_freq()
                clock = f.current if f else None
            except Exception:
                clock = None
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        gpu = (self.p_gpu.get(max_age=10) if hasattr(self, "p_gpu") else self.nv.read()) or lh.get("gpu")
        fps = self.rtss.read()
        net = self.net_rates()
        return {
            "cpu": {"load": psutil.cpu_percent(None), "temp": lh.get("cpu_temp"), "clock": clock},
            "gpu": gpu,
            "ram": {"load": vm.percent, "used": vm.used / 1024 ** 3, "total": vm.total / 1024 ** 3,
                    "avail": vm.available / 1024 ** 3, "swap": sw.used / 1024 ** 3,
                    "temp": lh.get("ram_temp")},
            "fps": fps,
            "net": net,
            "disk": self.disk_info(),
        }

    NET_SKIP = ("loopback", "vethernet", "vmware", "virtualbox", "bluetooth", "hyper-v", "npcap",
                "teredo", "isatap", "pseudo", "tailscale", "zerotier")

    def net_rates(self):
        """Download/Upload in Bytes/s über alle echten Netzwerkadapter (WLAN + LAN)."""
        now = time.time()
        rx = tx = 0
        try:
            for name, c in psutil.net_io_counters(pernic=True).items():
                if any(w in name.lower() for w in self.NET_SKIP):
                    continue
                rx += c.bytes_recv
                tx += c.bytes_sent
        except Exception:
            return None
        prev = getattr(self, "_net_prev", None)
        self._net_prev = (now, rx, tx)
        out = {"down": 0.0, "up": 0.0, "rx_total": rx, "tx_total": tx}
        if prev and now > prev[0]:
            dt = now - prev[0]
            out["down"] = max(0.0, (rx - prev[1]) / dt)
            out["up"] = max(0.0, (tx - prev[2]) / dt)
        p = getattr(self, "p_wifi", None)
        out.update((p.get() if p else None) or {"ssid": None, "signal": None})
        return out

    def _wifi_query(self):
        self._wifi = None          # Cache umgehen: der Poller ruft nur alle 10 s auf
        return self.wifi_info()

    def wifi_info(self):
        """WLAN-Name und Signalstärke (alle 10 s über 'netsh wlan show interfaces')."""
        now = time.time()
        cache = getattr(self, "_wifi", None)
        if cache and now - cache[0] < 10:
            return cache[1]
        info = {"ssid": None, "signal": None}
        if IS_WIN:
            try:
                r = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True,
                                   errors="replace", timeout=3, creationflags=CREATE_NO_WINDOW)
                ifaces, cur = [], None
                for line in r.stdout.splitlines():
                    if ":" not in line:
                        continue
                    k, v = [x.strip() for x in line.split(":", 1)]
                    if k in ("Name",):           # neuer Adapter-Block
                        cur = {"ssid": None, "signal": None}
                        ifaces.append(cur)
                    elif cur is None:
                        continue
                    elif k == "SSID" and v:
                        cur["ssid"] = v
                    elif k == "Signal" and v.endswith("%"):
                        cur["signal"] = num(v.rstrip("%"))
                live = [i for i in ifaces if i["ssid"]]  # nur verbundene Adapter haben eine SSID
                if live:
                    info = max(live, key=lambda i: i["signal"] or 0)
            except Exception:
                pass
        self._wifi = (now, info)
        return info

    def disk_info(self):
        """Belegung der lokalen Laufwerke + Lese-/Schreibgeschwindigkeit."""
        now = time.time()
        drives = []
        try:
            for part in psutil.disk_partitions(all=False):
                opts = part.opts.lower()
                if IS_WIN and ("cdrom" in opts or "fixed" not in opts):
                    continue
                try:
                    u = psutil.disk_usage(part.mountpoint)
                except Exception:
                    continue
                drives.append({"name": part.mountpoint.rstrip("\\/") or part.mountpoint,
                               "used": u.used, "total": u.total, "pct": u.percent})
        except Exception:
            pass
        read = write = None
        try:
            io = psutil.disk_io_counters()
            prev = getattr(self, "_disk_prev", None)
            self._disk_prev = (now, io.read_bytes, io.write_bytes)
            if prev and now > prev[0]:
                read = max(0.0, (io.read_bytes - prev[1]) / (now - prev[0]))
                write = max(0.0, (io.write_bytes - prev[2]) / (now - prev[0]))
        except Exception:
            pass
        return {"drives": drives[:3], "read": read, "write": write}


# ───────────────────────── Oberfläche ─────────────────────────
try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk
    try:
        from PIL import ImageGrab   # Bildschirmfoto für den Glas-Stil (nur Windows/macOS)
    except Exception:
        ImageGrab = None
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def ring_image(size, width, pct, color):
    """Kantengeglätteter Ring mit runden Enden und leichtem Glow (Pillow)."""
    import math
    ss = 4
    S, w, m = size * ss, width * ss, int(size * ss * 0.08)
    box = (m, m, S - m, S - m)
    rc = (S - 2 * m) / 2 - w / 2          # Radius der Strichmitte
    cx = cy = S / 2
    base = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(base).ellipse(box, outline=_rgb(TRACK) + (255,), width=int(w))
    if pct > 0.2:
        arc = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(arc)
        col = _rgb(color) + (255,)
        start, end = -90.0, -90.0 + 3.6 * min(pct, 99.9)
        d.arc(box, start, end, fill=col, width=int(w))
        for a in (start, end):
            t = math.radians(a)
            x, y = cx + rc * math.cos(t), cy + rc * math.sin(t)
            d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=col)
        glow = arc.resize((size, size), Image.LANCZOS).filter(ImageFilter.GaussianBlur(size * 0.045))
        glow.putalpha(glow.getchannel("A").point(lambda a: int(a * 0.55)))
        out = Image.alpha_composite(base.resize((size, size), Image.LANCZOS), glow)
        return Image.alpha_composite(out, arc.resize((size, size), Image.LANCZOS))
    return base.resize((size, size), Image.LANCZOS)


def round_rect(cv, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, splinesteps=24, **kw)


class Card:
    def __init__(self, app, key, title, x, y, w, h):
        self.cv, s = app.cv, app.s
        self.key, self.accent = key, ACCENT[key]
        self.x, self.y, self.w, self.h = x, y, w, h
        self.hist = deque([0.0] * HISTORY, maxlen=HISTORY)
        self.started = False
        cv = self.cv

        round_rect(cv, x, y, x + w, y + h, s(18), fill=CARD, outline=CARD_BORDER)
        cv.create_oval(x + s(20), y + s(24), x + s(28), y + s(32), fill=LABEL, outline="")
        cv.create_text(x + s(36), y + s(28), text=title, anchor="w", fill=LABEL, font=(FONT, -s(14), "bold"))
        self.sub = cv.create_text(x + s(20), y + s(50), text="", anchor="w", fill=MUTED, font=(FONT, -s(11)))

        # Ring
        self.cx, self.cy, r = x + w / 2, y + s(128), s(52)
        self.r, self.ring_w = r, s(11)
        self.last_pct = None
        if HAS_PIL:
            self.ring_size = int((r + self.ring_w / 2) * 2 / 0.84)
            self.ring = cv.create_image(self.cx, self.cy, anchor="center")
        else:  # Ausweich-Zeichnung ohne Pillow
            cv.create_oval(self.cx - r, self.cy - r, self.cx + r, self.cy + r, outline=TRACK, width=self.ring_w)
            self.ring = cv.create_line(0, 0, 0, 0, fill=self.accent, width=self.ring_w,
                                       capstyle="round", smooth=True, state="hidden")
        self.pct = cv.create_text(self.cx, self.cy - s(5), text="–", fill=ICE, font=(FONT, -s(30), "bold"))
        cv.create_text(self.cx, self.cy + s(22), text="Auslastung", fill=MUTED, font=(FONT, -s(10)))

        # Werte-Zeilen
        self.rows = []
        for i in range(3):
            ry = y + s(208) + i * s(22)
            lab = cv.create_text(x + s(20), ry, text="", anchor="w", fill=MUTED, font=(FONT, -s(12)))
            val = cv.create_text(x + w - s(20), ry, text="", anchor="e", fill=TEXT, font=(FONT, -s(12), "bold"))
            self.rows.append((lab, val))

        # Verlauf
        self.gx1, self.gx2 = x + s(16), x + w - s(16)
        self.gy1, self.gy2 = y + s(272), y + h - s(14)
        cv.create_line(self.gx1, self.gy2, self.gx2, self.gy2, fill=CARD_BORDER)
        self.area = cv.create_polygon(0, 0, 0, 0, 0, 0, fill=blend(self.accent, CARD, 0.16), outline="")
        self.line = cv.create_line(0, 0, 0, 0, fill=self.accent, width=s(2), smooth=True)

    def set_value(self, v, has_data=True):
        import math
        v = max(0.0, min(100.0, v))
        key = round(v * 2) / 2
        if key != self.last_pct:
            self.last_pct = key
            if HAS_PIL:
                self._img = ImageTk.PhotoImage(ring_image(self.ring_size, self.ring_w, key, self.accent))
                self.cv.itemconfigure(self.ring, image=self._img)
            elif key < 0.5:
                self.cv.itemconfigure(self.ring, state="hidden")
            else:
                n = max(2, int(key / 2))
                pts = []
                for i in range(n + 1):
                    t = math.radians(-90 + 3.6 * min(key, 99.9) * i / n)
                    pts += [self.cx + self.r * math.cos(t), self.cy + self.r * math.sin(t)]
                self.cv.coords(self.ring, *pts)
                self.cv.itemconfigure(self.ring, state="normal")
        self.cv.itemconfigure(self.pct, text=f"{v:.0f}%" if has_data else "–")

    def set_info(self, subtitle, rows):
        self.cv.itemconfigure(self.sub, text=subtitle)
        for (lab, val), (l_txt, v_txt, col) in zip(self.rows, rows):
            self.cv.itemconfigure(lab, text=l_txt)
            self.cv.itemconfigure(val, text=v_txt, fill=col or TEXT)

    def push(self, v):
        v = max(0.0, min(100.0, v or 0.0))
        if not self.started:  # Verlauf mit erstem Wert füllen statt mit Nullen
            self.hist.extend([v] * HISTORY)
            self.started = True
        self.hist.append(v)
        n = len(self.hist)
        dx = (self.gx2 - self.gx1) / (n - 1)
        hgt = self.gy2 - self.gy1
        pts = []
        for i, val in enumerate(self.hist):
            pts += [self.gx1 + i * dx, self.gy2 - hgt * val / 100]
        self.cv.coords(self.line, *pts)
        self.cv.coords(self.area, self.gx1, self.gy2, *pts, self.gx2, self.gy2)


class _RECT(ctypes.Structure):
    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]


def taskbar_geometry():
    """Liefert (Taskleisten-Rechteck, linke Kante des Infobereichs/Uhr) in Pixeln."""
    u = ctypes.windll.user32
    tray = u.FindWindowW("Shell_TrayWnd", None)
    if not tray:
        return None, None
    r = _RECT()
    u.GetWindowRect(tray, ctypes.byref(r))
    notify = u.FindWindowExW(tray, None, "TrayNotifyWnd", None)
    n_left = None
    if notify:
        n = _RECT()
        u.GetWindowRect(notify, ctypes.byref(n))
        if n.r > n.l:
            n_left = n.l
    return (r.l, r.t, r.r, r.b), n_left


def fullscreen_app_active():
    """True, wenn gerade ein Spiel/Video im Vollbild läuft (dann Anzeige ausblenden)."""
    u = ctypes.windll.user32
    hwnd = u.GetForegroundWindow()
    if not hwnd:
        return False
    buf = ctypes.create_unicode_buffer(64)
    u.GetClassNameW(hwnd, buf, 64)
    if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False
    r = _RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return r.l <= 0 and r.t <= 0 and r.r >= u.GetSystemMetrics(0) and r.b >= u.GetSystemMetrics(1)


CONFIG = os.path.join(os.environ.get("APPDATA", APP_DIR), APP_KEY, "config.json")
_OLD_CONFIG = os.path.join(os.environ.get("APPDATA", APP_DIR), "SystemMonitor", "config.json")
if not os.path.exists(CONFIG) and os.path.exists(_OLD_CONFIG):  # Einstellungen der Vorversion übernehmen
    try:
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        shutil.copyfile(_OLD_CONFIG, CONFIG)
    except Exception:
        pass


def load_cfg():
    import json
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(cfg):
    import json
    try:
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
    except Exception:
        pass


def _rgba(c, a=255):
    return (int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16), a)


_FONTS = {}


def pil_font(size, bold=False):
    """Segoe UI für das Zeichnen mit Pillow (Ausweich: Arial, dann Standardschrift)."""
    key = (size, bold)
    if key not in _FONTS:
        from PIL import ImageFont
        names = ("segoeuib.ttf", "arialbd.ttf") if bold else ("segoeui.ttf", "arial.ttf")
        f = None
        for n in names:
            try:
                f = ImageFont.truetype(n, size)
                break
            except Exception:
                continue
        _FONTS[key] = f or ImageFont.load_default()
    return _FONTS[key]


class LayeredWindow:
    """Echt transparentes Fenster: Inhalt als Bild mit Alpha pro Pixel (UpdateLayeredWindow).
    Hintergrund mit Deckkraft 1/255 = unsichtbar, aber klickbar."""

    def __init__(self, win):
        u32 = ctypes.windll.user32
        u32.GetParent.restype = ctypes.c_void_p
        u32.GetParent.argtypes = [ctypes.c_void_p]
        self.hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
        u32.GetWindowLongW.restype = ctypes.c_long
        u32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        ex = u32.GetWindowLongW(self.hwnd, -20)                    # GWL_EXSTYLE
        u32.SetWindowLongW(self.hwnd, -20, ex | 0x80000)           # WS_EX_LAYERED

    def show(self, img):
        from PIL import ImageChops
        w, h = img.size
        r, g, b, a = img.split()
        data = Image.merge("RGBA", (ImageChops.multiply(b, a), ImageChops.multiply(g, a),
                                    ImageChops.multiply(r, a), a)).tobytes()   # BGRA, vormultipliziert
        u32, gdi = ctypes.windll.user32, ctypes.windll.gdi32
        vp = ctypes.c_void_p
        u32.GetDC.restype = vp
        u32.GetDC.argtypes = [vp]
        u32.ReleaseDC.argtypes = [vp, vp]
        gdi.CreateCompatibleDC.restype = vp
        gdi.CreateCompatibleDC.argtypes = [vp]
        gdi.CreateDIBSection.restype = vp
        gdi.CreateDIBSection.argtypes = [vp, vp, ctypes.c_uint, ctypes.POINTER(vp), vp, ctypes.c_uint32]
        gdi.SelectObject.restype = vp
        gdi.SelectObject.argtypes = [vp, vp]
        gdi.DeleteObject.argtypes = [vp]
        gdi.DeleteDC.argtypes = [vp]
        u32.UpdateLayeredWindow.argtypes = [vp, vp, vp, vp, vp, vp, ctypes.c_uint32, vp, ctypes.c_uint32]

        class BIH(ctypes.Structure):
            _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16),
                        ("biCompression", ctypes.c_uint32), ("biSizeImage", ctypes.c_uint32),
                        ("biXPelsPerMeter", ctypes.c_int32), ("biYPelsPerMeter", ctypes.c_int32),
                        ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]

        class PT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class SZ(ctypes.Structure):
            _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

        class BF(ctypes.Structure):
            _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                        ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

        screen = u32.GetDC(None)
        mem = gdi.CreateCompatibleDC(screen)
        bits = vp()
        bih = BIH(40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        hbmp = gdi.CreateDIBSection(mem, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
        ok = False
        if hbmp and bits:
            ctypes.memmove(bits, data, len(data))
            old = gdi.SelectObject(mem, hbmp)
            ok = bool(u32.UpdateLayeredWindow(self.hwnd, screen, None, ctypes.byref(SZ(w, h)), mem,
                                              ctypes.byref(PT(0, 0)), 0, ctypes.byref(BF(0, 0, 255, 1)), 2))
            gdi.SelectObject(mem, old)
            gdi.DeleteObject(hbmp)
        gdi.DeleteDC(mem)
        u32.ReleaseDC(None, screen)
        return ok


class TaskbarWidget:
    """Kompakte Live-Anzeige, die in der Taskleiste links neben der Uhr sitzt.
    Linksklick: Detailfenster ein/aus · Ziehen: verschieben · Rechtsklick: Menü."""
    KEY = "#010203"  # transparente Farbe

    def __init__(self, app):
        self.app = app
        self.cfg = load_cfg()
        self.k = BAR_SIZES.get(self.cfg.get("bar_size", "Normal"), 1.0)
        self.glass = IS_WIN and self.cfg.get("bar_style", "Standard") == "Glas"
        if self.glass:  # helle Schrift auf Milchglas, unabhängig vom Farbschema
            self.c_text, self.c_muted, self.c_track = "#f3f5f9", "#c4cbd7", "#4d5361"
            self.c_border, self.c_sep, self.c_bg = "", "#454b58", "#1a1d24"
        else:
            self.c_text, self.c_muted, self.c_track = TEXT, MUTED, TRACK
            self.c_border, self.c_sep, self.c_bg = CARD_BORDER, CARD_BORDER, CARD
        s = self.s
        self.top = tk.Toplevel(app.root)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg=self.KEY)
        # Glas-Stil: echt transparentes Fenster (nur Windows + Pillow). Sonst Farbschlüssel-Transparenz.
        self.layered = None
        if self.glass and HAS_PIL:
            try:
                self.top.update_idletasks()
                self.layered = LayeredWindow(self.top)
            except Exception:
                self.layered = None
        if not self.layered:
            try:
                self.top.attributes("-transparentcolor", self.KEY)
            except tk.TclError:
                pass

        tb, _ = taskbar_geometry() if IS_WIN else (None, None)
        tb_h = (tb[3] - tb[1]) if tb else s(48)
        widths = {"cpu": 132, "gpu": 96, "ram": 96, "fps": 92, "net": 116}
        labels = {"cpu": "CPU", "gpu": "GPU", "ram": "RAM", "fps": "FPS", "net": "NET"}
        bh_ = set(cfg_get(self.cfg, "bar_hidden"))
        keys = [k for k in cfg_get(self.cfg, "bar_cols") if k in widths and k not in bh_] or ["cpu"]
        cols = [(k, labels[k], widths[k]) for k in keys]
        self.W = sum(s(w) for _, _, w in cols)
        self.H = max(s(30), min(tb_h - s(8), s(42)))
        self.cv = tk.Canvas(self.top, width=self.W, height=self.H, bg=self.KEY, highlightthickness=0,
                            cursor="hand2")
        self.cv.pack()
        self.pill = round_rect(self.cv, 1, 1, self.W - 1, self.H - 1, s(8 if self.glass else 10),
                               fill=self.c_bg if self.glass else CARD, outline=self.c_border)
        self.glass_bg = None
        self.bg_item = self.cv.create_image(0, 0, anchor="nw") if self.glass else None
        if self.bg_item:
            self.cv.tag_lower(self.bg_item)
        self._bgimg, self._grab_pos = None, None

        self.items = {}
        self.layout = []
        self.state = {"ghz": "", "down": "↓ –", "up": "↑ –"}
        self.ram_range = (-1, -1)
        self.ghz = None
        y1, y2 = self.H * 0.32, self.H * 0.70
        x = 0
        for i, (k, lab, w) in enumerate(cols):
            x0, x1 = x + s(10), x + s(w) - s(10)
            if i and not self.glass:
                self.cv.create_line(x, s(8), x, self.H - s(8), fill=self.c_sep)
            lab_id = self.cv.create_text(x0, y1, text=lab, anchor="w", fill=LABEL, font=(FONT, -s(11), "bold"))
            self.layout.append({"k": k, "lab": lab, "x0": x0, "x1": x1, "y1": y1, "y2": y2,
                                "bx1": x0 + (x1 - x0) * (0.40 if k == "cpu" else 0.45)})
            self.state[k] = {"main": "–", "pct": 0.0, "sub": "", "col": None}
            if k == "net":
                down = self.cv.create_text(x1, y1, text="↓ –", anchor="e", fill=ICE, font=(FONT, -s(11), "bold"))
                up = self.cv.create_text(x1, y2, text="↑ –", anchor="e", fill=blend(ICE, self.c_bg, 0.7),
                                         font=(FONT, -s(11)))
                self.items[k] = (down, up)
            else:
                pct = self.cv.create_text(x1, y1, text="–", anchor="e", fill=ICE, font=(FONT, -s(12), "bold"))
                bx1 = x0 + (x1 - x0) * (0.40 if k == "cpu" else 0.45)
                bh = s(4)
                self.cv.create_rectangle(x0, y2 - bh / 2, bx1, y2 + bh / 2, fill=self.c_track, outline="")
                bar = self.cv.create_rectangle(x0, y2 - bh / 2, x0, y2 + bh / 2, fill=ICE, outline="")
                sub = self.cv.create_text(x1, y2, text="", anchor="e", fill=self.c_muted, font=(FONT, -s(11)))
                self.items[k] = (pct, bar, sub, x0, bx1)
                if k == "cpu":  # Takt direkt neben "CPU"
                    self.cv.update_idletasks()
                    bb = self.cv.bbox(lab_id)
                    gx = (bb[2] if bb else x0 + s(26)) + s(5)
                    self.ghz = self.cv.create_text(gx, y1, text="", anchor="w", fill=self.c_muted,
                                                   font=(FONT, -s(10)))
            if k == "ram":
                self.ram_range = (x, x + s(w))
            x += s(w)

        self.drag = None
        self.top.bind("<ButtonPress-1>", self.on_press)
        self.top.bind("<B1-Motion>", self.on_drag)
        self.top.bind("<ButtonRelease-1>", self.on_release)
        self.top.bind("<Button-3>", self.on_menu)
        self.menu = tk.Menu(self.top, tearoff=0, bg=CARD, fg=TEXT, activebackground=TRACK,
                            activeforeground=TEXT, bd=0)
        self.menu.add_command(label=f"{APP_NAME} {APP_BY}  v{VERSION}", state="disabled")
        self.menu.add_separator()
        self.menu.add_command(label="Detailansicht öffnen/schliessen", command=app.toggle_main)
        self.menu.add_command(label="RAM: Programme anzeigen", command=app.open_ram)
        self.menu.add_command(label="Einstellungen…", command=app.open_settings)
        self.menu.add_command(label="Einrichtung (Autostart, Verknüpfung)…", command=app.open_setup)
        self.menu.add_command(label="Fehlerbehebung…", command=app.open_trouble)
        self.menu.add_command(label="Nach Updates suchen", command=lambda: app.check_updates(manual=True))
        self.menu.add_command(label="Position zurücksetzen", command=self.reset_pos)
        self.overlay_var = tk.BooleanVar(value=self.cfg.get("overlay", True))
        self.menu.add_checkbutton(label="In Spielen als Overlay anzeigen (oben links)",
                                  variable=self.overlay_var, command=self.toggle_overlay)
        self.overlay = False
        self.tb_rect, self.tb_hidden, self.fullscreen = None, False, False
        self.menu.add_separator()
        self.menu.add_command(label="Beenden", command=app.quit)

        self.place()
        if self.glass:
            self.top.after(800, lambda: self.update_glass_bg(force=True))
        self.top.after(500, self.keep_on_top)
        self.top.after(100, self.watch_taskbar)

    def s(self, v):
        return max(1, int(round(self.app.scale * self.k * v)))

    # Position: Abstand zur Uhr wird gespeichert
    def place(self):
        s = self.s
        tb, n_left = taskbar_geometry() if IS_WIN else (None, None)
        if tb is None:
            sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
            tb, n_left = (0, sh - s(48), sw, sh), sw - s(320)
        if n_left is None:
            n_left = tb[2] - s(320)
        gap = self.cfg.get("gap", s(8))
        x = int(n_left - self.W - gap)
        y = int(tb[1] + (tb[3] - tb[1] - self.H) / 2)
        self.n_left = n_left
        self.top.geometry(f"{self.W}x{self.H}+{x}+{y}")

    def toggle_overlay(self):
        self.cfg["overlay"] = bool(self.overlay_var.get())
        save_cfg(self.cfg)

    def render(self):
        """Glas-Stil: Anzeige als transparentes Bild zeichnen – nur Schrift und Balken sichtbar."""
        s, W, H = self.s, self.W, self.H
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        alpha = GLASS_TINTS.get(self.cfg.get("bar_tint", "Klar")) or 0
        if self.overlay:
            bg = (13, 15, 20, 210)                 # im Spiel: lesbare dunkle Fläche
        elif alpha:
            bg = (11, 13, 18, alpha)               # leichte Tönung
        else:
            bg = (0, 0, 0, 1)                      # unsichtbar, aber klickbar
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=s(8), fill=bg)
        f_lab, f_main = pil_font(s(11), True), pil_font(s(12), True)
        f_sub, f_ghz = pil_font(s(11)), pil_font(s(10))
        txt_muted = _rgba(self.c_muted)
        bh = s(4)
        for c in self.layout:
            k, x0, x1, y1, y2, bx1 = c["k"], c["x0"], c["x1"], c["y1"], c["y2"], c["bx1"]
            d.text((x0, y1), c["lab"], font=f_lab, fill=_rgba(LABEL), anchor="lm")
            if k == "net":
                d.text((x1, y1), self.state["down"], font=f_lab, fill=_rgba(ICE), anchor="rm")
                d.text((x1, y2), self.state["up"], font=f_sub, fill=_rgba(blend(ICE, "#1a1d24", 0.75)), anchor="rm")
                continue
            st = self.state[k]
            if k == "cpu" and self.state["ghz"]:
                gx = x0 + d.textlength(c["lab"], font=f_lab) + s(5)
                d.text((gx, y1), self.state["ghz"], font=f_ghz, fill=txt_muted, anchor="lm")
            d.text((x1, y1), st["main"], font=f_main, fill=_rgba(ICE), anchor="rm")
            d.rectangle((x0, y2 - bh / 2, bx1, y2 + bh / 2), fill=_rgba(self.c_track))
            p = max(0.0, min(100.0, st["pct"]))
            if p > 0:
                d.rectangle((x0, y2 - bh / 2, x0 + (bx1 - x0) * p / 100, y2 + bh / 2), fill=_rgba(ICE))
            col = st["col"] if st["col"] not in (None, MUTED) else self.c_muted
            d.text((x1, y2), st["sub"] or "", font=f_sub, fill=_rgba(col), anchor="rm")
        try:
            if not self.layered.show(img):
                raise RuntimeError("UpdateLayeredWindow fehlgeschlagen")
        except Exception:
            # Ausweichweg: klassische Anzeige mit Farbschlüssel
            self.layered = None
            try:
                self.top.attributes("-transparentcolor", self.KEY)
            except tk.TclError:
                pass
            self.update_glass_bg(force=True)

    def update_glass_bg(self, force=False):
        """Glas-Stil: Hintergrund = Bildschirmfoto der Taskleiste genau an dieser Stelle
        (gleiche Farbe, gleicher Verlauf). Bleibt überall klickbar, Schrift bleibt scharf.
        Ohne Pillow/ImageGrab: einfarbig in der gemessenen Taskleistenfarbe."""
        if not self.glass:
            return
        if self.layered:
            self.render()
            return
        alpha = GLASS_TINTS.get(self.cfg.get("bar_tint", "Klar")) or 0
        if self.overlay:  # im Spiel-Overlay: dunkle Fläche
            self.cv.itemconfigure(self.bg_item, state="hidden")
            self.cv.itemconfigure(self.pill, fill=self.c_bg)
            self._grab_pos = None
            return
        pos = (self.top.winfo_x(), self.top.winfo_y(), self.W, self.H)
        if HAS_PIL and ImageGrab is not None and IS_WIN:
            if not force and pos == self._grab_pos:
                return
            try:
                img = self._grab_behind(pos)
                if img is None:
                    raise RuntimeError("kein Abbild")
                if alpha:
                    img = Image.blend(img, Image.new("RGB", img.size, (11, 13, 18)), alpha / 255)
                self._bgimg = ImageTk.PhotoImage(img)
                self.cv.itemconfigure(self.bg_item, image=self._bgimg, state="normal")
                self.cv.itemconfigure(self.pill, fill="")
                self._grab_pos = pos
                return
            except Exception:
                pass
        # Ausweichweg: eine gemessene Farbe
        try:
            tb, _ = taskbar_geometry()
            ty = (tb[1] + 2) if tb else pos[1] - 2
            pts = [(pos[0] + self.W * f, ty) for f in (0.1, 0.3, 0.5, 0.7, 0.9)]
        except Exception:
            pts = []
        base = screen_color(pts) or self.c_bg
        col = blend("#0b0d12", base, alpha / 255) if alpha else base
        if col != self.glass_bg:
            self.glass_bg = col
            self.cv.itemconfigure(self.pill, fill=col)

    def _grab_behind(self, pos):
        """Bildschirmfoto der Taskleiste hinter der Anzeige – ohne die Anzeige selbst.
        1. Weg: Anzeige per SetWindowDisplayAffinity aus Bildschirmfotos ausnehmen (kein Blinken).
        2. Weg: Anzeige kurz ausblenden. Ergebnis wird mit der Taskleiste daneben verglichen."""
        x, y, w, h = pos
        u32 = ctypes.windll.user32
        hwnd = u32.GetParent(self.top.winfo_id()) or self.top.winfo_id()
        ref = screen_color([(x - 4, y + 3), (x - 4, y + h / 2), (x - 4, y + h - 3), (x + w / 2, y - 2)])

        def plausible(img):
            if ref is None:
                return True
            r0, g0, b0 = (int(ref[i:i + 2], 16) for i in (1, 3, 5))
            px = [img.getpixel((cx, cy)) for cx in (0, 1, 2) for cy in range(0, h, max(1, h // 6))]
            r = sum(p[0] for p in px) / len(px)
            g = sum(p[1] for p in px) / len(px)
            b = sum(p[2] for p in px) / len(px)
            return abs(r - r0) + abs(g - g0) + abs(b - b0) < 40

        img = None
        try:
            if u32.SetWindowDisplayAffinity(hwnd, 0x11):        # WDA_EXCLUDEFROMCAPTURE
                try:
                    self.top.update()
                    time.sleep(0.15)
                    img = ImageGrab.grab(bbox=(x, y, x + w, y + h)).convert("RGB")
                finally:
                    u32.SetWindowDisplayAffinity(hwnd, 0)       # WDA_NONE
        except Exception:
            img = None
        if img is not None and plausible(img):
            return img
        try:                                                    # Ausweichweg: kurz ausblenden
            self.top.withdraw()
            self.top.update()
            time.sleep(0.25)
            img = ImageGrab.grab(bbox=(x, y, x + w, y + h)).convert("RGB")
        except Exception:
            img = None
        finally:
            self.top.deiconify()
            self.top.attributes("-topmost", True)
            self.top.lift()
        return img if img is not None and plausible(img) else None

    def reset_pos(self):
        self.cfg.pop("gap", None)
        save_cfg(self.cfg)
        self.place()

    def on_press(self, e):
        self.drag = (e.x_root, self.top.winfo_x(), False)

    def on_drag(self, e):
        if not self.drag:
            return
        x_root, x0, moved = self.drag
        dx = e.x_root - x_root
        if abs(dx) > 4 or moved:
            self.drag = (x_root, x0, True)
            self.top.geometry(f"+{x0 + dx}+{self.top.winfo_y()}")

    def on_release(self, e):
        if self.drag and self.drag[2]:
            self.cfg["gap"] = int(self.n_left - self.top.winfo_x() - self.W)
            save_cfg(self.cfg)
            if self.glass:
                self.top.after(200, lambda: self.update_glass_bg(force=True))
        elif self.ram_range[0] <= e.x < self.ram_range[1]:
            self.app.open_ram()  # Klick auf RAM -> Programme anzeigen
        else:
            self.app.toggle_main()
        self.drag = None

    def on_menu(self, e):
        self.menu.tk_popup(e.x_root, e.y_root)

    def set_visible(self, show):
        try:
            if not show:
                if self.top.state() != "withdrawn":
                    self.top.withdraw()
            else:
                if self.top.state() == "withdrawn":
                    self.top.deiconify()
                    if self.layered:
                        self.render()
                self.top.lift()
        except tk.TclError:
            pass

    def watch_taskbar(self):
        """Folgt der Taskleiste ohne Verzögerung (alle 100 ms): beim automatischen Ausblenden
        verschwindet die Anzeige sofort mit, beim Einblenden erscheint sie sofort an der richtigen Stelle."""
        try:
            if IS_WIN and not self.overlay and not self.drag and not getattr(self, "fullscreen", False):
                tb, _ = taskbar_geometry()
                if tb and tb != self.tb_rect:
                    self.tb_rect = tb
                    sh = ctypes.windll.user32.GetSystemMetrics(1)
                    visible = min(tb[3], sh) - max(tb[1], 0)      # sichtbare Höhe der Taskleiste
                    self.tb_hidden = visible < self.H * 0.9
                    if self.tb_hidden:
                        self.set_visible(False)
                    else:
                        self.place()
                        self.set_visible(True)
                elif not self.tb_hidden:
                    self.top.lift()   # Taskleiste schiebt sich gern darüber -> sofort wieder nach vorne
        except Exception:
            pass
        try:
            self.top.after(100, self.watch_taskbar)
        except tk.TclError:
            pass

    def keep_on_top(self):
        """Bleibt über der Taskleiste. Bei Vollbild-Spielen: als Overlay oben links
        (wenn FPS fürs Spiel vorhanden und Option aktiv), sonst ausblenden."""
        s = self.app.s
        try:
            fs = IS_WIN and fullscreen_app_active()
            show = True
            if fs:
                if self.cfg.get("overlay", True) and self.app.fps_fg:
                    if not self.overlay:
                        self.overlay = True
                        self.top.geometry(f"+{s(16)}+{s(16)}")
                        self.update_glass_bg()
                else:
                    show = False
            elif self.overlay:
                self.overlay = False
                self.place()
                self.top.after(300, lambda: self.update_glass_bg(force=True))
            elif self.tb_hidden:
                show = False  # Taskleiste automatisch ausgeblendet -> Anzeige auch
            self.fullscreen = fs
            self.set_visible(show)
            if show:
                self.top.attributes("-topmost", True)
            self._n = getattr(self, "_n", 0) + 1
            if self._n % 10 == 0 and not self.drag and not self.overlay:  # alle 5 s Position prüfen
                self.place()
                self.update_glass_bg(force=self._n % 1200 == 0)  # Hintergrund alle 10 min auffrischen
        except tk.TclError:
            return
        self.top.after(500, self.keep_on_top)

    def update(self, vals):
        """vals: {key: (haupttext, balken-prozent, untertext, untertext-farbe)}"""
        net = vals.get("net")
        if net is not None:
            self.state["down"] = f"↓ {fmt_rate(net.get('down'))}"
            self.state["up"] = f"↑ {fmt_rate(net.get('up'))}"
        if vals.get("ghz") is not None:
            self.state["ghz"] = vals["ghz"]
        for k, v in vals.items():
            if k in self.state and isinstance(v, tuple):
                self.state[k] = {"main": v[0], "pct": v[1] or 0.0, "sub": v[2], "col": v[3]}
        if self.layered:
            self.render()
        net = vals.pop("net", None)
        if net is not None and "net" in self.items:
            self.cv.itemconfigure(self.items["net"][0], text=f"↓ {fmt_rate(net.get('down'))}")
            self.cv.itemconfigure(self.items["net"][1], text=f"↑ {fmt_rate(net.get('up'))}")
        ghz = vals.pop("ghz", None)
        if ghz is not None and self.ghz:
            self.cv.itemconfigure(self.ghz, text=ghz)
        for k, (main, pct, sub_txt, sub_col) in vals.items():
            if k not in self.items:
                continue
            t_main, bar, t_sub, x0, bx1 = self.items[k]
            self.cv.itemconfigure(t_main, text=main)
            p = max(0.0, min(100.0, pct or 0.0))
            c = self.cv.coords(bar)
            self.cv.coords(bar, x0, c[1], x0 + (bx1 - x0) * p / 100, c[3])
            self.cv.itemconfigure(t_sub, text=sub_txt, fill=sub_col if sub_col not in (None, MUTED) else self.c_muted)



HW_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$o = @{}
$os = Get-CimInstance Win32_OperatingSystem
$o.os_build = "$($os.BuildNumber)"
$bb = Get-CimInstance Win32_BaseBoard
$o.board = "$($bb.Manufacturer) $($bb.Product)"
$bi = Get-CimInstance Win32_BIOS
$o.bios = "$($bi.SMBIOSBIOSVersion)"
if ($bi.ReleaseDate) { $o.bios_date = $bi.ReleaseDate.ToString('dd.MM.yyyy') }
$c = Get-CimInstance Win32_Processor | Select-Object -First 1
$o.cpu_max = $c.MaxClockSpeed
$o.gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object { @{ name = $_.Name; drv = $_.DriverVersion;
    w = $_.CurrentHorizontalResolution; h = $_.CurrentVerticalResolution; hz = $_.CurrentRefreshRate } })
$o.ram = @(Get-CimInstance Win32_PhysicalMemory | ForEach-Object { @{ maker = "$($_.Manufacturer)".Trim();
    part = "$($_.PartNumber)".Trim(); cap = [double]$_.Capacity; speed = $_.ConfiguredClockSpeed;
    type = $_.SMBIOSMemoryType } })
$o.disks = @(Get-PhysicalDisk | ForEach-Object { @{ name = $_.FriendlyName; size = [double]$_.Size;
    media = "$($_.MediaType)"; bus = "$($_.BusType)" } })
$o.nics = @(Get-CimInstance Win32_NetworkAdapter -Filter "PhysicalAdapter=True" |
    Where-Object { $_.NetEnabled } | ForEach-Object { $_.Name })
$o.monitors = @(Get-CimInstance -Namespace root\wmi -ClassName WmiMonitorID | ForEach-Object { @{
    inst = $_.InstanceName;
    name = (($_.UserFriendlyName | Where-Object { $_ -ne 0 } | ForEach-Object { [char]$_ }) -join '');
    maker = (($_.ManufacturerName | Where-Object { $_ -ne 0 } | ForEach-Object { [char]$_ }) -join '') } })
$o | ConvertTo-Json -Depth 4 -Compress
"""


def list_monitors():
    """Alle aktiven Bildschirme mit Auflösung, Hz und PnP-Kennung (Windows-API)."""
    if not IS_WIN:
        return []
    from ctypes import wintypes as wt

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("DeviceName", ctypes.c_wchar * 32), ("DeviceString", ctypes.c_wchar * 128),
                    ("StateFlags", wt.DWORD), ("DeviceID", ctypes.c_wchar * 128), ("DeviceKey", ctypes.c_wchar * 128)]

    class DEVMODEW(ctypes.Structure):
        _fields_ = [("dmDeviceName", ctypes.c_wchar * 32), ("dmSpecVersion", wt.WORD), ("dmDriverVersion", wt.WORD),
                    ("dmSize", wt.WORD), ("dmDriverExtra", wt.WORD), ("dmFields", wt.DWORD),
                    ("dmPositionX", wt.LONG), ("dmPositionY", wt.LONG), ("dmDisplayOrientation", wt.DWORD),
                    ("dmDisplayFixedOutput", wt.DWORD), ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                    ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short),
                    ("dmFormName", ctypes.c_wchar * 32), ("dmLogPixels", wt.WORD), ("dmBitsPerPel", wt.DWORD),
                    ("dmPelsWidth", wt.DWORD), ("dmPelsHeight", wt.DWORD), ("dmDisplayFlags", wt.DWORD),
                    ("dmDisplayFrequency", wt.DWORD), ("dmICMMethod", wt.DWORD), ("dmICMIntent", wt.DWORD),
                    ("dmMediaType", wt.DWORD), ("dmDitherType", wt.DWORD), ("dmReserved1", wt.DWORD),
                    ("dmReserved2", wt.DWORD), ("dmPanningWidth", wt.DWORD), ("dmPanningHeight", wt.DWORD)]

    u32 = ctypes.windll.user32
    mons, i = [], 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        if not u32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        i += 1
        if not dd.StateFlags & 0x1:  # DISPLAY_DEVICE_ATTACHED_TO_DESKTOP
            continue
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(dm)
        if not u32.EnumDisplaySettingsW(dd.DeviceName, -1, ctypes.byref(dm)):  # ENUM_CURRENT_SETTINGS
            continue
        mon = DISPLAY_DEVICEW()
        mon.cb = ctypes.sizeof(mon)
        code, desc = "", ""
        if u32.EnumDisplayDevicesW(dd.DeviceName, 0, ctypes.byref(mon), 0):
            parts = mon.DeviceID.split("\\")
            code = parts[1] if len(parts) > 1 else ""
            desc = mon.DeviceString
        mons.append({"w": dm.dmPelsWidth, "h": dm.dmPelsHeight, "hz": dm.dmDisplayFrequency,
                     "primary": bool(dd.StateFlags & 0x4), "code": code, "desc": desc, "x": dm.dmPositionX})
    mons.sort(key=lambda m: (not m["primary"], m["x"]))
    return mons


def fmt_size(b):
    if not b:
        return "?"
    tb = b / 1e12
    if tb >= 0.95:
        return f"{tb:.0f} TB" if abs(tb - round(tb)) < 0.1 else f"{tb:.1f} TB"
    return f"{b / 1e9:.0f} GB"


def hardware_info():
    """Hardware-Übersicht einmalig über PowerShell/CIM lesen (dauert 1–3 s)."""
    import json
    import base64
    info = {}
    if not IS_WIN:
        return info
    try:
        enc = base64.b64encode(HW_PS.encode("utf-16-le")).decode()
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                           capture_output=True, text=True, errors="replace", timeout=25,
                           creationflags=CREATE_NO_WINDOW)
        info = json.loads(r.stdout.strip() or "{}")
    except Exception:
        info = {}
    try:
        info["displays"] = list_monitors()
    except Exception:
        info["displays"] = []
    nv = NvidiaSmi()
    if nv.exe:
        try:
            r = subprocess.run([nv.exe, "--query-gpu=driver_version,memory.total", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=5, creationflags=CREATE_NO_WINDOW)
            drv, mem = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
            info["nv_driver"], info["nv_vram"] = drv, num(mem)
        except Exception:
            pass
    return info


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


class SystemPanel:
    """Rechte Spalte der grossen Ansicht: aktuelle Hardware des PCs."""

    def __init__(self, app, x, y, w, h):
        self.app, self.cv, s = app, app.cv, app.s
        self.x, self.y, self.w, self.h = x, y, w, h
        round_rect(self.cv, x, y, x + w, y + h, s(18), fill=CARD, outline=CARD_BORDER)
        self.cv.create_oval(x + s(20), y + s(24), x + s(28), y + s(32), fill=LABEL, outline="")
        self.cv.create_text(x + s(36), y + s(28), text="System", anchor="w", fill=LABEL,
                            font=(FONT, -s(14), "bold"))
        self.items = []
        self.loading = self.cv.create_text(x + w / 2, y + h / 2, text="Hardware wird gelesen…", fill=MUTED,
                                           font=(FONT, -s(12)))
        self.result = None
        threading.Thread(target=self._load, daemon=True).start()
        self.cv.after(300, self._poll)

    def _load(self):
        try:
            self.result = hardware_info()
        except Exception:
            self.result = {}

    def _poll(self):
        if self.result is None:
            self.cv.after(300, self._poll)
            return
        self.cv.delete(self.loading)
        self.draw(self.result)

    def sections(self, hw):
        app, col = self.app, self.app.col
        sec = []
        build = hw.get("os_build")
        sec.append(("WINDOWS", [app.os_name or "Windows"], [f"Build {build}" if build else ""]))
        board = (hw.get("board") or app.board or "").replace("ASUSTeK COMPUTER INC.", "ASUS") \
            .replace("Micro-Star International Co., Ltd.", "MSI").strip()
        bios = " · ".join(x for x in (f"BIOS {hw['bios']}" if hw.get("bios") else "", hw.get("bios_date", "")) if x)
        sec.append(("MAINBOARD", [board or "–"], [bios]))
        mx = hw.get("cpu_max")
        sec.append(("PROZESSOR", [col.cpu],
                    [f"{col.cores} Kerne · {col.threads} Threads" + (f" · Basis {mx / 1000:.1f} GHz" if mx else "")]))
        gpus = [g for g in _as_list(hw.get("gpus")) if g and g.get("name")
                and not any(w in g["name"] for w in ("Basic Display", "Virtual", "Parsec", "Meta", "Remote"))]
        gpu = next((g for g in gpus if "NVIDIA" in g["name"] or "AMD" in g["name"] or "Radeon" in g["name"]),
                   gpus[0] if gpus else None)
        gsub = []
        if hw.get("nv_vram"):
            gsub.append(f"{hw['nv_vram'] / 1024:.0f} GB VRAM")
        if hw.get("nv_driver"):
            gsub.append(f"Treiber {hw['nv_driver']}")
        elif gpu and gpu.get("drv"):
            gsub.append(f"Treiber {gpu['drv']}")
        sec.append(("GRAFIKKARTE", [short_name(gpu["name"]) if gpu else "–"], [" · ".join(gsub)]))
        mods = [m for m in _as_list(hw.get("ram")) if m and m.get("cap")]
        if mods:
            total = sum(m["cap"] for m in mods) / 1024 ** 3
            typ = {34: "DDR5", 26: "DDR4", 24: "DDR3"}.get(mods[0].get("type"), "")
            spd = mods[0].get("speed")
            line = f"{total:.0f} GB {typ}" + (f" · {spd} MT/s" if spd else "")
            m0 = mods[0]
            maker = (m0.get("maker") or "").replace(" Inc.", "").replace(" Inc", "")
            sub = f"{len(mods)}× {maker} {m0.get('part', '')} ({m0['cap'] / 1024 ** 3:.0f} GB)".strip()
            sec.append(("ARBEITSSPEICHER", [line], [sub]))
        else:
            sec.append(("ARBEITSSPEICHER", [f"{psutil.virtual_memory().total / 1024 ** 3:.0f} GB"], [""]))
        disks = [d for d in _as_list(hw.get("disks")) if d and d.get("name")]
        dl = []
        for d in disks[:3]:
            kind = d.get("bus") if d.get("bus") in ("NVMe", "SATA", "USB") else ""
            if d.get("media") in ("SSD", "HDD") and kind != "NVMe":
                kind = f"{d['media']} {kind}".strip()
            dl.append(f"{d['name']}  ·  {fmt_size(d.get('size'))} {kind}".strip())
        sec.append(("FESTPLATTEN", dl or ["–"], []))
        nics = [" ".join(n.replace("(R)", "").replace("(TM)", "").split()) for n in _as_list(hw.get("nics")) if n]
        sec.append(("NETZWERK", nics[:2] or ["–"], []))
        names = {}
        for m in _as_list(hw.get("monitors")):
            if m and m.get("inst"):
                parts = str(m["inst"]).split("\\")
                if len(parts) > 1 and m.get("name"):
                    names[parts[1].upper()] = m["name"]
        disp = hw.get("displays") or []
        if disp:
            lines, subs = [], []
            for n, d in enumerate(disp, 1):
                nm = names.get(d["code"].upper()) or (d["desc"] if d["desc"] and "Generic" not in d["desc"]
                                                       and "PnP" not in d["desc"] else f"Monitor {n}")
                tag = " · Hauptbildschirm" if d["primary"] else ""
                lines.append((nm, f"{d['w']} × {d['h']} @ {d['hz']} Hz{tag}"))
            sec.append(("MONITORE" if len(disp) > 1 else "MONITOR", lines, None))
        elif gpu and gpu.get("w"):
            sec.append(("MONITOR", [f"{gpu['w']} × {gpu['h']}" + (f" @ {gpu['hz']} Hz" if gpu.get("hz") else "")], []))
        return sec

    def draw(self, hw):
        s, cv = self.app.s, self.cv
        x0, maxw = self.x + s(20), self.w - s(40)
        y = self.y + s(60)

        def fit(txt, size, bold=False):
            # Text auf Spaltenbreite kürzen
            tid = cv.create_text(-1000, -1000, text=txt, anchor="w", font=(FONT, -s(size), "bold" if bold else ""))
            bb = cv.bbox(tid)
            cv.delete(tid)
            if not bb or bb[2] - bb[0] <= maxw:
                return txt
            n = max(4, int(len(txt) * maxw / (bb[2] - bb[0])) - 1)
            return txt[:n] + "…"

        for title, lines, subs in self.sections(hw):
            cv.create_text(x0, y, text=title, anchor="w", fill=DIM, font=(FONT, -s(9), "bold"))
            y += s(17)
            for ln in lines:
                sub_ln = None
                if isinstance(ln, tuple):
                    ln, sub_ln = ln
                cv.create_text(x0, y, text=fit(ln, 12, True), anchor="w", fill=TEXT, font=(FONT, -s(12), "bold"))
                y += s(18)
                if sub_ln:
                    cv.create_text(x0, y - s(1), text=fit(sub_ln, 11), anchor="w", fill=MUTED, font=(FONT, -s(11)))
                    y += s(17)
            for sb in subs or []:
                if sb:
                    cv.create_text(x0, y - s(1), text=fit(sb, 11), anchor="w", fill=MUTED, font=(FONT, -s(11)))
                    y += s(17)
            y += s(9)
            if y > self.y + self.h - s(30):
                break


class MiniCard:
    """Kleine Karte: Titel, grosse Zahl, Zusatzwert, Zeilen (optional mit Balken), Verlauf."""

    def __init__(self, app, title, x, y, w, h, nrows=2, spark=True, row_bars=False):
        self.cv, s = app.cv, app.s
        self._s = s
        self.x, self.y, self.w, self.h = x, y, w, h
        cv = self.cv
        round_rect(cv, x, y, x + w, y + h, s(18), fill=CARD, outline=CARD_BORDER)
        cv.create_oval(x + s(20), y + s(24), x + s(28), y + s(32), fill=LABEL, outline="")
        cv.create_text(x + s(36), y + s(28), text=title, anchor="w", fill=LABEL, font=(FONT, -s(14), "bold"))
        self.sub = cv.create_text(x + w - s(20), y + s(28), text="", anchor="e", fill=MUTED, font=(FONT, -s(11)))
        self.big = cv.create_text(x + s(20), y + s(66), text="–", anchor="w", fill=ICE, font=(FONT, -s(26), "bold"))
        self.side = cv.create_text(x + w - s(20), y + s(68), text="", anchor="e", fill=MUTED,
                                   font=(FONT, -s(13), "bold"))
        self.rows = []
        step = s(28) if row_bars else s(22)
        for i in range(nrows):
            ry = y + s(102) + i * step
            lab = cv.create_text(x + s(20), ry, text="", anchor="w", fill=MUTED, font=(FONT, -s(12)))
            val = cv.create_text(x + w - s(20), ry, text="", anchor="e", fill=TEXT, font=(FONT, -s(12), "bold"))
            bar = track = None
            if row_bars:
                track = cv.create_rectangle(x + s(20), ry + s(10), x + w - s(20), ry + s(13), fill=TRACK, outline="")
                bar = cv.create_rectangle(x + s(20), ry + s(10), x + s(20), ry + s(13), fill=ICE, outline="")
            self.rows.append((lab, val, bar, ry))
            self.tracks = getattr(self, "tracks", []) + [track]
        self.spark = spark
        if spark:
            self.hist = deque([0.0] * HISTORY, maxlen=HISTORY)
            self.gx1, self.gx2 = x + s(16), x + w - s(16)
            self.gy1, self.gy2 = y + h - s(56), y + h - s(14)
            cv.create_line(self.gx1, self.gy2, self.gx2, self.gy2, fill=CARD_BORDER)
            self.area = cv.create_polygon(0, 0, 0, 0, 0, 0, fill=blend(ICE, CARD, 0.16), outline="")
            self.line = cv.create_line(0, 0, 0, 0, fill=ICE, width=s(2), smooth=True)

    def set(self, big, side="", sub="", rows=()):
        cv = self.cv
        cv.itemconfigure(self.big, text=big)
        cv.itemconfigure(self.side, text=side)
        cv.itemconfigure(self.sub, text=sub)
        for i, (lab, val, bar, ry) in enumerate(self.rows):
            r = rows[i] if i < len(rows) else ("", "", None, None)
            l_txt, v_txt, col = r[0], r[1], r[2]
            pct = r[3] if len(r) > 3 else None
            cv.itemconfigure(lab, text=l_txt)
            cv.itemconfigure(val, text=v_txt, fill=col or TEXT)
            if bar is not None:
                st = "normal" if i < len(rows) else "hidden"
                cv.itemconfigure(bar, state=st)
                cv.itemconfigure(self.tracks[i], state=st)
                x0, x1 = self.x + self.app_s(20), self.x + self.w - self.app_s(20)
                p = max(0.0, min(100.0, pct or 0.0))
                cv.coords(bar, x0, ry + self.app_s(10), x0 + (x1 - x0) * p / 100, ry + self.app_s(13))
                cv.itemconfigure(bar, fill=HOT if p >= 90 else WARN if p >= 80 else ICE)

    def app_s(self, v):
        return self._s(v)

    def push(self, v, vmax=None):
        if not self.spark:
            return
        self.hist.append(max(0.0, v or 0.0))
        top = vmax or max(max(self.hist), 1e-9)
        n, hgt = len(self.hist), self.gy2 - self.gy1
        dx = (self.gx2 - self.gx1) / (n - 1)
        pts = []
        for i, val in enumerate(self.hist):
            pts += [self.gx1 + i * dx, self.gy2 - hgt * min(1.0, val / top)]
        self.cv.coords(self.line, *pts)
        self.cv.coords(self.area, self.gx1, self.gy2, *pts, self.gx2, self.gy2)


PROTECTED = {"system", "system idle process", "registry", "smss.exe", "csrss.exe", "wininit.exe",
             "winlogon.exe", "services.exe", "lsass.exe", "lsaiso.exe", "svchost.exe", "dwm.exe",
             "memcompression", "memory compression", "fontdrvhost.exe", "sihost.exe", "ctfmon.exe",
             "explorer.exe", "taskhostw.exe", "runtimebroker.exe", "audiodg.exe", "spoolsv.exe",
             "searchindexer.exe", "msmpeng.exe", "securityhealthservice.exe", "wudfhost.exe",
             "startmenuexperiencehost.exe", "shellexperiencehost.exe", "textinputhost.exe",
             "searchhost.exe", "lockapp.exe", "conhost.exe", "dllhost.exe", "secure system", "vmmem"}


def fmt_mem(b):
    gb = b / 1024 ** 3
    return f"{gb:.2f} GB" if gb >= 1 else f"{b / 1024 ** 2:.0f} MB"


def apply_dark_titlebar(win):
    if not IS_WIN:
        return
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        on = ctypes.c_int(1 if is_dark(BG) else 0)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), 4) == 0:
                break
        color = ctypes.c_int(int(BG[5:7] + BG[3:5] + BG[1:3], 16))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(color), 4)
    except Exception:
        pass


def ram_by_program():
    """Arbeitsspeicher pro Programm (Prozesse gleichen Namens zusammengefasst)."""
    own = os.getpid()
    groups = {}
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            mi = p.info["memory_info"]
            name = p.info["name"] or "?"
            if not mi or p.info["pid"] in (0, 4):
                continue
            g = groups.setdefault(name.lower(), {"name": name, "mem": 0, "pids": []})
            g["mem"] += mi.rss
            g["pids"].append(p.info["pid"])
        except Exception:
            continue
    for g in groups.values():
        g["own"] = own in g["pids"]
        g["protected"] = g["name"].lower() in PROTECTED or g["own"]
    return sorted(groups.values(), key=lambda g: g["mem"], reverse=True)


class RamWindow:
    """Fenster: welche Programme wie viel RAM belegen, mit 'Beenden'-Knopf."""
    ROWS = 14
    SEG = ["#7dd3fc", "#38bdf8", "#0ea5e9", "#0284c7", "#22d3ee", "#67e8f9", "#a5f3fc", "#bae6fd"]

    def __init__(self, app):
        self.app, s = app, app.s
        self.win = tk.Toplevel(app.root)
        self.win.title("Arbeitsspeicher – Programme")
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        self.W, self.H = s(560), s(176) + self.ROWS * s(34) + s(16)
        sx, sy = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        self.win.geometry(f"{self.W}x{self.H}+{(sx - self.W) // 2}+{(sy - self.H) // 3}")
        self.cv = tk.Canvas(self.win, width=self.W, height=self.H, bg=BG, highlightthickness=0)
        self.cv.pack()
        try:
            self.win.iconphoto(False, app._icon)
        except Exception:
            pass
        apply_dark_titlebar(self.win)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.data, self.busy, self.alive = None, False, True
        self.refresh()
        self.win.after(100, self.poll)

    def close(self):
        self.alive = False
        self.win.destroy()
        self.app.ram_win = None

    def show(self):
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    def refresh(self):
        if self.busy:
            return
        self.busy = True

        def work():
            try:
                self.data = (ram_by_program(), psutil.virtual_memory())
            finally:
                self.busy = False
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        if not self.alive:
            return
        if self.data:
            progs, vm = self.data
            self.data = None
            self.draw(progs, vm)
            self.win.after(2000, self.refresh)
        self.win.after(150, self.poll)

    def draw(self, progs, vm):
        s, cv, W = self.app.s, self.cv, self.W
        cv.delete("all")
        pad = s(20)
        cv.create_text(pad, s(28), text="Arbeitsspeicher", anchor="w", fill=LABEL, font=(FONT, -s(18), "bold"))
        cv.create_text(W - pad, s(28), text=f"{vm.percent:.0f}%", anchor="e", fill=ICE, font=(FONT, -s(20), "bold"))
        cv.create_text(pad, s(54), anchor="w", fill=MUTED, font=(FONT, -s(11)),
                       text=f"{fmt_mem(vm.used)} von {fmt_mem(vm.total)} belegt  ·  {fmt_mem(vm.available)} frei")

        # Gesamtbalken: Anteil der grössten Programme
        bx0, bx1, by0, by1 = pad, W - pad, s(72), s(96)
        round_rect(cv, bx0, by0, bx1, by1, s(8), fill=TRACK, outline="")
        x = bx0
        top = progs[:6]
        for i, g in enumerate(top):
            w = (bx1 - bx0) * g["mem"] / vm.total
            if w < 2:
                continue
            cv.create_rectangle(x, by0, x + w, by1, fill=self.SEG[i % len(self.SEG)], outline=BG)
            x += w
        rest = max(0, vm.used - sum(g["mem"] for g in top))
        wr = (bx1 - bx0) * rest / vm.total
        cv.create_rectangle(x, by0, min(bx1, x + wr), by1, fill=DIM, outline=BG)
        # Legende
        lx, ly = pad, s(114)
        for i, g in enumerate(top[:4]):
            cv.create_rectangle(lx, ly - s(4), lx + s(8), ly + s(4), fill=self.SEG[i], outline="")
            label = os.path.splitext(g["name"])[0][:14]
            tid = cv.create_text(lx + s(13), ly, text=label, anchor="w", fill=MUTED, font=(FONT, -s(10)))
            bb = cv.bbox(tid)
            lx = (bb[2] if bb else lx + s(90)) + s(14)
        cv.create_rectangle(lx, ly - s(4), lx + s(8), ly + s(4), fill=DIM, outline="")
        cv.create_text(lx + s(13), ly, text="Rest", anchor="w", fill=MUTED, font=(FONT, -s(10)))

        # Kopfzeile Liste
        y = s(146)
        cv.create_text(pad, y, text="PROGRAMM", anchor="w", fill=DIM, font=(FONT, -s(10), "bold"))
        cv.create_text(W - s(140), y, text="BELEGT", anchor="e", fill=DIM, font=(FONT, -s(10), "bold"))
        cv.create_line(pad, y + s(12), W - pad, y + s(12), fill=CARD_BORDER)

        maxmem = progs[0]["mem"] if progs else 1
        for i, g in enumerate(progs[:self.ROWS]):
            ry = s(176) + i * s(34)
            if i % 2 == 0:
                cv.create_rectangle(pad - s(6), ry - s(15), W - pad + s(6), ry + s(15), fill=CARD, outline="")
            name = os.path.splitext(g["name"])[0]
            if len(name) > 24:
                name = name[:23] + "…"
            cnt = f"  ({len(g['pids'])})" if len(g["pids"]) > 1 else ""
            cv.create_text(pad, ry - s(5), text=name + cnt, anchor="w", fill=TEXT, font=(FONT, -s(12), "bold"))
            # kleiner Balken relativ zum grössten Programm
            bw = (W - s(330)) * g["mem"] / maxmem
            cv.create_rectangle(pad, ry + s(8), pad + max(2, bw), ry + s(11), fill=ICE, outline="")
            pct = 100 * g["mem"] / vm.total
            cv.create_text(W - s(140), ry - s(3), text=fmt_mem(g["mem"]), anchor="e", fill=ICE,
                           font=(FONT, -s(12), "bold"))
            cv.create_text(W - s(140), ry + s(10), text=f"{pct:.1f} %", anchor="e", fill=MUTED,
                           font=(FONT, -s(10)))
            # Beenden-Knopf
            kx1, kx0 = W - pad, W - pad - s(96)
            if g["protected"]:
                cv.create_text((kx0 + kx1) / 2, ry, text="System" if not g["own"] else "dieses Tool",
                               fill=DIM, font=(FONT, -s(10)))
            else:
                tag = f"kill{i}"
                round_rect(cv, kx0, ry - s(12), kx1, ry + s(12), s(12), fill=blend(HOT, CARD, 0.18),
                           outline=blend(HOT, CARD, 0.5), tags=tag)
                cv.create_text((kx0 + kx1) / 2, ry, text="Beenden", fill=HOT, font=(FONT, -s(11), "bold"),
                               tags=tag)
                cv.tag_bind(tag, "<Button-1>", lambda e, g=g: self.kill(g))
                cv.tag_bind(tag, "<Enter>", lambda e: cv.config(cursor="hand2"))
                cv.tag_bind(tag, "<Leave>", lambda e: cv.config(cursor=""))

    def kill(self, g):
        import tkinter.messagebox as mb
        name = os.path.splitext(g["name"])[0]
        n = len(g["pids"])
        if not mb.askyesno("Programm beenden",
                           f"'{name}' beenden?\n\n{n} Prozess(e), {fmt_mem(g['mem'])} RAM.\n"
                           "Nicht gespeicherte Daten in diesem Programm gehen verloren.",
                           icon="warning", parent=self.win):
            return
        procs, failed = [], 0
        for pid in g["pids"]:
            try:
                pr = psutil.Process(pid)
                pr.terminate()
                procs.append(pr)
            except psutil.NoSuchProcess:
                pass
            except Exception:
                failed += 1
        _gone, alive = psutil.wait_procs(procs, timeout=3)
        for pr in alive:
            try:
                pr.kill()
            except Exception:
                failed += 1
        if failed:
            mb.showwarning("Programm beenden",
                           f"{failed} Prozess(e) von '{name}' konnten nicht beendet werden (keine Berechtigung).",
                           parent=self.win)
        self.refresh()


class SettingsWindow:
    """Einstellungen: Design (Farbschema, Farben), Kacheln anordnen/ausblenden, Taskleisten-Spalten."""
    LABEL_PRESETS = ["#fb923c", "#f472b6", "#facc15", "#4ade80", "#f87171", "#a78bfa", "#38bdf8", "#e5e7eb"]
    USAGE_PRESETS = ["#7dd3fc", "#22d3ee", "#60a5fa", "#34d399", "#a78bfa", "#f472b6", "#fbbf24", "#ffffff"]

    def __init__(self, app):
        self.app, s = app, app.s
        c = load_cfg()
        self.theme = tk.StringVar(value=cfg_get(c, "theme"))
        self.colors = {"label_color": cfg_get(c, "label_color"), "usage_color": cfg_get(c, "usage_color")}
        self.top, self.bottom = cfg_get(c, "top"), cfg_get(c, "bottom")
        self.bar_cols = cfg_get(c, "bar_cols")
        self.show = {k: tk.BooleanVar(value=k not in cfg_get(c, "hidden")) for k in TILE_NAMES}
        self.bar_show = {k: tk.BooleanVar(value=k not in cfg_get(c, "bar_hidden")) for k in BAR_NAMES}
        self.side = tk.StringVar(value=cfg_get(c, "sys_panel"))

        self.win = tk.Toplevel(app.root)
        self.win.title(f"Einstellungen – {APP_NAME}")
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        try:
            self.win.iconphoto(False, app._icon)
        except Exception:
            pass
        apply_dark_titlebar(self.win)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.f_b = (FONT, -s(12), "bold")
        self.f_n = (FONT, -s(12))
        self.f_h = (FONT, -s(14), "bold")

        body = tk.Frame(self.win, bg=BG, padx=s(22), pady=s(18))
        body.pack(fill="both", expand=True)
        left = tk.Frame(body, bg=BG)
        right = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="n", padx=(0, s(28)))
        right.grid(row=0, column=1, sticky="n")

        # ── Design ──
        self.header(left, "Design")
        self.small(left, "Farbschema")
        row = tk.Frame(left, bg=BG)
        row.pack(anchor="w", pady=(s(2), s(10)))
        for name in THEMES:
            self.pill(row, name, self.theme, name)
        self.color_row(left, "Beschriftungen (CPU, GPU …)", "label_color", self.LABEL_PRESETS)
        self.color_row(left, "Auslastung (Zahlen, Balken, Ringe)", "usage_color", self.USAGE_PRESETS)

        # ── Grosse Ansicht ──
        self.header(left, "Grosse Ansicht – Kacheln", top=s(16))
        self.small(left, "Obere Reihe (Haken = anzeigen, Pfeile = verschieben)")
        self.top_box = tk.Frame(left, bg=BG)
        self.top_box.pack(anchor="w", fill="x")
        self.small(left, "Untere Reihe", top=s(8))
        self.bot_box = tk.Frame(left, bg=BG)
        self.bot_box.pack(anchor="w", fill="x")
        self.small(left, "System-Spalte", top=s(8))
        row = tk.Frame(left, bg=BG)
        row.pack(anchor="w", pady=(s(2), 0))
        for val, txt in (("left", "Links"), ("right", "Rechts"), ("off", "Aus")):
            self.pill(row, txt, self.side, val)

        # ── Taskleiste ──
        self.header(right, "Taskleiste – Spalten")
        self.small(right, "Grösse")
        row = tk.Frame(right, bg=BG)
        row.pack(anchor="w", pady=(s(2), s(10)))
        self.bar_size = tk.StringVar(value=c.get("bar_size", "Normal"))
        for name in BAR_SIZES:
            self.pill(row, name, self.bar_size, name)
        self.small(right, "Stil")
        row = tk.Frame(right, bg=BG)
        row.pack(anchor="w", pady=(s(2), s(10)))
        self.bar_style = tk.StringVar(value=c.get("bar_style", "Standard"))
        for name in BAR_STYLES:
            self.pill(row, name, self.bar_style, name)
        self.small(right, "Glas-Tönung")
        row = tk.Frame(right, bg=BG)
        row.pack(anchor="w", pady=(s(2), s(10)))
        self.bar_tint = tk.StringVar(value=c.get("bar_tint", "Klar"))
        for name in GLASS_TINTS:
            self.pill(row, name, self.bar_tint, name)
        self.small(right, "Haken = anzeigen, Pfeile = Reihenfolge")
        self.bar_box = tk.Frame(right, bg=BG)
        self.bar_box.pack(anchor="w", fill="x")
        tk.Label(right, text="Tipp: Die Anzeige lässt sich mit gedrückter\nMaustaste in der Taskleiste verschieben.",
                 bg=BG, fg=DIM, font=(FONT, -s(11)), justify="left").pack(anchor="w", pady=(s(14), 0))

        # ── Knöpfe ──
        btns = tk.Frame(self.win, bg=BG, padx=s(22), pady=s(14))
        btns.pack(fill="x")
        self.button(btns, "Standard", self.reset).pack(side="left")
        self.button(btns, "Speichern & neu starten", self.save, accent=True).pack(side="right")
        self.button(btns, "Abbrechen", self.close).pack(side="right", padx=s(8))

        self.render_lists()
        self.win.update_idletasks()
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        sx, sy = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        self.win.geometry(f"+{(sx - w) // 2}+{max(0, (sy - h) // 3)}")

    # ── Bausteine ──
    def header(self, parent, text, top=0):
        tk.Label(parent, text=text, bg=BG, fg=LABEL, font=self.f_h).pack(anchor="w", pady=(top, self.app.s(6)))

    def small(self, parent, text, top=0):
        tk.Label(parent, text=text, bg=BG, fg=MUTED, font=(FONT, -self.app.s(11))).pack(anchor="w", pady=(top, 0))

    def pill(self, parent, text, var, value):
        s = self.app.s
        rb = tk.Radiobutton(parent, text=text, variable=var, value=value, indicatoron=0, bg=CARD, fg=TEXT,
                            selectcolor=blend(LABEL, CARD, 0.35), activebackground=TRACK, activeforeground=TEXT,
                            font=self.f_b, relief="flat", bd=0, padx=s(12), pady=s(5), cursor="hand2",
                            highlightthickness=0)
        rb.pack(side="left", padx=(0, s(6)))
        return rb

    def button(self, parent, text, cmd, accent=False):
        s = self.app.s
        return tk.Button(parent, text=text, command=cmd, bg=LABEL if accent else CARD,
                         fg="#111111" if accent else TEXT, activebackground=TRACK, activeforeground=TEXT,
                         font=self.f_b, relief="flat", bd=0, padx=s(14), pady=s(7), cursor="hand2")

    def color_row(self, parent, label, key, presets):
        s = self.app.s
        self.small(parent, label, top=s(4))
        row = tk.Frame(parent, bg=BG)
        row.pack(anchor="w", pady=(s(3), s(6)))
        sw = tk.Label(row, bg=self.colors[key], width=4, relief="flat", cursor="hand2")
        sw.pack(side="left", padx=(0, s(10)), ipady=s(3))
        sw.bind("<Button-1>", lambda e: self.pick(key, sw))
        setattr(self, f"sw_{key}", sw)
        for col in presets:
            b = tk.Label(row, bg=col, width=2, cursor="hand2")
            b.pack(side="left", padx=s(2), ipady=s(1))
            b.bind("<Button-1>", lambda e, c=col: self.set_color(key, c))
        more = tk.Label(row, text="Eigene…", bg=BG, fg=MUTED, font=(FONT, -s(11), "underline"), cursor="hand2")
        more.pack(side="left", padx=(s(8), 0))
        more.bind("<Button-1>", lambda e: self.pick(key, sw))

    def set_color(self, key, col):
        self.colors[key] = col
        getattr(self, f"sw_{key}").configure(bg=col)

    def pick(self, key, _sw):
        from tkinter import colorchooser
        res = colorchooser.askcolor(color=self.colors[key], parent=self.win, title="Farbe wählen")
        if res and res[1]:
            self.set_color(key, res[1])

    def render_lists(self):
        self.list_editor(self.top_box, self.top, self.show, TILE_NAMES)
        self.list_editor(self.bot_box, self.bottom, self.show, TILE_NAMES)
        self.list_editor(self.bar_box, self.bar_cols, self.bar_show, BAR_NAMES)

    def list_editor(self, box, order, show, names):
        s = self.app.s
        for w in box.winfo_children():
            w.destroy()
        for i, k in enumerate(order):
            row = tk.Frame(box, bg=CARD, padx=s(10), pady=s(3))
            row.pack(fill="x", pady=s(2))
            tk.Checkbutton(row, text=names[k], variable=show[k], bg=CARD, fg=TEXT, selectcolor=TRACK,
                           activebackground=CARD, activeforeground=TEXT, font=self.f_n, bd=0,
                           highlightthickness=0, cursor="hand2", width=16, anchor="w").pack(side="left")
            for sym, d in (("▼", 1), ("▲", -1)):
                j = i + d
                st = "normal" if 0 <= j < len(order) else "disabled"
                tk.Button(row, text=sym, state=st, bg=CARD, fg=ICE, disabledforeground=DIM, activebackground=TRACK,
                          relief="flat", bd=0, font=self.f_b, width=2, cursor="hand2",
                          command=lambda o=order, a=i, b=j, bx=box: self.move(o, a, b, bx)).pack(side="right")

    def move(self, order, a, b, box):
        order[a], order[b] = order[b], order[a]
        self.render_lists()

    def reset(self):
        self.theme.set(DEFAULTS["theme"])
        self.set_color("label_color", DEFAULTS["label_color"])
        self.set_color("usage_color", DEFAULTS["usage_color"])
        self.top[:], self.bottom[:], self.bar_cols[:] = DEFAULTS["top"], DEFAULTS["bottom"], DEFAULTS["bar_cols"]
        for v in list(self.show.values()) + list(self.bar_show.values()):
            v.set(True)
        self.side.set(DEFAULTS["sys_panel"])
        self.bar_size.set("Normal")
        self.bar_style.set("Standard")
        self.bar_tint.set("Klar")
        self.render_lists()

    def save(self):
        c = load_cfg()  # frisch laden (Position der Taskleisten-Anzeige behalten)
        c.update({"theme": self.theme.get(), "label_color": self.colors["label_color"],
                  "usage_color": self.colors["usage_color"], "top": self.top, "bottom": self.bottom,
                  "hidden": [k for k, v in self.show.items() if not v.get()], "sys_panel": self.side.get(),
                  "bar_cols": self.bar_cols, "bar_hidden": [k for k, v in self.bar_show.items() if not v.get()],
                  "bar_size": self.bar_size.get(), "bar_style": self.bar_style.get(),
                  "bar_tint": self.bar_tint.get()})
        save_cfg(c)
        self.app.restart()

    def show_win(self):
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    def close(self):
        self.win.destroy()
        self.app.settings_win = None


# ───────────────────────── Updates (GitHub Releases) ─────────────────────────
def _ver_tuple(v):
    import re
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3]) or (0,)


def http_get(url, timeout=15):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_KEY}/{VERSION}",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def check_update():
    """Neueste Version auf GitHub prüfen. Gibt dict zurück, wenn neuer als die laufende Version."""
    import json
    if GITHUB_REPO.startswith("__"):
        return None
    try:
        rel = json.loads(http_get(f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest").decode())
    except Exception:
        return None
    tag = str(rel.get("tag_name", "")).lstrip("vV")
    if not tag or _ver_tuple(tag) <= _ver_tuple(VERSION):
        return None
    exe = next((a for a in rel.get("assets", []) if str(a.get("name", "")).lower().endswith(".exe")), None)
    return {"version": tag, "url": exe.get("browser_download_url") if exe else None,
            "page": rel.get("html_url"), "notes": (rel.get("body") or "").strip()}


def cleanup_old_exe():
    """Reste eines früheren Updates entfernen."""
    if getattr(sys, "frozen", False):
        old = sys.executable + ".old"
        try:
            if os.path.exists(old):
                os.remove(old)
        except Exception:
            pass


def install_update(info, progress=None):
    """Neue .exe herunterladen und die laufende ersetzen (Windows erlaubt das Umbenennen laufender .exe)."""
    import urllib.request
    exe = sys.executable
    new = exe + ".new"
    req = urllib.request.Request(info["url"], headers={"User-Agent": f"{APP_KEY}/{VERSION}"})
    with urllib.request.urlopen(req, timeout=60) as r, open(new, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    if os.path.getsize(new) < 1_000_000:
        raise RuntimeError("Download unvollständig")
    old = exe + ".old"
    if os.path.exists(old):
        os.remove(old)
    os.replace(exe, old)
    os.replace(new, exe)


# ───────────────────────── Ersteinrichtung ─────────────────────────
def run_powershell(script, timeout=120):
    import base64
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-EncodedCommand", enc], capture_output=True, text=True, errors="replace",
                          timeout=timeout, creationflags=CREATE_NO_WINDOW)


def clean_env():
    """Umgebung für einen Neustart ohne PyInstaller-Variablen der laufenden Instanz.
    Sonst hält sich die neue .exe für einen Unterprozess der alten und bricht ab
    ("Security validation failure: invalid originating onefile parent process")."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("_PYI") and k.upper() not in ("_MEIPASS2", "_MEIPASS")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    # PATH-Einträge, die auf den temporären Entpack-Ordner zeigen, entfernen
    mei = getattr(sys, "_MEIPASS", None)
    if mei and "PATH" in env:
        env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep)
                                      if not os.path.normcase(p).startswith(os.path.normcase(mei)))
    return env


def launch_command():
    """(Programm, Argumente) für Autostart/Neustart – .exe oder Python-Skript."""
    if getattr(sys, "frozen", False):
        return sys.executable, ""
    exe = sys.executable
    if exe.lower().endswith("python.exe") and os.path.exists(exe[:-10] + "pythonw.exe"):
        exe = exe[:-10] + "pythonw.exe"
    return exe, f'"{os.path.abspath(__file__)}"'


def ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def setup_autostart(exe, args, workdir, shortcut=True, trigger=True):
    """Aufgabe 'bei Anmeldung, mit höchsten Rechten' + Desktop-Verknüpfung (startet ohne UAC-Abfrage)."""
    icon = exe if exe.lower().endswith(".exe") and getattr(sys, "frozen", False) else os.path.join(APP_DIR, "icon.ico")
    script = f"""
$ErrorActionPreference = 'Stop'
$user = "$env:USERDOMAIN\\$env:USERNAME"
$a = New-ScheduledTaskAction -Execute {ps_quote(exe)} {('-Argument ' + ps_quote(args)) if args else ''} -WorkingDirectory {ps_quote(workdir)}
$t = New-ScheduledTaskTrigger -AtLogOn -User $user
$t.Delay = 'PT15S'
$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$p = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName '{APP_KEY}' -Action $a {'-Trigger $t' if trigger else ''} -Settings $s -Principal $p -Force | Out-Null
foreach ($old in 'SystemMonitor') {{ Unregister-ScheduledTask -TaskName $old -Confirm:$false -ErrorAction SilentlyContinue }}
$desk = [Environment]::GetFolderPath('Desktop')
foreach ($n in 'System Monitor.lnk','Performance Monitor.lnk') {{ Remove-Item (Join-Path $desk $n) -ErrorAction SilentlyContinue }}
"""
    if shortcut:
        script += f"""
$ws = New-Object -ComObject WScript.Shell
$l = $ws.CreateShortcut((Join-Path $desk '{APP_NAME}.lnk'))
$l.TargetPath = "$env:SystemRoot\\System32\\schtasks.exe"
$l.Arguments = '/run /tn "{APP_KEY}"'
$l.WindowStyle = 7
$l.IconLocation = {ps_quote(icon)}
$l.Description = '{APP_NAME} starten'
$l.Save()
"""
    r = run_powershell(script)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "PowerShell-Fehler").strip().splitlines()[-1])


def remove_autostart():
    run_powershell(f"""
Unregister-ScheduledTask -TaskName '{APP_KEY}' -Confirm:$false -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) '{APP_NAME}.lnk') -ErrorAction SilentlyContinue
""")


def autostart_active():
    try:
        r = subprocess.run(["schtasks", "/query", "/tn", APP_KEY], capture_output=True,
                           creationflags=CREATE_NO_WINDOW, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


LHM_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <appSettings>
    <add key="startMinMenuItem" value="true" />
    <add key="minTrayMenuItem" value="true" />
    <add key="minCloseMenuItem" value="true" />
    <add key="runWebServerMenuItem" value="true" />
    <add key="listenerPort" value="8085" />
  </appSettings>
</configuration>
"""


def download_lhm(progress=None):
    """Neueste LibreHardwareMonitor-Version von GitHub laden (bevorzugt .NET-Framework-Variante)."""
    import io
    import re
    import json
    import zipfile
    rel = json.loads(http_get("https://api.github.com/repos/LibreHardwareMonitor/LibreHardwareMonitor/releases/latest"))
    zips = [a for a in rel.get("assets", []) if a["name"].lower().endswith(".zip")]
    pick = next((a for a in zips if "net4" in a["name"].lower()), None) or \
        next((a for a in zips if not re.search(r"net(\d{2}|[5-9])", a["name"].lower())), None) or \
        (zips[0] if zips else None)
    if not pick:
        raise RuntimeError("Kein LibreHardwareMonitor-Download gefunden")
    if progress:
        progress(f"Lade {pick['name']} …")
    data = http_get(pick["browser_download_url"], timeout=120)
    os.makedirs(LHM_DIR, exist_ok=True)
    zipfile.ZipFile(io.BytesIO(data)).extractall(LHM_DIR)
    exe = find_lhm_exe()
    if exe:
        cfg = os.path.join(os.path.dirname(exe), "LibreHardwareMonitor.config")
        if not os.path.exists(cfg):
            with open(cfg, "w", encoding="utf-8") as f:
                f.write(LHM_CONFIG)
        # "Aus dem Internet"-Markierung entfernen, sonst blockiert Windows die DLLs
        run_powershell(f"Get-ChildItem -Path {ps_quote(LHM_DIR)} -Recurse | Unblock-File", timeout=60)
    return exe


class SetupWindow:
    """Ersteinrichtung: installieren, Autostart, Verknüpfung, LibreHardwareMonitor."""

    def __init__(self, app, first_run=False):
        self.app, s = app, app.s
        self.win = tk.Toplevel(app.root)
        self.win.title(f"Einrichtung – {APP_NAME}")
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        apply_dark_titlebar(self.win)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        frozen = getattr(sys, "frozen", False)
        in_install = frozen and os.path.normcase(os.path.dirname(sys.executable)) == os.path.normcase(INSTALL_DIR)
        self.v_install = tk.BooleanVar(value=frozen and not in_install)
        self.v_auto = tk.BooleanVar(value=True)
        self.v_link = tk.BooleanVar(value=True)
        self.v_lhm = tk.BooleanVar(value=find_lhm_exe() is None)

        body = tk.Frame(self.win, bg=BG, padx=s(24), pady=s(20))
        body.pack(fill="both")
        tk.Label(body, text=("Willkommen bei " if first_run else "") + APP_NAME, bg=BG, fg=LABEL,
                 font=(FONT, -s(18), "bold")).pack(anchor="w")
        tk.Label(body, text=f"{APP_BY}  ·  Version {VERSION}", bg=BG, fg=MUTED, font=(FONT, -s(11))).pack(anchor="w")
        tk.Label(body, text="Was soll eingerichtet werden?", bg=BG, fg=TEXT, font=(FONT, -s(12), "bold")).pack(
            anchor="w", pady=(s(16), s(6)))
        opts = [(self.v_lhm, "LibreHardwareMonitor herunterladen", "für CPU- und RAM-Temperatur (empfohlen)"),
                (self.v_auto, "Mit Windows starten", "startet automatisch nach der Anmeldung"),
                (self.v_link, "Desktop-Verknüpfung", f"„{APP_NAME}“ auf dem Desktop")]
        if frozen:
            opts.insert(0, (self.v_install, "Programm installieren",
                            "kopiert die .exe an einen festen Ort (empfohlen, wenn sie im Download-Ordner liegt)"))
        for var, title, sub in opts:
            row = tk.Frame(body, bg=CARD, padx=s(12), pady=s(8))
            row.pack(fill="x", pady=s(3))
            tk.Checkbutton(row, text=title, variable=var, bg=CARD, fg=TEXT, selectcolor=TRACK, activebackground=CARD,
                           activeforeground=TEXT, font=(FONT, -s(12), "bold"), bd=0, highlightthickness=0,
                           anchor="w").pack(anchor="w")
            tk.Label(row, text=sub, bg=CARD, fg=MUTED, font=(FONT, -s(11))).pack(anchor="w", padx=(s(24), 0))
        tk.Label(body, text="Für FPS optional: „RivaTuner Statistics Server“ (RTSS) gratis von guru3d.com installieren.",
                 bg=BG, fg=DIM, font=(FONT, -s(11)), wraplength=s(460), justify="left").pack(anchor="w", pady=(s(12), 0))
        self.status = tk.Label(body, text="", bg=BG, fg=ICE, font=(FONT, -s(11), "bold"), wraplength=s(460),
                               justify="left")
        self.status.pack(anchor="w", pady=(s(10), 0))
        btns = tk.Frame(self.win, bg=BG, padx=s(24), pady=s(14))
        btns.pack(fill="x")
        self.go = tk.Button(btns, text="Einrichten", command=self.start, bg=LABEL, fg="#111111", font=(FONT, -s(12), "bold"),
                            relief="flat", bd=0, padx=s(16), pady=s(7), cursor="hand2")
        self.go.pack(side="right")
        tk.Button(btns, text="Später" if first_run else "Schliessen", command=self.close, bg=CARD, fg=TEXT,
                  font=(FONT, -s(12), "bold"), relief="flat", bd=0, padx=s(14), pady=s(7),
                  cursor="hand2").pack(side="right", padx=s(8))
        if autostart_active():
            tk.Button(btns, text="Autostart entfernen", command=self.remove, bg=CARD, fg=MUTED,
                      font=(FONT, -s(11)), relief="flat", bd=0, padx=s(10), pady=s(7), cursor="hand2").pack(side="left")
        self.win.update_idletasks()
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        self.win.geometry(f"+{(self.win.winfo_screenwidth() - w) // 2}+{max(0, (self.win.winfo_screenheight() - h) // 3)}")
        self.msg, self.done, self.relaunch = None, False, None

    def say(self, txt):
        self.msg = txt

    def start(self):
        self.go.configure(state="disabled")
        choice = (self.v_install.get(), self.v_auto.get(), self.v_link.get(), self.v_lhm.get())
        threading.Thread(target=self.work, args=choice, daemon=True).start()
        self.poll()

    def work(self, inst, auto, link, lhm):
        errs = []
        exe, args = launch_command()
        workdir = APP_DIR
        if inst and getattr(sys, "frozen", False):
            try:
                self.say("Installiere Programm …")
                os.makedirs(INSTALL_DIR, exist_ok=True)
                target = os.path.join(INSTALL_DIR, f"{APP_KEY}.exe")
                shutil.copyfile(sys.executable, target)
                exe, args, workdir = target, "", INSTALL_DIR
                self.relaunch = target
            except Exception as e:
                errs.append(f"Installation: {e}")
        if lhm:
            try:
                self.say("Lade LibreHardwareMonitor …")
                download_lhm(self.say)
                launch_lhm()
            except Exception as e:
                errs.append(f"LibreHardwareMonitor: {e}")
        if auto or link:
            try:
                self.say("Richte Autostart und Verknüpfung ein …")
                setup_autostart(exe, args, workdir, shortcut=link, trigger=auto)
            except Exception as e:
                errs.append(f"Autostart: {e}")
        c = load_cfg()
        c["setup_done"] = True
        save_cfg(c)
        self.say(("Fertig mit Hinweisen:\n• " + "\n• ".join(errs)) if errs else "Fertig! ✔")
        self.done = True

    def poll(self):
        if self.msg:
            self.status.configure(text=self.msg)
        if self.done:
            self.go.configure(text="Fertig", state="normal", command=self.finish)
            return
        self.win.after(200, self.poll)

    def finish(self):
        self.close()
        if self.relaunch:  # installierte Kopie starten, diese beenden
            self.app.restart(exe=self.relaunch)

    def remove(self):
        remove_autostart()
        self.status.configure(text="Autostart und Verknüpfung entfernt.")

    def close(self):
        c = load_cfg()
        if not c.get("setup_done"):
            c["setup_done"] = True  # nicht bei jedem Start erneut fragen
            save_cfg(c)
        self.win.destroy()
        self.app.setup_win = None


class UpdateToast:
    """Kleines Hinweisfenster unten rechts: 'Update verfügbar'."""

    def __init__(self, app, info):
        self.app, self.info, s = app, info, app.s
        self.top = tk.Toplevel(app.root)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg=CARD_BORDER)
        f = tk.Frame(self.top, bg=CARD, padx=s(16), pady=s(12))
        f.pack(padx=1, pady=1)
        tk.Label(f, text=f"Update verfügbar: Version {info['version']}", bg=CARD, fg=LABEL,
                 font=(FONT, -s(13), "bold")).pack(anchor="w")
        notes = info.get("notes") or ""
        first = notes.splitlines()[0][:70] if notes else f"Du nutzt Version {VERSION}."
        tk.Label(f, text=first, bg=CARD, fg=MUTED, font=(FONT, -s(11))).pack(anchor="w", pady=(s(2), s(8)))
        self.status = tk.Label(f, text="", bg=CARD, fg=ICE, font=(FONT, -s(11), "bold"))
        self.status.pack(anchor="w")
        row = tk.Frame(f, bg=CARD)
        row.pack(anchor="e", pady=(s(6), 0))
        tk.Button(row, text="Später", command=self.close, bg=TRACK, fg=TEXT, relief="flat", bd=0,
                  font=(FONT, -s(11), "bold"), padx=s(12), pady=s(5), cursor="hand2").pack(side="left", padx=(0, s(8)))
        self.btn = tk.Button(row, text="Jetzt aktualisieren", command=self.install, bg=LABEL, fg="#111111",
                             relief="flat", bd=0, font=(FONT, -s(11), "bold"), padx=s(12), pady=s(5), cursor="hand2")
        self.btn.pack(side="left")
        self.top.update_idletasks()
        w, h = self.top.winfo_reqwidth(), self.top.winfo_reqheight()
        tb, _ = taskbar_geometry() if IS_WIN else (None, None)
        bottom = tb[1] if tb else self.top.winfo_screenheight() - s(60)
        self.top.geometry(f"+{self.top.winfo_screenwidth() - w - s(16)}+{bottom - h - s(16)}")
        self.prog, self.err, self.ok = None, None, False

    def install(self):
        if not (getattr(sys, "frozen", False) and self.info.get("url")):
            import webbrowser
            webbrowser.open(self.info.get("page") or f"https://github.com/{GITHUB_REPO}/releases")
            self.close()
            return
        self.btn.configure(state="disabled")
        self.status.configure(text="Lade herunter …")

        def work():
            try:
                install_update(self.info, progress=lambda p: setattr(self, "prog", p))
                self.ok = True
            except Exception as e:  # noqa: BLE001
                self.err = str(e)
        threading.Thread(target=work, daemon=True).start()
        self.poll()

    def poll(self):
        if self.err:
            self.status.configure(text=f"Fehler: {self.err}", fg=HOT)
            self.btn.configure(state="normal")
            return
        if self.ok:
            self.status.configure(text="Fertig – starte neu …")
            self.top.after(600, lambda: self.app.restart())
            return
        if self.prog is not None:
            self.status.configure(text=f"Lade herunter … {self.prog * 100:.0f} %")
        self.top.after(200, self.poll)

    def close(self):
        try:
            self.top.destroy()
        except Exception:
            pass
        self.app.toast = None


# ───────────────────────── Fehlerbehebung ─────────────────────────
def lhm_enable_webserver(exe):
    """In der LibreHardwareMonitor-Konfiguration Webserver (Port 8085), Start minimiert und Tray einschalten."""
    import xml.etree.ElementTree as ET
    cfg = os.path.join(os.path.dirname(exe), "LibreHardwareMonitor.config")
    want = {"runWebServerMenuItem": "true", "listenerPort": "8085", "startMinMenuItem": "true",
            "minTrayMenuItem": "true", "minCloseMenuItem": "true"}
    try:
        tree = ET.parse(cfg)
        root = tree.getroot()
    except Exception:
        root = ET.Element("configuration")
        tree = ET.ElementTree(root)
    app = root.find("appSettings")
    if app is None:
        app = ET.SubElement(root, "appSettings")
    have = {e.get("key"): e for e in app.findall("add")}
    for k, v in want.items():
        if k in have:
            have[k].set("value", v)
        else:
            ET.SubElement(app, "add", key=k, value=v)
    tree.write(cfg, encoding="utf-8", xml_declaration=True)


def kill_process(name):
    n = 0
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() == name.lower():
                p.terminate()
                n += 1
        except Exception:
            pass
    if n:
        time.sleep(1.5)
    return n


def restart_lhm_with_webserver():
    """LibreHardwareMonitor beenden, Webserver in der Konfiguration einschalten, als Admin neu starten."""
    exe = find_lhm_exe()
    if not exe:
        raise RuntimeError("LibreHardwareMonitor nicht gefunden")
    kill_process("LibreHardwareMonitor.exe")      # vor dem Schreiben beenden, sonst überschreibt es die Datei
    lhm_enable_webserver(exe)
    if not launch_lhm():
        raise RuntimeError("Start abgelehnt (Admin-Abfrage?)")


def wait_for(cond, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def run_diagnosis(app):
    """Alle Prüfungen. Liefert Liste von dicts: key, title, ok (True/False/None=Hinweis), detail, fix (Text oder None)."""
    col = app.col
    out = []
    exe = find_lhm_exe()
    out.append({"key": "lhm_inst", "title": "LibreHardwareMonitor installiert", "ok": bool(exe),
                "detail": exe or "nicht gefunden – nötig für CPU- und RAM-Temperatur",
                "fix": None if exe else "Herunterladen"})
    running = process_running("LibreHardwareMonitor.exe")
    out.append({"key": "lhm_run", "title": "LibreHardwareMonitor läuft", "ok": running,
                "detail": "läuft im Hintergrund" if running else "läuft nicht",
                "fix": None if running or not exe else "Starten"})
    r = LHMWebReader()
    d = r.read()
    out.append({"key": "lhm_web", "title": "Webserver von LibreHardwareMonitor", "ok": r.ok,
                "detail": "erreichbar (Port 8085)" if r.ok else "nicht erreichbar – Webserver ist aus",
                "fix": None if r.ok or not exe else "Einschalten & neu starten"})
    temp = d.get("cpu_temp")
    if r.ok:
        out.append({"key": "lhm_temp", "title": "CPU-Temperatur wird gelesen", "ok": temp is not None,
                    "detail": f"{temp:.0f} °C" if temp is not None else "keine Werte – braucht Administratorrechte",
                    "fix": None if temp is not None else "Als Admin neu starten"})
    gpu_ok = bool(getattr(col, "nvml", None) and col.nvml.ok) or bool(col.nv.exe) or bool(d.get("gpu"))
    out.append({"key": "gpu", "title": "Grafikkarte", "ok": gpu_ok if gpu_ok else None,
                "detail": "NVIDIA-Treiber direkt" if getattr(col, "nvml", None) and col.nvml.ok else
                ("über LibreHardwareMonitor / nvidia-smi" if gpu_ok else "keine Werte (AMD/Intel: über LibreHardwareMonitor)"),
                "fix": None})
    rtss_exe, rtss_run = find_rtss_exe(), process_running("RTSS.exe")
    out.append({"key": "rtss", "title": "RTSS (für FPS, optional)", "ok": rtss_run if rtss_exe else None,
                "detail": "läuft" if rtss_run else ("installiert, läuft nicht" if rtss_exe else "nicht installiert"),
                "fix": None if rtss_run else ("Starten" if rtss_exe else "Download-Seite")})
    auto = autostart_active()
    out.append({"key": "auto", "title": "Autostart mit Windows", "ok": auto,
                "detail": "eingerichtet" if auto else "nicht eingerichtet", "fix": None if auto else "Einrichten"})
    upd = check_update()
    out.append({"key": "upd", "title": "Programmversion", "ok": not upd,
                "detail": f"Version {VERSION} ist aktuell" if not upd else f"Version {upd['version']} verfügbar",
                "fix": "Aktualisieren" if upd else None, "info": upd})
    return out


def run_fix(app, item):
    k = item["key"]
    if k == "lhm_inst":
        download_lhm()
        lhm_enable_webserver(find_lhm_exe())
        launch_lhm()
        r = LHMWebReader()
        wait_for(lambda: (r.read(), r.ok)[1], 20)
    elif k == "lhm_run":
        exe = find_lhm_exe()
        lhm_enable_webserver(exe)
        if not launch_lhm():
            raise RuntimeError("Start abgelehnt")
        wait_for(lambda: process_running("LibreHardwareMonitor.exe"), 15)
    elif k in ("lhm_web", "lhm_temp"):
        restart_lhm_with_webserver()
        r = LHMWebReader()
        wait_for(lambda: (r.read(), r.ok)[1], 20)
    elif k == "rtss":
        exe = find_rtss_exe()
        if exe:
            ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, None, os.path.dirname(exe), 7)
            wait_for(lambda: process_running("RTSS.exe"), 10)
        else:
            import webbrowser
            webbrowser.open("https://www.guru3d.com/download/rtss-rivatuner-statistics-server-download/")
    elif k == "auto":
        exe, args = launch_command()
        setup_autostart(exe, args, os.path.dirname(exe) if not args else APP_DIR)


class TroubleshootWindow:
    """Fehlerbehebung: prüft alles Wichtige und behebt Probleme per Klick."""

    def __init__(self, app):
        self.app, s = app, app.s
        self.win = tk.Toplevel(app.root)
        self.win.title(f"Fehlerbehebung – {APP_NAME}")
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        try:
            self.win.iconphoto(False, app._icon)
        except Exception:
            pass
        apply_dark_titlebar(self.win)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        head = tk.Frame(self.win, bg=BG, padx=s(22), pady=s(16))
        head.pack(fill="x")
        tk.Label(head, text="Fehlerbehebung", bg=BG, fg=LABEL, font=(FONT, -s(18), "bold")).pack(anchor="w")
        self.sub = tk.Label(head, text="Prüfe System …", bg=BG, fg=MUTED, font=(FONT, -s(11)))
        self.sub.pack(anchor="w")
        self.body = tk.Frame(self.win, bg=BG, padx=s(22))
        self.body.pack(fill="both")
        btns = tk.Frame(self.win, bg=BG, padx=s(22), pady=s(14))
        btns.pack(fill="x")
        self.b_all = tk.Button(btns, text="Alles beheben", command=self.fix_all, bg=LABEL, fg="#111111",
                               font=(FONT, -s(12), "bold"), relief="flat", bd=0, padx=s(16), pady=s(7),
                               cursor="hand2", state="disabled")
        self.b_all.pack(side="right")
        tk.Button(btns, text="Erneut prüfen", command=self.check, bg=CARD, fg=TEXT, font=(FONT, -s(12), "bold"),
                  relief="flat", bd=0, padx=s(14), pady=s(7), cursor="hand2").pack(side="right", padx=s(8))
        tk.Button(btns, text="Schliessen", command=self.close, bg=CARD, fg=MUTED, font=(FONT, -s(11)),
                  relief="flat", bd=0, padx=s(10), pady=s(7), cursor="hand2").pack(side="left")
        self.items, self.busy, self.result, self.msg = [], False, None, None
        self.check()
        self.win.update_idletasks()
        w = max(self.win.winfo_reqwidth(), s(560))
        self.win.geometry(f"{w}x{self.win.winfo_reqheight()}+{(self.win.winfo_screenwidth() - w) // 2}+"
                          f"{max(0, (self.win.winfo_screenheight() - s(520)) // 3)}")

    def run_bg(self, fn, done_msg=None):
        if self.busy:
            return
        self.busy = True

        def work():
            try:
                fn()
                self.msg = done_msg
            except Exception as e:  # noqa: BLE001
                self.msg = f"Fehler: {e}"
            try:
                self.result = run_diagnosis(self.app)
            except Exception as e:  # noqa: BLE001
                self.msg = f"Prüfung fehlgeschlagen: {e}"
                self.result = []
            self.busy = False
        threading.Thread(target=work, daemon=True).start()
        self.poll()

    def check(self):
        self.sub.configure(text="Prüfe System …", fg=MUTED)
        self.run_bg(lambda: None)

    def fix(self, item):
        if item["key"] == "upd":
            info = item.get("info")
            if info and not getattr(self.app, "toast", None):
                self.app.toast = UpdateToast(self.app, info)
            return
        self.sub.configure(text=f"Behebe: {item['title']} … (evtl. Admin-Abfrage bestätigen)", fg=ICE)
        self.run_bg(lambda: run_fix(self.app, item), f"Erledigt: {item['title']}")

    def fix_all(self):
        todo = [i for i in (self.items or []) if i.get("fix") and i["ok"] is False and i["key"] not in ("rtss", "upd")]
        if not todo:
            return
        self.sub.configure(text="Behebe alle Probleme … (evtl. Admin-Abfrage bestätigen)", fg=ICE)

        def all_fixes():
            done = set()
            for it in todo:
                # LHM-Probleme hängen zusammen: ein Neustart behebt Lauf, Webserver und Temperatur
                grp = "lhm" if it["key"].startswith("lhm") and it["key"] != "lhm_inst" else it["key"]
                if grp in done:
                    continue
                run_fix(self.app, it)
                done.add(grp)
        self.run_bg(all_fixes, "Fertig – alles geprüft")

    def poll(self):
        if self.busy:
            self.win.after(250, self.poll)
            return
        self.render(self.result or [])

    def render(self, items):
        s = self.app.s
        self.items = items
        for w in self.body.winfo_children():
            w.destroy()
        problems = 0
        for it in items:
            row = tk.Frame(self.body, bg=CARD, padx=s(12), pady=s(8))
            row.pack(fill="x", pady=s(3))
            col = OK if it["ok"] else (MUTED if it["ok"] is None else WARN)
            if it["ok"] is False:
                problems += 1
            tk.Label(row, text="●", bg=CARD, fg=col, font=(FONT, -s(14))).pack(side="left", padx=(0, s(10)))
            txt = tk.Frame(row, bg=CARD)
            txt.pack(side="left", fill="x", expand=True)
            tk.Label(txt, text=it["title"], bg=CARD, fg=TEXT, font=(FONT, -s(12), "bold"), anchor="w").pack(anchor="w")
            tk.Label(txt, text=it["detail"], bg=CARD, fg=MUTED, font=(FONT, -s(11)), anchor="w",
                     wraplength=s(330), justify="left").pack(anchor="w")
            if it.get("fix"):
                tk.Button(row, text=it["fix"], command=lambda i=it: self.fix(i), bg=TRACK, fg=TEXT,
                          activebackground=LABEL, font=(FONT, -s(11), "bold"), relief="flat", bd=0,
                          padx=s(10), pady=s(4), cursor="hand2").pack(side="right")
        summary = "Alles in Ordnung ✔" if not problems else f"{problems} Problem(e) gefunden"
        if self.msg:
            summary = f"{self.msg}  ·  {summary}"
            self.msg = None
        self.sub.configure(text=summary, fg=OK if not problems else WARN)
        fixable = [i for i in items if i.get("fix") and i["ok"] is False and i["key"] not in ("rtss", "upd")]
        self.b_all.configure(state="normal" if fixable else "disabled")
        self.win.update_idletasks()
        self.win.geometry(f"{max(self.win.winfo_reqwidth(), s(560))}x{self.win.winfo_reqheight()}")

    def show(self):
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    def close(self):
        self.win.destroy()
        self.app.trouble_win = None


class App:
    def __init__(self):
        if IS_WIN:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass
            try:  # eigenes Taskleisten-Symbol statt Python-Symbol
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SB.PerformanceOverview")
            except Exception:
                pass

        self.cfg = load_cfg()
        apply_theme(self.cfg)
        if IS_WIN:  # etwas mehr Rechenzeit, damit die Anzeige neben Spielen flüssig bleibt
            try:
                k32 = ctypes.windll.kernel32
                k32.GetCurrentProcess.restype = ctypes.c_void_p
                k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                k32.SetPriorityClass(k32.GetCurrentProcess(), 0x8000)  # ABOVE_NORMAL_PRIORITY_CLASS
            except Exception:
                pass
        self.root = tk.Tk()
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        s = self.s
        self.root.title(APP_NAME)
        self.root.configure(bg=BG)
        self.root.resizable(False, False)

        # ── Layout aus den Einstellungen ──
        hidden = set(cfg_get(self.cfg, "hidden"))
        top = [k for k in cfg_get(self.cfg, "top") if k not in hidden]
        bottom = [k for k in cfg_get(self.cfg, "bottom") if k not in hidden]
        side = cfg_get(self.cfg, "sys_panel")
        pad, gap, cw, ch, head = s(20), s(16), s(250), s(330), s(78)
        ch2, sw = s(228), s(320)
        ncols = max(len(top), len(bottom), 1)
        area_w = ncols * cw + (ncols - 1) * gap
        rows_h = (ch if top else 0) + (ch2 if bottom else 0) + (gap if top and bottom else 0)
        rows_h = max(rows_h, s(560) if side != "off" else s(120))
        W = pad * 2 + area_w + ((sw + gap) if side != "off" else 0)
        W = max(W, s(560))
        H = head + rows_h + pad
        sx, sy = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"{W}x{H}+{(sx - W) // 2}+{max(0, (sy - H) // 3)}")
        self.cv = tk.Canvas(self.root, width=W, height=H, bg=BG, highlightthickness=0)
        self.cv.pack()

        # Kopfzeile
        tid = self.cv.create_text(pad, s(30), text=APP_NAME, anchor="w", fill=TEXT, font=(FONT, -s(20), "bold"))
        self.cv.update_idletasks()
        bb = self.cv.bbox(tid)
        self.cv.create_text((bb[2] if bb else pad + s(200)) + s(10), s(33), text=f"{APP_BY}  ·  v{VERSION}",
                            anchor="w", fill=LABEL, font=(FONT, -s(12), "bold"))
        self.status = self.cv.create_text(pad, s(56), text="Starte Sensoren…", anchor="w", fill=MUTED, tags="stat",
                                          font=(FONT, -s(11)))
        self.topmost = False
        bx2, bw, by1, bh = W - pad, s(118), s(24), s(32)
        self.pin_bg = round_rect(self.cv, bx2 - bw, by1, bx2, by1 + bh, s(16),
                                 fill=CARD, outline=CARD_BORDER, tags="pin")
        self.pin_txt = self.cv.create_text(bx2 - bw / 2, by1 + bh / 2, text="Immer oben: Aus",
                                           fill=MUTED, font=(FONT, -s(11), "bold"), tags="pin")
        self.cv.tag_bind("pin", "<Button-1>", self.toggle_pin)
        sx2 = bx2 - bw - s(10)
        round_rect(self.cv, sx2 - s(118), by1, sx2, by1 + bh, s(16), fill=CARD, outline=CARD_BORDER, tags="set")
        self.cv.create_text(sx2 - s(59), by1 + bh / 2, text="⚙  Einstellungen", fill=MUTED,
                            font=(FONT, -s(11), "bold"), tags="set")
        self.cv.tag_bind("set", "<Button-1>", lambda e: self.open_settings())
        ux2 = sx2 - s(128)
        round_rect(self.cv, ux2 - s(118), by1, ux2, by1 + bh, s(16), fill=blend(LABEL, CARD, 0.25),
                   outline=LABEL, tags="upd")
        self.upd_txt = self.cv.create_text(ux2 - s(59), by1 + bh / 2, text="", fill=LABEL,
                                           font=(FONT, -s(11), "bold"), tags="upd")
        self.cv.itemconfigure("upd", state="hidden")
        self.cv.tag_bind("upd", "<Button-1>", lambda e: self.update_info and (
            getattr(self, "toast", None) or setattr(self, "toast", UpdateToast(self, self.update_info))))
        self.cv.tag_bind("stat", "<Button-1>", lambda e: self.open_trouble())
        dx2 = sx2 - s(128)  # Platz links vom Update-Knopf
        round_rect(self.cv, dx2 - s(250), by1, dx2 - s(132), by1 + bh, s(16), fill=CARD, outline=CARD_BORDER,
                   tags="diag")
        self.cv.create_text(dx2 - s(191), by1 + bh / 2, text="🛠  Fehlerbehebung", fill=MUTED,
                            font=(FONT, -s(11), "bold"), tags="diag")
        self.cv.tag_bind("diag", "<Button-1>", lambda e: self.open_trouble())
        for tg in ("pin", "set", "upd", "diag", "stat"):
            self.cv.tag_bind(tg, "<Enter>", lambda e: self.cv.config(cursor="hand2"))
            self.cv.tag_bind(tg, "<Leave>", lambda e: self.cv.config(cursor=""))

        # Kacheln
        x_area = pad + ((sw + gap) if side == "left" else 0)
        null = NullCard()
        self.cards = {k: null for k in ("cpu", "gpu", "ram")}
        self.fps_card = self.net_card = self.disk_card = null
        made = {}

        def build(key, x, y, w, h):
            if key in ("cpu", "gpu", "ram"):
                made[key] = Card(self, key, TILE_NAMES[key], x, y, w, h)
            elif key == "fps":
                made[key] = MiniCard(self, "FPS", x, y, w, h, nrows=2)
            elif key == "net":
                made[key] = MiniCard(self, "Netzwerk", x, y, w, h, nrows=2)
            elif key == "disk":
                made[key] = MiniCard(self, "Laufwerke", x, y, w, h, nrows=3, spark=False, row_bars=True)

        y = head
        for row, rh in ((top, ch), (bottom, ch2)):
            if not row:
                continue
            # Kacheln in Reihe 1 (gross) brauchen mind. die volle Höhe; Mini-Kacheln passen sich an
            tw = (area_w - (len(row) - 1) * gap) / len(row)
            for i, k in enumerate(row):
                h = ch if (k in ("cpu", "gpu", "ram")) else rh
                build(k, x_area + i * (tw + gap), y, tw, max(h, rh))
            y += max([ch if k in ("cpu", "gpu", "ram") else rh for k in row]) + gap
        for k in ("cpu", "gpu", "ram"):
            if k in made:
                self.cards[k] = made[k]
        self.fps_card = made.get("fps", null)
        self.net_card = made.get("net", null)
        self.disk_card = made.get("disk", null)
        self.visible_cards = {k: v for k, v in self.cards.items() if not isinstance(v, NullCard)}

        self.fps_hist = deque(maxlen=60)
        self.os_name, self.board = system_info()
        sys_x = pad if side == "left" else pad + area_w + gap
        self.sys_geom = None if side == "off" else (sys_x, head, sw, H - head - pad)
        rc = self.cards["ram"]
        if not isinstance(rc, NullCard):
            self.cv.bind("<Button-1>", lambda e: self.open_ram()
                         if rc.x <= e.x <= rc.x + rc.w and rc.y <= e.y <= rc.y + rc.h else None, add="+")

        self.target = {k: 0.0 for k in ("cpu", "gpu", "ram")}
        self.shown = {k: 0.0 for k in ("cpu", "gpu", "ram")}
        self.has = {k: False for k in ("cpu", "gpu", "ram")}
        self.last_seq = -1
        self.boot = psutil.boot_time()
        self.host = socket.gethostname()

        self.dark_titlebar()
        self.root.withdraw()  # Start nur mit der Taskleisten-Anzeige
        self.fps_fg = False
        self.widget = TaskbarWidget(self)
        self.col = Collector()
        self.col.start()
        self.sys_panel = SystemPanel(self, *self.sys_geom) if self.sys_geom else None
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)  # X = nur ausblenden
        self.root.after(30, self.tick)
        cleanup_old_exe()
        self.update_info = None
        self.root.after(5000, self.check_updates)
        self.root.after(6 * 3600 * 1000, self._periodic_update)
        if not self.cfg.get("setup_done"):
            self.root.after(1500, lambda: self.open_setup(first_run=True))

    def _periodic_update(self):
        if not self.update_info:
            self.check_updates()
        self.root.after(6 * 3600 * 1000, self._periodic_update)

    def open_trouble(self):
        if getattr(self, "trouble_win", None):
            self.trouble_win.show()
        else:
            self.trouble_win = TroubleshootWindow(self)

    def open_setup(self, first_run=False):
        if getattr(self, "setup_win", None):
            self.setup_win.win.lift()
        else:
            self.setup_win = SetupWindow(self, first_run=first_run)

    def check_updates(self, manual=False):
        """Im Hintergrund nach neuer Version suchen; bei Fund Hinweis anzeigen."""
        def work():
            self._upd = check_update() or False
        self._upd = None
        threading.Thread(target=work, daemon=True).start()

        def wait():
            if self._upd is None:
                self.root.after(500, wait)
                return
            if self._upd:
                self.update_info = self._upd
                self.cv.itemconfigure("upd", state="normal")
                self.cv.itemconfigure(self.upd_txt, text=f"↑ Update {self._upd['version']}")
                if not getattr(self, "toast", None):
                    self.toast = UpdateToast(self, self._upd)
            elif manual:
                import tkinter.messagebox as mb
                msg = (f"Du hast die neueste Version ({VERSION})." if not GITHUB_REPO.startswith("__")
                       else "Diese Version wurde nicht über GitHub gebaut – Update-Prüfung nicht verfügbar.")
                mb.showinfo(APP_NAME, msg)
        wait()

    def open_settings(self):
        if getattr(self, "settings_win", None):
            self.settings_win.show_win()
        else:
            self.settings_win = SettingsWindow(self)

    def restart(self, exe=None):
        """Programm neu starten (nach Einstellungen, Update oder Installation)."""
        try:
            h = getattr(already_running, "handle", None)
            if IS_WIN and h:
                k32 = ctypes.windll.kernel32
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                k32.CloseHandle(h)
        except Exception:
            pass
        if exe:
            args = [exe]
        else:
            prog, extra = launch_command()
            args = [prog] + ([os.path.abspath(__file__)] if extra else [])
        try:
            subprocess.Popen(args, cwd=os.path.dirname(args[0]) if exe else APP_DIR, env=clean_env(),
                             close_fds=True, creationflags=0x00000008 if IS_WIN else 0)  # DETACHED_PROCESS
        except Exception:
            pass
        self.quit()

    def open_ram(self):
        if getattr(self, "ram_win", None):
            self.ram_win.show()
        else:
            self.ram_win = RamWindow(self)

    def toggle_main(self):
        if self.root.state() == "withdrawn":
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        else:
            self.root.withdraw()

    def s(self, v):
        return int(round(v * self.scale))

    # ── Windows-Feinschliff ──
    def dark_titlebar(self):
        if not IS_WIN:
            return
        try:
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            on = ctypes.c_int(1 if is_dark(BG) else 0)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), 4) == 0:
                    break
            color = ctypes.c_int(int(BG[5:7] + BG[3:5] + BG[1:3], 16))  # COLORREF = 0x00BBGGRR
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(color), 4)  # Win11 Titelfarbe
        except Exception:
            pass

    def update_icon(self, vals):
        """Taskleisten-Icon = drei Live-Balken (CPU, GPU, RAM)."""
        img = tk.PhotoImage(width=32, height=32)
        for i, k in enumerate(("cpu", "gpu", "ram")):
            x0 = 2 + i * 10
            img.put(TRACK, to=(x0, 3, x0 + 8, 30))
            h = max(2, int(27 * max(0.0, min(100.0, vals[k])) / 100))
            img.put(ACCENT[k], to=(x0, 30 - h, x0 + 8, 30))
        self.root.iconphoto(False, img)
        self._icon = img  # Referenz halten

    def toggle_pin(self, _e=None):
        self.topmost = not self.topmost
        self.root.attributes("-topmost", self.topmost)
        self.cv.itemconfigure(self.pin_txt, text=f"Immer oben: {'An' if self.topmost else 'Aus'}",
                              fill=ACCENT["cpu"] if self.topmost else MUTED)
        self.cv.itemconfigure(self.pin_bg, outline=ACCENT["cpu"] if self.topmost else CARD_BORDER)

    # ── Daten anwenden ──
    def apply(self, d):
        c, g, r = d["cpu"], d["gpu"], d["ram"]
        col = self.col

        self.target["cpu"], self.has["cpu"] = c["load"], True
        self.cards["cpu"].set_info(col.cpu, [
            ("Temperatur", f"{c['temp']:.0f} °C" if c["temp"] is not None else "–", temp_color(c["temp"])),
            ("Takt", f"{c['clock'] / 1000:.2f} GHz" if c["clock"] else "–", None),
            ("Kerne / Threads", f"{col.cores} / {col.threads}", None),
        ])
        self.cards["cpu"].push(c["load"])

        if g and g.get("load") is not None:
            self.target["gpu"], self.has["gpu"] = g["load"], True
            vram = (f"{g['mem_used'] / 1024:.1f} / {g['mem_total'] / 1024:.0f} GB"
                    if g.get("mem_used") is not None and g.get("mem_total") else "–")
            self.cards["gpu"].set_info(short_name(g["name"]), [
                ("Temperatur", f"{g['temp']:.0f} °C" if g.get("temp") is not None else "–", temp_color(g.get("temp"))),
                ("VRAM", vram, None),
                ("Leistung", f"{g['power']:.0f} W" if g.get("power") is not None else "–", None),
            ])
            self.cards["gpu"].push(g["load"])
        else:
            self.target["gpu"], self.has["gpu"] = 0.0, False
            self.cards["gpu"].set_info("Keine GPU-Daten", [("Temperatur", "–", None), ("VRAM", "–", None),
                                                          ("Leistung", "–", None)])
            self.cards["gpu"].push(0)

        self.target["ram"], self.has["ram"] = r["load"], True
        self.cards["ram"].set_info(f"{r['total']:.0f} GB  ·  Klick für Programme ›", [
            ("Temperatur", f"{r['temp']:.0f} °C" if r.get("temp") is not None else "–", ram_temp_color(r.get("temp"))),
            ("Belegt", f"{r['used']:.1f} / {r['total']:.1f} GB", None),
            ("Verfügbar", f"{r['avail']:.1f} GB", None),
        ])
        self.cards["ram"].push(r["load"])

        # ── FPS ──
        f = d.get("fps")
        if f:
            self.fps_hist.append(f["fps"])
            lo, hi = min(self.fps_hist), max(self.fps_hist)
            self.fps_card.set(f"{f['fps']:.0f}", "FPS", short_name(f["name"])[:22], [
                ("Frametime", f"{1000 / f['fps']:.1f} ms" if f["fps"] > 0 else "–", None),
                ("Min / Max (60 s)", f"{lo:.0f} / {hi:.0f}", None),
            ])
            self.fps_card.push(f["fps"])
        else:
            self.fps_hist.clear()
            hint = "kein Spiel aktiv" if col.rtss.ok else "RTSS läuft nicht"
            self.fps_card.set("–", "FPS", hint, [("Frametime", "–", None), ("Min / Max (60 s)", "–", None)])
            self.fps_card.push(0)

        # ── Netzwerk ──
        n = d.get("net") or {}
        sig = n.get("signal")
        self.net_card.set(f"↓ {fmt_rate(n.get('down'))}", f"↑ {fmt_rate(n.get('up'))}",
                          f"WLAN: {n['ssid']}" if n.get("ssid") else "LAN / kein WLAN", [
            ("WLAN-Signal", f"{sig:.0f} %" if sig is not None else "–",
             (OK if sig >= 70 else WARN if sig >= 40 else HOT) if sig is not None else None),
            ("Seit Start", f"↓ {fmt_mem(n.get('rx_total', 0))}   ↑ {fmt_mem(n.get('tx_total', 0))}", None),
        ])
        self.net_card.push(n.get("down", 0))

        # ── Laufwerke ──
        dk = d.get("disk") or {}
        drv = dk.get("drives", [])
        rows = [(f"{x['name']}  {x['pct']:.0f}%", f"{fmt_mem(x['used'])} / {fmt_mem(x['total'])}", None, x["pct"])
                for x in drv]
        main_drive = drv[0] if drv else None
        self.disk_card.set(f"{main_drive['pct']:.0f}%" if main_drive else "–",
                           f"L {fmt_rate(dk.get('read'))}  ·  S {fmt_rate(dk.get('write'))}",
                           main_drive["name"] + " belegt" if main_drive else "", rows)


        # Statuszeile
        up = int(time.time() - self.boot)
        uptime = f"{up // 86400}d {up % 86400 // 3600}h" if up >= 86400 else f"{up // 3600}h {up % 3600 // 60}m"
        web = getattr(col.lhm, "web", False)
        if col.lhm and c["temp"] is not None:
            sens, scol = "Temperatursensoren aktiv", MUTED
        elif web and not col.lhm.ok:
            sens, scol = "CPU-Temperatur: LibreHardwareMonitor starten + Webserver aktivieren", WARN
        elif web:
            sens, scol = "CPU-Temperatur: LibreHardwareMonitor als Administrator starten", WARN
        elif col.lhm and not is_admin():
            sens, scol = "CPU-Temperatur: als Administrator starten", WARN
        elif col.lhm:
            sens, scol = "CPU-Temperatursensor nicht gefunden", WARN
        else:
            sens, scol = f"CPU-Temperatur nicht verfügbar ({col.lhm_error})", WARN
        hint = "  ›  Klicken für Fehlerbehebung" if scol == WARN else ""
        self.cv.itemconfigure(self.status, text=f"{self.host}  ·  Laufzeit {uptime}  ·  {sens}{hint}", fill=scol)

        # Taskleiste: Titel + Icon live
        gtxt = f"{g['load']:.0f}%" if self.has["gpu"] else "–"
        self.root.title(f"CPU {c['load']:.0f}% · GPU {gtxt} · RAM {r['load']:.0f}%")
        self.update_icon({"cpu": c["load"], "gpu": self.target["gpu"], "ram": r["load"]})

        # Taskleisten-Anzeige
        def tc(v):
            return f"{v:.0f}°C" if v is not None else None

        # fehlende Temperatur: kurzer Hinweis statt "–"
        if c["temp"] is not None:
            cpu_sub = (tc(c["temp"]), temp_color(c["temp"]))
        elif web and not col.lhm.ok:
            cpu_sub = ("LHM aus", WARN)
        elif col.lhm:
            cpu_sub = ("Admin?", WARN)
        else:
            cpu_sub = ("–", MUTED)
        gt = g.get("temp") if g else None
        ram_sub = (tc(r.get("temp")), ram_temp_color(r.get("temp"))) if r.get("temp") is not None \
            else (f"{r['used']:.0f} GB", MUTED)

        f = d.get("fps")
        self.fps_fg = bool(f and f.get("fg"))
        if f:
            fps_main, fps_pct = f"{f['fps']:.0f}", f["fps"] / 144 * 100
            name = f["name"]
            fps_sub = ((name[:7] + "…") if len(name) > 8 else name, MUTED)
        else:
            fps_main, fps_pct = "–", 0
            fps_sub = ("–", MUTED) if col.rtss.ok else ("RTSS aus", WARN)

        self.widget.update({
            "cpu": (f"{c['load']:.0f}%", c["load"], *cpu_sub),
            "gpu": (f"{g['load']:.0f}%" if self.has["gpu"] else "–", self.target["gpu"], tc(gt) or "–",
                    temp_color(gt)),
            "ram": (f"{r['load']:.0f}%", r["load"], *ram_sub),
            "fps": (fps_main, fps_pct, *fps_sub),
            "net": d.get("net") or {"down": None, "up": None},
            "ghz": f"{c['clock'] / 1000:.1f} GHz" if c.get("clock") else "",
        })

    def tick(self):
        with self.col.lock:
            d, seq = self.col.data, self.col.seq
        if d is not None and seq != self.last_seq:
            self.last_seq = seq
            self.apply(d)
        visible = self.root.state() != "withdrawn"
        for k, card in self.visible_cards.items():  # weiche Animation (nur wenn Fenster sichtbar)
            self.shown[k] += (self.target[k] - self.shown[k]) * 0.15
            if visible:
                card.set_value(self.shown[k], self.has[k])
        self.root.after(30, self.tick)

    def quit(self):
        if self.col.lhm:
            self.col.lhm.close()
        self.root.destroy()


if __name__ == "__main__":
    if not already_running():
        App().root.mainloop()
