"""ctypes bindings for native/libipodshim.so (a thin layer over libgpod)."""
import ctypes as C
import json
import os
import plistlib
import shutil
import subprocess

from . import osdeps

_LIB_PATH = osdeps.shim_path()


def _build_if_needed():
    """Running from source: build the C layer on first run (and after ipodshim.c changes)."""
    if osdeps.FROZEN:
        return
    src = os.path.join(os.path.dirname(_LIB_PATH), "ipodshim.c")
    if not os.path.exists(_LIB_PATH) or (os.path.exists(src) and os.path.getmtime(src) > os.path.getmtime(_LIB_PATH)):
        subprocess.run(["make", "-C", os.path.dirname(_LIB_PATH)], check=True)


_build_if_needed()
if osdeps.IS_WIN:
    for _d in {os.path.dirname(_LIB_PATH), osdeps.BUNDLE or ""}:
        if _d and os.path.isdir(_d):
            os.add_dll_directory(_d)
_lib = C.CDLL(_LIB_PATH)

_vp, _cp, _u64, _i64, _int = C.c_void_p, C.c_char_p, C.c_uint64, C.c_int64, C.c_int


def _sig(name, res, *args):
    f = getattr(_lib, name)
    f.restype = res
    f.argtypes = list(args)
    return f


_sig("ip_last_error", _cp)
_sig("ip_free", None, _vp)
_sig("ip_open", _vp, _cp)
_sig("ip_close", None, _vp)
_sig("ip_write", _int, _vp)
_sig("ip_init", _int, _cp, _cp)
_sig("ip_info_json", _vp, _vp)
_sig("ip_tracks_json", _vp, _vp)
_sig("ip_playlists_json", _vp, _vp)
_sig("ip_track_new", _vp)
_sig("ip_track_discard", None, _vp)
_sig("ip_track_set_str", _int, _vp, _cp, _cp)
_sig("ip_track_set_int", _int, _vp, _cp, _i64)
_sig("ip_track_set_art", _int, _vp, _cp, C.c_size_t)
_sig("ip_track_add", _vp, _vp, _vp, _cp)
_sig("ip_track_update_str", _int, _vp, _u64, _cp, _cp)
_sig("ip_track_update_int", _int, _vp, _u64, _cp, _i64)
_sig("ip_track_update_art", _int, _vp, _u64, _cp, C.c_size_t)
_sig("ip_track_filename", _vp, _vp, _u64)
_sig("ip_track_remove", _int, _vp, _u64, _int)
_sig("ip_track_art_png", _int, _vp, _u64, _int, _cp)
_sig("ip_playlist_create", _vp, _vp, _cp)
_sig("ip_playlist_rename", _int, _vp, _u64, _cp)
_sig("ip_playlist_delete", _int, _vp, _u64)
_sig("ip_playlist_add_track", _int, _vp, _u64, _u64)
_sig("ip_playlist_remove_track", _int, _vp, _u64, _u64)
_sig("ip_playlist_set_order", _int, _vp, _u64, C.POINTER(_u64), _int)
_sig("ph_open", _vp, _cp)
_sig("ph_close", None, _vp)
_sig("ph_write", _int, _vp)
_sig("ph_json", _vp, _vp)
_sig("ph_add", _int, _vp, _cp, _cp)
_sig("ph_remove", _int, _vp, _cp, C.c_uint32)
_sig("ph_album_delete", _int, _vp, _cp, _int)
_sig("ph_photo_png", _int, _vp, C.c_uint32, _int, _int, _cp)


class IPodError(Exception):
    pass


def _err():
    return IPodError(_lib.ip_last_error().decode("utf-8", "replace"))


def _take_str(ptr):
    if not ptr:
        raise _err()
    try:
        return C.string_at(ptr).decode("utf-8", "replace")
    finally:
        _lib.ip_free(ptr)


def _b(s):
    return None if s is None else str(s).encode("utf-8")


def _ok(rc):
    if not rc:
        raise _err()


# Media types, as the iPod understands them
AUDIO, MOVIE, PODCAST, AUDIOBOOK, MUSICVIDEO, TVSHOW = 1, 2, 4, 8, 32, 64
VIDEO_PODCAST = MOVIE | PODCAST
ITUNES_U = 1 << 21
VOICE_MEMO = 1 << 20
# Orchard's own kind for plain videos (iTunes called them "Home Videos"). The iPod classic has
# no menu for them, so on the iPod they're stored as Movies, marked in the otherwise unused
# (for movies) category field, and turned back into HOME_VIDEO whenever tracks are read.
HOME_VIDEO = 1 << 13
HOME_VIDEO_TAG = "Home Video"


def _to_device(fields):
    f = dict(fields)
    mt = f.get("mediatype")
    if mt is None:
        return f
    mt = int(mt)
    if mt & HOME_VIDEO:
        f["mediatype"] = (mt & ~HOME_VIDEO) | MOVIE
        f["category"] = HOME_VIDEO_TAG
    elif not mt & PODCAST and "category" not in f:
        f["category"] = ""   # changing a Video into another kind drops the marker
    return f


def _from_device(t):
    mt = int(t.get("mediatype") or 0)
    if t.get("category") == HOME_VIDEO_TAG and mt & MOVIE and not mt & (PODCAST | TVSHOW | MUSICVIDEO):
        t["mediatype"] = (mt & ~MOVIE) | HOME_VIDEO
    return t

STR_FIELDS = {
    "title", "album", "artist", "genre", "filetype", "comment", "category", "composer",
    "grouping", "description", "podcasturl", "podcastrss", "subtitle", "tvshow",
    "tvepisode", "tvnetwork", "albumartist", "keywords", "sort_artist", "sort_title",
    "sort_album", "sort_albumartist", "sort_composer", "sort_tvshow",
}


def find_ipods():
    """Return mountpoints of mounted iPods (folders containing iPod_Control)."""
    return osdeps.find_ipods()


def find_unmounted_ipods():
    """Block devices that look like an iPod's data partition but aren't mounted (Linux;
    macOS and Windows mount the iPod by themselves)."""
    if not osdeps.IS_LINUX:
        return []
    try:
        out = subprocess.run(["lsblk", "-J", "-o", "NAME,PATH,MODEL,VENDOR,FSTYPE,MOUNTPOINT,LABEL"],
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    res = []
    for dev in json.loads(out).get("blockdevices", []):
        if "ipod" not in (dev.get("model") or "").lower():
            continue
        for part in dev.get("children") or []:
            if part.get("fstype") in ("vfat", "hfsplus") and not part.get("mountpoint"):
                res.append(part["path"])
    return res


def mount(devpath):
    out = subprocess.run(["udisksctl", "mount", "-b", devpath], capture_output=True, text=True)
    if out.returncode != 0:
        raise IPodError(out.stderr.strip() or "mount failed")


def eject(mountpoint):
    err = osdeps.eject(mountpoint)
    if err:
        raise IPodError(err)


def read_sysinfo_extended(mountpoint):
    p = os.path.join(mountpoint, "iPod_Control", "Device", "SysInfoExtended")
    try:
        with open(p, "rb") as f:
            raw = f.read()
        # iPod plists sometimes use <array> with <key> children, which plistlib rejects.
        raw = raw.replace(b"<key>ImageSpecifications</key>\n<array>", b"<key>ImageSpecifications</key>\n<dict>")
        try:
            return plistlib.loads(raw)
        except Exception:
            import re
            out = {}
            for k, v in re.findall(rb"<key>([^<]+)</key>\s*<(?:string|integer)>([^<]*)<", raw):
                out.setdefault(k.decode(), v.decode())
            return out
    except OSError:
        return {}


# Apple order numbers → friendly description (the models that can show up here)
MODEL_NAMES = {
    "C293": "iPod classic 160GB (7th gen, late 2009) — Silver",
    "C297": "iPod classic 160GB (7th gen, late 2009) — Black",
    "B562": "iPod classic 120GB (6th gen, 2008) — Silver",
    "B565": "iPod classic 120GB (6th gen, 2008) — Black",
    "B029": "iPod classic 80GB (6th gen, 2007) — Silver",
    "B147": "iPod classic 80GB (6th gen, 2007) — Black",
    "B145": "iPod classic 160GB (6th gen, 2007) — Silver",
    "B150": "iPod classic 160GB (6th gen, 2007) — Black",
}


class IPod:
    """An open iPod database. Not thread-safe: use from one thread at a time."""

    def __init__(self, mountpoint):
        self.mountpoint = mountpoint
        osdeps.ensure_firewire_guid(mountpoint)
        self._h = _lib.ip_open(_b(mountpoint))
        if not self._h:
            raise _err()
        self._ph = None
        self.dirty = False
        self.photos_dirty = False

    # ---------------------------------------------------------------- basics
    def close(self):
        if self._ph:
            _lib.ph_close(self._ph)
            self._ph = None
        if self._h:
            _lib.ip_close(self._h)
            self._h = None

    def info(self):
        d = json.loads(_take_str(_lib.ip_info_json(self._h)))
        num = (d.get("model_num_str") or "")[1:] or (d.get("model_number") or "")
        d["friendly_model"] = MODEL_NAMES.get(num, f"iPod {d.get('generation', '')} ({num})")
        try:
            st = os.statvfs(self.mountpoint)
            d["capacity_bytes"] = st.f_blocks * st.f_frsize
            d["free_bytes"] = st.f_bavail * st.f_frsize
        except OSError:
            d["capacity_bytes"] = d["free_bytes"] = 0
        ext = read_sysinfo_extended(self.mountpoint)
        d["firmware"] = ext.get("VisibleBuildID", "")
        d["serial"] = ext.get("SerialNumber", "")
        d["max_tracks"] = int(ext.get("MaxTracks", 65534) or 65534)
        d["max_file_gb"] = int(ext.get("MaxFileSizeInGB", 4) or 4)
        return d

    def write(self):
        _ok(_lib.ip_write(self._h))
        if self._ph and self.photos_dirty:
            _ok(_lib.ph_write(self._ph))
            self.photos_dirty = False
        self.dirty = False

    # ---------------------------------------------------------------- tracks
    def tracks(self):
        return [_from_device(t) for t in json.loads(_take_str(_lib.ip_tracks_json(self._h)))]

    def add_track(self, srcfile, meta, artwork=None):
        """meta: dict of libgpod field → value. Returns the new dbid (int)."""
        t = _lib.ip_track_new()
        meta = _to_device(meta)
        try:
            for k, v in meta.items():
                if v is None:
                    continue
                if k in STR_FIELDS:
                    _ok(_lib.ip_track_set_str(t, _b(k), _b(v)))
                else:
                    _ok(_lib.ip_track_set_int(t, _b(k), int(v)))
            if artwork:
                if not _lib.ip_track_set_art(t, artwork, len(artwork)):
                    pass  # unusable image: add the track anyway, without art
        except Exception:
            _lib.ip_track_discard(t)
            raise
        dbid = int(_take_str(_lib.ip_track_add(self._h, t, _b(srcfile))))
        self.dirty = True
        return dbid

    def update_track(self, dbid, changes):
        for k, v in _to_device(changes).items():
            if k in STR_FIELDS:
                _ok(_lib.ip_track_update_str(self._h, int(dbid), _b(k), _b(v or "")))
            else:
                _ok(_lib.ip_track_update_int(self._h, int(dbid), _b(k), int(v or 0)))
        self.dirty = True

    def set_artwork(self, dbid, data):
        data = data or b""
        _ok(_lib.ip_track_update_art(self._h, int(dbid), data, len(data)))
        self.dirty = True

    def track_path(self, dbid):
        return _take_str(_lib.ip_track_filename(self._h, int(dbid)))

    def remove_track(self, dbid, delete_file=True):
        _ok(_lib.ip_track_remove(self._h, int(dbid), 1 if delete_file else 0))
        self.dirty = True

    def artwork_png(self, dbid, size, outpath):
        return bool(_lib.ip_track_art_png(self._h, int(dbid), size, _b(outpath)))

    # ------------------------------------------------------------- playlists
    def playlists(self):
        pls = json.loads(_take_str(_lib.ip_playlists_json(self._h)))
        for p in pls:
            p["id"] = int(p["id"])
            p["tracks"] = [int(x) for x in p["tracks"]]
        return pls

    def create_playlist(self, name):
        self.dirty = True
        return int(_take_str(_lib.ip_playlist_create(self._h, _b(name))))

    def rename_playlist(self, plid, name):
        _ok(_lib.ip_playlist_rename(self._h, plid, _b(name)))
        self.dirty = True

    def delete_playlist(self, plid):
        _ok(_lib.ip_playlist_delete(self._h, plid))
        self.dirty = True

    def playlist_add(self, plid, dbid):
        _ok(_lib.ip_playlist_add_track(self._h, plid, int(dbid)))
        self.dirty = True

    def playlist_remove(self, plid, dbid):
        _ok(_lib.ip_playlist_remove_track(self._h, plid, int(dbid)))
        self.dirty = True

    def playlist_set_order(self, plid, dbids):
        arr = (_u64 * len(dbids))(*[int(x) for x in dbids])
        _ok(_lib.ip_playlist_set_order(self._h, plid, arr, len(dbids)))
        self.dirty = True

    # ---------------------------------------------------------------- photos
    def _photos(self):
        if not self._ph:
            self._ph = _lib.ph_open(_b(self.mountpoint))
            if not self._ph:
                raise _err()
        return self._ph

    def photo_albums(self):
        return json.loads(_take_str(_lib.ph_json(self._photos())))

    def add_photo(self, path, album):
        _ok(_lib.ph_add(self._photos(), _b(album), _b(path)))
        self.photos_dirty = True

    def remove_photo(self, photo_id, album=None):
        _ok(_lib.ph_remove(self._photos(), _b(album), photo_id))
        self.photos_dirty = True

    def delete_photo_album(self, album, remove_photos=True):
        _ok(_lib.ph_album_delete(self._photos(), _b(album), 1 if remove_photos else 0))
        self.photos_dirty = True

    def photo_png(self, photo_id, w, h, outpath):
        return bool(_lib.ph_photo_png(self._photos(), photo_id, w, h, _b(outpath)))

    # ---------------------------------------------------------- extras (files)
    EXTRA_DIRS = {"notes": "Notes", "contacts": "Contacts", "calendars": "Calendars",
                  "recordings": "Recordings"}

    def extras(self, kind):
        d = os.path.join(self.mountpoint, self.EXTRA_DIRS[kind])
        if not os.path.isdir(d):
            return []
        return sorted(os.path.join(d, f) for f in os.listdir(d) if not f.startswith("."))

    def add_extra(self, kind, path):
        d = os.path.join(self.mountpoint, self.EXTRA_DIRS[kind])
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, os.path.basename(path))
        if os.path.isdir(path):
            shutil.copytree(path, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(path, dst)
        return dst


def erase_media(mountpoint, name):
    """Delete every song/video and the music & artwork databases, then write a
    brand new empty database. Leaves SysInfo, Notes, Contacts, Calendars,
    Recordings, Photos and game data alone."""
    ctl = os.path.join(mountpoint, "iPod_Control")
    removed = 0
    music = os.path.join(ctl, "Music")
    if os.path.isdir(music):
        for sub in os.listdir(music):
            sp = os.path.join(music, sub)
            if os.path.isdir(sp) and sub.upper().startswith("F"):
                for f in os.listdir(sp):
                    fp = os.path.join(sp, f)
                    if os.path.isfile(fp):
                        os.unlink(fp)
                        removed += 1
    art = os.path.join(ctl, "Artwork")
    if os.path.isdir(art):
        for f in os.listdir(art):
            fp = os.path.join(art, f)
            if os.path.isfile(fp):
                os.unlink(fp)
    itunes = os.path.join(ctl, "iTunes")
    for f in ("iTunesDB", "iTunesCDB", "iTunesSD", "Play Counts", "Play Counts.bak", "OTGPlaylistInfo",
              "iTunesControl", "iTunesPrefs", "iTunesPrefs.plist", "Rentals.plist", "Extras.itdb"):
        fp = os.path.join(itunes, f)
        if os.path.isfile(fp):
            os.unlink(fp)
    pc = os.path.join(ctl, "Device", "PlayCounts")
    if os.path.isfile(pc):
        os.unlink(pc)
    _ok(_lib.ip_init(_b(mountpoint), _b(name)))
    if hasattr(os, "sync"):
        os.sync()
    return removed
