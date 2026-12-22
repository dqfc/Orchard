"""A connected iPod, driven from one worker thread so libgpod is never used
concurrently. The UI submits jobs and receives snapshots/progress through a
dispatch function (GLib.idle_add)."""
import concurrent.futures
import os
import queue
import sys
import threading
import time
import traceback

from . import ipod as I
from . import media
from .albums import base_title, fix_ipod_album_artists, primary_artist
from .library import CACHE, album_key

INT_FIELDS = {"size", "tracklen", "cd_nr", "cds", "track_nr", "tracks", "bitrate", "samplerate", "year",
              "rating", "playcount", "compilation", "mediatype", "season_nr", "episode_nr", "movie_flag",
              "remember_playback_position", "skip_when_shuffling", "mark_unplayed", "flag4", "type1",
              "type2", "bpm", "bookmark_time", "explicit_flag"}
WRITE_EVERY = 40   # tracks between database checkpoints during big syncs
VIDEO_PLAYLIST = "Videos"


def find_video_playlist(tracks, playlists):
    """(playlist, is_users) for the auto-kept "Videos" playlist. A playlist with that
    name holding anything but videos is someone's own and is never touched."""
    kinds = {int(t["dbid"]): int(t.get("mediatype") or 0) for t in tracks}
    named = [p for p in playlists if p["name"] == VIDEO_PLAYLIST
             and not (p.get("is_mpl") or p.get("is_podcasts") or p.get("is_smart"))]
    for p in named:
        if all(media.is_video_kind(kinds.get(int(d), 0)) for d in p["tracks"]):
            return p, False
    return None, bool(named)


def sync_video_playlist(ip):
    """Make the iPod's "Videos" playlist (Videos → Video Playlists → Videos on the iPod)
    hold exactly the plain videos, in title order; drop it when there are none.
    Returns True if it changed anything."""
    tracks = ip.tracks()
    pl, users = find_video_playlist(tracks, ip.playlists())
    if users:
        return False
    vids = [t for t in tracks if int(t.get("mediatype") or 0) & I.HOME_VIDEO]
    want = [int(t["dbid"]) for t in sorted(vids, key=lambda t: ((t.get("title") or "").lower(), int(t["dbid"])))]
    if not want:
        if pl:
            ip.delete_playlist(pl["id"])
            return True
        return False
    cur = [int(d) for d in pl["tracks"]] if pl else []
    if pl and cur == want:
        return False
    plid = pl["id"] if pl else ip.create_playlist(VIDEO_PLAYLIST)
    for d in set(cur) - set(want):
        ip.playlist_remove(plid, d)
    for d in want:
        if d not in cur:
            ip.playlist_add(plid, d)
    ip.playlist_set_order(plid, want)
    return True


def to_ipod_fields(meta):
    f = media.ipod_fields(meta)
    return {k: v for k, v in f.items() if k in I.STR_FIELDS or k in INT_FIELDS}


class JobContext:
    def __init__(self, dev, title):
        self.dev, self.title = dev, title
        self.cancel = threading.Event()

    def progress(self, frac, text=None):
        self.dev._emit("progress", self.title, frac, text)

    def check(self):
        if self.cancel.is_set():
            raise media.Cancelled()


class Device:
    def __init__(self, mountpoint, settings, dispatch, listener, scrobbles=None):
        """listener(event, *args) is called on the UI thread for:
        'changed' (snapshot), 'progress' (title, frac, text), 'idle', 'error' (msg),
        'art' (dbid, path), 'gone'."""
        self.mountpoint = mountpoint
        self.settings = settings
        self.dispatch = dispatch
        self.listener = listener
        self.ipod = I.IPod(mountpoint)
        self.info = self.ipod.info()
        self.art_dir = os.path.join(CACHE, "ipod-art", self.info.get("serial") or "ipod")
        os.makedirs(self.art_dir, exist_ok=True)
        self.snapshot = self._take_snapshot()
        # The iPod's "Play Counts" file is only readable until the next database
        # write, so copy the plays out for Last.fm before any job can run.
        self.new_plays = 0
        if scrobbles is not None:
            self.new_plays = scrobbles.record_ipod_plays(self.info.get("serial") or mountpoint,
                                                         self.snapshot["tracks"])
        self.jobs = queue.Queue()
        self.art_requests = queue.Queue()
        self.current = None
        self.pending = 0
        self.closed = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        # bring album artists and the Videos playlist up to date (those checks run after
        # every job; this one does nothing else)
        self.submit("Checking iPod", lambda ip, ctx: None)

    # ------------------------------------------------------------ plumbing
    def _emit(self, *args):
        self.dispatch(lambda: (self.listener(*args), False)[1])

    def _take_snapshot(self):
        tracks = self.ipod.tracks()
        for t in tracks:
            t["dbid"] = int(t["dbid"])
            t["path"] = os.path.join(self.mountpoint, *(t.get("ipod_path") or "").split(":")) \
                if t.get("ipod_path") else None
        self.info = self.ipod.info()
        playlists = self.ipod.playlists()
        auto, _users = find_video_playlist(tracks, playlists)
        return {"tracks": tracks, "playlists": playlists, "info": self.info,
                "auto_playlist": auto["id"] if auto and self.settings.get("ipod_video_playlist", True) else None}

    def submit(self, title, fn):
        ctx = JobContext(self, title)
        self.pending += 1
        self.jobs.put((ctx, fn))
        return ctx

    def cancel_current(self):
        if self.current:
            self.current.cancel.set()

    def _run(self):
        while not self.closed:
            try:
                ctx, fn = self.jobs.get(timeout=0.1)
            except queue.Empty:
                self._serve_art()
                continue
            if fn is None:
                break
            self.current = ctx
            err = None
            try:
                ctx.progress(0, None)
                fn(self.ipod, ctx)
            except media.Cancelled:
                err = None
            except Exception as e:  # noqa: BLE001 — surface everything to the UI
                traceback.print_exc()
                err = f"{ctx.title}: {e}"
            try:
                fix_ipod_album_artists(self.ipod)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                err = (err + "\n" if err else "") + f"Fixing album artists failed: {e}"
            try:
                if self.settings.get("ipod_video_playlist", True):
                    sync_video_playlist(self.ipod)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                err = (err + "\n" if err else "") + f"Updating the Videos playlist failed: {e}"
            try:
                if self.ipod.dirty or self.ipod.photos_dirty:
                    ctx.progress(1.0, "Updating iPod database…")
                    self.ipod.write()
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                err = (err + "\n" if err else "") + f"Writing the iPod database failed: {e}"
            self.current = None
            self.pending -= 1
            try:
                self.snapshot = self._take_snapshot()
                self._emit("changed", self.snapshot)
            except Exception as e:  # noqa: BLE001
                err = err or str(e)
            if err:
                self._emit("error", err)
            if self.pending == 0:
                self._emit("idle")

    def _serve_art(self):
        while True:
            try:
                dbid, size = self.art_requests.get_nowait()
            except queue.Empty:
                return
            out = os.path.join(self.art_dir, f"{dbid}-{size}.png")
            if not os.path.exists(out):
                try:
                    if not self.ipod.artwork_png(dbid, size, out):
                        open(out, "wb").close()
                except Exception:  # noqa: BLE001
                    open(out, "wb").close()
            self._emit("art", dbid, out if os.path.getsize(out) else None)

    def art_path(self, dbid, size=200):
        """Cached artwork path, or None while it's being fetched (an 'art'
        event follows)."""
        out = os.path.join(self.art_dir, f"{dbid}-{size}.png")
        if os.path.exists(out):
            return out if os.path.getsize(out) else ""
        self.art_requests.put((dbid, size))
        return None

    def _drop_art_cache(self, dbid):
        for f in os.listdir(self.art_dir):
            if f.startswith(f"{dbid}-"):
                os.unlink(os.path.join(self.art_dir, f))

    def close(self):
        """Flush and stop the worker (call before ejecting)."""
        done = threading.Event()

        def fin(ip, ctx):
            if ip.dirty or ip.photos_dirty:
                ip.write()
            done.set()
        self.submit("Finishing", fin)
        done.wait(timeout=120)
        self.closed = True
        self.jobs.put((None, None))
        self.thread.join(timeout=5)
        self.ipod.close()

    # ---------------------------------------------------------------- jobs
    def add_files(self, items, playlist_id=None):
        """items: list of (path, meta or None, artwork_fn or None)."""
        settings = dict(self.settings)
        # the same file twice would make two parallel conversions write one temp file
        uniq = {}
        for it in items:
            uniq.setdefault(os.path.realpath(it[0]), it)
        items = list(uniq.values())

        def job(ip, ctx):
            have = {}
            for t in ip.tracks():
                have[_dupe_key(t)] = int(t["dbid"])
            album_art = {}
            tmp = media.tmpdir()
            n = len(items)
            # Conversions run in a pool (audio uses one core each, video already uses many,
            # so at most a couple of videos at once); libgpod and the copies stay on this thread.
            workers = media.parallel_jobs(settings, video=False)
            video_slots = threading.BoundedSemaphore(media.parallel_jobs(settings, video=True))
            window = workers * 2           # how far ahead of the copying to convert
            frac = [0.0] * n
            active = {}
            lock = threading.Lock()
            state = {"copied": 0, "last": 0.0}

            def report(text=None, force=False):
                with lock:
                    now = time.monotonic()
                    if not force and now - state["last"] < 0.3:
                        return
                    state["last"] = now
                    total = (state["copied"] + sum(frac[i] for i in active)) / n
                    names = list(active.values())
                if text is None and names:
                    text = (f"Converting “{names[0]}”" if len(names) == 1 else
                            f"Converting {len(names)} items at once") + f" ({state['copied']} of {n} done)"
                ctx.progress(min(total, 1.0), text)

            def prep(i):
                ctx.check()
                path, meta, _artfn = items[i]
                if meta is None:
                    meta = media.probe(path)
                meta = dict(meta)
                if not os.path.exists(path):
                    raise RuntimeError("file is missing")
                key = _dupe_key(meta)
                if key in have:
                    return meta, key, None, None, False
                reason = media.needs_conversion(meta)
                if reason is None:
                    return meta, key, path, meta, False
                is_video = bool(meta["_probe"].get("video")) and reason != "remux"
                if is_video:
                    video_slots.acquire()
                try:
                    ctx.check()
                    with lock:
                        active[i] = meta.get("title") or os.path.basename(path)
                    report(force=True)

                    def prog(f, i=i):
                        frac[i] = f
                        report()
                    src, m2, converted = media.prepare_for_ipod(path, meta, settings, tmp, progress=prog,
                                                                cancel=ctx.cancel)
                finally:
                    with lock:
                        active.pop(i, None)
                    if is_video:
                        video_slots.release()
                return meta, key, src, m2, converted

            added = skipped = 0
            failures = []
            futs = {}
            nxt = 0
            pool = concurrent.futures.ThreadPoolExecutor(workers)
            try:
                for i in range(n):
                    while nxt < n and nxt <= i + window:
                        futs[nxt] = pool.submit(prep, nxt)
                        nxt += 1
                    path, _m, artfn = items[i]
                    name = os.path.basename(path)
                    fut = futs.pop(i)
                    while True:   # wait, but notice a cancel promptly
                        try:
                            res = fut.result(timeout=0.5)
                            break
                        except concurrent.futures.TimeoutError:
                            ctx.check()
                        except media.Cancelled:
                            raise
                        except Exception as e:  # noqa: BLE001
                            traceback.print_exc()
                            failures.append(f"{name}: {e}")
                            res = None
                            break
                    if res is None:
                        with lock:
                            state["copied"] += 1
                        continue
                    meta, key, src, m2, converted = res
                    if key in have:   # already on the iPod, or earlier in this same batch
                        skipped += 1
                        if converted and src:
                            os.unlink(src)
                        if playlist_id:
                            ip.playlist_add(playlist_id, have[key])
                        with lock:
                            state["copied"] += 1
                        continue
                    try:
                        label = meta.get("title") or name
                        report(f"Copying “{label}” ({i + 1} of {n})", force=True)
                        ak = album_key(meta) if not meta["_probe"].get("video") and meta.get("album") else None
                        art = album_art.get(ak) if ak else None
                        if art is None:
                            art = artfn() if artfn else media.extract_artwork(path, meta)
                            if ak and art:
                                album_art[ak] = art
                        dbid = ip.add_track(src, to_ipod_fields(m2), art)
                        have[key] = dbid
                        if playlist_id:
                            ip.playlist_add(playlist_id, dbid)
                        added += 1
                    except Exception as e:  # noqa: BLE001
                        traceback.print_exc()
                        failures.append(f"{name}: {e}")
                    finally:
                        if converted and src and os.path.exists(src):
                            os.unlink(src)
                        with lock:
                            state["copied"] += 1
                    if added and added % WRITE_EVERY == 0:
                        report("Saving progress to iPod…", force=True)
                        ip.write()
            finally:
                if sys.exc_info()[0] is not None:
                    ctx.cancel.set()   # stop conversions still running in the pool
                pool.shutdown(wait=True, cancel_futures=True)
                for f in futs.values():   # converted ahead but never copied (cancel/error)
                    if f.done() and not f.cancelled() and f.exception() is None:
                        _meta, _key, src, _m2, converted = f.result()
                        if converted and src and os.path.exists(src):
                            os.unlink(src)
            report(f"Added {added}" + (f", {skipped} already on iPod" if skipped else ""), force=True)
            if failures:
                raise RuntimeError(f"{len(failures)} item(s) couldn't be added:\n" + "\n".join(failures[:12]))
        return self.submit(f"Syncing {len(items)} item(s) to iPod", job)

    def remove_tracks(self, dbids):
        def job(ip, ctx):
            for i, d in enumerate(dbids):
                ctx.check()
                ctx.progress(i / max(1, len(dbids)), f"Removing {i + 1} of {len(dbids)}")
                ip.remove_track(d, True)
                self._drop_art_cache(d)
        return self.submit(f"Removing {len(dbids)} item(s)", job)

    def update_tracks(self, changes_by_dbid, artwork=None, remove_artwork=False):
        """artwork: JPEG bytes for every track, or a {dbid: bytes} dict."""
        def job(ip, ctx):
            for d, ch in changes_by_dbid.items():
                if ch:
                    ip.update_track(d, ch)
                art = artwork.get(d) if isinstance(artwork, dict) else artwork
                if art or remove_artwork:
                    ip.set_artwork(d, None if remove_artwork else art)
                    self._drop_art_cache(d)
        return self.submit("Saving changes", job)

    def set_rating(self, dbid, rating):
        return self.submit("Rating", lambda ip, ctx: ip.update_track(dbid, {"rating": rating}))

    def create_playlist(self, name, dbids=()):
        def job(ip, ctx):
            pid = ip.create_playlist(name)
            for d in dbids:
                ip.playlist_add(pid, d)
        return self.submit("New playlist", job)

    def rename_playlist(self, pid, name):
        return self.submit("Rename playlist", lambda ip, ctx: ip.rename_playlist(pid, name))

    def delete_playlist(self, pid):
        return self.submit("Delete playlist", lambda ip, ctx: ip.delete_playlist(pid))

    def playlist_add(self, pid, dbids):
        def job(ip, ctx):
            for d in dbids:
                ip.playlist_add(pid, d)
        return self.submit("Add to playlist", job)

    def playlist_remove(self, pid, dbids):
        def job(ip, ctx):
            for d in dbids:
                ip.playlist_remove(pid, d)
        return self.submit("Remove from playlist", job)

    def playlist_reorder(self, pid, dbids):
        return self.submit("Reorder playlist", lambda ip, ctx: ip.playlist_set_order(pid, dbids))

    def rename_ipod(self, name):
        def job(ip, ctx):
            mpl = next(p for p in ip.playlists() if p["is_mpl"])
            ip.rename_playlist(mpl["id"], name)
        return self.submit("Rename iPod", job)

    # photos
    def add_photos(self, paths, album):
        def job(ip, ctx):
            for i, p in enumerate(paths):
                ctx.check()
                ctx.progress(i / len(paths), f"Adding photo {i + 1} of {len(paths)}")
                ip.add_photo(p, album)
        return self.submit(f"Adding {len(paths)} photo(s)", job)

    def remove_photos(self, ids, album=None):
        def job(ip, ctx):
            for pid in ids:
                ip.remove_photo(pid, album)
        return self.submit("Removing photos", job)

    def delete_photo_album(self, album):
        return self.submit("Deleting album", lambda ip, ctx: ip.delete_photo_album(album, True))

    def photo_albums(self, cb):
        """Fetch photo albums on the worker, cb(albums) on the UI thread."""
        def job(ip, ctx):
            albums = ip.photo_albums()
            d = os.path.join(self.art_dir, "photos")
            os.makedirs(d, exist_ok=True)
            for a in albums:
                for ph in a["photos"][:400]:
                    out = os.path.join(d, f"{ph['id']}.png")
                    if not os.path.exists(out):
                        ip.photo_png(ph["id"], 120, 90, out)
                    ph["thumb"] = out if os.path.exists(out) else None
            self.dispatch(lambda: (cb(albums), False)[1])
        return self.submit("Reading photos", job)

    def erase(self, name):
        def job(ip, ctx):
            ctx.progress(0.1, "Erasing songs and videos…")
            ip.close()
            n = I.erase_media(self.mountpoint, name)
            for f in os.listdir(self.art_dir):
                p = os.path.join(self.art_dir, f)
                if os.path.isfile(p):
                    os.unlink(p)
            self.ipod = I.IPod(self.mountpoint)
            ctx.progress(1.0, f"Erased {n} files")
            time.sleep(0.2)
        # the job replaces self.ipod; make the runner use the new handle afterwards
        return self.submit("Erasing iPod", lambda ip, ctx: job(self.ipod, ctx))


def _dupe_key(t):
    # lead artist and title without "(feat. …)", so "Song" by "Artist, Guest" in the
    # library matches "Song (feat. Guest)" by "Artist" on the iPod (see albums.py)
    return (base_title(t.get("title")).strip().lower(), primary_artist(t.get("artist")).strip().lower(),
            (t.get("album") or "").strip().lower(), int(t.get("tracklen") or 0) // 2000,
            int(t.get("mediatype") or 1), int(t.get("season_nr") or 0), int(t.get("episode_nr") or 0))
