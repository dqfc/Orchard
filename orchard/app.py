"""Orchard — an iTunes-style library manager and player for the iPod classic."""
import collections
import concurrent.futures
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import traceback

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from . import ipod as I  # noqa: E402
from . import media  # noqa: E402
from . import osdeps  # noqa: E402
from . import player  # noqa: E402
from . import scrobble  # noqa: E402
from . import tvdb  # noqa: E402
from .device import Device, _dupe_key  # noqa: E402
from .library import ART_CACHE, Library, Settings, album_key  # noqa: E402
from .widgets import (LastfmDialog, TvdbDialog, ConvertDialog, InfoDialog, IPodPicture, CapacityBar, PrefsDialog, IMAGE_FILTERS,  # noqa: E402
                      MEDIA_FILTERS, alert, ask_text, confirm, file_filter, fmt_duration_long, fmt_size,
                      fmt_time, kind_name, pick_files, pick_folders, stars, texture_from_bytes)

APP_ID = "app.orchard.Orchard"

# ----------------------------------------------------------------- categories

CATS = [("music", "Music", ["audio-x-generic-symbolic"]),
        ("movies", "Movies", ["video-x-generic-symbolic"]),
        ("tv", "TV Shows", ["video-display-symbolic", "tv-symbolic", "video-x-generic-symbolic"]),
        ("musicvideos", "Music Videos", ["camera-video-symbolic", "video-x-generic-symbolic"]),
        ("videos", "Videos", ["folder-videos-symbolic", "video-x-generic-symbolic"]),
        ("podcasts", "Podcasts", ["audio-input-microphone-symbolic", "microphone-sensitivity-high-symbolic"]),
        ("audiobooks", "Audiobooks", ["accessories-dictionary-symbolic", "x-office-document-symbolic"])]
CAT_NAMES = {c: n for c, n, _ in CATS}


def in_cat(mt, cat):
    mt = mt or I.AUDIO
    video = mt & (I.MOVIE | I.TVSHOW | I.MUSICVIDEO | I.HOME_VIDEO)
    if cat == "music":
        return bool(mt & I.AUDIO) and not video and not mt & (I.PODCAST | I.AUDIOBOOK | I.VOICE_MEMO | I.ITUNES_U)
    if cat == "movies":
        return bool(mt & I.MOVIE) and not mt & (I.PODCAST | I.TVSHOW | I.MUSICVIDEO)
    if cat == "tv":
        return bool(mt & I.TVSHOW)
    if cat == "musicvideos":
        return bool(mt & I.MUSICVIDEO) and not mt & I.TVSHOW
    if cat == "videos":
        return bool(mt & I.HOME_VIDEO)
    if cat == "podcasts":
        return bool(mt & (I.PODCAST | I.ITUNES_U))
    if cat == "audiobooks":
        return bool(mt & I.AUDIOBOOK)
    if cat == "memos":
        return bool(mt & I.VOICE_MEMO)
    return True


def s(v):
    return (v or "").lower()


def sortable(v):
    v = s(v)
    for art in ("the ", "a ", "an "):
        if v.startswith(art):
            return v[len(art):]
    return v


# column key → (title, sort key, text, width or None for expand)
COLS = collections.OrderedDict([
    ("playing", ("", None, None, 28)),
    ("num", ("#", lambda r: r.pos, lambda r: str(r.pos + 1), 44)),
    ("show", ("Show", lambda r: sortable(r.d.get("tvshow")), lambda r: r.d.get("tvshow") or "", 160)),
    ("season", ("Season", lambda r: r.d.get("season_nr") or 0, lambda r: str(r.d.get("season_nr") or ""), 64)),
    ("episode", ("Ep.", lambda r: r.d.get("episode_nr") or 0, lambda r: str(r.d.get("episode_nr") or ""), 52)),
    ("title", ("Name", lambda r: sortable(r.d.get("title")), lambda r: r.d.get("title") or "", None)),
    ("time", ("Time", lambda r: r.d.get("tracklen") or 0, lambda r: fmt_time(r.d.get("tracklen")), 64)),
    ("artist", ("Artist", lambda r: sortable(r.d.get("artist")), lambda r: r.d.get("artist") or "", 180)),
    ("album", ("Album", lambda r: sortable(r.d.get("album")), lambda r: r.d.get("album") or "", 180)),
    ("genre", ("Genre", lambda r: s(r.d.get("genre")), lambda r: r.d.get("genre") or "", 110)),
    ("year", ("Year", lambda r: r.d.get("year") or 0, lambda r: str(r.d.get("year") or ""), 56)),
    ("rating", ("Rating", lambda r: r.d.get("rating") or 0, lambda r: stars(r.d.get("rating")), 84)),
    ("plays", ("Plays", lambda r: r.d.get("playcount") or 0, lambda r: str(r.d.get("playcount") or ""), 56)),
    ("kind", ("Kind", lambda r: s(r.d.get("filetype")), lambda r: r.d.get("filetype") or "", 150)),
    ("size", ("Size", lambda r: r.d.get("size") or 0, lambda r: fmt_size(r.d.get("size")), 80)),
    ("added", ("Date Added", lambda r: r.d.get("time_added") or 0,
               lambda r: time.strftime("%Y-%m-%d", time.localtime(r.d["time_added"])) if r.d.get("time_added")
               else "", 96)),
    ("onipod", ("iPod", lambda r: r.on_ipod, lambda r: "✓" if r.on_ipod else "", 44)),
])
VIEW_COLS = {
    "music": ["playing", "title", "time", "artist", "album", "genre", "rating", "plays", "onipod"],
    "movies": ["playing", "title", "time", "year", "genre", "rating", "plays", "size", "onipod"],
    "tv": ["playing", "show", "season", "episode", "title", "time", "plays", "size", "onipod"],
    "musicvideos": ["playing", "title", "artist", "time", "year", "plays", "onipod"],
    "videos": ["playing", "title", "time", "year", "added", "plays", "size", "onipod"],
    "podcasts": ["playing", "album", "title", "time", "added", "plays", "onipod"],
    "audiobooks": ["playing", "title", "artist", "time", "plays", "onipod"],
    "memos": ["playing", "title", "time", "added"],
    "playlist": ["playing", "num", "title", "time", "artist", "album", "genre", "rating", "plays"],
}


def base_order(cat):
    if cat == "tv":
        return lambda d: (sortable(d.get("tvshow")), d.get("season_nr") or 0, d.get("episode_nr") or 0,
                          s(d.get("title")))
    if cat in ("movies", "musicvideos", "videos", "audiobooks", "memos"):
        return lambda d: (sortable(d.get("title")),)
    if cat == "podcasts":
        return lambda d: (sortable(d.get("album")), -(d.get("time_added") or 0))
    return lambda d: (sortable(d.get("albumartist") or d.get("artist")), sortable(d.get("album")),
                      d.get("cd_nr") or 0, d.get("track_nr") or 0, s(d.get("title")))


class Row(GObject.Object):
    def __init__(self, d, src, pos=0):
        super().__init__()
        self.d, self.src, self.pos = d, src, pos
        self.on_ipod = False

    @property
    def ref(self):
        return self.d["dbid"] if self.src == "ipod" else self.d["key"]

    @property
    def is_video(self):
        return media.is_video_kind(self.d.get("mediatype") or 1)


class AlbumItem(GObject.Object):
    def __init__(self, key, title, artist, rows):
        super().__init__()
        self.key, self.title, self.artist, self.rows = key, title, artist, rows


# --------------------------------------------------------------- background

class Ctx:
    def __init__(self, worker, title):
        self.worker, self.title = worker, title
        self.cancel = threading.Event()

    def progress(self, frac, text=None):
        GLib.idle_add(lambda: (self.worker.listener("progress", self.title, frac, text), False)[1])

    def check(self):
        if self.cancel.is_set():
            raise media.Cancelled()


class LocalWorker:
    """Runs library-side jobs (scanning, converting) one at a time."""

    def __init__(self, listener):
        self.listener = listener
        self.q = queue.Queue()
        self.current = None
        self.pending = 0
        threading.Thread(target=self._run, daemon=True).start()

    def submit(self, title, fn):
        ctx = Ctx(self, title)
        self.pending += 1
        self.q.put((ctx, fn))
        return ctx

    def cancel_current(self):
        if self.current:
            self.current.cancel.set()

    def _run(self):
        while True:
            ctx, fn = self.q.get()
            self.current = ctx
            err = None
            try:
                fn(ctx)
            except media.Cancelled:
                pass
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                err = f"{ctx.title}: {e}"
            self.current = None
            self.pending -= 1
            GLib.idle_add(lambda err=err: (self.listener("done", err, self.pending), False)[1])


class ArtLoader:
    """Small-texture cache for list/grid art, from the library or the iPod."""

    def __init__(self, win):
        self.win = win
        self.cache = collections.OrderedDict()
        self.waiting = {}
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)

    def get(self, src, ref, cb):
        k = (src, ref)
        if k in self.cache:
            self.cache.move_to_end(k)
            cb(self.cache[k])
            return
        if k in self.waiting:
            self.waiting[k].append(cb)
            return
        self.waiting[k] = [cb]
        if src == "lib":
            self.pool.submit(self._lib_thumb, k, ref)
        else:
            dev = self.win.device
            p = dev.art_path(ref, 200) if dev else ""
            if p is not None:
                self.done(k, p)

    def _lib_thumb(self, k, key):
        out = os.path.join(ART_CACHE, f"{key}-200.png")
        try:
            if not os.path.exists(out):
                src = self.win.library.art_path(key)
                if src:
                    from PIL import Image
                    im = Image.open(src).convert("RGB")
                    im.thumbnail((200, 200))
                    im.save(out)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        GLib.idle_add(lambda: (self.done(k, out if os.path.exists(out) else ""), False)[1])

    def done(self, k, path):
        tex = None
        if path:
            try:
                tex = Gdk.Texture.new_from_filename(path)
            except GLib.Error:
                tex = None
        self.cache[k] = tex
        while len(self.cache) > 600:
            self.cache.popitem(last=False)
        for cb in self.waiting.pop(k, []):
            cb(tex)

    def invalidate(self, src, ref):
        self.cache.pop((src, ref), None)
        if src == "lib":
            p = os.path.join(ART_CACHE, f"{ref}-200.png")
            if os.path.exists(p):
                os.unlink(p)


# ------------------------------------------------------------------- player

class Player:
    def __init__(self, win):
        self.win = win
        self.stream = None
        self.queue = []
        self.index = -1
        self.volume = float(win.settings.get("volume", 0.8))
        self.video_win = None
        self.counted = False

    @property
    def current(self):
        return self.queue[self.index] if 0 <= self.index < len(self.queue) else None

    def play_rows(self, rows, index):
        self.queue, self.index = list(rows), index
        self._start()

    def _start(self):
        self._drop_stream()
        row = self.current
        if not row:
            self.win.on_now_playing(None)
            return
        path = row.d.get("path")
        if not path or not os.path.exists(path):
            self.next()
            return
        st = player.open_stream(path)
        st.set_volume(self.volume)
        st.connect("notify::timestamp", lambda *a: (self.win.on_tick(st), self._check_scrobble(st)))
        st.connect("notify::ended", self._ended)
        st.connect("notify::playing", lambda *a: self.win.on_play_state(st.get_playing()))
        st.connect("notify::error", self._error)
        self.stream = st
        self.counted = False
        self.scrobbled = False
        self.started_at = time.time()
        if row.is_video:
            self._show_video(row)
        elif self.video_win:
            self.video_win.destroy()
        st.play()
        self.win.on_now_playing(row)
        self.win.lastfm_now_playing(row)

    def _check_scrobble(self, st):
        """Last.fm's rule: a play counts once half the song (or 4 minutes) has played."""
        if self.scrobbled or st is not self.stream:
            return
        dur, ts = st.get_duration(), st.get_timestamp()
        if dur >= 30_000_000 and ts >= min(dur / 2, 240_000_000):
            self.scrobbled = True
            self.win.scrobble_local(self.current, self.started_at)

    def _show_video(self, row):
        if not self.video_win:
            w = Gtk.Window(title=row.d.get("title") or "Video", default_width=800, default_height=480)
            w.set_transient_for(None)
            v = Gtk.Video(autoplay=False, css_classes=["video-bg"])
            w.set_child(v)
            w._video = v
            w.connect("close-request", lambda *a: (self._video_closed(), False)[1])
            self.video_win = w
        self.video_win.set_title(row.d.get("title") or "Video")
        self.video_win._video.set_media_stream(self.stream)
        self.video_win.present()

    def _video_closed(self):
        self.video_win = None
        self.stop()

    def _drop_stream(self):
        if self.stream:
            st = self.stream
            self.stream = None
            st.pause()
            st.clear()   # releases the file (matters before deleting it or ejecting)

    def _ended(self, st, *a):
        if st is self.stream and st.get_ended():
            row = self.current
            if row and not self.counted:
                self.counted = True
                self.win.count_play(row)
            self.next()

    def _error(self, st, *a):
        err = st.get_error()
        if err and st is self.stream:
            self.win.status_flash(f"Can't play “{self.current.d.get('title')}”: {err.message}")
            GLib.timeout_add(800, lambda: (self.next(), False)[1])

    def toggle(self):
        if not self.stream:
            self.win.play_selected()
            return
        if self.stream.get_playing():
            self.stream.pause()
        else:
            self.stream.play()

    def next(self):
        if self.index + 1 < len(self.queue):
            self.index += 1
            self._start()
        else:
            self.stop()

    def prev(self):
        if self.stream and self.stream.get_timestamp() > 3_000_000:
            self.stream.seek(0)
            return
        if self.index > 0:
            self.index -= 1
            self._start()

    def stop(self):
        self._drop_stream()
        self.index = -1
        if self.video_win:
            w, self.video_win = self.video_win, None
            w.destroy()
        self.win.on_now_playing(None)

    def seek(self, frac):
        if self.stream and self.stream.get_duration():
            self.stream.seek(int(self.stream.get_duration() * frac))

    def set_volume(self, v):
        self.volume = v
        if self.stream:
            self.stream.set_volume(v)


# -------------------------------------------------------------- the window

CSS = b"""
.sidebar-pane { background: alpha(@theme_fg_color, 0.045); }
.side-header { font-size: 0.72em; font-weight: 800; letter-spacing: 0.08em; opacity: 0.55;
               margin: 14px 12px 4px 12px; }
.side-row { padding: 5px 10px; }
.side-row.indent { padding-left: 22px; }
.lcd { border-radius: 8px; padding: 3px 14px; min-width: 430px;
       background: linear-gradient(to bottom, alpha(#f7f7e8, 0.95), alpha(#e2e4d2, 0.95));
       border: 1px solid alpha(black, 0.25); color: #222; box-shadow: inset 0 1px 2px alpha(black, 0.18); }
.lcd label { color: #222; }
.lcd .lcd-title { font-weight: 700; }
.lcd .lcd-sub { font-size: 0.85em; opacity: 0.8; }
.lcd .lcd-time { font-size: 0.75em; font-feature-settings: "tnum"; opacity: 0.75; }
.lcd scale trough { min-height: 5px; background: alpha(black, 0.15); }
.lcd scale highlight { background: #555; }
.lcd scale slider { min-width: 8px; min-height: 8px; margin: -3px; background: #444; box-shadow: none; border: none; }
.view-title { font-size: 1.5em; font-weight: 800; }
.album-title { font-weight: 700; font-size: 0.9em; }
.album-artist { font-size: 0.85em; opacity: 0.65; }
.art-frame { border-radius: 4px; box-shadow: 0 1px 4px alpha(black, 0.35); background: alpha(@theme_fg_color, 0.08); }
.cap-big { font-size: 1.6em; font-weight: 800; }
.statusbar { padding: 3px 10px; font-size: 0.85em; border-top: 1px solid alpha(@theme_fg_color, 0.1); }
.rating { color: #e0a000; }
.onipod { color: #2f7de1; font-weight: 800; }
.video-bg { background: black; }
.drop-hover { background: alpha(@theme_selected_bg_color, 0.35); }
.empty-icon { opacity: 0.35; }
.pill { border-radius: 999px; padding: 2px 10px; }
"""


def icon(names):
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    for n in names:
        if theme.has_icon(n):
            return n
    return names[-1]


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Orchard", default_width=1280, default_height=800)
        self.settings = Settings()
        self.library = Library()
        self.scrobbles = scrobble.ScrobbleQueue()
        self.scrobble_listeners = []   # open Last.fm dialogs, refreshed after sends
        self.device = None
        self.view = ("lib", "music", None)
        self.album_filter = None
        self.grid_mode = False
        self.search = ""
        self.ipod_keys = set()
        self.bound_playing = set()
        self.side_rows = {}
        self.mount_attempted = set()
        self.ignored_devs = set()
        self.connecting = False
        self.ejecting = False
        self.lib_dirty = False
        self.art = ArtLoader(self)
        self.player = Player(self)
        self.worker = LocalWorker(self._local_event)
        self.jobs_active = {}
        self._build()
        self._actions()
        self.refresh_view()
        GLib.timeout_add_seconds(2, self.poll_devices)
        GLib.idle_add(lambda: (self.poll_devices(), False)[1])
        GLib.timeout_add_seconds(10, self._autosave)
        self.connect("close-request", self._on_close)
        if self.settings.get("watch_folders"):
            self.scan_paths(self.settings["watch_folders"], quiet=True)

    # ------------------------------------------------------------ building
    def _build(self):
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # header bar: transport | LCD | search, menu
        hb = Gtk.HeaderBar()
        self.set_titlebar(hb)
        tb = Gtk.Box(spacing=2)
        self.prev_btn = Gtk.Button(icon_name="media-skip-backward-symbolic", tooltip_text="Previous")
        self.play_btn = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text="Play / Pause (Space)")
        self.next_btn = Gtk.Button(icon_name="media-skip-forward-symbolic", tooltip_text="Next")
        self.prev_btn.connect("clicked", lambda *a: self.player.prev())
        self.play_btn.connect("clicked", lambda *a: self.player.toggle())
        self.next_btn.connect("clicked", lambda *a: self.player.next())
        for b in (self.prev_btn, self.play_btn, self.next_btn):
            b.add_css_class("flat")
            tb.append(b)
        tb.append(Gtk.Image(icon_name="audio-volume-high-symbolic", margin_start=8))
        self.vol = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.01)
        self.vol.set_size_request(100, -1)
        self.vol.set_value(self.player.volume)
        self.vol.connect("value-changed", self._on_volume)
        tb.append(self.vol)
        hb.pack_start(tb)

        lcd = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["lcd"], valign=Gtk.Align.CENTER)
        self.lcd_title = Gtk.Label(label="Orchard", css_classes=["lcd-title"], ellipsize=Pango.EllipsizeMode.END,
                                   max_width_chars=50)
        self.lcd_sub = Gtk.Label(label="", css_classes=["lcd-sub"], ellipsize=Pango.EllipsizeMode.END,
                                 max_width_chars=60)
        posrow = Gtk.Box(spacing=6)
        self.lcd_el = Gtk.Label(label="", css_classes=["lcd-time"], width_chars=7, xalign=1)
        self.lcd_rem = Gtk.Label(label="", css_classes=["lcd-time"], width_chars=7, xalign=0)
        self.pos = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.001)
        self.pos.set_draw_value(False)
        self.pos.set_hexpand(True)
        self.pos.connect("change-value", lambda sc, scroll, v: (self.player.seek(max(0, min(1, v))), False)[1])
        posrow.append(self.lcd_el)
        posrow.append(self.pos)
        posrow.append(self.lcd_rem)
        lcd.append(self.lcd_title)
        lcd.append(self.lcd_sub)
        lcd.append(posrow)
        self.posrow = posrow
        posrow.set_visible(False)
        hb.set_title_widget(lcd)

        menu = Gio.Menu()
        sec = Gio.Menu()
        sec.append("Add Files to Library…", "win.add-files")
        sec.append("Add Folder to Library…", "win.add-folder")
        sec.append("Convert Video for iPod…", "win.convert")
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append("Sync Library to iPod…", "win.sync-all")
        sec.append("Eject iPod", "win.eject")
        sec.append("Erase iPod Media…", "win.erase")
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append("Last.fm…", "win.lastfm")
        sec.append("Send Plays to Last.fm", "win.scrobble-now")
        sec.append("TheTVDB…", "win.tvdb")
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append("Preferences", "win.prefs")
        sec.append("Clean Up Missing Files", "win.prune")
        sec.append("About Orchard", "win.about")
        menu.append_section(None, sec)
        mb = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu")
        hb.pack_end(mb)
        self.search_entry = Gtk.SearchEntry(placeholder_text="Search", width_chars=22)
        self.search_entry.connect("search-changed", self._on_search)
        hb.pack_end(self.search_entry)

        # body
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=230, vexpand=True,
                          shrink_start_child=False, resize_start_child=False)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["sidebar-pane"])
        self.sidebar = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.sidebar.connect("row-selected", self._on_side_selected)
        side.append(Gtk.ScrolledWindow(child=self.sidebar, vexpand=True,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.np_art = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, css_classes=["art-frame"],
                                  margin_start=10, margin_end=10, margin_bottom=10, margin_top=6)
        self.np_art.set_size_request(-1, 200)
        self.np_art.set_visible(False)
        side.append(self.np_art)
        paned.set_start_child(side)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bar = Gtk.Box(spacing=8, margin_start=16, margin_end=12, margin_top=10, margin_bottom=8)
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.title_lbl = Gtk.Label(xalign=0, css_classes=["view-title"], ellipsize=Pango.EllipsizeMode.END)
        self.sub_lbl = Gtk.Label(xalign=0, css_classes=["dim-label"])
        tbox.append(self.title_lbl)
        tbox.append(self.sub_lbl)
        bar.append(tbox)
        self.back_btn = Gtk.Button(label="All Albums", icon_name="go-previous-symbolic", visible=False,
                                   valign=Gtk.Align.CENTER, css_classes=["pill"])
        self.back_btn.connect("clicked", lambda *a: self.set_album_filter(None))
        bar.append(self.back_btn)
        self.mode_box = Gtk.Box(css_classes=["linked"], valign=Gtk.Align.CENTER)
        self.songs_tb = Gtk.ToggleButton(label="Songs", active=True)
        self.albums_tb = Gtk.ToggleButton(label="Albums", group=self.songs_tb)
        self.albums_tb.connect("toggled", self._on_mode)
        self.mode_box.append(self.songs_tb)
        self.mode_box.append(self.albums_tb)
        bar.append(self.mode_box)
        self.btn_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        bar.append(self.btn_box)
        content.append(bar)

        self.stack = Gtk.Stack(vexpand=True, transition_type=Gtk.StackTransitionType.NONE)
        self.stack.add_named(self._build_list(), "list")
        self.stack.add_named(self._build_grid(), "grid")
        self.summary_box = Gtk.ScrolledWindow()
        self.stack.add_named(self.summary_box, "summary")
        self.photos_box = Gtk.ScrolledWindow()
        self.stack.add_named(self.photos_box, "photos")
        self.extras_box = Gtk.ScrolledWindow()
        self.stack.add_named(self.extras_box, "extras")
        self.empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, valign=Gtk.Align.CENTER,
                                 halign=Gtk.Align.CENTER)
        self.stack.add_named(self.empty_box, "empty")
        content.append(self.stack)
        paned.set_end_child(content)
        root.append(paned)

        sb = Gtk.CenterBox(css_classes=["statusbar"])
        self.status_lbl = Gtk.Label(css_classes=["dim-label"])
        sb.set_center_widget(self.status_lbl)
        jb = Gtk.Box(spacing=8)
        self.job_lbl = Gtk.Label(ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=60, xalign=1)
        self.job_bar = Gtk.ProgressBar(valign=Gtk.Align.CENTER)
        self.job_bar.set_size_request(160, -1)
        self.job_cancel = Gtk.Button(icon_name="process-stop-symbolic", css_classes=["flat"],
                                     tooltip_text="Stop")
        self.job_cancel.connect("clicked", self._cancel_jobs)
        jb.append(self.job_lbl)
        jb.append(self.job_bar)
        jb.append(self.job_cancel)
        self.job_box = jb
        jb.set_visible(False)
        sb.set_end_widget(jb)
        root.append(sb)
        self.set_child(root)

        # drag files in from the file manager
        dt = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        dt.connect("drop", self._on_window_drop)
        self.add_controller(dt)
        self.rebuild_sidebar()

    def _build_list(self):
        self.store = Gio.ListStore(item_type=Row)
        self.filter = Gtk.CustomFilter.new(self._match, None)
        self.filter_model = Gtk.FilterListModel(model=self.store, filter=self.filter)
        self.cv = Gtk.ColumnView(show_row_separators=False, show_column_separators=False,
                                 reorderable=True, css_classes=["data-table"])
        self.sort_model = Gtk.SortListModel(model=self.filter_model, sorter=self.cv.get_sorter())
        self.selection = Gtk.MultiSelection(model=self.sort_model)
        self.cv.set_model(self.selection)
        self.cols = {}
        self.cell_items = {}   # cell widget → its Gtk.ListItem (for right-click / drag hit-testing)
        for key, (title, sk, _txt, width) in COLS.items():
            f = Gtk.SignalListItemFactory()
            f.connect("setup", self._cell_setup, key)
            f.connect("bind", self._cell_bind, key)
            f.connect("unbind", self._cell_unbind, key)
            f.connect("teardown", lambda f, li: self.cell_items.pop(li.get_child(), None))
            col = Gtk.ColumnViewColumn(title=title, factory=f, resizable=key != "playing")
            if width:
                col.set_fixed_width(width)
            else:
                col.set_expand(True)
            if sk:
                col.set_sorter(Gtk.CustomSorter.new(self._make_cmp(sk), None))
            self.cv.append_column(col)
            self.cols[key] = col
        self.cv.connect("activate", self._on_activate)
        g = Gtk.GestureClick(button=3)
        g.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)   # rows would swallow it otherwise
        g.connect("pressed", self._on_right_click)
        self.cv.add_controller(g)
        kc = Gtk.EventControllerKey()
        kc.connect("key-pressed", self._on_list_key)
        self.cv.add_controller(kc)
        ds = Gtk.DragSource(actions=Gdk.DragAction.COPY)
        ds.connect("prepare", self._on_drag_prepare)
        self.cv.add_controller(ds)
        self.drag_rows = []
        sw = Gtk.ScrolledWindow(child=self.cv, vexpand=True)
        return sw

    def _make_cmp(self, sk):
        def cmp(a, b, *u):
            x, y = sk(a), sk(b)
            if x == y:
                x, y = a.pos, b.pos
            return (x > y) - (x < y)
        return cmp

    def _cell_setup(self, f, li, key):
        if key == "playing":
            w = Gtk.Image(icon_name="audio-volume-high-symbolic", visible=False)
        else:
            w = Gtk.Label(xalign=1 if key in ("time", "plays", "year", "size", "num", "season", "episode")
                          else 0, ellipsize=Pango.EllipsizeMode.END, hexpand=True)
            if key == "rating":
                w.add_css_class("rating")
            if key == "onipod":
                w.add_css_class("onipod")
                w.set_xalign(0.5)
            if key in ("time", "plays", "num"):
                w.add_css_class("numeric")
        self.cell_items[w] = li
        li.set_child(w)

    def _cell_bind(self, f, li, key):
        w = li.get_child()
        row = li.get_item()
        if key == "playing":
            w._row = row
            w.set_visible(row is self.player.current or self._same(row, self.player.current))
            self.bound_playing.add(w)
        else:
            w.set_text(COLS[key][2](row))

    def _cell_unbind(self, f, li, key):
        if key == "playing":
            self.bound_playing.discard(li.get_child())

    @staticmethod
    def _same(a, b):
        return bool(a and b and a.src == b.src and a.ref == b.ref)

    def _build_grid(self):
        self.album_store = Gio.ListStore(item_type=AlbumItem)
        f = Gtk.SignalListItemFactory()
        f.connect("setup", self._album_setup)
        f.connect("bind", self._album_bind)
        self.grid = Gtk.GridView(model=Gtk.NoSelection(model=self.album_store), factory=f,
                                 max_columns=12, min_columns=2, single_click_activate=True)
        self.grid.connect("activate", self._on_album_activate)
        return Gtk.ScrolledWindow(child=self.grid, vexpand=True)

    def _album_setup(self, f, li):
        b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, margin_top=8, margin_bottom=8,
                    margin_start=8, margin_end=8)
        pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, css_classes=["art-frame"])
        pic.set_size_request(160, 160)
        t = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=18, css_classes=["album-title"])
        a = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=18, css_classes=["album-artist"])
        b.append(pic)
        b.append(t)
        b.append(a)
        b._pic, b._t, b._a = pic, t, a
        li.set_child(b)

    def _album_bind(self, f, li):
        b = li.get_child()
        al = li.get_item()
        b._t.set_text(al.title or "Unknown Album")
        b._a.set_text(al.artist or "")
        b._pic.set_paintable(None)
        b._key = al.key
        r = al.rows[0]
        self.art.get(r.src, r.ref, lambda tex, b=b, k=al.key: b._pic.set_paintable(tex or self.placeholder_art())
                     if b._key == k else None)

    def placeholder_art(self):
        if not hasattr(self, "_placeholder"):
            import cairo
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 200, 200)
            cr = cairo.Context(surf)
            g = cairo.LinearGradient(0, 0, 200, 200)
            g.add_color_stop_rgb(0, .42, .44, .48)
            g.add_color_stop_rgb(1, .25, .26, .29)
            cr.set_source(g)
            cr.paint()
            cr.set_source_rgba(1, 1, 1, .55)
            cr.select_font_face("Sans")
            cr.set_font_size(96)
            e = cr.text_extents("\u266b")
            cr.move_to(100 - e.width / 2 - e.x_bearing, 100 - e.height / 2 - e.y_bearing)
            cr.show_text("\u266b")
            p = os.path.join(ART_CACHE, "_placeholder.png")
            surf.write_to_png(p)
            self._placeholder = Gdk.Texture.new_from_filename(p)
        return self._placeholder

    # ------------------------------------------------------------- sidebar
    def rebuild_sidebar(self):
        cur = self.view
        self._rebuilding = True
        while (c := self.sidebar.get_first_child()):
            self.sidebar.remove(c)
        self.side_rows = {}

        def header(text, extra=None):
            row = Gtk.ListBoxRow(selectable=False, activatable=False)
            box = Gtk.Box()
            box.append(Gtk.Label(label=text.upper(), xalign=0, hexpand=True, css_classes=["side-header"]))
            if extra:
                box.append(extra)
            row.set_child(box)
            self.sidebar.append(row)
            return row

        def item(target, label, icons, indent=False, count=None, drop=False):
            row = Gtk.ListBoxRow()
            box = Gtk.Box(spacing=8, css_classes=["side-row"] + (["indent"] if indent else []))
            box.append(Gtk.Image(icon_name=icon(icons)))
            box.append(Gtk.Label(label=label, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
            if count:
                box.append(Gtk.Label(label=str(count), css_classes=["dim-label", "caption"]))
            row.set_child(box)
            row._target = target
            self.sidebar.append(row)
            self.side_rows[target] = row
            if drop:
                self._make_drop_target(row, target)
            return row

        header("Library")
        lib_counts = collections.Counter()
        for t in self.library.tracks.values():
            for c, _, _ in CATS:
                if in_cat(t.get("mediatype"), c):
                    lib_counts[c] += 1
        for c, n, ic in CATS:
            if c in ("music", "movies", "tv") or lib_counts[c]:
                item(("lib", c, None), n, ic)

        if self.device:
            snap = self.device.snapshot
            ej = Gtk.Button(icon_name="media-eject-symbolic", css_classes=["flat"], tooltip_text="Eject iPod",
                            margin_end=6)
            ej.connect("clicked", lambda *a: self.eject())
            header("Devices", ej)
            item(("ipod", "summary", None), snap["info"].get("name") or "iPod",
                 ["multimedia-player-symbolic", "media-removable-symbolic"], drop=True)
            counts = collections.Counter()
            for t in snap["tracks"]:
                for c in list(CAT_NAMES) + ["memos"]:
                    if in_cat(t.get("mediatype"), c):
                        counts[c] += 1
            for c, n, ic in CATS:
                if c in ("music", "movies", "tv") or counts[c]:
                    item(("ipod", c, None), n, ic, indent=True, count=counts[c] or None, drop=True)
            if counts["memos"]:
                item(("ipod", "memos", None), "Voice Memos", ["audio-input-microphone-symbolic"], indent=True,
                     count=counts["memos"])
            item(("ipod", "photos", None), "Photos", ["image-x-generic-symbolic"], indent=True)
            item(("ipod", "extras", None), "Notes, Contacts & More",
                 ["x-office-address-book-symbolic", "text-x-generic-symbolic"], indent=True)
            add = Gtk.Button(icon_name="list-add-symbolic", css_classes=["flat"], tooltip_text="New Playlist",
                             margin_end=6)
            add.connect("clicked", lambda *a: self.new_playlist([]))
            header("iPod Playlists", add)
            for p in snap["playlists"]:
                if p["is_mpl"] or p["is_podcasts"]:
                    continue
                auto = p["id"] == snap.get("auto_playlist")
                item(("ipod", "playlist", p["id"]), p["name"],
                     ["folder-videos-symbolic", "video-x-generic-symbolic"] if auto else
                     ["view-list-bullet-symbolic", "view-list-symbolic"], count=len(p["tracks"]) or None,
                     drop=not auto)
        elif self.connecting:
            header("Devices")
            r = Gtk.ListBoxRow(selectable=False)
            bx = Gtk.Box(spacing=8, css_classes=["side-row"])
            bx.append(Gtk.Spinner(spinning=True))
            bx.append(Gtk.Label(label="Reading iPod…", css_classes=["dim-label"]))
            r.set_child(bx)
            self.sidebar.append(r)

        target = cur if cur in self.side_rows else ("lib", "music", None)
        self.sidebar.select_row(self.side_rows[target])
        self._rebuilding = False
        if target != cur:
            self.view = target
            self.refresh_view()

    def _make_drop_target(self, row, target):
        dt = Gtk.DropTarget.new(GObject.TYPE_NONE, Gdk.DragAction.COPY)
        dt.set_gtypes([Gdk.FileList, GObject.TYPE_STRING])
        dt.connect("enter", lambda *a: (row.add_css_class("drop-hover"), Gdk.DragAction.COPY)[1])
        dt.connect("leave", lambda *a: row.remove_css_class("drop-hover"))
        dt.connect("drop", lambda t, v, x, y: (row.remove_css_class("drop-hover"),
                                               self._drop_on_target(target, v))[1])
        row.add_controller(dt)

    def _drop_on_target(self, target, value):
        if not self.device:
            return False
        pid = target[2] if target[1] == "playlist" else None
        if isinstance(value, Gdk.FileList):
            paths = [f.get_path() for f in value.get_files() if f.get_path()]
            self.send_paths_to_ipod(paths, pid)
            return True
        if isinstance(value, str) and value.startswith("orchard:"):
            rows = self.drag_rows
            lib_rows = [r for r in rows if r.src == "lib"]
            ipod_rows = [r for r in rows if r.src == "ipod"]
            if lib_rows:
                self.send_rows_to_ipod(lib_rows, pid)
            if ipod_rows and pid:
                self.device.playlist_add(pid, [r.ref for r in ipod_rows])
            return True
        return False

    def _on_side_selected(self, lb, row):
        if getattr(self, "_rebuilding", False) or row is None or not hasattr(row, "_target"):
            return
        if row._target != self.view:
            self.view = row._target
            self.album_filter = None
            self.refresh_view()

    # --------------------------------------------------------------- views
    def current_source_rows(self):
        src, cat, extra = self.view
        if src == "lib":
            with self.library.lock:
                tracks = list(self.library.tracks.values())
            rows = [Row(t, "lib") for t in tracks if in_cat(t.get("mediatype"), cat)]
            for r in rows:
                r.on_ipod = _dupe_key(r.d) in self.ipod_keys
        elif not self.device:
            return []
        elif cat == "playlist":
            pl = next((p for p in self.device.snapshot["playlists"] if p["id"] == extra), None)
            by = {t["dbid"]: t for t in self.device.snapshot["tracks"]}
            return [Row(by[d], "ipod", i) for i, d in enumerate(pl["tracks"] if pl else []) if d in by]
        else:
            rows = [Row(t, "ipod") for t in self.device.snapshot["tracks"] if in_cat(t.get("mediatype"), cat)]
        key = base_order(cat)
        rows.sort(key=lambda r: key(r.d))
        for i, r in enumerate(rows):
            r.pos = i
        return rows

    def refresh_view(self, keep_scroll=False):
        src, cat, extra = self.view
        while (c := self.btn_box.get_first_child()):
            self.btn_box.remove(c)
        music_like = cat == "music"
        self.mode_box.set_visible(music_like)
        self.back_btn.set_visible(music_like and self.album_filter is not None)
        if src == "ipod" and cat in ("summary", "photos", "extras"):
            self.title_lbl.set_text({"summary": (self.device.snapshot["info"].get("name") or "iPod")
                                     if self.device else "iPod",
                                     "photos": "Photos", "extras": "Notes, Contacts & More"}[cat])
            self.sub_lbl.set_text("")
            self.status_lbl.set_text("")
            getattr(self, f"show_{cat}")()
            return

        rows = self.current_source_rows()
        if self.album_filter is not None:
            rows = [r for r in rows if album_key(r.d) == self.album_filter]
            for i, r in enumerate(rows):
                r.pos = i
        self.rows = rows
        self.store.splice(0, self.store.get_n_items(), rows)
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        vc = VIEW_COLS["playlist" if cat == "playlist" else cat]
        for k, col in self.cols.items():
            col.set_visible(k in vc and not (k == "onipod" and (src != "lib" or not self.device)))
        if cat == "playlist":
            pl = next((p for p in self.device.snapshot["playlists"] if p["id"] == extra), {})
            title = pl.get("name", "Playlist")
        else:
            title = CAT_NAMES.get(cat, "Voice Memos")
            if self.album_filter is not None and rows:
                title = rows[0].d.get("album") or title
        where = "" if src == "lib" else " on iPod"
        self.title_lbl.set_text(title)
        self.sub_lbl.set_text(("Library" if src == "lib" else (self.device.snapshot["info"].get("name") or "iPod")))
        _ = where

        # contextual buttons
        def btn(label, cb, icon_name=None, suggested=False, tip=None):
            b = Gtk.Button(label=label, tooltip_text=tip)
            if icon_name:
                b.set_child(self._icon_label(icon_name, label))
            if suggested:
                b.add_css_class("suggested-action")
            b.connect("clicked", lambda *a: cb())
            self.btn_box.append(b)
            return b
        if src == "lib":
            if self.device:
                btn("Add to iPod", self.send_selection_to_ipod, "go-next-symbolic", True,
                    "Copy the selected items to the iPod (converting if needed)")
            btn("Add…", self.add_files_dialog, "list-add-symbolic", tip="Add files to the library")
        else:
            btn("Add…", lambda: pick_files(self, "Add to iPod", MEDIA_FILTERS(),
                                           lambda p: self.send_paths_to_ipod(p, extra if cat == "playlist"
                                                                             else None)),
                "list-add-symbolic", tip="Copy files from your computer straight to the iPod")
            if cat == "playlist":
                btn("Rename", lambda: self.rename_playlist(extra), "document-edit-symbolic")
                btn("Delete Playlist", lambda: self.delete_playlist(extra), "user-trash-symbolic")
        btn("", self.get_info, "document-properties-symbolic", tip="Get Info (Ctrl+I)")

        has = len(rows) > 0
        if not has:
            self._show_empty()
        elif self.grid_mode and music_like and self.album_filter is None:
            self._fill_albums()
            self.stack.set_visible_child_name("grid")
        else:
            self.stack.set_visible_child_name("list")
        self.update_status()

    def _icon_label(self, icon_name, label):
        b = Gtk.Box(spacing=6)
        b.append(Gtk.Image(icon_name=icon_name))
        if label:
            b.append(Gtk.Label(label=label))
        return b

    def _show_empty(self):
        while (c := self.empty_box.get_first_child()):
            self.empty_box.remove(c)
        src, cat, _ = self.view
        img = Gtk.Image(icon_name=icon(dict((c, i) for c, _, i in CATS).get(cat, ["audio-x-generic-symbolic"])),
                        pixel_size=96, css_classes=["empty-icon"])
        self.empty_box.append(img)
        name = CAT_NAMES.get(cat, "items").lower()
        if cat == "playlist":
            self.empty_box.append(Gtk.Label(label="This playlist is empty", css_classes=["title-2"]))
            self.empty_box.append(Gtk.Label(
                label="Right-click songs or videos and choose Add to iPod Playlist, or drag them onto it "
                      "in the sidebar.", css_classes=["dim-label"], wrap=True, max_width_chars=60,
                justify=Gtk.Justification.CENTER))
            self.stack.set_visible_child_name("empty")
            return
        if src == "lib":
            msg = f"No {name} in your library yet"
            hint = "Drag files here, or add a folder. Orchard indexes them in place and never moves them."
        else:
            msg = f"No {name} on the iPod"
            hint = "Drag files onto the iPod in the sidebar, or pick them in your Library and click Add to iPod."
            if cat in ("movies", "tv", "videos"):
                hint += "\nVideos are converted automatically. Use Convert Video for iPod… to set names " \
                        "and episodes first."
        self.empty_box.append(Gtk.Label(label=msg, css_classes=["title-2"]))
        self.empty_box.append(Gtk.Label(label=hint, css_classes=["dim-label"], justify=Gtk.Justification.CENTER,
                                        wrap=True, max_width_chars=60))
        bb = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        if src == "lib":
            b1 = Gtk.Button(label="Add Folder…", css_classes=["suggested-action", "pill"])
            b1.connect("clicked", lambda *a: self.add_folder_dialog())
            b2 = Gtk.Button(label="Add Files…", css_classes=["pill"])
            b2.connect("clicked", lambda *a: self.add_files_dialog())
            bb.append(b1)
            bb.append(b2)
            if cat in ("movies", "tv", "videos"):
                b3 = Gtk.Button(label="Convert Video for iPod…", css_classes=["pill"])
                b3.connect("clicked", lambda *a: self.convert_dialog())
                bb.append(b3)
        else:
            b1 = Gtk.Button(label="Add Files to iPod…", css_classes=["suggested-action", "pill"])
            b1.connect("clicked", lambda *a: pick_files(self, "Add to iPod", MEDIA_FILTERS(),
                                                        self.send_paths_to_ipod))
            bb.append(b1)
        self.empty_box.append(bb)
        self.stack.set_visible_child_name("empty")

    def _fill_albums(self):
        groups = collections.OrderedDict()
        for i in range(self.sort_model.get_n_items()):
            r = self.sort_model.get_item(i)
            groups.setdefault(album_key(r.d), []).append(r)
        items = []
        for k, rows in groups.items():
            d = rows[0].d
            artist = d.get("albumartist") or d.get("artist")
            if d.get("compilation") and not d.get("albumartist"):
                artist = "Various Artists"
            items.append(AlbumItem(k, d.get("album") or "Unknown Album", artist, rows))
        items.sort(key=lambda a: (sortable(a.artist), sortable(a.title)))
        self.album_store.splice(0, self.album_store.get_n_items(), items)

    def _on_album_activate(self, gv, pos):
        self.set_album_filter(self.album_store.get_item(pos).key)

    def set_album_filter(self, key):
        self.album_filter = key
        self.refresh_view()

    def _on_mode(self, *a):
        self.grid_mode = self.albums_tb.get_active()
        self.album_filter = None
        self.refresh_view()

    def _match(self, row, *u):
        if not self.search:
            return True
        d = row.d
        hay = " ".join(str(d.get(k) or "") for k in ("title", "artist", "album", "albumartist", "genre",
                                                    "tvshow", "composer", "comment")).lower()
        return all(tok in hay for tok in self.search.split())

    def _on_search(self, e):
        self.search = e.get_text().strip().lower()
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        if self.stack.get_visible_child_name() == "grid":
            self._fill_albums()
        self.update_status()

    def update_status(self):
        n = self.sort_model.get_n_items()
        ms = size = 0
        for i in range(n):
            d = self.sort_model.get_item(i).d
            ms += d.get("tracklen") or 0
            size += d.get("size") or 0
        cat = self.view[1]
        noun = {"music": "song", "movies": "movie", "tv": "episode", "podcasts": "episode",
                "audiobooks": "audiobook", "musicvideos": "video", "videos": "video"}.get(cat, "item")
        self.status_lbl.set_text(f"{n} {noun}{'' if n == 1 else 's'}, {fmt_duration_long(ms)}, {fmt_size(size)}"
                                 if n else "")

    def selected_rows(self):
        bs = self.selection.get_selection()
        return [self.sort_model.get_item(bs.get_nth(i)) for i in range(bs.get_size())]

    def visible_rows(self):
        return [self.sort_model.get_item(i) for i in range(self.sort_model.get_n_items())]

    # ------------------------------------------------------- list actions
    def _on_activate(self, cv, pos):
        rows = self.visible_rows()
        self.player.play_rows(rows, pos)

    def play_selected(self):
        rows = self.visible_rows()
        sel = self.selected_rows()
        if not rows:
            return
        idx = rows.index(sel[0]) if sel else 0
        self.player.play_rows(rows, idx)

    def _on_list_key(self, kc, keyval, code, state):
        if keyval == Gdk.KEY_space:
            self.player.toggle()
            return True
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace):
            self.delete_selection()
            return True
        return False

    def _row_at(self, x, y):
        w = self.cv.pick(x, y, Gtk.PickFlags.DEFAULT)
        while w is not None and w not in self.cell_items:
            w = w.get_parent()
        return self.cell_items.get(w) if w is not None else None

    def _on_right_click(self, g, n, x, y):
        li = self._row_at(x, y)
        if li is not None and not li.get_selected():
            self.selection.select_item(li.get_position(), True)
        rows = self.selected_rows()
        if not rows:
            return
        src, cat, extra = self.view
        m = Gio.Menu()
        sec = Gio.Menu()
        sec.append("Play", "win.play")
        sec.append("Get Info", "win.info")
        if any(int(r.d.get("mediatype") or 0) & I.TVSHOW for r in rows):
            sec.append("Get Episode Info from TheTVDB", "win.tvdb-lookup")
        m.append_section(None, sec)
        sec = Gio.Menu()
        if src == "lib" and self.device:
            sec.append("Add to iPod", "win.to-ipod")
        if self.device:
            sub = Gio.Menu()
            sub.append("New Playlist…", "win.add-to-playlist::new")
            for p in self.device.snapshot["playlists"]:
                if not p["is_mpl"] and not p["is_podcasts"] and p["id"] != self.device.snapshot.get("auto_playlist"):
                    sub.append(p["name"], f"win.add-to-playlist::{p['id']}")
            sec.append_submenu("Add to iPod Playlist", sub)
        rate = Gio.Menu()
        for i in range(6):
            rate.append("★" * i if i else "None", f"win.rate({i})")
        sec.append_submenu("Rating", rate)
        m.append_section(None, sec)
        if cat == "playlist":
            mv = Gio.Menu()
            for k, lab in (("top", "Move to Top"), ("up", "Move Up"), ("down", "Move Down"),
                           ("bottom", "Move to Bottom")):
                mv.append(lab, f"win.move::{k}")
            m.append_section(None, mv)
        sec = Gio.Menu()
        if src == "ipod":
            sec.append("Copy to Computer…", "win.copy-out")
            if cat == "playlist":
                sec.append("Remove from Playlist", "win.remove-from-playlist")
            sec.append("Delete from iPod…", "win.delete-items")
        else:
            sec.append("Show in Folder", "win.show-file")
            sec.append("Remove from Library…", "win.delete-items")
        m.append_section(None, sec)
        pop = Gtk.PopoverMenu.new_from_model(m)
        pop.set_parent(self.cv)
        pop.set_has_arrow(False)
        r = Gdk.Rectangle()
        r.x, r.y, r.width, r.height = int(x), int(y), 1, 1
        pop.set_pointing_to(r)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        pop.popup()

    def _on_drag_prepare(self, src, x, y):
        li = self._row_at(x, y)
        if li is None:
            return None
        if not li.get_selected():
            self.selection.select_item(li.get_position(), True)
        self.drag_rows = self.selected_rows()
        return Gdk.ContentProvider.new_for_value(f"orchard:{len(self.drag_rows)}")

    def _actions(self):
        def add(name, cb, ptype=None):
            a = Gio.SimpleAction.new(name, GLib.VariantType.new(ptype) if ptype else None)
            a.connect("activate", lambda act, p: cb(p) if ptype else cb())
            self.add_action(a)
        add("play", self.play_selected)
        add("info", self.get_info)
        add("to-ipod", self.send_selection_to_ipod)
        add("add-to-playlist", lambda p: self.add_selection_to_playlist(p.get_string()), "s")
        add("rate", lambda p: self.rate_selection(p.get_int32()), "i")
        add("move", lambda p: self.move_in_playlist(p.get_string()), "s")
        add("remove-from-playlist", self.remove_from_playlist)
        add("delete-items", self.delete_selection)
        add("copy-out", self.copy_out)
        add("show-file", self.show_file)
        add("add-files", self.add_files_dialog)
        add("add-folder", self.add_folder_dialog)
        add("convert", self.convert_dialog)
        add("sync-all", self.sync_all)
        add("eject", self.eject)
        add("erase", self.erase)
        add("prefs", lambda: PrefsDialog(self, self.settings, lambda: None).present())
        add("prune", self.prune)
        add("lastfm", lambda: LastfmDialog(self).present())
        add("scrobble-now", lambda: self.send_scrobbles(quiet=False))
        add("tvdb", lambda: TvdbDialog(self, self.settings).present())
        add("tvdb-lookup", self.tvdb_lookup_selection)
        add("about", self.about)
        add("find", lambda: self.search_entry.grab_focus())
        app = self.get_application()
        app.set_accels_for_action("win.info", ["<Control>i"])
        app.set_accels_for_action("win.find", ["<Control>f"])
        app.set_accels_for_action("win.add-files", ["<Control>o"])
        app.set_accels_for_action("win.convert", ["<Control><Shift>v"])

    # -------------------------------------------------------- operations
    def get_info(self):
        rows = self.selected_rows()
        if not rows:
            return
        first = rows[0]

        def open_with(tex):
            InfoDialog(self, [r.d for r in rows], tex, lambda ch, art, rm: self._save_info(rows, ch, art, rm)
                       ).present()
        self.art.get(first.src, first.ref, open_with)

    def _save_info(self, rows, changes, art, remove_art):
        ipod_rows = [r for r in rows if r.src == "ipod"]
        lib_rows = [r for r in rows if r.src == "lib"]
        if ipod_rows and self.device:
            self.device.update_tracks({r.ref: dict(changes) for r in ipod_rows}, art, remove_art)
            for r in ipod_rows:
                self.art.invalidate("ipod", r.ref)
        if lib_rows:
            for r in lib_rows:
                if changes:
                    self.library.edit(r.ref, changes)
            self.library.refresh_album_artists()
            for r in lib_rows:
                if art or remove_art:
                    self.library.set_artwork(r.ref, b"" if remove_art else art)
                    self.art.invalidate("lib", r.ref)
            self.lib_dirty = True
            self.rebuild_sidebar()
            self.refresh_view()

    def rate_selection(self, n):
        rows = self.selected_rows()
        ch = {"rating": n * 20}
        ipod = {r.ref: dict(ch) for r in rows if r.src == "ipod"}
        if ipod and self.device:
            self.device.update_tracks(ipod)
        for r in rows:
            r.d["rating"] = n * 20
            if r.src == "lib":
                self.library.edit(r.ref, ch)
                self.lib_dirty = True
        self.filter.changed(Gtk.FilterChange.DIFFERENT)

    # ------------------------------------------------------------ Last.fm
    def lastfm_credentials(self):
        user = self.settings.get("lastfm_user") or ""
        return user, scrobble.load_password_hash(user) if user else None

    def _scrobbleable(self, row):
        return row is not None and not row.is_video and \
            (row.d.get("mediatype") or 1) in scrobble.SCROBBLE_MEDIATYPES

    def lastfm_now_playing(self, row):
        if not self.settings.get("lastfm_scrobble_local") or not self._scrobbleable(row):
            return
        user, pw = self.lastfm_credentials()
        if user and pw:
            d = dict(row.d)
            threading.Thread(target=self.scrobbles.now_playing, args=(user, pw, d), daemon=True).start()

    def scrobble_local(self, row, started):
        if not self.settings.get("lastfm_scrobble_local") or not self._scrobbleable(row):
            return
        if self.scrobbles.record_local_play(row.d, started):
            self._scrobbles_changed()
            if self.lastfm_credentials()[1]:
                self.send_scrobbles(quiet=True)

    def send_scrobbles(self, quiet=False):
        """Send everything queued, in the background. quiet: only report problems
        in the status bar instead of a dialog."""
        user, pw = self.lastfm_credentials()
        if not user or not pw:
            if not quiet:
                LastfmDialog(self).present()
            return
        if not len(self.scrobbles):
            if not quiet:
                self.status_flash("No plays waiting for Last.fm.")
            return
        if getattr(self, "_scrobbling", False):
            return
        self._scrobbling = True

        def work():
            err, n = None, 0
            try:
                n = self.scrobbles.send(user, pw)
            except scrobble.ScrobbleError as e:
                err = e

            def done():
                self._scrobbling = False
                self._scrobbles_changed()
                if err is None:
                    if n and (not quiet or n > 1):
                        self.status_flash(f"Sent {n} play{'s' if n != 1 else ''} to Last.fm")
                elif quiet:
                    self.status_flash(f"Last.fm: {err} ({len(self.scrobbles)} plays kept for later)")
                else:
                    alert(self, "Couldn't send plays to Last.fm",
                          f"{err}\n\n{len(self.scrobbles)} play(s) are kept and will be sent next time.")
            GLib.idle_add(lambda: (done(), False)[1])
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ TheTVDB
    def tvdb_client(self):
        try:
            return tvdb.TVDB.from_saved(self.settings.get("tvdb_lang") or "eng")
        except tvdb.TVDBError:
            return None

    def tvdb_lookup_selection(self):
        rows = [r for r in self.selected_rows() if int(r.d.get("mediatype") or 0) & I.TVSHOW]
        if not rows:
            self.status_flash("Select some TV episodes first.")
            return
        client = self.tvdb_client()
        if client is None:
            TvdbDialog(self, self.settings).present()
            return
        n = len(rows)
        self.status_flash(f"Looking up {n} episode{'s' if n != 1 else ''} on TheTVDB…")
        items = [(r.src, r.ref, dict(r.d)) for r in rows]

        def work():
            results, errors = [], []
            for src, ref, d in items:
                try:
                    f = client.lookup(d.get("tvshow") or "", int(d.get("season_nr") or 0),
                                      int(d.get("episode_nr") or 0), d.get("title"))
                    results.append((src, ref, f))
                except tvdb.TVDBError as e:
                    errors.append(f"{d.get('title') or os.path.basename(d.get('path') or '') or ref}: {e}")
                    if e.bad_key:
                        break
                except Exception as e:  # noqa: BLE001
                    traceback.print_exc()
                    errors.append(f"{d.get('title') or ref}: {e}")
            GLib.idle_add(lambda: (self._tvdb_apply(results, errors), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def _tvdb_apply(self, results, errors):
        ipod_ch, ipod_art = {}, {}
        for src, ref, f in results:
            ch = {k: v for k, v in f.items() if not k.startswith("_")}
            art = f.get("_art")
            if src == "ipod":
                ipod_ch[ref] = ch
                if art:
                    ipod_art[ref] = art
            else:
                self.library.edit(ref, ch)
                if art:
                    self.library.set_artwork(ref, art)
                    self.art.invalidate("lib", ref)
                self.lib_dirty = True
        if ipod_ch and self.device:
            self.device.update_tracks(ipod_ch, ipod_art)
            for d in ipod_art:
                self.art.invalidate("ipod", d)
        if any(src == "lib" for src, _r, _f in results):
            self.library.save()
            self.rebuild_sidebar()
            self.refresh_view()
        n = len(results)
        if n:
            self.status_flash(f"Updated {n} episode{'s' if n != 1 else ''} from TheTVDB")
        if errors:
            alert(self, "Some episodes weren't found on TheTVDB" if n else "Couldn't get episode info",
                  "\n".join(errors[:12]) + (f"\n…and {len(errors) - 12} more" if len(errors) > 12 else "") +
                  "\n\nCheck the show name, season and episode in Get Info, then try again.")

    def _scrobbles_changed(self):
        for cb in list(self.scrobble_listeners):
            cb()

    def count_play(self, row):
        if row.src == "lib":
            with self.library.lock:
                t = self.library.tracks.get(row.ref)
                if t:
                    t["playcount"] = (t.get("playcount") or 0) + 1
                    t["time_played"] = int(time.time())
            self.lib_dirty = True

    def delete_selection(self):
        rows = self.selected_rows()
        if not rows:
            return
        n = len(rows)
        if self.view[0] == "ipod":
            if self.view[1] == "playlist":
                self.remove_from_playlist()
                return
            if not self.device:
                return
            confirm(self, f"Delete {n} item{'s' if n > 1 else ''} from the iPod?",
                    "The files will be permanently removed from the iPod. Copies in your library are not "
                    "affected.", "Delete", lambda: self._stop_if_playing_any(rows) or
                    self.device.remove_tracks([r.ref for r in rows]), destructive=True)
        else:
            def go():
                self.library.remove([r.ref for r in rows])
                self.lib_dirty = True
                self.rebuild_sidebar()
                self.refresh_view()
            confirm(self, f"Remove {n} item{'s' if n > 1 else ''} from your library?",
                    "The files stay on your computer; they just won't be listed here.", "Remove", go)

    def _stop_if_playing_any(self, rows):
        if any(self._same(r, self.player.current) for r in rows):
            self.player.stop()
        return None

    def remove_from_playlist(self):
        rows = self.selected_rows()
        if rows and self.device and self.view[1] == "playlist":
            self.device.playlist_remove(self.view[2], [r.ref for r in rows])

    def move_in_playlist(self, where):
        sel = self.selected_rows()
        if not sel or self.view[1] != "playlist":
            return
        order = [r.ref for r in sorted(self.rows, key=lambda r: r.pos)]
        chosen = [r.ref for r in sorted(sel, key=lambda r: r.pos)]
        rest = [d for d in order if d not in chosen]
        first = min(r.pos for r in sel)
        if where == "top":
            new = chosen + rest
        elif where == "bottom":
            new = rest + chosen
        else:
            idx = max(0, first - 1) if where == "up" else min(len(rest), first + 1)
            new = rest[:idx] + chosen + rest[idx:]
        self.device.playlist_reorder(self.view[2], new)

    def add_selection_to_playlist(self, target):
        rows = self.selected_rows()
        if not rows or not self.device:
            return
        if target == "new":
            self.new_playlist(rows)
            return
        pid = int(target)
        lib_rows = [r for r in rows if r.src == "lib"]
        ipod_rows = [r for r in rows if r.src == "ipod"]
        if ipod_rows:
            self.device.playlist_add(pid, [r.ref for r in ipod_rows])
        if lib_rows:
            self.send_rows_to_ipod(lib_rows, pid)

    def new_playlist(self, rows):
        if not self.device:
            return

        def made(name):
            ipod_rows = [r.ref for r in rows if r.src == "ipod"]
            lib_rows = [r for r in rows if r.src == "lib"]
            self.device.create_playlist(name, ipod_rows)
            if lib_rows:
                def after(ip, ctx):
                    pid = next(p["id"] for p in reversed(ip.playlists()) if p["name"] == name)
                    GLib.idle_add(lambda: (self.send_rows_to_ipod(lib_rows, pid), False)[1])
                self.device.submit("Preparing playlist", after)
        ask_text(self, "New Playlist", "Name of the new playlist on the iPod:", "Untitled Playlist", made,
                 "Create")

    def rename_playlist(self, pid):
        pl = next((p for p in self.device.snapshot["playlists"] if p["id"] == pid), None)
        if pl:
            ask_text(self, "Rename Playlist", "New name:", pl["name"],
                     lambda n: self.device.rename_playlist(pid, n), "Rename")

    def delete_playlist(self, pid):
        pl = next((p for p in self.device.snapshot["playlists"] if p["id"] == pid), None)
        if pl:
            confirm(self, f"Delete the playlist “{pl['name']}”?",
                    "Only the playlist is deleted; its songs stay on the iPod.", "Delete",
                    lambda: self.device.delete_playlist(pid))

    def copy_out(self):
        rows = [r for r in self.selected_rows() if r.src == "ipod"]
        if not rows:
            return

        def go(paths):
            dest = paths[0]

            def job(ctx):
                for i, r in enumerate(rows):
                    ctx.check()
                    ctx.progress(i / len(rows), f"Copying {i + 1} of {len(rows)}")
                    d = r.d
                    name = d.get("title") or "Untitled"
                    if d.get("track_nr"):
                        name = f"{d['track_nr']:02d} {name}"
                    if d.get("artist"):
                        name = f"{d['artist']} - {name}"
                    name = "".join(c if c not in '/\\:*?"<>|' else "_" for c in name)[:150]
                    ext = os.path.splitext(d["path"])[1]
                    out = os.path.join(dest, name + ext)
                    n = 1
                    while os.path.exists(out):
                        out = os.path.join(dest, f"{name} ({n}){ext}")
                        n += 1
                    shutil.copy2(d["path"], out)
            self.worker.submit(f"Copying {len(rows)} item(s) to computer", job)
        pick_folders(self, "Copy to…", go, multiple=False)

    def show_file(self):
        rows = self.selected_rows()
        if rows and rows[0].d.get("path"):
            f = Gio.File.new_for_path(rows[0].d["path"])
            try:
                Gtk.FileLauncher.new(f).open_containing_folder(self, None, None)
            except Exception:  # noqa: BLE001
                osdeps.open_folder(os.path.dirname(rows[0].d["path"]))

    # --------------------------------------------------- library adding
    def add_files_dialog(self):
        pick_files(self, "Add to Library", MEDIA_FILTERS(), self.scan_paths)

    def add_folder_dialog(self):
        def got(paths):
            wf = self.settings.setdefault("watch_folders", [])
            for p in paths:
                if p not in wf:
                    wf.append(p)
            self.settings.save()
            self.scan_paths(paths)
        pick_folders(self, "Add Folder to Library", got)

    def scan_paths(self, paths, quiet=False):
        lib = self.library

        def job(ctx):
            ctx.progress(0, "Looking for music and videos…")
            files = media.media_files_in(paths)
            with lib.lock:
                known = {t["path"]: t.get("mtime") for t in lib.tracks.values()}
            todo = []
            for f in files:
                try:
                    if known.get(os.path.abspath(f)) != os.path.getmtime(f):
                        todo.append(f)
                except OSError:
                    pass
            bad = []

            def one(f):
                if ctx.cancel.is_set():
                    return
                try:
                    lib.add_file(f)
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{os.path.basename(f)}: {e}")
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                for i, _ in enumerate(ex.map(one, todo)):
                    if i % 10 == 0:
                        ctx.progress(i / max(1, len(todo)), f"Adding to library: {i} of {len(todo)}")
            ctx.check()
            lib.save()
            found = {os.path.abspath(f) for f in files}
            with lib.lock:
                kinds = [t.get("mediatype") for t in lib.tracks.values() if t["path"] in found]
            added = len(todo) - len(bad)

            def done():
                self._lib_changed()
                if not quiet:
                    self._report_scan(len(files), added, len(kinds) - added, kinds)
                return False
            GLib.idle_add(done)
            if bad and not quiet:
                raise RuntimeError(f"{len(bad)} file(s) couldn't be read:\n" + "\n".join(bad[:10]))
        self.worker.submit("Updating library", job)

    def _report_scan(self, n_files, added, already, kinds):
        """Say what an Add Folder / Add Files / drop did, and show those files."""
        if not n_files:
            alert(self, "No music or video files found there",
                  "Orchard looks for audio and video files in the folder and all of its subfolders.")
            return
        if not added and not already:
            return   # nothing could be read; the error dialog says why
        cats = collections.Counter(c for c, _n, _i in CATS for mt in kinds if in_cat(mt, c))
        cat = cats.most_common(1)[0][0] if cats else None
        where = f" Showing them in Library → {CAT_NAMES[cat]}." if cat else ""
        s = lambda n: "" if n == 1 else "s"  # noqa: E731
        if added and already:
            msg = f"Added {added} new item{s(added)} to your library; {already} were already there.{where}"
        elif added:
            msg = f"Added {added} item{s(added)} to your library.{where}"
        else:
            msg = f"All {already} item{s(already)} there are already in your library.{where}"
        target = ("lib", cat, None)
        if cat and target in self.side_rows:
            if self.search_entry.get_text():
                self.search_entry.set_text("")
            self.sidebar.select_row(self.side_rows[target])
        # after the job bar has gone, so the message isn't replaced straight away
        GLib.timeout_add(1700, lambda: (self.status_flash(msg), False)[1])

    def _lib_changed(self):
        self.library.refresh_album_artists()
        self.rebuild_sidebar()
        if self.view[0] == "lib":
            self.refresh_view()

    def prune(self):
        def job(ctx):
            n = self.library.prune_missing()
            self.library.save()
            GLib.idle_add(lambda: (self._lib_changed(), self.status_flash(f"Removed {n} missing file(s)"),
                                   False)[2])
        self.worker.submit("Cleaning up library", job)

    def _autosave(self):
        if self.lib_dirty:
            self.lib_dirty = False
            threading.Thread(target=self.library.save, daemon=True).start()
        return True

    # -------------------------------------------------------- to the iPod
    def send_selection_to_ipod(self):
        rows = [r for r in self.selected_rows() if r.src == "lib"]
        if not rows:
            self.status_flash("Select some items in your library first.")
            return
        self.send_rows_to_ipod(rows)

    def send_rows_to_ipod(self, rows, playlist_id=None):
        if not self.device:
            return
        lib = self.library
        items = [(r.d["path"], r.d, (lambda k=r.ref: lib.artwork(k))) for r in rows]
        self.device.add_files(items, playlist_id)

    def send_paths_to_ipod(self, paths, playlist_id=None):
        if not self.device:
            return
        files = media.media_files_in(paths)
        if not files:
            self.status_flash("No music or video files there.")
            return
        self.device.add_files([(p, None, None) for p in files], playlist_id)
        self.scan_paths(files, quiet=True)  # also index them in the library

    def _on_window_drop(self, t, value, x, y):
        paths = [f.get_path() for f in value.get_files() if f.get_path()]
        if self.view[0] == "ipod" and self.device:
            self.send_paths_to_ipod(paths, self.view[2] if self.view[1] == "playlist" else None)
        else:
            self.scan_paths(paths)
        return True

    def sync_all(self):
        if not self.device:
            alert(self, "No iPod connected")
            return
        with self.library.lock:
            tracks = list(self.library.tracks.values())
        todo = [t for t in tracks if _dupe_key(t) not in self.ipod_keys and os.path.exists(t["path"])]
        if not todo:
            alert(self, "Everything in your library is already on the iPod.")
            return
        size = sum(t.get("size") or 0 for t in todo)
        free = self.device.snapshot["info"].get("free_bytes", 0)
        detail = (f"{len(todo)} items ({fmt_size(size)} before conversion) will be copied. "
                  f"The iPod has {fmt_size(free)} free.")
        if size > free:
            detail += "\n\nThat may not all fit. Orchard will stop when the iPod is full."
        lib = self.library
        confirm(self, "Copy everything in your library that isn't on the iPod yet?", detail, "Sync",
                lambda: self.device.add_files([(t["path"], t, (lambda k=t["key"]: lib.artwork(k))) for t in todo]))

    # ------------------------------------------------------------ convert
    def convert_dialog(self, paths=()):
        ConvertDialog(self, list(paths), self.settings, bool(self.device), self._start_convert).present()

    def _start_convert(self, jobs, to_lib, to_ipod):
        settings = dict(self.settings)
        lib = self.library
        dev = self.device
        if not to_lib:
            if to_ipod and dev:
                dev.add_files([(p, m, (lambda a=m.get("_art"): a) if m.get("_art") else None) for p, m in jobs])
            return
        outdir = settings["converted_video_dir"]

        def out_name(meta, path):
            if meta["mediatype"] == I.TVSHOW and meta.get("tvshow"):
                name = f"{meta['tvshow']} - S{meta.get('season_nr') or 0:02d}E{meta.get('episode_nr') or 0:02d}"
                if meta.get("title") and not meta["title"].startswith("Episode "):
                    name += f" - {meta['title']}"
            else:
                name = meta.get("title") or os.path.splitext(os.path.basename(path))[0]
                if meta.get("year"):
                    name += f" ({meta['year']})"
            return "".join(c if c not in '/\\:*?"<>|' else "_" for c in name)

        # decide every output name up front so parallel jobs never collide
        outs, used = [], set()
        for path, meta in jobs:
            base = out_name(meta, path)
            name, k = base, 2
            while name.lower() in used:
                name, k = f"{base} ({k})", k + 1
            used.add(name.lower())
            outs.append(os.path.join(outdir, name + ".m4v"))

        def job(ctx):
            os.makedirs(outdir, exist_ok=True)
            n = len(jobs)
            frac = [0.0] * n
            active = {}
            state = {"finished": 0, "last": 0.0}
            lock = threading.Lock()

            def report(force=False):
                with lock:
                    now = time.monotonic()
                    if not force and now - state["last"] < 0.25:
                        return
                    state["last"] = now
                    names = list(active.values())
                    total, fin = sum(frac) / n, state["finished"]
                if len(names) == 1:
                    label = f"Converting “{names[0]}”"
                elif names:
                    label = f"Converting {len(names)} videos at once"
                else:
                    label = "Converting"
                ctx.progress(total, f"{label} ({fin} of {n} done)" if n > 1 else label)

            def one(i):
                ctx.check()
                path, meta = jobs[i]
                out = outs[i]
                with lock:
                    active[i] = meta.get("title") or os.path.basename(path)
                report(force=True)
                try:
                    reason = media.needs_conversion(meta)
                    if reason is None:
                        shutil.copy2(path, out)
                    else:
                        def prog(f, i=i):
                            frac[i] = f
                            report()
                        media.convert_video(path, meta, out, settings, progress=prog, cancel=ctx.cancel,
                                            remux_only=(reason == "remux"))
                except BaseException:
                    try:
                        os.unlink(out)   # don't leave half-written files behind
                    except OSError:
                        pass
                    raise
                finally:
                    with lock:
                        active.pop(i, None)
                frac[i] = 1.0
                return out

            done, failures = [], []
            workers = min(media.parallel_jobs(settings), n)
            with concurrent.futures.ThreadPoolExecutor(workers) as ex:
                futs = {ex.submit(one, i): i for i in range(n)}
                for fut in concurrent.futures.as_completed(futs):
                    i = futs[fut]
                    path, meta = jobs[i]
                    try:
                        out = fut.result()
                    except media.Cancelled:
                        continue
                    except Exception as e:  # noqa: BLE001
                        traceback.print_exc()
                        failures.append(f"{os.path.basename(path)}: {e}")
                        continue
                    if meta.get("_art"):
                        media.embed_mp4_art(out, meta["_art"])
                    key = lib.add_file(out)
                    edits = {k: meta.get(k) for k in ("title", "mediatype", "tvshow", "season_nr", "episode_nr",
                                                      "tvepisode", "tvnetwork", "album", "artist", "year",
                                                      "genre", "description")
                             if meta.get(k) not in (None, "")}
                    lib.edit(key, edits)
                    if meta.get("_art"):
                        lib.set_artwork(key, meta["_art"])
                    with lib.lock:
                        done.append((i, dict(lib.tracks[key])))
                    with lock:
                        state["finished"] += 1
                    report(force=True)
            lib.save()
            done = [t for _, t in sorted(done, key=lambda x: x[0])]

            def after():
                self._lib_changed()
                if to_ipod and self.device and done:
                    self.device.add_files([(t["path"], t, (lambda k=t["key"]: lib.artwork(k))) for t in done])
                if done:
                    self.status_flash(f"Converted {len(done)} video(s) into {outdir}")
                return False
            GLib.idle_add(after)
            if ctx.cancel.is_set():
                raise media.Cancelled()
            if failures:
                raise RuntimeError(f"{len(failures)} video(s) couldn't be converted:\n" + "\n".join(failures[:12]))
        self.worker.submit(f"Converting {len(jobs)} video(s)", job)

    # ----------------------------------------------------------- device
    def poll_devices(self):
        if self.ejecting:
            return True
        mps = I.find_ipods()
        if self.device and self.device.mountpoint not in mps:
            self._device_lost()
        if not self.device and not self.connecting:
            if mps:
                self._connect(mps[0])
            else:
                devs = I.find_unmounted_ipods()
                self.ignored_devs &= set(devs) | self.ignored_devs
                for d in devs:
                    if d not in self.mount_attempted and d not in self.ignored_devs:
                        self.mount_attempted.add(d)
                        threading.Thread(target=self._try_mount, args=(d,), daemon=True).start()
                if not devs:
                    self.mount_attempted.clear()
                    self.ignored_devs.clear()
        return True

    def _try_mount(self, dev):
        try:
            I.mount(dev)
        except Exception as e:  # noqa: BLE001
            GLib.idle_add(lambda: (self.status_flash(f"Couldn't mount the iPod: {e}"), False)[1])

    def _connect(self, mp):
        self.connecting = True
        self.rebuild_sidebar()

        def work():
            try:
                dev = Device(mp, self.settings, GLib.idle_add, self._device_event, self.scrobbles)
                GLib.idle_add(lambda: (self._connected(dev), False)[1])
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                err = str(e)
                GLib.idle_add(lambda: (self._connect_failed(mp, err), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def _connect_failed(self, mp, err):
        self.connecting = False
        self.rebuild_sidebar()

        def reinit():
            try:
                I.erase_media(mp, "iPod")
            except Exception as e:  # noqa: BLE001
                alert(self, "Couldn't set up the iPod", str(e))
                return
        confirm(self, "The iPod's music database couldn't be read",
                f"{err}\n\nYou can set up a fresh, empty database. This deletes the songs and videos on the "
                f"iPod (not photos, notes or voice memos).", "Erase and Set Up", reinit, destructive=True)

    def _connected(self, dev):
        self.connecting = False
        self.device = dev
        self._device_changed(dev.snapshot)
        self.status_flash(f"Connected: {dev.info.get('friendly_model')}")
        if dev.new_plays:
            n = dev.new_plays
            self.status_flash(f"Connected: {dev.info.get('friendly_model')} — {n} new play{'s' if n != 1 else ''} "
                              f"for Last.fm")
            if self.settings.get("lastfm_auto_send"):
                self.send_scrobbles(quiet=True)

    def _device_lost(self):
        if self.player.current and self.player.current.src == "ipod":
            self.player.stop()
        dev, self.device = self.device, None
        dev.closed = True
        self.ipod_keys = set()
        self.rebuild_sidebar()
        if self.view[0] == "lib":
            self.refresh_view()
        self.status_flash("iPod disconnected")

    def _device_event(self, ev, *args):
        if not self.device:
            return
        if ev == "changed":
            self._device_changed(args[0])
        elif ev == "progress":
            self._job_progress("ipod", *args)
        elif ev == "idle":
            self._job_done("ipod")
        elif ev == "error":
            alert(self, "Something went wrong", args[0])
        elif ev == "art":
            self.art.done(("ipod", args[0]), args[1])

    def _device_changed(self, snap):
        self.ipod_keys = {_dupe_key(t) for t in snap["tracks"]}
        self.rebuild_sidebar()
        if self.view[0] == "ipod" and self.view[1] in ("photos", "extras"):
            return
        self.refresh_view()

    def eject(self):
        if not self.device or self.ejecting:
            return
        if self.player.current and self.player.current.src == "ipod":
            self.player.stop()
        self.ejecting = True
        dev = self.device
        self._job_progress("eject", "Ejecting", 0.5, "Finishing up and ejecting the iPod…")

        def work():
            err = None
            try:
                dev.close()
                src = osdeps.run(["findmnt", "-n", "-o", "SOURCE", dev.mountpoint], capture_output=True,
                                 text=True).stdout.strip() if osdeps.IS_LINUX else ""
                I.eject(dev.mountpoint)
                if src:
                    self.ignored_devs.add(src)
            except Exception as e:  # noqa: BLE001
                err = str(e)

            def done():
                self.ejecting = False
                self._job_done("eject")
                if err:
                    alert(self, "The iPod couldn't be ejected", err +
                          "\n\nClose anything that's using it (like a file manager window) and try again.")
                    self.device = None
                    self.poll_devices()
                    return False
                self.device = None
                self.ipod_keys = set()
                self.rebuild_sidebar()
                self.refresh_view()
                self.status_flash("It's safe to disconnect your iPod.")
                return False
            GLib.idle_add(done)
        threading.Thread(target=work, daemon=True).start()

    def erase(self):
        if not self.device:
            return
        snap = self.device.snapshot
        n = len(snap["tracks"])
        name = snap["info"].get("name") or "iPod"
        size = sum(t.get("size") or 0 for t in snap["tracks"])

        def go():
            if self.player.current and self.player.current.src == "ipod":
                self.player.stop()
            self.device.erase(name)
        confirm(self, f"Erase all songs and videos from “{name}”?",
                f"{n} items ({fmt_size(size)}) and the music and artwork databases will be permanently deleted "
                f"from the iPod, and a fresh database will be made. Photos, notes, contacts, calendars and "
                f"voice memos are kept. This can't be undone.", "Erase", go, destructive=True)

    # ----------------------------------------------------------- jobs UI
    def _job_progress(self, src, title, frac, text):
        self.jobs_active[src] = True
        self.job_box.set_visible(True)
        self.job_bar.set_fraction(max(0, min(1, frac or 0)))
        if text:
            self.job_lbl.set_text(text)
        elif not self.job_lbl.get_text():
            self.job_lbl.set_text(title)

    def _job_done(self, src):
        self.jobs_active.pop(src, None)
        if not self.jobs_active:
            GLib.timeout_add(1500, self._hide_jobs)

    def _hide_jobs(self):
        if not self.jobs_active:
            self.job_box.set_visible(False)
            self.job_lbl.set_text("")
        return False

    def _local_event(self, ev, *args):
        if ev == "progress":
            self._job_progress("local", *args)
        elif ev == "done":
            err, pending = args
            if err:
                alert(self, "Something went wrong", err)
            if pending == 0:
                self._job_done("local")

    def _cancel_jobs(self, *a):
        self.worker.cancel_current()
        if self.device:
            self.device.cancel_current()
        self.status_flash("Stopping…")

    def status_flash(self, text):
        self.status_lbl.set_text(text)
        GLib.timeout_add_seconds(6, lambda: (self.update_status() if self.stack.get_visible_child_name()
                                             in ("list", "grid") else None, False)[1])

    # --------------------------------------------------- player callbacks
    def on_now_playing(self, row):
        for w in list(self.bound_playing):
            w.set_visible(self._same(getattr(w, "_row", None), row))
        if not row:
            self.lcd_title.set_text("Orchard")
            self.lcd_sub.set_text("")
            self.posrow.set_visible(False)
            self.play_btn.set_icon_name("media-playback-start-symbolic")
            self.np_art.set_visible(False)
            return
        d = row.d
        self.lcd_title.set_text(d.get("title") or "")
        if d.get("tvshow"):
            sub = f"{d['tvshow']} — Season {d.get('season_nr') or '?'}, Episode {d.get('episode_nr') or '?'}"
        else:
            sub = " — ".join(x for x in (d.get("artist"), d.get("album")) if x)
        self.lcd_sub.set_text(sub)
        self.posrow.set_visible(True)
        self.np_art.set_visible(True)
        self.np_art.set_paintable(None)
        self.art.get(row.src, row.ref, lambda tex, r=row: self.np_art.set_paintable(tex)
                     if self._same(r, self.player.current) else None)

    def on_tick(self, st):
        dur = st.get_duration()
        ts = st.get_timestamp()
        if dur > 0:
            self.pos.set_value(ts / dur)
            self.lcd_el.set_text(fmt_time(ts / 1000))
            self.lcd_rem.set_text("-" + fmt_time((dur - ts) / 1000))

    def on_play_state(self, playing):
        self.play_btn.set_icon_name("media-playback-pause-symbolic" if playing else "media-playback-start-symbolic")

    def _on_volume(self, sc):
        self.player.set_volume(sc.get_value())
        self.settings["volume"] = sc.get_value()

    # ------------------------------------------------------------ pages
    def show_summary(self):
        dev = self.device
        if not dev:
            return
        snap = dev.snapshot
        info = snap["info"]
        outer = Gtk.Box(spacing=32, margin_top=24, margin_bottom=24, margin_start=32, margin_end=32)
        num = (info.get("model_num_str") or "")[1:]
        black = num in ("C297", "B147", "B150", "B565")
        outer.append(IPodPicture(black=black, size=(190, 310)))
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, hexpand=True)
        name = Gtk.Entry(text=info.get("name") or "iPod", css_classes=["view-title"], width_chars=24,
                         tooltip_text="Rename your iPod. Press Enter to save.")
        name.connect("activate", lambda e: dev.rename_ipod(e.get_text().strip()) if e.get_text().strip() else None)
        right.append(name)
        g = Gtk.Grid(column_spacing=16, row_spacing=6)
        cap = info.get("capacity_bytes", 0)
        nominal = info.get("nominal_capacity_gb") or 0
        cap_txt = fmt_size(cap)
        if nominal and cap > nominal * 1e9 * 1.15:
            cap_txt += f"  (upgraded storage; originally {nominal:.0f} GB)"
        facts = [("Model", info.get("friendly_model")), ("Capacity", cap_txt),
                 ("Software Version", info.get("firmware")), ("Serial Number", info.get("serial")),
                 ("Format", "FAT32 (Windows format)"),
                 ("Items", f"{len(snap['tracks'])} of {info.get('max_tracks', 65534):,} maximum")]
        for i, (k, v) in enumerate(facts):
            g.attach(Gtk.Label(label=k, xalign=1, css_classes=["dim-label"]), 0, i, 1, 1)
            g.attach(Gtk.Label(label=v or "—", xalign=0, selectable=True), 1, i, 1, 1)
        right.append(g)

        audio = video = 0
        for t in snap["tracks"]:
            if media.is_video_kind(t.get("mediatype") or 1):
                video += t.get("size") or 0
            else:
                audio += t.get("size") or 0
        photos = 0
        for root, _, files in os.walk(os.path.join(dev.mountpoint, "Photos")):
            for f in files:
                try:
                    photos += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        free = info.get("free_bytes", 0)
        other = max(0, cap - free - audio - video - photos)
        bar = CapacityBar()
        bar.set_parts([("Audio", audio), ("Video", video), ("Photos", photos), ("Other", other), ("Free", free)])
        right.append(Gtk.Label(label="Capacity", xalign=0, css_classes=["heading"], margin_top=10))
        right.append(bar)

        btns = Gtk.Box(spacing=8, margin_top=10)
        for label, cb, cls in (("Sync Library to iPod…", self.sync_all, "suggested-action"),
                               ("Eject", self.eject, None), ("Erase iPod Media…", self.erase, "destructive-action")):
            b = Gtk.Button(label=label)
            if cls:
                b.add_css_class(cls)
            b.connect("clicked", lambda *a, cb=cb: cb())
            btns.append(b)
        right.append(btns)

        fmt = Gtk.Label(xalign=0, wrap=True, use_markup=True, css_classes=["dim-label"], margin_top=14,
                        max_width_chars=90)
        fmt.set_markup(
            "<b>What this iPod plays</b>\n"
            "Music: MP3 (up to 320 kbps), AAC, Apple Lossless (16-bit), WAV and AIFF, all up to 48 kHz stereo.\n"
            "Video: H.264 Baseline Profile level 3.0 or MPEG-4 Simple Profile, up to 640×480, with stereo AAC "
            "audio, in .m4v/.mp4 files of up to 4 GB.\n"
            "Anything else (FLAC, OGG, Opus, WMA, MKV, HEVC, 1080p…) is converted automatically when you add it.")
        right.append(fmt)
        outer.append(right)
        self.summary_box.set_child(outer)
        self.stack.set_visible_child_name("summary")
        self.status_lbl.set_text(f"{fmt_size(free)} free")

    def show_photos(self):
        dev = self.device
        if not dev:
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=12,
                      margin_start=16, margin_end=16)
        tb = Gtk.Box(spacing=8)
        b1 = Gtk.Button(label="Add Photos…", css_classes=["suggested-action"])
        b2 = Gtk.Button(label="Add Folder as Album…")
        b3 = Gtk.Button(label="Remove Selected")
        tb.append(b1)
        tb.append(b2)
        tb.append(b3)
        box.append(tb)
        box.append(Gtk.Label(label="Photos are resized for the iPod's screen and TV-out. Full-size copies aren't "
                                   "kept on the iPod.", xalign=0, css_classes=["dim-label", "caption"]))
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        holder.append(Gtk.Spinner(spinning=True, halign=Gtk.Align.START))
        box.append(holder)
        self.photos_box.set_child(box)
        self.stack.set_visible_child_name("photos")
        flows = []

        def got(albums):
            while (c := holder.get_first_child()):
                holder.remove(c)
            if not albums or not any(a["photos"] for a in albums):
                holder.append(Gtk.Label(label="No photos on the iPod yet.", xalign=0, css_classes=["dim-label"]))
            for a in albums:
                if a["album_type"] == 1 and (len(albums) > 1 or not a["photos"]):
                    continue  # the master "Photo Library" duplicates every album
                hdr = Gtk.Box(spacing=8)
                hdr.append(Gtk.Label(label=f"{a['name']}", xalign=0, css_classes=["heading"]))
                hdr.append(Gtk.Label(label=f"{len(a['photos'])} photos", css_classes=["dim-label"],
                                     hexpand=True, xalign=0))
                if a["album_type"] != 1:
                    db = Gtk.Button(icon_name="user-trash-symbolic", css_classes=["flat"],
                                    tooltip_text="Delete this album and its photos")
                    db.connect("clicked", lambda *x, n=a["name"]: confirm(
                        self, f"Delete the album “{n}” from the iPod?", "Its photos are removed too.", "Delete",
                        lambda: (dev.delete_photo_album(n), dev.submit("refresh", lambda ip, c: None),
                                 GLib.timeout_add(800, lambda: (self.show_photos(), False)[1]))))
                    hdr.append(db)
                holder.append(hdr)
                fb = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.MULTIPLE, max_children_per_line=12,
                                 homogeneous=True, column_spacing=6, row_spacing=6)
                for ph in a["photos"]:
                    pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, css_classes=["art-frame"])
                    pic.set_size_request(120, 90)
                    if ph.get("thumb"):
                        try:
                            pic.set_paintable(Gdk.Texture.new_from_filename(ph["thumb"]))
                        except GLib.Error:
                            pass
                    pic._photo_id = ph["id"]
                    fb.append(pic)
                if len(a["photos"]) > 400:
                    holder.append(Gtk.Label(label=f"(showing the first 400 of {len(a['photos'])})",
                                            css_classes=["dim-label"]))
                flows.append(fb)
                holder.append(fb)

        def add_photos(paths, album=None):
            imgs = media.media_files_in(paths, media.IMAGE_EXT)
            if not imgs:
                return

            def go(name):
                dev.add_photos(imgs, name)
                dev.submit("refresh", lambda ip, c: GLib.idle_add(lambda: (self.show_photos(), False)[1]))
            if album:
                go(album)
            else:
                ask_text(self, "Photo Album", f"Put {len(imgs)} photo(s) in album:", "Photos", go, "Add")

        def remove_sel(*a):
            ids = [c.get_child()._photo_id for fb in flows for c in fb.get_selected_children()]
            if not ids:
                return
            confirm(self, f"Remove {len(ids)} photo(s) from the iPod?", "They're deleted from every album.",
                    "Remove", lambda: (dev.remove_photos(ids), dev.submit(
                        "refresh", lambda ip, c: GLib.idle_add(lambda: (self.show_photos(), False)[1]))))
        b1.connect("clicked", lambda *a: pick_files(self, "Add Photos", IMAGE_FILTERS(), add_photos))
        b2.connect("clicked", lambda *a: pick_folders(self, "Add Folder as Album",
                                                      lambda ps: [add_photos([p], os.path.basename(p)) for p in ps]))
        b3.connect("clicked", remove_sel)
        dev.photo_albums(got)

    def show_extras(self):
        dev = self.device
        if not dev:
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=16,
                      margin_start=16, margin_end=16)
        sections = [
            ("notes", "Notes", "Plain-text notes shown under Extras → Notes. Each note is limited to 4 KB; "
                               "longer text gets cut off.", [file_filter("Text", ["text/plain"])]),
            ("contacts", "Contacts", "vCard (.vcf) files, shown under Extras → Contacts.",
             [file_filter("vCard", ["text/vcard", "text/x-vcard"], ["*.vcf"])]),
            ("calendars", "Calendars", "iCalendar (.ics) files, shown under Extras → Calendars.",
             [file_filter("iCalendar", ["text/calendar"], ["*.ics"])]),
            ("recordings", "Voice Memos (Recordings folder)", "Recordings made with a microphone accessory.",
             [file_filter("Audio", ["audio/wav", "audio/x-wav"])]),
        ]
        for kind, title, hint, filters in sections:
            hdr = Gtk.Box(spacing=8, margin_top=10)
            hdr.append(Gtk.Label(label=title, xalign=0, css_classes=["heading"], hexpand=True))
            add = Gtk.Button(label="Add…")
            add.connect("clicked", lambda *a, k=kind, f=filters: pick_files(
                self, "Add to iPod", f, lambda ps, k=k: self._add_extras(k, ps)))
            if kind == "notes":
                nb = Gtk.Button(label="New Note…")
                nb.connect("clicked", lambda *a: self._new_note())
                hdr.append(nb)
            if kind != "recordings":
                hdr.append(add)
            box.append(hdr)
            box.append(Gtk.Label(label=hint, xalign=0, css_classes=["dim-label", "caption"]))
            lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
            files = dev.ipod.extras(kind) if hasattr(dev, "ipod") else []
            if not files:
                lb.append(Gtk.Label(label="Nothing here", css_classes=["dim-label"], margin_top=6,
                                    margin_bottom=6))
            for f in files:
                r = Gtk.Box(spacing=8, margin_start=8, margin_end=8, margin_top=4, margin_bottom=4)
                r.append(Gtk.Label(label=os.path.basename(f), xalign=0, hexpand=True,
                                   ellipsize=Pango.EllipsizeMode.MIDDLE))
                try:
                    sz = os.path.getsize(f) if os.path.isfile(f) else 0
                except OSError:
                    sz = 0
                r.append(Gtk.Label(label=fmt_size(sz) if sz else "folder", css_classes=["dim-label"]))
                if kind == "recordings":
                    pb = Gtk.Button(icon_name="media-playback-start-symbolic", css_classes=["flat"],
                                    tooltip_text="Play")
                    pb.connect("clicked", lambda *a, f=f: self.player.play_rows(
                        [Row({"title": os.path.basename(f), "path": f, "key": f, "mediatype": I.VOICE_MEMO},
                             "lib")], 0))
                    r.append(pb)
                    sb = Gtk.Button(icon_name="document-save-symbolic", css_classes=["flat"],
                                    tooltip_text="Save to computer")
                    sb.connect("clicked", lambda *a, f=f: pick_folders(
                        self, "Save Recording to…", lambda ps, f=f: (shutil.copy2(f, ps[0]),
                                                                     self.status_flash("Saved")), multiple=False))
                    r.append(sb)
                if kind == "notes" and os.path.isfile(f):
                    eb = Gtk.Button(icon_name="document-edit-symbolic", css_classes=["flat"], tooltip_text="Edit")
                    eb.connect("clicked", lambda *a, f=f: self._new_note(f))
                    r.append(eb)
                rm = Gtk.Button(icon_name="user-trash-symbolic", css_classes=["flat"], tooltip_text="Delete")
                rm.connect("clicked", lambda *a, f=f: confirm(
                    self, f"Delete “{os.path.basename(f)}” from the iPod?", "This can't be undone.", "Delete",
                    lambda: self._delete_extra(f), destructive=True))
                r.append(rm)
                lb.append(r)
            box.append(lb)
        self.extras_box.set_child(box)
        self.stack.set_visible_child_name("extras")

    def _add_extras(self, kind, paths):
        for p in paths:
            try:
                self.device.ipod.add_extra(kind, p)
            except OSError as e:
                alert(self, "Couldn't copy to the iPod", str(e))
        self.show_extras()

    def _delete_extra(self, f):
        try:
            if os.path.isdir(f):
                shutil.rmtree(f)
            else:
                os.unlink(f)
        except OSError as e:
            alert(self, "Couldn't delete", str(e))
        self.show_extras()

    def _new_note(self, path=None):
        win = Gtk.Window(title="Note", transient_for=self, modal=True, default_width=420, default_height=420)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12,
                      margin_start=12, margin_end=12)
        title = Gtk.Entry(placeholder_text="Title", text=os.path.splitext(os.path.basename(path))[0] if path else "")
        tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=6, left_margin=6, right_margin=6)
        if path:
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    tv.get_buffer().set_text(fh.read())
            except OSError:
                pass
        count = Gtk.Label(xalign=1, css_classes=["dim-label", "caption"])

        def upd(*a):
            b = tv.get_buffer()
            n = len(b.get_text(b.get_start_iter(), b.get_end_iter(), False).encode())
            count.set_text(f"{n} / 4096 bytes")
        tv.get_buffer().connect("changed", upd)
        upd()
        box.append(title)
        box.append(Gtk.ScrolledWindow(child=tv, vexpand=True, css_classes=["frame"]))
        box.append(count)
        save = Gtk.Button(label="Save to iPod", css_classes=["suggested-action"], halign=Gtk.Align.END)

        def do_save(*a):
            name = "".join(c if c not in '/\\:*?"<>|' else "_" for c in (title.get_text().strip() or "Note"))
            b = tv.get_buffer()
            text = b.get_text(b.get_start_iter(), b.get_end_iter(), False)
            d = os.path.join(self.device.mountpoint, "Notes")
            os.makedirs(d, exist_ok=True)
            out = os.path.join(d, name + ".txt")
            if path and os.path.abspath(path) != os.path.abspath(out) and os.path.exists(path):
                os.unlink(path)
            with open(out, "w", encoding="utf-8") as fh:
                fh.write(text)
            win.destroy()
            self.show_extras()
        save.connect("clicked", do_save)
        box.append(save)
        win.set_child(box)
        win.present()

    # ------------------------------------------------------------ misc
    def about(self):
        d = Gtk.AboutDialog(transient_for=self, modal=True, program_name="Orchard",
                            comments="Music, movies, TV shows, podcasts, photos and notes for your iPod classic.",
                            version="1.0", logo_icon_name="multimedia-player")
        d.present()

    def _on_close(self, *a):
        self.player.stop()
        self.settings.save()
        self.library.save()
        if self.device:
            busy = self.device.pending > 0
            if busy:
                self.device.cancel_current()
            self.device.close()
        return False


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = Window(self)
        self.win.present()

    def do_open(self, files, n, hint):
        self.do_activate()
        self.win.scan_paths([f.get_path() for f in files if f.get_path()])


def main():
    GLib.set_application_name("Orchard")
    GLib.set_prgname("orchard")
    return App().run(sys.argv)
