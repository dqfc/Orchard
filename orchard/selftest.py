"""`orchard --self-test [report.txt]`: checks that a build has everything it needs, without an
iPod: libgpod, ffmpeg's encoders, GTK and its icons, and the playback backend. It builds a
pretend iPod classic in a temporary folder, converts a test tone and a test video, adds them,
writes the database (with its hash signature) and reads it back."""
import glob
import os
import sys
import tempfile
import traceback


def _checks(tmp, say):
    from . import osdeps
    say(f"platform: {sys.platform}, frozen: {osdeps.FROZEN}")

    from . import ipod as I
    say(f"libgpod layer: {I._LIB_PATH}")

    pod = os.path.join(tmp, "pod")
    os.makedirs(os.path.join(pod, "iPod_Control", "Device"))
    with open(os.path.join(pod, "iPod_Control", "Device", "SysInfo"), "w") as f:
        f.write("ModelNumStr: MC293\nFirewireGuid: 0x000A270012345678\n")
    I.erase_media(pod, "Self Test")

    from . import media
    ff = osdeps.tool("ffmpeg")
    r = osdeps.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True)
    for enc in ("libx264", "aac", "alac"):
        if f" {enc} " not in r.stdout:
            raise RuntimeError(f"ffmpeg has no {enc} encoder")
    say(f"ffmpeg: {ff} (libx264, aac, alac)")

    src_a = os.path.join(tmp, "tone.flac")
    src_v = os.path.join(tmp, "clip.mkv")
    osdeps.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-metadata", "title=Tone", "-metadata", "artist=Orchard", src_a], check=True)
    osdeps.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=2",
                "-f", "lavfi", "-i", "sine=frequency=330:duration=2", "-shortest",
                "-c:v", "libx264", "-c:a", "libopus" if "libopus" in r.stdout else "aac", src_v], check=True)

    settings = {"hw_decode": False}
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    ip = I.IPod(pod)
    for src in (src_a, src_v):
        meta = media.probe(src)
        if media.needs_conversion(meta):
            if meta["_probe"].get("video"):
                path = media.convert_video(src, meta, os.path.join(out, "clip.m4v"), settings)
            else:
                path = media.convert_audio(src, meta, out, settings)
            meta = media.probe(path)
        else:
            path = src
        if media.needs_conversion(meta):
            raise RuntimeError(f"{os.path.basename(src)} still isn't iPod-ready after converting")
        ip.add_track(path, media.ipod_fields(meta))
    ip.write()
    ip.close()
    ip = I.IPod(pod)
    n = len(ip.tracks())
    ip.close()
    if n != 2:
        raise RuntimeError(f"wrote 2 tracks, read back {n}")
    with open(os.path.join(pod, "iPod_Control", "iTunes", "iTunesDB"), "rb") as f:
        db = f.read()
    if db[0x58:0x58 + 20] == bytes(20):
        raise RuntimeError("database written without its hash signature")
    say("pretend iPod classic: converted FLAC and MKV, wrote a signed database, read back 2 tracks")

    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
    if not Gtk.init_check():
        say("GTK: no display here, skipped the window checks")
        return
    from gi.repository import Gdk
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    for name in ("media-playback-start-symbolic", "media-eject-symbolic", "folder-symbolic"):
        if not theme.has_icon(name):
            raise RuntimeError(f"icon {name} missing")
    say(f"GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}, icons present")
    if osdeps.BUNDLE:
        mods = glob.glob(os.path.join(osdeps.BUNDLE, "lib", "gtk-4.0", "*", "media", "*"))
        if not mods:
            raise RuntimeError("GTK's media (playback) module isn't bundled")
        say("playback module: " + ", ".join(os.path.basename(m) for m in mods))


def main(args):
    lines = []

    def say(s):
        lines.append(s)
        print(s, flush=True)

    ok = True
    with tempfile.TemporaryDirectory(prefix="orchard-selftest-") as tmp:
        try:
            _checks(tmp, say)
            say("SELF-TEST PASSED")
        except Exception:  # noqa: BLE001
            ok = False
            say(traceback.format_exc())
            say("SELF-TEST FAILED")
    if args:
        with open(args[0], "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return 0 if ok else 1
