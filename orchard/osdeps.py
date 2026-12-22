"""The parts of Orchard that differ between Linux, macOS and Windows: where things are kept,
finding and ejecting the iPod, the bundled ffmpeg, and opening folders."""
import os
import plistlib
import re
import shutil
import subprocess
import sys

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = not (IS_WIN or IS_MAC)
FROZEN = getattr(sys, "frozen", False)          # running from a packaged build
BUNDLE = getattr(sys, "_MEIPASS", None)         # PyInstaller's unpacked files

_NO_WINDOW = 0x08000000 if IS_WIN else 0        # CREATE_NO_WINDOW: no console flashing up


def run(cmd, **kw):
    """subprocess.run that never pops up a console window on Windows."""
    if IS_WIN:
        kw.setdefault("creationflags", _NO_WINDOW)
    return subprocess.run(cmd, **kw)


def popen(cmd, **kw):
    if IS_WIN:
        kw.setdefault("creationflags", _NO_WINDOW)
    return subprocess.Popen(cmd, **kw)


# ------------------------------------------------------------------ folders
def _dirs():
    home = os.path.expanduser("~")
    if IS_WIN:
        roaming = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        return (os.path.join(roaming, "Orchard"), os.path.join(roaming, "Orchard"),
                os.path.join(local, "Orchard", "Cache"))
    if IS_MAC:
        sup = os.path.join(home, "Library", "Application Support", "Orchard")
        return sup, sup, os.path.join(home, "Library", "Caches", "Orchard")
    return (os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "orchard"),
            os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "orchard"),
            os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"), "orchard"))


DATA_DIR, CONFIG_DIR, CACHE_DIR = _dirs()
if os.environ.get("ORCHARD_HOME"):              # one folder for everything (testing, portable use)
    DATA_DIR = CONFIG_DIR = os.environ["ORCHARD_HOME"]
    CACHE_DIR = os.path.join(DATA_DIR, "cache")


def videos_dir():
    home = os.path.expanduser("~")
    return os.path.join(home, "Movies" if IS_MAC else "Videos", "iPod")


# ------------------------------------------------------------------ bundled programs
def tool(name):
    """Path to ffmpeg/ffprobe: the copy shipped inside a packaged build, else the one on PATH."""
    exe = name + (".exe" if IS_WIN else "")
    for d in ([os.path.join(BUNDLE, "bin"), BUNDLE] if BUNDLE else []) + [os.path.dirname(sys.executable)]:
        p = os.path.join(d, exe)
        if FROZEN and os.path.isfile(p):
            return p
    return shutil.which(name) or name


def shim_path():
    """Where libipodshim (the C layer with libgpod inside) lives."""
    name = "ipodshim.dll" if IS_WIN else "libipodshim.dylib" if IS_MAC else "libipodshim.so"
    if BUNDLE:
        for d in (BUNDLE, os.path.join(BUNDLE, "native")):
            if os.path.isfile(os.path.join(d, name)):
                return os.path.join(d, name)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "native", name)


# ------------------------------------------------------------------ the iPod
def mounted_volumes():
    if IS_WIN:
        import ctypes
        import string
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        out = []
        for i, letter in enumerate(string.ascii_uppercase):
            if mask & (1 << i) and letter not in "AB":
                root = f"{letter}:\\"
                # 2 = removable, 3 = fixed (iPods usually show up as one of these)
                if ctypes.windll.kernel32.GetDriveTypeW(root) in (2, 3):
                    out.append(root)
        return out
    if IS_MAC:
        try:
            return [os.path.join("/Volumes", v) for v in os.listdir("/Volumes")]
        except OSError:
            return []
    out = []
    try:
        with open("/proc/self/mounts") as f:
            for line in f:
                out.append(line.split()[1].encode().decode("unicode_escape"))
    except OSError:
        pass
    return out


def find_ipods():
    """Mountpoints of connected iPods (volumes with an iPod_Control folder)."""
    return [mp for mp in mounted_volumes() if os.path.isdir(os.path.join(mp, "iPod_Control"))]


def eject(mountpoint):
    """Flush and eject. Returns an error message, or None."""
    if IS_WIN:
        drive = os.path.splitdrive(mountpoint)[0] or mountpoint[:2]
        ps = ("$ErrorActionPreference='Stop';"
              f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{drive}').InvokeVerb('Eject')")
        r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True)
        return None if r.returncode == 0 else (r.stderr.strip() or "Windows couldn't eject the iPod")
    if IS_MAC:
        r = run(["diskutil", "eject", mountpoint], capture_output=True, text=True)
        return None if r.returncode == 0 else (r.stderr.strip() or r.stdout.strip() or "eject failed")
    dev = run(["findmnt", "-n", "-o", "SOURCE", mountpoint], capture_output=True, text=True).stdout.strip()
    run(["sync"])
    if not dev:
        return None
    r = run(["udisksctl", "unmount", "-b", dev], capture_output=True, text=True)
    if r.returncode != 0:
        return r.stderr.strip() or "unmount failed"
    disk = run(["lsblk", "-n", "-o", "PKNAME", dev], capture_output=True, text=True).stdout.strip()
    if disk:
        run(["udisksctl", "power-off", "-b", "/dev/" + disk], capture_output=True)
    return None


def _usb_ipod_serials():
    """USB serial numbers of connected iPods. On an iPod classic this is its FireWire GUID."""
    out = []
    try:
        if IS_WIN:
            r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                     "Get-CimInstance Win32_PnPEntity | Where-Object { $_.DeviceID -like 'USB\\VID_05AC&PID_12*' }"
                     " | ForEach-Object { $_.DeviceID }"], capture_output=True, text=True, timeout=20)
            out = [line.rsplit("\\", 1)[-1] for line in r.stdout.split()]
        elif IS_MAC:
            r = run(["ioreg", "-a", "-p", "IOUSB", "-l", "-w0"], capture_output=True, timeout=20)

            def walk(node):
                if isinstance(node, dict):
                    if node.get("idVendor") == 0x05AC and 0x1200 <= int(node.get("idProduct") or 0) < 0x1300:
                        out.append(str(node.get("USB Serial Number") or node.get("kUSBSerialNumberString") or ""))
                    for v in node.values():
                        walk(v)
                elif isinstance(node, list):
                    for v in node:
                        walk(v)
            walk(plistlib.loads(r.stdout))
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return sorted({s.upper() for s in out if re.fullmatch(r"[0-9A-Fa-f]{16}", s)})


def ensure_firewire_guid(mountpoint):
    """The iPod classic and nano 3G/4G sign their database with the iPod's FireWire GUID.
    On Linux libgpod's udev helper saves it in iPod_Control/Device/SysInfoExtended; iPods
    that have only seen iTunes may lack it, so on macOS/Windows read it from USB and save
    it in iPod_Control/Device/SysInfo, where libgpod also looks."""
    if IS_LINUX:
        return
    dev = os.path.join(mountpoint, "iPod_Control", "Device")
    for name, pat in (("SysInfoExtended", rb"FireWireGUID"), ("SysInfo", rb"FirewireGuid")):
        try:
            with open(os.path.join(dev, name), "rb") as f:
                if re.search(pat, f.read(), re.IGNORECASE):
                    return
        except OSError:
            pass
    serials = _usb_ipod_serials()
    if len(serials) != 1:            # none found, or several iPods and no way to tell them apart
        return
    try:
        os.makedirs(dev, exist_ok=True)
        with open(os.path.join(dev, "SysInfo"), "a", encoding="ascii") as f:
            f.write(f"FirewireGuid: 0x{serials[0]}\n")
    except OSError:
        pass


# ------------------------------------------------------------------ desktop
def open_folder(path):
    if IS_WIN:
        os.startfile(path)  # noqa: S606
    elif IS_MAC:
        popen(["open", path])
    else:
        popen(["xdg-open", path])
