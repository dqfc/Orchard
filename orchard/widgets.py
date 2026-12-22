"""Dialogs and custom-drawn widgets."""
import math
import os

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import ipod as I  # noqa: E402
from . import media  # noqa: E402

KIND_CHOICES = [(I.AUDIO, "Music"), (I.MOVIE, "Movie"), (I.TVSHOW, "TV Show"),
                (I.MUSICVIDEO, "Music Video"), (I.HOME_VIDEO, "Video"), (I.PODCAST, "Podcast"),
                (I.VIDEO_PODCAST, "Video Podcast"), (I.AUDIOBOOK, "Audiobook"),
                (I.ITUNES_U, "iTunes U"), (I.VOICE_MEMO, "Voice Memo")]


# ------------------------------------------------------------------ helpers

def fmt_time(ms):
    s = int((ms or 0) / 1000)
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(b):
    b = float(b or 0)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if b < 1000 or unit == "TB":
            return f"{b:.0f} {unit}" if unit in ("bytes", "KB") else f"{b:.1f} {unit}"
        b /= 1000


def fmt_duration_long(ms):
    s = (ms or 0) / 1000
    if s >= 86400:
        return f"{s / 86400:.1f} days"
    if s >= 3600:
        return f"{s / 3600:.1f} hours"
    return f"{s / 60:.0f} minutes"


def stars(rating):
    n = int(round((rating or 0) / 20))
    return "★" * n + "☆" * (5 - n) if n else ""


def kind_name(mt):
    for v, n in KIND_CHOICES:
        if mt == v:
            return n
    return media.KIND_NAMES.get(mt, "Music")


def alert(parent, message, detail=None):
    d = Gtk.AlertDialog()
    d.set_message(message)
    if detail:
        d.set_detail(detail)
    d.show(parent)


def confirm(parent, message, detail, ok_label, callback, destructive=False):
    d = Gtk.AlertDialog()
    d.set_message(message)
    d.set_detail(detail)
    d.set_buttons(["Cancel", ok_label])
    d.set_cancel_button(0)
    d.set_default_button(0 if destructive else 1)

    def done(dlg, res):
        try:
            if dlg.choose_finish(res) == 1:
                callback()
        except GLib.Error:
            pass
    d.choose(parent, None, done)


def ask_text(parent, title, label, initial, callback, ok_label="OK"):
    win = Gtk.Window(title=title, transient_for=parent, modal=True, resizable=False)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=18, margin_bottom=18,
                  margin_start=18, margin_end=18)
    box.append(Gtk.Label(label=label, xalign=0))
    entry = Gtk.Entry(text=initial or "", width_chars=32, activates_default=True)
    box.append(entry)
    btns = Gtk.Box(spacing=8, halign=Gtk.Align.END)
    cancel = Gtk.Button(label="Cancel")
    ok = Gtk.Button(label=ok_label, css_classes=["suggested-action"])
    btns.append(cancel)
    btns.append(ok)
    box.append(btns)
    win.set_child(box)
    win.set_default_widget(ok)
    cancel.connect("clicked", lambda *_: win.destroy())

    def go(*_):
        t = entry.get_text().strip()
        win.destroy()
        if t:
            callback(t)
    ok.connect("clicked", go)
    win.present()


def file_filter(name, mimes=(), patterns=()):
    f = Gtk.FileFilter()
    f.set_name(name)
    for m in mimes:
        f.add_mime_type(m)
    for p in patterns:
        f.add_pattern(p)
    return f


def pick_files(parent, title, filters, callback, multiple=True):
    dlg = Gtk.FileDialog(title=title)
    store = Gio.ListStore.new(Gtk.FileFilter)
    for f in filters:
        store.append(f)
    dlg.set_filters(store)

    def done(d, res):
        try:
            if multiple:
                files = d.open_multiple_finish(res)
                paths = [files.get_item(i).get_path() for i in range(files.get_n_items())]
            else:
                paths = [d.open_finish(res).get_path()]
        except GLib.Error:
            return
        callback([p for p in paths if p])
    (dlg.open_multiple if multiple else dlg.open)(parent, None, done)


def pick_folders(parent, title, callback, multiple=True):
    dlg = Gtk.FileDialog(title=title)

    def done(d, res):
        try:
            if multiple:
                files = d.select_multiple_folders_finish(res)
                paths = [files.get_item(i).get_path() for i in range(files.get_n_items())]
            else:
                paths = [d.select_folder_finish(res).get_path()]
        except GLib.Error:
            return
        callback([p for p in paths if p])
    (dlg.select_multiple_folders if multiple else dlg.select_folder)(parent, None, done)


MEDIA_FILTERS = lambda: [  # noqa: E731
    file_filter("Music and Video", ["audio/*", "video/*"]),
    file_filter("Music", ["audio/*"]), file_filter("Video", ["video/*"]),
    file_filter("All files", patterns=["*"])]
IMAGE_FILTERS = lambda: [file_filter("Images", ["image/*"])]  # noqa: E731


def texture_from_bytes(data):
    try:
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
    except GLib.Error:
        return None


# ----------------------------------------------------------- iPod drawing

def draw_ipod(cr, w, h, black=False, name=""):
    ratio = 61.8 / 103.5
    bw = min(w, h * ratio) * 0.92
    bh = bw / ratio
    x0, y0 = (w - bw) / 2, (h - bh) / 2

    def rrect(x, y, ww, hh, r):
        cr.new_sub_path()
        cr.arc(x + ww - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + ww - r, y + hh - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + hh - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    import cairo
    # shadow
    cr.set_source_rgba(0, 0, 0, 0.18)
    rrect(x0 + 3, y0 + 5, bw, bh, bw * 0.09)
    cr.fill()
    g = cairo.LinearGradient(x0, y0, x0 + bw, y0 + bh)
    if black:
        g.add_color_stop_rgb(0, .23, .23, .25)
        g.add_color_stop_rgb(1, .08, .08, .09)
    else:
        g.add_color_stop_rgb(0, .94, .94, .95)
        g.add_color_stop_rgb(.5, .84, .85, .86)
        g.add_color_stop_rgb(1, .74, .75, .77)
    rrect(x0, y0, bw, bh, bw * 0.09)
    cr.set_source(g)
    cr.fill_preserve()
    cr.set_source_rgba(0, 0, 0, .25)
    cr.set_line_width(1)
    cr.stroke()

    # screen
    sx, sy, sw = x0 + bw * 0.085, y0 + bw * 0.085, bw * 0.83
    sh = sw * 0.75
    cr.set_source_rgb(.05, .05, .06)
    rrect(sx - 3, sy - 3, sw + 6, sh + 6, 4)
    cr.fill()
    cr.set_source_rgb(1, 1, 1)
    cr.rectangle(sx, sy, sw, sh)
    cr.fill()
    bar = sh * 0.11
    tg = cairo.LinearGradient(0, sy, 0, sy + bar)
    tg.add_color_stop_rgb(0, .97, .97, .98)
    tg.add_color_stop_rgb(1, .80, .82, .85)
    cr.set_source(tg)
    cr.rectangle(sx, sy, sw, bar)
    cr.fill()
    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    cr.set_font_size(bar * 0.62)
    cr.set_source_rgb(.1, .1, .1)
    ext = cr.text_extents("iPod")
    cr.move_to(sx + (sw / 2 - ext.width) / 2, sy + bar * 0.76)
    cr.show_text("iPod")
    # battery
    cr.rectangle(sx + sw / 2 - bar * 1.5, sy + bar * 0.3, bar * 1.1, bar * 0.45)
    cr.set_source_rgb(.3, .75, .3)
    cr.fill()
    items = ["Music", "Videos", "Photos", "Podcasts", "Extras", "Settings", "Shuffle Songs"]
    ih = (sh - bar) / 8.2
    cr.set_font_size(ih * 0.62)
    for i, it in enumerate(items):
        iy = sy + bar + i * ih
        if i == 0:
            hg = cairo.LinearGradient(0, iy, 0, iy + ih)
            hg.add_color_stop_rgb(0, .45, .65, .95)
            hg.add_color_stop_rgb(1, .15, .40, .85)
            cr.set_source(hg)
            cr.rectangle(sx, iy, sw / 2, ih)
            cr.fill()
            cr.set_source_rgb(1, 1, 1)
        else:
            cr.set_source_rgb(0, 0, 0)
        cr.move_to(sx + ih * 0.3, iy + ih * 0.72)
        cr.show_text(it)
    # right half: album art mosaic placeholder
    ag = cairo.LinearGradient(sx + sw / 2, sy + bar, sx + sw, sy + sh)
    ag.add_color_stop_rgb(0, .55, .27, .65)
    ag.add_color_stop_rgb(1, .95, .55, .25)
    cr.set_source(ag)
    cr.rectangle(sx + sw / 2, sy + bar, sw / 2, sh - bar)
    cr.fill()

    # click wheel
    cx, cy = x0 + bw / 2, y0 + bh * 0.715
    R = bw * 0.355
    wg = cairo.RadialGradient(cx, cy - R * .3, R * .1, cx, cy, R)
    if black:
        wg.add_color_stop_rgb(0, .22, .22, .23)
        wg.add_color_stop_rgb(1, .12, .12, .13)
    else:
        wg.add_color_stop_rgb(0, 1, 1, 1)
        wg.add_color_stop_rgb(1, .93, .93, .94)
    cr.arc(cx, cy, R, 0, 2 * math.pi)
    cr.set_source(wg)
    cr.fill_preserve()
    cr.set_source_rgba(0, 0, 0, .15)
    cr.stroke()
    cr.arc(cx, cy, R * 0.37, 0, 2 * math.pi)
    cr.set_source(g)
    cr.fill_preserve()
    cr.set_source_rgba(0, 0, 0, .15)
    cr.stroke()
    fg = (.75, .75, .77) if black else (.62, .63, .65)
    cr.set_source_rgb(*fg)
    cr.set_font_size(R * 0.15)
    e = cr.text_extents("MENU")
    cr.move_to(cx - e.width / 2, cy - R * 0.70)
    cr.show_text("MENU")

    def tri(x, y, s, d):
        cr.move_to(x, y - s)
        cr.line_to(x + d * s * 1.2, y)
        cr.line_to(x, y + s)
        cr.close_path()
        cr.fill()
    s = R * 0.07
    tri(cx + R * 0.66, cy, s, 1)                 # next
    tri(cx + R * 0.66 + s * 1.2, cy, s, 1)
    cr.rectangle(cx + R * 0.66 + s * 2.4, cy - s, s * .3, 2 * s)
    cr.fill()
    tri(cx - R * 0.66, cy, s, -1)                # previous
    tri(cx - R * 0.66 - s * 1.2, cy, s, -1)
    cr.rectangle(cx - R * 0.66 - s * 2.7, cy - s, s * .3, 2 * s)
    cr.fill()
    tri(cx - s * 0.9, cy + R * 0.7, s * .8, 1)    # play/pause
    cr.rectangle(cx + s * 0.4, cy + R * 0.7 - s * .8, s * .3, s * 1.6)
    cr.rectangle(cx + s * 0.9, cy + R * 0.7 - s * .8, s * .3, s * 1.6)
    cr.fill()


class IPodPicture(Gtk.DrawingArea):
    def __init__(self, black=False, size=(170, 270)):
        super().__init__()
        self.black = black
        self.set_content_width(size[0])
        self.set_content_height(size[1])
        self.set_draw_func(lambda a, cr, w, h: draw_ipod(cr, w, h, self.black))


CAP_COLORS = {"Audio": (0.23, 0.51, 0.96), "Video": (0.66, 0.33, 0.97), "Photos": (0.96, 0.62, 0.04),
              "Other": (0.92, 0.77, 0.15), "Free": (0.85, 0.86, 0.88)}


class CapacityBar(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.parts = []
        self.area = Gtk.DrawingArea()
        self.area.set_content_height(26)
        self.area.set_hexpand(True)
        self.area.set_draw_func(self._draw)
        self.legend = Gtk.Box(spacing=18)
        self.append(self.area)
        self.append(self.legend)

    def set_parts(self, parts):
        """parts: list of (name, bytes)"""
        self.parts = parts
        while (c := self.legend.get_first_child()):
            self.legend.remove(c)
        for name, b in parts:
            row = Gtk.Box(spacing=6)
            sw = Gtk.DrawingArea()
            sw.set_content_width(11)
            sw.set_content_height(11)
            col = CAP_COLORS[name]
            sw.set_draw_func(lambda a, cr, w, h, col=col: (cr.set_source_rgb(*col), cr.arc(w / 2, h / 2, 5, 0, 7),
                                                            cr.fill()))
            row.append(sw)
            lbl = Gtk.Label(use_markup=True, xalign=0)
            lbl.set_markup(f"<b>{name}</b>\n<small>{fmt_size(b)}</small>")
            row.append(lbl)
            self.legend.append(row)
        self.area.queue_draw()

    def _draw(self, area, cr, w, h):
        total = sum(b for _, b in self.parts) or 1
        x = 0.0
        r = h / 2

        cr.new_sub_path()
        cr.arc(r, r, r, math.pi / 2, 3 * math.pi / 2)
        cr.arc(w - r, r, r, -math.pi / 2, math.pi / 2)
        cr.close_path()
        cr.clip()
        for name, b in self.parts:
            ww = w * b / total
            if name != "Free" and 0 < ww < 2:
                ww = 2
            cr.set_source_rgb(*CAP_COLORS[name])
            cr.rectangle(x, 0, ww + 0.5, h)
            cr.fill()
            x += ww
        import cairo
        gl = cairo.LinearGradient(0, 0, 0, h)
        gl.add_color_stop_rgba(0, 1, 1, 1, .35)
        gl.add_color_stop_rgba(.5, 1, 1, 1, 0)
        gl.add_color_stop_rgba(1, 0, 0, 0, .12)
        cr.set_source(gl)
        cr.paint()


# --------------------------------------------------------------- Get Info

class InfoDialog(Gtk.Window):
    """Edit tags for one or more items. on_save(changes, artwork_bytes,
    remove_artwork) is called with only the fields the user touched."""

    TEXT = [("title", "Name"), ("artist", "Artist"), ("albumartist", "Album Artist"), ("album", "Album"),
            ("genre", "Genre"), ("composer", "Composer"), ("grouping", "Grouping"), ("comment", "Comments")]
    VIDEO = [("tvshow", "Show"), ("tvepisode", "Episode ID"), ("tvnetwork", "Network")]

    def __init__(self, parent, items, art_texture, on_save):
        many = len(items) > 1
        title = f"{len(items)} items" if many else (items[0].get("title") or "Info")
        super().__init__(title=f"Info — {title}", transient_for=parent, modal=True, default_width=640)
        self.items, self.on_save = items, on_save
        self.touched = set()
        self.new_art = None
        self.remove_art = False
        self.widgets = {}

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=16, margin_bottom=16,
                        margin_start=16, margin_end=16)
        top = Gtk.Box(spacing=16)
        artbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, css_classes=["art-frame"])
        self.pic.set_size_request(180, 180)
        if art_texture:
            self.pic.set_paintable(art_texture)
        artbox.append(self.pic)
        hb = Gtk.Box(spacing=6, homogeneous=True)
        ch = Gtk.Button(label="Change…")
        rm = Gtk.Button(label="Remove")
        ch.connect("clicked", self._pick_art)
        rm.connect("clicked", self._remove_art)
        hb.append(ch)
        hb.append(rm)
        artbox.append(hb)
        top.append(artbox)

        grid = Gtk.Grid(column_spacing=10, row_spacing=6, hexpand=True)
        row = 0

        def common(key):
            vals = {str(it.get(key) or "") for it in items}
            return vals.pop() if len(vals) == 1 else ""

        def placeholder(key):
            vals = {str(it.get(key) or "") for it in items}
            return "Mixed" if len(vals) > 1 else ""

        for key, label in self.TEXT:
            grid.attach(Gtk.Label(label=label, xalign=1, css_classes=["dim-label"]), 0, row, 1, 1)
            e = Gtk.Entry(text=common(key), placeholder_text=placeholder(key), hexpand=True)
            e.connect("changed", lambda w, k=key: self.touched.add(k))
            self.widgets[key] = e
            grid.attach(e, 1, row, 3, 1)
            row += 1

        def num_row(label, a, b):
            nonlocal row
            grid.attach(Gtk.Label(label=label, xalign=1, css_classes=["dim-label"]), 0, row, 1, 1)
            box = Gtk.Box(spacing=6)
            for i, key in enumerate((a, b)):
                if not key:
                    continue
                if i == 1:
                    box.append(Gtk.Label(label="of"))
                v = common(key)
                e = Gtk.Entry(text="" if v in ("", "0") else v, width_chars=5, max_width_chars=6,
                              placeholder_text=placeholder(key), input_purpose=Gtk.InputPurpose.DIGITS)
                e.connect("changed", lambda w, k=key: self.touched.add(k))
                self.widgets[key] = e
                box.append(e)
            grid.attach(box, 1, row, 3, 1)
            row += 1

        num_row("Year", "year", None)
        num_row("Track", "track_nr", "tracks")
        num_row("Disc", "cd_nr", "cds")

        grid.attach(Gtk.Label(label="Rating", xalign=1, css_classes=["dim-label"]), 0, row, 1, 1)
        self.rating = Gtk.DropDown.new_from_strings(["None", "★", "★★", "★★★", "★★★★", "★★★★★"])
        rs = {int(round((it.get("rating") or 0) / 20)) for it in items}
        self.rating.set_selected(rs.pop() if len(rs) == 1 else 0)
        self.rating.connect("notify::selected", lambda *a: self.touched.add("rating"))
        grid.attach(self.rating, 1, row, 1, 1)
        self.compilation = Gtk.CheckButton(label="Part of a compilation",
                                           active=all(it.get("compilation") for it in items))
        self.compilation.connect("toggled", lambda *a: self.touched.add("compilation"))
        grid.attach(self.compilation, 2, row, 2, 1)
        row += 1

        grid.attach(Gtk.Label(label="Media Kind", xalign=1, css_classes=["dim-label"]), 0, row, 1, 1)
        self.kind = Gtk.DropDown.new_from_strings([n for _, n in KIND_CHOICES])
        kinds = {it.get("mediatype") or 1 for it in items}
        if len(kinds) == 1:
            k = kinds.pop()
            idx = next((i for i, (v, _) in enumerate(KIND_CHOICES) if v == k), 0)
            self.kind.set_selected(idx)
        self.kind.connect("notify::selected", self._kind_changed)
        grid.attach(self.kind, 1, row, 1, 1)
        row += 1

        self.video_rows = []
        for key, label in self.VIDEO:
            lw = Gtk.Label(label=label, xalign=1, css_classes=["dim-label"])
            grid.attach(lw, 0, row, 1, 1)
            e = Gtk.Entry(text=common(key), placeholder_text=placeholder(key), hexpand=True)
            e.connect("changed", lambda w, k=key: self.touched.add(k))
            self.widgets[key] = e
            grid.attach(e, 1, row, 3, 1)
            self.video_rows += [lw, e]
            row += 1
        lw = Gtk.Label(label="Season", xalign=1, css_classes=["dim-label"])
        grid.attach(lw, 0, row, 1, 1)
        box = Gtk.Box(spacing=6)
        for key, lab in (("season_nr", None), ("episode_nr", "Episode")):
            if lab:
                box.append(Gtk.Label(label=lab, css_classes=["dim-label"]))
            v = common(key)
            e = Gtk.Entry(text="" if v in ("", "0") else v, width_chars=5, placeholder_text=placeholder(key))
            e.connect("changed", lambda w, k=key: self.touched.add(k))
            self.widgets[key] = e
            box.append(e)
        grid.attach(box, 1, row, 3, 1)
        self.video_rows += [lw, box]
        row += 1

        grid.attach(Gtk.Label(label="Description", xalign=1, yalign=0, css_classes=["dim-label"]), 0, row, 1, 1)
        self.desc = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=4, left_margin=4)
        self.desc.get_buffer().set_text(common("description"))
        self.desc.get_buffer().connect("changed", lambda *a: self.touched.add("description"))
        sc = Gtk.ScrolledWindow(min_content_height=60, child=self.desc, css_classes=["frame"])
        grid.attach(sc, 1, row, 3, 1)
        row += 1

        top.append(grid)
        outer.append(top)
        if items and not many and items[0].get("path"):
            pl = Gtk.Label(label=items[0]["path"], xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE,
                           css_classes=["dim-label", "caption"], selectable=True)
            outer.append(pl)
            p = items[0]
            tech = []
            if p.get("filetype"):
                tech.append(p["filetype"])
            if p.get("bitrate"):
                tech.append(f"{p['bitrate']} kbps")
            if p.get("samplerate"):
                tech.append(f"{p['samplerate']} Hz")
            if p.get("size"):
                tech.append(fmt_size(p["size"]))
            if p.get("playcount"):
                tech.append(f"played {p['playcount']}×")
            outer.append(Gtk.Label(label=" · ".join(tech), xalign=0, css_classes=["dim-label", "caption"]))

        btns = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        ok = Gtk.Button(label="OK", css_classes=["suggested-action"])
        cancel.connect("clicked", lambda *a: self.destroy())
        ok.connect("clicked", self._save)
        btns.append(cancel)
        btns.append(ok)
        outer.append(btns)
        self.set_child(outer)
        self.set_default_widget(ok)
        self._kind_changed()

    def _kind_changed(self, *a):
        if a:
            self.touched.add("mediatype")
        mt = KIND_CHOICES[self.kind.get_selected()][0]
        show = bool(mt & (I.TVSHOW | I.MOVIE | I.MUSICVIDEO | I.HOME_VIDEO))
        for w in self.video_rows:
            w.set_visible(show)

    def _pick_art(self, *a):
        def got(paths):
            data = media.load_image_file(paths[0])
            if data:
                self.new_art, self.remove_art = data, False
                self.pic.set_paintable(texture_from_bytes(data))
        pick_files(self, "Choose Artwork", IMAGE_FILTERS(), got, multiple=False)

    def _remove_art(self, *a):
        self.new_art, self.remove_art = None, True
        self.pic.set_paintable(None)

    def _save(self, *a):
        ch = {}
        for k in self.touched:
            if k == "rating":
                ch[k] = self.rating.get_selected() * 20
            elif k == "compilation":
                ch[k] = 1 if self.compilation.get_active() else 0
            elif k == "mediatype":
                ch[k] = KIND_CHOICES[self.kind.get_selected()][0]
            elif k == "description":
                b = self.desc.get_buffer()
                ch[k] = b.get_text(b.get_start_iter(), b.get_end_iter(), False)
            elif k in ("year", "track_nr", "tracks", "cd_nr", "cds", "season_nr", "episode_nr"):
                t = self.widgets[k].get_text().strip()
                ch[k] = int(t) if t.isdigit() else 0
            else:
                ch[k] = self.widgets[k].get_text().strip()
        self.destroy()
        if ch or self.new_art or self.remove_art:
            self.on_save(ch, self.new_art, self.remove_art)


# ------------------------------------------------------------ Preferences

class PrefsDialog(Gtk.Window):
    def __init__(self, parent, settings, on_change):
        super().__init__(title="Preferences", transient_for=parent, modal=True, default_width=560)
        self.settings, self.on_change = settings, on_change
        g = Gtk.Grid(column_spacing=12, row_spacing=10, margin_top=18, margin_bottom=18, margin_start=18,
                     margin_end=18)
        r = 0

        def header(text):
            nonlocal r
            g.attach(Gtk.Label(label=text, xalign=0, css_classes=["heading"]), 0, r, 2, 1)
            r += 1

        def choice(label, key, options, hint=None):
            nonlocal r
            g.attach(Gtk.Label(label=label, xalign=1), 0, r, 1, 1)
            dd = Gtk.DropDown.new_from_strings([o[1] for o in options])
            cur = settings.get(key)
            dd.set_selected(next((i for i, o in enumerate(options) if o[0] == cur), 0))
            dd.connect("notify::selected", lambda d, *_: self._set(key, options[d.get_selected()][0]))
            g.attach(dd, 1, r, 1, 1)
            r += 1
            if hint:
                g.attach(Gtk.Label(label=hint, xalign=0, wrap=True, max_width_chars=50,
                                   css_classes=["dim-label", "caption"]), 1, r, 1, 1)
                r += 1

        header("When syncing music the iPod can't play")
        choice("FLAC / lossless becomes", "lossless_target",
               [("alac", "Apple Lossless (16-bit, bit-perfect at CD quality)"), ("aac", "AAC (smaller)")],
               "Your iPod classic plays Apple Lossless up to 16-bit/48 kHz; hi-res files are downsampled.")
        choice("Other formats & AAC option", "aac_bitrate",
               [(128, "AAC 128 kbps"), (192, "AAC 192 kbps"), (256, "AAC 256 kbps"), (320, "AAC 320 kbps")],
               "Used for OGG, Opus, WMA, HE-AAC… and for lossless when AAC is chosen above.")
        header("Video")
        choice("Format", "video_codec", [(k, v) for k, v in media.VIDEO_PRESETS.items()],
               "H.264 Baseline 3.0 at up to 640×480 looks better at the same size. "
               "MPEG-4 Simple Profile matches what WinX made for you.")
        choice("Quality", "video_quality",
               [("standard", "Standard — ~1.3 Mbps, ≈600 MB per hour"),
                ("high", "High — ~2.2 Mbps, ≈1 GB per hour"),
                ("max", "Maximum — ~2.7 Mbps, ≈1.2 GB per hour")],
               "The iPod's own screen is 320×240; higher quality mainly helps on TV-out.")
        choice("Conversions at once", "convert_jobs",
               [(0, "1 (default)"), (2, "2"), (3, "3"), (4, "4")],
               "One conversion already spreads itself over all your CPU cores. Running more at once "
               "can be slower, especially when the files are on a hard drive.")
        gpu = media.vaapi_device()
        choice("Decode video on", "hw_decode",
               [(True, "Graphics chip, when possible (faster)"), (False, "CPU only")],
               "Found a usable graphics chip at " + gpu + "." if gpu else
               "No AMD/Intel graphics chip ffmpeg can use was found, so the CPU is used either way.")
        g.attach(Gtk.Label(label="Save converted videos in", xalign=1), 0, r, 1, 1)
        self.dir_btn = Gtk.Button(label=settings.get("converted_video_dir"))
        self.dir_btn.connect("clicked", self._pick_dir)
        g.attach(self.dir_btn, 1, r, 1, 1)
        r += 1

        header("iPod")
        choice("Videos playlist", "ipod_video_playlist",
               [(True, "Keep one up to date on the iPod"), (False, "Don't manage it")],
               "The iPod classic has no menu for plain videos, so they sit in Movies. This keeps a playlist "
               "of just them under Videos → Video Playlists → Videos. Turning it off leaves the playlist as "
               "it is; delete it yourself if you don't want it.")
        header("Library")
        self.folders = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        self._fill_folders()
        g.attach(Gtk.Label(label="Watched folders", xalign=1, yalign=0), 0, r, 1, 1)
        g.attach(self.folders, 1, r, 1, 1)
        r += 1
        close = Gtk.Button(label="Close", halign=Gtk.Align.END, css_classes=["suggested-action"])
        close.connect("clicked", lambda *a: self.destroy())
        g.attach(close, 1, r, 1, 1)
        self.set_child(g)

    def _fill_folders(self):
        while (c := self.folders.get_first_child()):
            self.folders.remove(c)
        for f in self.settings.get("watch_folders", []):
            row = Gtk.Box(spacing=6, margin_start=6, margin_end=6, margin_top=4, margin_bottom=4)
            row.append(Gtk.Label(label=f, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE))
            b = Gtk.Button(icon_name="list-remove-symbolic", css_classes=["flat"])
            b.connect("clicked", lambda *a, f=f: self._remove_folder(f))
            row.append(b)
            self.folders.append(row)
        if not self.settings.get("watch_folders"):
            self.folders.append(Gtk.Label(label="None yet — use “Add Folder to Library…”", margin_top=6,
                                          margin_bottom=6, css_classes=["dim-label"]))

    def _remove_folder(self, f):
        self.settings["watch_folders"] = [x for x in self.settings["watch_folders"] if x != f]
        self._set("watch_folders", self.settings["watch_folders"])
        self._fill_folders()

    def _pick_dir(self, *a):
        def got(paths):
            self._set("converted_video_dir", paths[0])
            self.dir_btn.set_label(paths[0])
        pick_folders(self, "Converted videos folder", got, multiple=False)

    def _set(self, k, v):
        self.settings[k] = v
        self.settings.save()
        self.on_change()


# ------------------------------------------------------------ Converter

class ConvertDialog(Gtk.Window):
    """Convert videos into iPod-ready .m4v files (optionally straight onto
    the iPod). on_start(jobs, add_to_library, add_to_ipod) with
    jobs=[(path, meta)]. Files and whole folders (searched recursively) can be
    added with the buttons or by dropping them on the window."""

    def __init__(self, parent, paths, settings, device_connected, on_start):
        super().__init__(title="Convert Video for iPod", transient_for=parent, modal=True,
                         default_width=760, default_height=600)
        self.settings, self.on_start = settings, on_start
        self.rows = []
        self.known = set()
        self.loading = 0
        hb = Gtk.HeaderBar()
        add_files = Gtk.Button(label="Add Files…", tooltip_text="Choose one or more video files")
        add_files.connect("clicked", lambda *a: pick_files(
            self, "Choose videos to convert",
            [file_filter("Video", ["video/*"], [f"*{e}" for e in media.VIDEO_EXT]),
             file_filter("All files", patterns=["*"])], self.add_paths))
        add_dirs = Gtk.Button(label="Add Folders…",
                              tooltip_text="Choose one or more folders; every video inside them "
                                           "(and their subfolders) is added")
        add_dirs.connect("clicked", lambda *a: pick_folders(self, "Choose folders of videos", self.add_paths))
        hb.pack_start(add_files)
        hb.pack_start(add_dirs)
        self.looking = 0
        look = Gtk.Button(label="Look Up Episodes",
                          tooltip_text="Fill in TV episode titles, synopses and season posters from TheTVDB")
        look.connect("clicked", lambda *a: self.lookup())
        hb.pack_end(look)
        self.set_titlebar(hb)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=16, margin_bottom=16,
                      margin_start=16, margin_end=16)
        intro = Gtk.Label(xalign=0, wrap=True, use_markup=True)
        intro.set_markup(
            "Converts to the format your <b>iPod classic</b> plays: H.264 Baseline 3.0 (or MPEG-4 Simple) "
            "video up to 640×480, stereo AAC audio, in an .m4v file. Check the details below. They're "
            "what the iPod's TV Shows and Movies menus will show. You can also drop files or folders here.")
        box.append(intro)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        self.empty = Gtk.Label(label="Add video files or folders to convert.", css_classes=["dim-label"],
                               margin_top=40, margin_bottom=40)
        self.list.set_placeholder(self.empty)
        box.append(Gtk.ScrolledWindow(child=self.list, vexpand=True, css_classes=["frame"]))
        self.count = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"])
        box.append(self.count)

        opts = Gtk.Grid(column_spacing=10, row_spacing=6)
        opts.attach(Gtk.Label(label="Format", xalign=1), 0, 0, 1, 1)
        self.codec = Gtk.DropDown.new_from_strings(list(media.VIDEO_PRESETS.values()))
        self.codec.set_selected(list(media.VIDEO_PRESETS).index(settings.get("video_codec", "h264")))
        opts.attach(self.codec, 1, 0, 1, 1)
        opts.attach(Gtk.Label(label="Quality", xalign=1), 0, 1, 1, 1)
        self.quality = Gtk.DropDown.new_from_strings(["Standard (≈600 MB/hour)", "High (≈1 GB/hour)",
                                                      "Maximum (≈1.2 GB/hour)"])
        self.quality.set_selected(["standard", "high", "max"].index(settings.get("video_quality", "high")))
        opts.attach(self.quality, 1, 1, 1, 1)
        self.to_lib = Gtk.CheckButton(label=f"Save in {settings.get('converted_video_dir')} and add to Library",
                                      active=True)
        self.to_ipod = Gtk.CheckButton(label="Put on the iPod", active=device_connected,
                                       sensitive=device_connected)
        opts.attach(self.to_lib, 2, 0, 1, 1)
        opts.attach(self.to_ipod, 2, 1, 1, 1)
        box.append(opts)

        btns = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        self.go = Gtk.Button(label="Convert", css_classes=["suggested-action"])
        cancel.connect("clicked", lambda *a: self.destroy())
        self.go.connect("clicked", self._go)
        btns.append(cancel)
        btns.append(self.go)
        box.append(btns)
        self.set_child(box)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", lambda t, v, x, y: (self.add_paths([f.get_path() for f in v.get_files()
                                                                  if f.get_path()]), True)[1])
        self.add_controller(drop)
        self._update_count()
        if paths:
            self.add_paths(paths)

    def add_paths(self, paths):
        """Add files and/or folders; reading them happens off the UI thread."""
        import threading
        self.loading += 1
        self._update_count()

        def work():
            files = [f for f in dict.fromkeys(media.media_files_in(paths, media.VIDEO_EXT)) if f not in self.known]
            found = []
            for f in files:
                try:
                    meta = media.probe(f)
                except Exception as e:  # noqa: BLE001
                    found.append((f, None, str(e)))
                    continue
                if meta["_probe"]["video"]:
                    found.append((f, meta, None))

            def key(item):
                f, m, _ = item
                if m and m.get("mediatype") == I.TVSHOW:
                    return (0, (m.get("tvshow") or "").lower(), m.get("season_nr") or 0,
                            m.get("episode_nr") or 0, f.lower())
                return (1, "", 0, 0, f.lower())
            found.sort(key=key)

            def done():
                self.loading -= 1
                new = []
                for f, meta, err in found:
                    if f in self.known:
                        continue
                    self.known.add(f)
                    if err:
                        self.list.append(Gtk.Label(label=f"{os.path.basename(f)}: {err}", xalign=0,
                                                   wrap=True, margin_start=8, margin_top=6, margin_bottom=6))
                    else:
                        self.list.append(self._row(f, meta))
                        new.append(self.rows[-1])
                if not files and not self.loading and not self.rows:
                    self.empty.set_text("No video files found there.")
                self._update_count()
                if new and self.settings.get("tvdb_auto", True):
                    self.lookup(new, quiet=True)
                return False
            GLib.idle_add(done)
        threading.Thread(target=work, daemon=True).start()

    def _update_count(self):
        n = len(self.rows)
        total = sum((r[1].get("tracklen") or 0) for r in self.rows)
        text = f"{n} video{'s' if n != 1 else ''}, {fmt_time(total)}" if n else ""
        if self.loading:
            text = (text + " · " if text else "") + "Reading files…"
        if self.looking:
            text = (text + " · " if text else "") + "Looking up episodes on TheTVDB…"
        self.count.set_text(text)
        self.go.set_sensitive(bool(n) and not self.loading and not self.looking)

    def lookup(self, entries=None, quiet=False):
        """Fill TV rows from TheTVDB in the background. quiet: say nothing if no key is set."""
        import threading
        from . import tvdb
        try:
            client = tvdb.TVDB.from_saved(self.settings.get("tvdb_lang") or "eng")
        except tvdb.TVDBError:
            if not quiet:
                TvdbDialog(self, self.settings).present()
            return
        todo = []
        for e in (entries or self.rows):
            path, meta, kind, kinds, show, season, ep, title, extra, status = e
            if kinds[kind.get_selected()] != I.TVSHOW or not show.get_text().strip():
                continue
            num = lambda w: int(w.get_text()) if w.get_text().strip().isdigit() else 0  # noqa: E731
            todo.append((e, show.get_text().strip(), num(season), num(ep), title.get_text().strip()))
            status.set_text("Looking up…")
            status.set_visible(True)
        if not todo:
            if not quiet:
                self.count.set_text("No TV episodes with a show name to look up.")
            return
        self.looking += 1
        self._update_count()

        def work():
            out = []
            for e, sh, s, n, t in todo:
                try:
                    out.append((e, client.lookup(sh, s, n, t), None))
                except tvdb.TVDBError as err:
                    out.append((e, None, str(err)))
                    if err.bad_key:
                        out += [(x[0], None, str(err)) for x in todo[len(out):]]
                        break
                except Exception as err:  # noqa: BLE001
                    out.append((e, None, f"Lookup failed: {err}"))

            def done():
                self.looking -= 1
                for e, f, err in out:
                    if e not in self.rows:
                        continue
                    path, meta, kind, kinds, show, season, ep, title, extra, status = e
                    if err:
                        status.set_text("✗ " + err)
                        status.remove_css_class("success")
                        continue
                    show.set_text(f["tvshow"])
                    season.set_text(str(f["season_nr"]))
                    ep.set_text(str(f["episode_nr"]))
                    if f.get("title"):
                        title.set_text(f["title"])
                    extra.clear()
                    extra.update(f)
                    desc = (f.get("description") or "").replace("\n", " ")
                    status.set_text("✓ TheTVDB: " + f["_matched"] + (" — " + desc[:140] + ("…" if len(desc) > 140
                                                                                          else "") if desc else ""))
                self._update_count()
                return False
            GLib.idle_add(done)
        threading.Thread(target=work, daemon=True).start()

    def _remove_row(self, row_widget, entry):
        self.rows.remove(entry)
        self.known.discard(entry[0])
        self.list.remove(row_widget.get_parent() if isinstance(row_widget.get_parent(), Gtk.ListBoxRow)
                         else row_widget)
        self._update_count()

    def _row(self, path, meta):
        v = meta["_probe"]["video"]
        a = meta["_probe"]["audio"] or {}
        reason = media.needs_conversion(meta)
        g = Gtk.Grid(column_spacing=8, row_spacing=4, margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
        name = Gtk.Label(label=os.path.basename(path), xalign=0, hexpand=True,
                         ellipsize=Pango.EllipsizeMode.MIDDLE, css_classes=["heading"])
        g.attach(name, 0, 0, 5, 1)
        rm = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Don't convert this one",
                        css_classes=["flat", "circular"], halign=Gtk.Align.END)
        g.attach(rm, 5, 0, 1, 1)
        src = f"{v.get('codec_name')} {v.get('width')}×{v.get('height')}, {a.get('codec_name', 'no audio')} · " \
              f"{fmt_time(meta['tracklen'])} · " + ("already iPod-ready (will be copied as-is)" if reason is None
                                                    else f"needs converting ({reason})")
        g.attach(Gtk.Label(label=src, xalign=0, css_classes=["dim-label", "caption"]), 0, 1, 6, 1)
        kind = Gtk.DropDown.new_from_strings(["Movie", "TV Show", "Music Video", "Video"])
        kinds = [I.MOVIE, I.TVSHOW, I.MUSICVIDEO, I.HOME_VIDEO]
        kind.set_selected(kinds.index(meta["mediatype"]) if meta["mediatype"] in kinds else 0)
        g.attach(kind, 0, 2, 1, 1)
        show = Gtk.Entry(text=meta.get("tvshow") or "", placeholder_text="Show", width_chars=16)
        season = Gtk.Entry(text=str(meta.get("season_nr") or ""), placeholder_text="Season", width_chars=4)
        ep = Gtk.Entry(text=str(meta.get("episode_nr") or ""), placeholder_text="Ep", width_chars=4)
        title = Gtk.Entry(text=meta.get("title") or "", placeholder_text="Title", hexpand=True)
        g.attach(show, 1, 2, 1, 1)
        g.attach(season, 2, 2, 1, 1)
        g.attach(ep, 3, 2, 1, 1)
        g.attach(title, 4, 2, 2, 1)
        status = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["dim-label", "caption"])
        g.attach(status, 0, 3, 6, 1)
        extra = {}

        def upd(*a):
            tv = kinds[kind.get_selected()] == I.TVSHOW
            for w in (show, season, ep):
                w.set_visible(tv)
        kind.connect("notify::selected", upd)
        upd()
        entry = (path, meta, kind, kinds, show, season, ep, title, extra, status)
        self.rows.append(entry)
        rm.connect("clicked", lambda *a: self._remove_row(g, entry))
        return g

    def _go(self, *a):
        jobs = []
        for path, meta, kind, kinds, show, season, ep, title, extra, status in self.rows:
            m = dict(meta)
            m["mediatype"] = kinds[kind.get_selected()]
            if m["mediatype"] == I.TVSHOW and extra:
                # TheTVDB details (synopsis, network, genre, year, poster); the boxes above still win
                m.update({k: v for k, v in extra.items() if k in ("description", "tvnetwork", "genre", "year",
                                                                   "_art")})
            m["title"] = title.get_text().strip() or m["title"]
            if m["mediatype"] == I.TVSHOW:
                m["tvshow"] = show.get_text().strip() or None
                m["season_nr"] = int(season.get_text()) if season.get_text().isdigit() else 0
                m["episode_nr"] = int(ep.get_text()) if ep.get_text().isdigit() else 0
                if m["season_nr"] and m["episode_nr"]:
                    m["tvepisode"] = f"S{m['season_nr']:02d}E{m['episode_nr']:02d}"
                if m["tvshow"]:
                    m["album"] = f"{m['tvshow']}, Season {m['season_nr'] or 1}"
                    m["artist"] = m["tvshow"]
            jobs.append((path, m))
        self.settings["video_codec"] = list(media.VIDEO_PRESETS)[self.codec.get_selected()]
        self.settings["video_quality"] = ["standard", "high", "max"][self.quality.get_selected()]
        self.settings.save()
        self.destroy()
        if jobs:
            self.on_start(jobs, self.to_lib.get_active(), self.to_ipod.get_active())


# ------------------------------------------------------------ Last.fm

class LastfmDialog(Gtk.Window):
    """Sign in with a Last.fm username and password, see and send queued plays."""

    def __init__(self, win):
        super().__init__(title="Last.fm", transient_for=win, modal=False, default_width=520,
                         default_height=560)
        from . import scrobble
        self.win, self.S = win, scrobble
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=18,
                      margin_start=18, margin_end=18)
        self.set_child(box)

        # account
        box.append(Gtk.Label(label="Account", xalign=0, css_classes=["heading"]))
        self.account = Gtk.Stack(vhomogeneous=False)
        box.append(self.account)

        g = Gtk.Grid(column_spacing=12, row_spacing=8)
        g.attach(Gtk.Label(label="Username", xalign=1), 0, 0, 1, 1)
        self.user_entry = Gtk.Entry(hexpand=True, text=win.settings.get("lastfm_user") or "")
        g.attach(self.user_entry, 1, 0, 1, 1)
        g.attach(Gtk.Label(label="Password", xalign=1), 0, 1, 1, 1)
        self.pw_entry = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True)
        self.pw_entry.connect("activate", lambda *a: self._sign_in())
        self.user_entry.connect("activate", lambda *a: self.pw_entry.grab_focus())
        g.attach(self.pw_entry, 1, 1, 1, 1)
        self.sign_in_btn = Gtk.Button(label="Sign In", halign=Gtk.Align.END, css_classes=["suggested-action"])
        self.sign_in_btn.connect("clicked", lambda *a: self._sign_in())
        g.attach(self.sign_in_btn, 1, 2, 1, 1)
        self.login_msg = Gtk.Label(xalign=0, wrap=True, css_classes=["caption"])
        g.attach(self.login_msg, 1, 3, 1, 1)
        self.account.add_named(g, "out")

        row = Gtk.Box(spacing=12)
        self.who = Gtk.Label(xalign=0, hexpand=True)
        row.append(self.who)
        out = Gtk.Button(label="Sign Out", valign=Gtk.Align.CENTER)
        out.connect("clicked", lambda *a: self._sign_out())
        row.append(out)
        self.account.add_named(row, "in")

        # options
        box.append(Gtk.Label(label="Scrobbling", xalign=0, css_classes=["heading"], margin_top=6))
        for key, text in (("lastfm_auto_send", "Send iPod plays as soon as the iPod connects"),
                          ("lastfm_scrobble_local", "Scrobble songs played in Orchard")):
            cb = Gtk.CheckButton(label=text, active=bool(win.settings.get(key)))
            cb.connect("toggled", lambda b, k=key: self._set(k, b.get_active()))
            box.append(cb)

        # queue
        head = Gtk.Box(spacing=8, margin_top=6)
        self.q_title = Gtk.Label(xalign=0, hexpand=True, css_classes=["heading"])
        head.append(self.q_title)
        self.discard_btn = Gtk.Button(label="Discard…")
        self.discard_btn.connect("clicked", lambda *a: self._discard())
        head.append(self.discard_btn)
        self.send_btn = Gtk.Button(label="Send Now", css_classes=["suggested-action"])
        self.send_btn.connect("clicked", lambda *a: self._send())
        head.append(self.send_btn)
        box.append(head)
        self.plays = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        sw = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=160)
        sw.set_child(self.plays)
        box.append(sw)
        self.result = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label", "caption"])
        box.append(self.result)
        box.append(Gtk.Label(
            label="The iPod remembers how many times each song was played since the last sync and when it "
                  "was last played; repeat plays are placed back to back before that time. Last.fm may "
                  "ignore plays more than two weeks old.",
            xalign=0, wrap=True, max_width_chars=60, css_classes=["dim-label", "caption"]))

        close = Gtk.Button(label="Close", halign=Gtk.Align.END)
        close.connect("clicked", lambda *a: self.close())
        box.append(close)

        win.scrobble_listeners.append(self.refresh)
        self.connect("close-request", lambda *a: (self._unlisten(), False)[1])
        self.refresh()

    def _unlisten(self):
        if self.refresh in self.win.scrobble_listeners:
            self.win.scrobble_listeners.remove(self.refresh)

    def _set(self, key, value):
        self.win.settings[key] = value
        self.win.settings.save()

    def refresh(self):
        user, pw = self.win.lastfm_credentials()
        signed_in = bool(user and pw)
        self.account.set_visible_child_name("in" if signed_in else "out")
        self.who.set_markup(f"Signed in as <b>{GLib.markup_escape_text(user)}</b>" if signed_in else "")
        q = self.win.scrobbles
        with q.lock:
            pending = list(q.pending)
            last = q.last_result
        n = len(pending)
        self.q_title.set_text(f"{n} play{'s' if n != 1 else ''} waiting" if n else "No plays waiting")
        self.send_btn.set_sensitive(bool(n) and signed_in and not getattr(self.win, "_scrobbling", False))
        self.discard_btn.set_sensitive(bool(n))
        while (c := self.plays.get_first_child()):
            self.plays.remove(c)
        for p in reversed(pending[-300:]):
            r = Gtk.Box(spacing=10, margin_top=4, margin_bottom=4, margin_start=8, margin_end=8)
            r.append(Gtk.Image(icon_name="multimedia-player-symbolic" if p.get("src") == "ipod"
                               else "audio-x-generic-symbolic",
                               tooltip_text="Played on the iPod" if p.get("src") == "ipod" else "Played in Orchard"))
            lbl = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
            lbl.set_markup(f"{GLib.markup_escape_text(p['title'])} "
                           f"<span alpha='60%'>— {GLib.markup_escape_text(p['artist'])}</span>")
            r.append(lbl)
            r.append(Gtk.Label(label=GLib.DateTime.new_from_unix_local(p["ts"]).format("%b %-d, %H:%M"),
                               css_classes=["dim-label", "caption"]))
            self.plays.append(r)
        if last:
            when = GLib.DateTime.new_from_unix_local(last["when"]).format("%b %-d, %H:%M")
            self.result.set_text(f"Last send ({when}): {last['text']}")

    def _sign_in(self):
        user, pw = self.user_entry.get_text().strip(), self.pw_entry.get_text()
        if not user or not pw:
            self.login_msg.set_text("Enter your Last.fm username and password.")
            return
        self.sign_in_btn.set_sensitive(False)
        self.login_msg.set_text("Checking with Last.fm…")

        def work():
            try:
                h = self.S.verify_login(user, pw)
                err = None
            except self.S.ScrobbleError as e:
                h, err = None, str(e)

            def done():
                self.sign_in_btn.set_sensitive(True)
                if err:
                    self.login_msg.set_text(err)
                    return
                old = self.win.settings.get("lastfm_user")
                if old and old != user:
                    self.S.forget_password(old)
                self.S.save_password_hash(user, h)
                self.win.scrobbles.session = None
                self._set("lastfm_user", user)
                self.pw_entry.set_text("")
                self.login_msg.set_text("")
                self.refresh()
            GLib.idle_add(lambda: (done(), False)[1])
        import threading
        threading.Thread(target=work, daemon=True).start()

    def _sign_out(self):
        user = self.win.settings.get("lastfm_user")
        if user:
            self.S.forget_password(user)
        self.win.scrobbles.session = None
        self.refresh()

    def _send(self):
        self.send_btn.set_sensitive(False)
        self.result.set_text("Sending…")
        self.win.send_scrobbles(quiet=False)

    def _discard(self):
        n = len(self.win.scrobbles)
        confirm(self, f"Discard {n} play{'s' if n != 1 else ''}?",
                "They won't be sent to Last.fm. This can't be undone.", "Discard",
                lambda: (self.win.scrobbles.discard(), self.refresh()), destructive=True)


# ------------------------------------------------------------ TheTVDB

class TvdbDialog(Gtk.Window):
    """Enter (and test) a TheTVDB API key; choose whether to look episodes up automatically."""

    def __init__(self, win, settings):
        super().__init__(title="TheTVDB", transient_for=win, modal=True, default_width=520)
        from . import tvdb
        self.T, self.settings = tvdb, settings
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=18,
                      margin_start=18, margin_end=18)
        self.set_child(box)
        intro = Gtk.Label(xalign=0, wrap=True, use_markup=True, max_width_chars=60)
        intro.set_markup(
            "Orchard can fill in TV episodes from <a href=\"https://thetvdb.com\">TheTVDB</a>: the show's "
            "proper name, episode titles, synopses, network, genre, air year and the season poster as "
            "artwork.\n\nIt needs your own API key. Sign in at thetvdb.com, then get a key from "
            "<a href=\"https://thetvdb.com/api-information\">thetvdb.com/api-information</a>. "
            "Some keys also need your subscriber PIN.")
        box.append(intro)
        key, pin = tvdb.load_credentials()
        g = Gtk.Grid(column_spacing=12, row_spacing=8)
        g.attach(Gtk.Label(label="API key", xalign=1), 0, 0, 1, 1)
        self.key = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True, text=key or "")
        g.attach(self.key, 1, 0, 1, 1)
        g.attach(Gtk.Label(label="PIN", xalign=1), 0, 1, 1, 1)
        self.pin = Gtk.Entry(hexpand=True, text=pin or "", placeholder_text="Only if your key needs one")
        g.attach(self.pin, 1, 1, 1, 1)
        box.append(g)
        self.msg = Gtk.Label(xalign=0, wrap=True, css_classes=["caption"])
        self.msg.set_text("A key is saved." if key else "")
        box.append(self.msg)
        auto = Gtk.CheckButton(label="Look up TV episodes automatically in Convert Video for iPod",
                               active=bool(settings.get("tvdb_auto", True)))
        auto.connect("toggled", lambda b: self._set("tvdb_auto", b.get_active()))
        box.append(auto)
        hint = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label", "caption"], max_width_chars=60,
                         label="For episodes already in your library or on the iPod, select them, right-click "
                               "and choose Get Episode Info from TheTVDB.")
        box.append(hint)
        btns = Gtk.Box(spacing=8, margin_top=6)
        forget = Gtk.Button(label="Forget Key")
        forget.connect("clicked", lambda *a: self._forget())
        btns.append(forget)
        btns.append(Gtk.Box(hexpand=True))
        close = Gtk.Button(label="Close")
        close.connect("clicked", lambda *a: self.destroy())
        btns.append(close)
        self.save_btn = Gtk.Button(label="Save and Test", css_classes=["suggested-action"])
        self.save_btn.connect("clicked", lambda *a: self._save())
        self.key.connect("activate", lambda *a: self._save())
        btns.append(self.save_btn)
        box.append(btns)
        credit = Gtk.Label(xalign=0, wrap=True, use_markup=True, css_classes=["dim-label", "caption"])
        credit.set_markup("Metadata and artwork provided by <a href=\"https://thetvdb.com\">TheTVDB</a>. "
                          "Please consider adding missing information or subscribing.")
        box.append(credit)

    def _set(self, k, v):
        self.settings[k] = v
        self.settings.save()

    def _forget(self):
        self.T.forget_credentials()
        self.key.set_text("")
        self.pin.set_text("")
        self.msg.set_text("Key removed.")

    def _save(self):
        import threading
        key, pin = self.key.get_text().strip(), self.pin.get_text().strip()
        if not key:
            self.msg.set_text("Paste your API key first.")
            return
        self.save_btn.set_sensitive(False)
        self.msg.set_text("Checking with TheTVDB…")

        def work():
            err = None
            try:
                self.T.TVDB(key, pin).login(force=True)
            except self.T.TVDBError as e:
                err = str(e)

            def done():
                self.save_btn.set_sensitive(True)
                if err:
                    self.msg.set_text(err)
                else:
                    self.T.save_credentials(key, pin)
                    self.msg.set_text("✓ Key works and is saved.")
                return False
            GLib.idle_add(done)
        threading.Thread(target=work, daemon=True).start()
