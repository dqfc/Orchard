# PyInstaller spec for the Windows (MSYS2 UCRT64) and macOS (Homebrew) builds.
# Run from the repository root:  pyinstaller packaging/orchard.spec
import glob
import os
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
sys.path.insert(0, ROOT)
from orchard import __version__  # noqa: E402

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

SHIM = "ipodshim.dll" if IS_WIN else "libipodshim.dylib" if IS_MAC else "libipodshim.so"
binaries = [(os.path.join(ROOT, "native", SHIM), ".")]

for tool in ("ffmpeg", "ffprobe"):
    path = shutil.which(tool)
    if not path:
        raise SystemExit(f"{tool} isn't installed")
    binaries.append((os.path.realpath(path), "bin"))

# GTK's GStreamer playback module
gtk_libdir = subprocess.check_output(["pkg-config", "--variable=libdir", "gtk4"], text=True).strip()
media = glob.glob(os.path.join(gtk_libdir, "gtk-4.0", "*", "media", "*gstreamer*"))
if media:
    binaries += [(m, os.path.relpath(os.path.dirname(m), os.path.dirname(gtk_libdir))) for m in media]
else:
    # some GTK builds have the GStreamer backend built in; the self-test checks playback works
    print(f"note: no separate GTK media module in {gtk_libdir}/gtk-4.0")

# app icons made from the PNG
from PIL import Image  # noqa: E402

icon_png = os.path.join(ROOT, "data", "orchard.png")
build_dir = os.path.join(ROOT, "build")
os.makedirs(build_dir, exist_ok=True)
if IS_WIN:
    icon = os.path.join(build_dir, "orchard.ico")
    Image.open(icon_png).save(icon, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
elif IS_MAC:
    icon = os.path.join(build_dir, "orchard.icns")
    Image.open(icon_png).save(icon)
else:
    icon = None

a = Analysis(
    [os.path.join(ROOT, "packaging", "launch.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=[(icon_png, "data")],
    hiddenimports=["orchard.app", "orchard.selftest", "cairo", "gi.repository.Gst"],
    hooksconfig={
        "gi": {
            "icons": ["Adwaita", "hicolor"],
            "themes": ["Adwaita"],
            "languages": ["en_US", "en_GB"],
            "module-versions": {"Gtk": "4.0", "Gdk": "4.0", "GdkPixbuf": "2.0", "Gst": "1.0"},
        },
        "gstreamer": {
            "include_plugins": [
                "coreelements", "playback", "typefindfunctions", "app", "autodetect",
                "audioconvert", "audioresample", "volume", "audioparsers", "videoparsersbad",
                "videoconvertscale", "videoconvert", "videoscale", "isomp4", "matroska",
                "id3demux", "apetag", "libav", "opengl",
                "wasapi", "wasapi2", "directsound", "osxaudio",
            ],
        },
    },
    excludes=["tkinter", "unittest", "pydoc_data"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Orchard",
    console=False,
    icon=icon,
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Orchard", strip=False, upx=False)

if IS_MAC:
    app = BUNDLE(
        coll,
        name="Orchard.app",
        icon=icon,
        bundle_identifier="app.orchard.Orchard",
        version=__version__,
        info_plist={
            "CFBundleName": "Orchard",
            "CFBundleDisplayName": "Orchard",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
        },
    )
