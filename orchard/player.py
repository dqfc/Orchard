"""Playback streams. GTK's own Gtk.MediaFile is used where GTK has a media backend (Linux,
Windows). Homebrew's GTK on macOS has none, so there Orchard plays through GStreamer itself:
GstStream is a Gtk.MediaStream (so Gtk.Video and the rest of the app treat it the same) that
runs a playbin and hands video frames to GTK as textures."""
import os

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, GObject, Gtk  # noqa: E402

_native = None


def gtk_has_backend():
    global _native
    if _native is None:
        if os.environ.get("ORCHARD_PLAYER") == "gstreamer":
            _native = False
        else:
            _native = GObject.type_name(Gtk.MediaFile.new()) != "GtkNoMediaFile"
    return _native


def open_stream(path):
    """A Gtk.MediaStream for a local file."""
    if gtk_has_backend():
        return Gtk.MediaFile.new_for_filename(path)
    return GstStream(path)


_Gst = None


def _gst():
    global _Gst
    if _Gst is None:
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init(None)
        _Gst = Gst
    return _Gst


class GstStream(Gtk.MediaStream, Gdk.Paintable):
    __gtype_name__ = "OrchardGstStream"

    def __init__(self, path):
        super().__init__()
        Gst = _gst()
        self._texture = None
        self._size = (0, 0)
        self._seeking = False
        self._tick = 0
        self._prepared = False
        self._pipe = Gst.ElementFactory.make("playbin", None)
        if self._pipe is None:
            self.gerror(GLib.Error("GStreamer's playbin isn't installed"))
            return
        self._pipe.set_property("uri", GLib.filename_to_uri(os.path.abspath(path), None))
        sink = Gst.parse_bin_from_description(
            "videoconvert ! videoscale ! video/x-raw,format=RGBA,pixel-aspect-ratio=1/1 ! "
            "appsink name=sink emit-signals=true max-buffers=2 drop=true sync=true", True)
        appsink = sink.get_by_name("sink")
        appsink.connect("new-sample", self._on_sample, "pull-sample")
        appsink.connect("new-preroll", self._on_sample, "pull-preroll")   # first frame while paused
        self._pipe.set_property("video-sink", sink)
        bus = self._pipe.get_bus()
        bus.add_signal_watch()
        self._bus_id = bus.connect("message", self._on_message)
        self._pipe.set_state(Gst.State.PAUSED)

    # ------------------------------------------------------------------ GStreamer side
    def _on_sample(self, sink, action):
        Gst = _Gst
        sample = sink.emit(action)
        if sample is None:
            return Gst.FlowReturn.OK
        s = sample.get_caps().get_structure(0)
        w, h = s.get_value("width"), s.get_value("height")
        buf = sample.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        if ok:
            data = GLib.Bytes.new(info.data)
            buf.unmap(info)
            GLib.idle_add(self._show_frame, w, h, data, priority=GLib.PRIORITY_DEFAULT)
        return Gst.FlowReturn.OK

    def _show_frame(self, w, h, data):
        self._texture = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8A8, data, w * 4)
        if (w, h) != self._size:
            self._size = (w, h)
            self.invalidate_size()
        self.invalidate_contents()
        return False

    def _on_message(self, bus, msg):
        Gst = _Gst
        t = msg.type
        if t == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            self._stop_tick()
            self.gerror(err)
        elif t == Gst.MessageType.EOS:
            self._stop_tick()
            self._update_position()
            self.stream_ended()
        elif t == Gst.MessageType.ASYNC_DONE:
            if not self._prepared:
                self._prepared = True
                ok, dur = self._pipe.query_duration(Gst.Format.TIME)
                n_video = self._pipe.get_property("n-video")
                n_audio = self._pipe.get_property("n-audio")
                self.stream_prepared(n_audio > 0, n_video > 0, True, dur // 1000 if ok and dur > 0 else 0)
            if self._seeking:
                self._seeking = False
                self._update_position()
                self.seek_success()

    def _update_position(self):
        ok, pos = self._pipe.query_position(_Gst.Format.TIME)
        if ok and pos >= 0:
            self.update(pos // 1000)

    def _start_tick(self):
        if not self._tick:
            self._tick = GLib.timeout_add(200, lambda: (self._update_position(), True)[1])

    def _stop_tick(self):
        if self._tick:
            GLib.source_remove(self._tick)
            self._tick = 0

    # ------------------------------------------------------------------ Gtk.MediaStream
    def do_play(self):
        if self._pipe is None:
            return False
        self._pipe.set_state(_Gst.State.PLAYING)
        self._start_tick()
        return True

    def do_pause(self):
        if self._pipe is not None:
            self._pipe.set_state(_Gst.State.PAUSED)
        self._stop_tick()

    def do_seek(self, timestamp):
        Gst = _Gst
        self._seeking = True
        if not self._pipe.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                                      timestamp * 1000):
            self._seeking = False
            self.seek_failed()

    def do_update_audio(self, muted, volume):
        if self._pipe is not None:
            self._pipe.set_property("mute", muted)
            self._pipe.set_property("volume", volume)

    def clear(self):
        """Stop and let go of the file (same name as Gtk.MediaFile.clear)."""
        self._stop_tick()
        if self._pipe is not None:
            self._pipe.set_state(_Gst.State.NULL)
            bus = self._pipe.get_bus()
            bus.disconnect(self._bus_id)
            bus.remove_signal_watch()
            self._pipe = None

    # ------------------------------------------------------------------ Gdk.Paintable
    def do_snapshot(self, snapshot, width, height):
        if self._texture is not None:
            from gi.repository import Graphene
            snapshot.append_texture(self._texture, Graphene.Rect().init(0, 0, width, height))

    def do_get_intrinsic_width(self):
        return self._size[0]

    def do_get_intrinsic_height(self):
        return self._size[1]

    def do_get_intrinsic_aspect_ratio(self):
        return self._size[0] / self._size[1] if self._size[1] else 0.0
