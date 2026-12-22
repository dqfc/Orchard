"""Entry point for the packaged (PyInstaller) builds of Orchard."""
import os
import sys

bundle = getattr(sys, "_MEIPASS", None)
if bundle:
    # GTK looks for its playback (media) module under <prefix>/lib/gtk-4.0/4.0.0/media
    os.environ.setdefault("GTK_EXE_PREFIX", bundle)
    os.environ.setdefault("GTK_PATH", os.path.join(bundle, "lib", "gtk-4.0"))
    os.environ.setdefault("GTK_MEDIA", "gstreamer")

if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
    from orchard.selftest import main as selftest
    sys.exit(selftest(sys.argv[2:]))

import gi  # noqa: E402

gi.require_version("Gst", "1.0")      # so PyInstaller bundles GStreamer for GTK's video/audio playback
from gi.repository import Gst  # noqa: E402,F401

from orchard.app import main  # noqa: E402

sys.exit(main())
