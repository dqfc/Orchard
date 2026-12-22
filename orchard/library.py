"""The local (computer-side) library: a JSON index of media files on disk,
plus settings and an artwork cache."""
import hashlib
import json
import os
import threading

from . import media

from .osdeps import CACHE_DIR as CACHE, CONFIG_DIR as CONFIG, DATA_DIR as DATA, videos_dir  # noqa: E402
ART_CACHE = os.path.join(CACHE, "art")
for _d in (DATA, CONFIG, ART_CACHE):
    os.makedirs(_d, exist_ok=True)

DEFAULT_SETTINGS = {
    "lossless_target": "alac",     # alac | aac
    "aac_bitrate": 256,
    "video_codec": "h264",         # h264 | mpeg4
    "video_quality": "high",       # standard | high | max
    "converted_video_dir": videos_dir(),
    "convert_jobs": 0,             # video conversions at once; 0 = automatic
    "hw_decode": True,
    "ipod_video_playlist": True,
    "tvdb_auto": True,             # look up TV episodes on TheTVDB when adding them to the converter
    "tvdb_lang": "eng",   # keep a "Videos" playlist of plain videos on the iPod             # let an AMD/Intel graphics chip decode and resize video
    "watch_folders": [],
    "volume": 0.8,
    "lastfm_user": "",             # password hash lives in the keyring (see scrobble.py)
    "lastfm_auto_send": True,      # send iPod plays as soon as the iPod connects
    "lastfm_scrobble_local": True, # also scrobble songs played in Orchard
}


class Settings(dict):
    path = os.path.join(CONFIG, "settings.json")

    def __init__(self):
        super().__init__(DEFAULT_SETTINGS)
        try:
            with open(self.path) as f:
                self.update(json.load(f))
        except (OSError, ValueError):
            pass

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self, f, indent=2)
        os.replace(tmp, self.path)


def track_key(path):
    return hashlib.sha1(os.path.abspath(path).encode()).hexdigest()[:16]


def album_key(meta):
    # "_aa": album artist worked out for albums with featured artists (see albums.py)
    return ((meta.get("albumartist") or meta.get("_aa") or meta.get("artist") or "").lower().strip(),
            (meta.get("album") or "").lower().strip())


class Library:
    path = os.path.join(DATA, "library.json")

    def __init__(self):
        self.lock = threading.RLock()
        self.tracks = {}          # key → meta dict (with 'path' and '_probe')
        self.playlists = []       # [{name, tracks: [keys]}]
        try:
            with open(self.path) as f:
                d = json.load(f)
            self.tracks = d.get("tracks", {})
            self.playlists = d.get("playlists", [])
        except (OSError, ValueError):
            pass
        self.refresh_album_artists()

    def refresh_album_artists(self):
        """Work out album artists for albums whose tracks credit featured artists, so
        "Artist" and "Artist, Guest" tracks show as one album."""
        from .albums import guess_album_artists
        with self.lock:
            for t in self.tracks.values():
                t.pop("_aa", None)
            for k, name in guess_album_artists(list(self.tracks.values()), key=lambda t: t["key"]).items():
                self.tracks[k]["_aa"] = name

    def save(self):
        with self.lock:
            data = json.dumps({"tracks": self.tracks, "playlists": self.playlists})
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            f.write(data)
        os.replace(tmp, self.path)

    def add_file(self, path):
        """Probe and add (or refresh) one file. Returns the key."""
        path = os.path.abspath(path)
        key = track_key(path)
        meta = media.probe(path)
        meta["path"] = path
        meta["key"] = key
        meta["mtime"] = os.path.getmtime(path)
        meta["time_added"] = int(os.path.getmtime(path))
        with self.lock:
            old = self.tracks.get(key)
            if old:  # keep edits the user made
                for k in old.get("_edited", []):
                    meta[k] = old[k]
                meta["_edited"] = old.get("_edited", [])
                meta["rating"] = old.get("rating", 0)
                meta["playcount"] = old.get("playcount", 0)
                meta["time_added"] = old.get("time_added", meta["time_added"])
            self.tracks[key] = meta
        return key

    def remove(self, keys):
        with self.lock:
            for k in keys:
                self.tracks.pop(k, None)
                art = os.path.join(ART_CACHE, k + ".jpg")
                if os.path.exists(art):
                    os.unlink(art)
            for p in self.playlists:
                p["tracks"] = [t for t in p["tracks"] if t not in keys]

    def edit(self, key, changes):
        with self.lock:
            t = self.tracks[key]
            t.update(changes)
            t["_edited"] = sorted(set(t.get("_edited", [])) | set(changes))

    def prune_missing(self):
        with self.lock:
            gone = [k for k, t in self.tracks.items() if not os.path.exists(t["path"])]
        self.remove(gone)
        return len(gone)

    # ------------------------------------------------------------- artwork
    def artwork(self, key):
        """JPEG bytes for a track (cached on disk), or None. Tracks on the same
        album share one image so the iPod shows consistent art."""
        p = os.path.join(ART_CACHE, key + ".jpg")
        if os.path.exists(p):
            with open(p, "rb") as f:
                data = f.read()
            return data or None
        with self.lock:
            meta = dict(self.tracks.get(key) or {})
        if not meta:
            return None
        data = None
        if not meta["_probe"].get("video") and meta.get("album"):
            ak = album_key(meta)
            with self.lock:
                sibs = [k for k, t in self.tracks.items() if k != key and album_key(t) == ak]
            for s in sibs:
                sp = os.path.join(ART_CACHE, s + ".jpg")
                if os.path.exists(sp) and os.path.getsize(sp):
                    with open(sp, "rb") as f:
                        data = f.read()
                    break
        if data is None:
            try:
                data = media.extract_artwork(meta["path"], meta)
            except Exception:
                data = None
        with open(p, "wb") as f:
            f.write(data or b"")
        return data

    def art_path(self, key):
        p = os.path.join(ART_CACHE, key + ".jpg")
        if not os.path.exists(p):
            self.artwork(key)
        return p if os.path.exists(p) and os.path.getsize(p) else None

    def set_artwork(self, key, data):
        p = os.path.join(ART_CACHE, key + ".jpg")
        with open(p, "wb") as f:
            f.write(data or b"")
