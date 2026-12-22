"""Last.fm scrobbling over the legacy Audioscrobbler 1.2.1 protocol, which only
needs a username and password (no API key).

Plays come from two places:
  * the iPod: its firmware writes a "Play Counts" file listing how many times
    each track was played since the last sync and when it was last played.
    libgpod merges that file when the database is opened and renames it away
    on the next write, so the plays are copied into a queue on disk as soon
    as the iPod is opened, before anything is written.
  * Orchard's own player, when "scrobble songs played in Orchard" is on.

Queued plays stay on disk until Last.fm accepts them, so nothing is lost when
you're offline or not signed in yet.

Only md5(password) is stored (the protocol never needs more), in the desktop
keyring when there is one, otherwise in a file only you can read."""
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .library import CONFIG, DATA

HANDSHAKE_URL = os.environ.get("ORCHARD_SCROBBLE_URL", "https://post.audioscrobbler.com/")
CLIENT_ID, CLIENT_VER = "tst", "1.0"   # the protocol's public client id
BATCH = 50                              # most plays per submission the protocol accepts
MIN_LENGTH = 30                         # Last.fm ignores tracks shorter than 30 s
TIMEOUT = 30
# iPod media types worth scrobbling: audio/video-agnostic 0, music, music video
SCROBBLE_MEDIATYPES = {0, 1, 32}
QUEUE_PATH = os.path.join(DATA, "scrobbles.json")
AUTH_FILE = os.path.join(CONFIG, "lastfm-auth.json")


class ScrobbleError(Exception):
    def __init__(self, msg, bad_auth=False):
        super().__init__(msg)
        self.bad_auth = bad_auth


def _md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


# ------------------------------------------------------------ credentials

def _schema():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret
    return Secret, Secret.Schema.new("app.orchard.LastFM", Secret.SchemaFlags.NONE,
                                     {"user": Secret.SchemaAttributeType.STRING})


def save_password_hash(user, pw_hash):
    try:
        Secret, schema = _schema()
        if Secret.password_store_sync(schema, {"user": user}, Secret.COLLECTION_DEFAULT,
                                      f"Last.fm ({user}) for Orchard", pw_hash, None):
            _drop_auth_file()
            return
    except Exception:  # noqa: BLE001 — no keyring running; fall back to a private file
        pass
    fd = os.open(AUTH_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"user": user, "md5": pw_hash}, f)


def load_password_hash(user):
    if not user:
        return None
    try:
        Secret, schema = _schema()
        v = Secret.password_lookup_sync(schema, {"user": user}, None)
        if v:
            return v
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(AUTH_FILE) as f:
            d = json.load(f)
        return d["md5"] if d.get("user") == user else None
    except (OSError, ValueError, KeyError):
        return None


def forget_password(user):
    try:
        Secret, schema = _schema()
        Secret.password_clear_sync(schema, {"user": user}, None)
    except Exception:  # noqa: BLE001
        pass
    _drop_auth_file()


def _drop_auth_file():
    try:
        os.unlink(AUTH_FILE)
    except FileNotFoundError:
        pass


# ------------------------------------------------------------ protocol

def _http(url, data=None):
    body = urllib.parse.urlencode(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"User-Agent": f"Orchard/{CLIENT_VER}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read().decode("utf-8", "replace").strip().split("\n")
    except urllib.error.HTTPError as e:
        raise ScrobbleError(f"Last.fm answered HTTP {e.code}") from e
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ScrobbleError(f"Couldn't reach Last.fm ({reason})") from e


def handshake(user, pw_hash):
    """Returns (session_id, now_playing_url, submission_url)."""
    ts = str(int(time.time()))
    q = urllib.parse.urlencode({"hs": "true", "p": "1.2.1", "c": CLIENT_ID, "v": CLIENT_VER,
                                "u": user, "t": ts, "a": _md5(pw_hash + ts)})
    lines = _http(HANDSHAKE_URL.rstrip("/") + "/?" + q)
    status = lines[0] if lines else ""
    if status == "OK" and len(lines) >= 4:
        return lines[1], lines[2], lines[3]
    if status == "BADAUTH":
        raise ScrobbleError("Last.fm didn't accept that username and password.", bad_auth=True)
    if status == "BANNED":
        raise ScrobbleError("Last.fm has blocked this client version.")
    if status == "BADTIME":
        raise ScrobbleError("Last.fm says this computer's clock is wrong. Fix the date and time and try again.")
    raise ScrobbleError(f"Last.fm sign-in failed: {status or 'empty answer'}")


def verify_login(user, password):
    """Check a username/password with Last.fm. Returns the hash to store."""
    pw_hash = _md5(password)
    handshake(user, pw_hash)
    return pw_hash


# ------------------------------------------------------------ queue

class ScrobbleQueue:
    """Plays waiting to be sent, plus a short history of what was sent."""

    def __init__(self, path=QUEUE_PATH):
        self.path = path
        self.lock = threading.RLock()
        self.pending, self.history, self.seen = [], [], {}
        self.last_result = None
        try:
            with open(path) as f:
                d = json.load(f)
            self.pending = d.get("pending", [])
            self.history = d.get("history", [])
            self.seen = d.get("seen", {})
            self.last_result = d.get("last_result")
        except (OSError, ValueError):
            pass
        self.session = None   # (session id, np url, submit url)
        self.send_lock = threading.Lock()

    def save(self):
        with self.lock:
            cutoff = time.time() - 120 * 86400
            self.seen = {k: v for k, v in self.seen.items() if v > cutoff}
            d = {"pending": self.pending, "history": self.history[-300:], "seen": self.seen,
                 "last_result": self.last_result}
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(d, f, indent=1, ensure_ascii=False)
            os.replace(tmp, self.path)

    def __len__(self):
        return len(self.pending)

    # -- adding plays
    @staticmethod
    def _play(t, ts, src):
        return {"artist": t.get("artist") or t.get("albumartist") or "",
                "title": t.get("title") or "", "album": t.get("album") or "",
                "length": int((t.get("tracklen") or 0) / 1000), "track_nr": t.get("track_nr") or 0,
                "ts": int(ts), "src": src}

    def record_ipod_plays(self, serial, tracks):
        """Queue the plays the iPod recorded since its last sync. Opening the
        same unsynced iPod twice doesn't queue them twice. Returns how many
        plays were queued."""
        now = int(time.time())
        added = 0
        with self.lock:
            for t in tracks:
                n = t.get("recent_playcount") or 0
                if n <= 0:
                    continue
                if (t.get("mediatype") or 0) not in SCROBBLE_MEDIATYPES:
                    continue   # podcasts, audiobooks, TV shows, movies, voice memos
                length = (t.get("tracklen") or 0) / 1000
                if length < MIN_LENGTH or not t.get("artist") or not t.get("title"):
                    continue
                last = t.get("time_played") or now
                key = f"{serial}:{t.get('dbid')}:{last}:{n}"
                if key in self.seen:
                    continue
                self.seen[key] = now
                # The iPod only keeps the last play time; earlier repeats are
                # placed back to back before it.
                last = min(last, now)
                for k in range(n):
                    self.pending.append(self._play(t, last - k * round(length), "ipod"))
                    added += 1
            if added:
                self.pending.sort(key=lambda p: p["ts"])
                self.save()
        return added

    def record_local_play(self, t, started):
        if (t.get("tracklen") or 0) / 1000 < MIN_LENGTH or not t.get("artist") or not t.get("title"):
            return False
        with self.lock:
            self.pending.append(self._play(t, started, "orchard"))
            self.pending.sort(key=lambda p: p["ts"])
            self.save()
        return True

    def discard(self):
        with self.lock:
            self.pending = []
            self.save()

    # -- sending
    def _ensure_session(self, user, pw_hash, renew=False):
        if renew or not self.session:
            self.session = handshake(user, pw_hash)
        return self.session

    def send(self, user, pw_hash, progress=None):
        """Submit every queued play, oldest first. Returns how many were
        accepted; raises ScrobbleError (after saving what was sent)."""
        if not user or not pw_hash:
            raise ScrobbleError("Sign in to Last.fm first.", bad_auth=True)
        with self.send_lock:
            sent = 0
            try:
                while True:
                    with self.lock:
                        batch = list(self.pending[:BATCH])
                    if not batch:
                        break
                    self._submit(user, pw_hash, batch)
                    with self.lock:
                        ids = {id(p) for p in batch}
                        self.pending = [p for p in self.pending if id(p) not in ids]
                        stamp = int(time.time())
                        self.history.extend(dict(p, sent=stamp) for p in batch)
                        self.save()
                    sent += len(batch)
                    if progress:
                        progress(sent, sent + len(self.pending))
            except ScrobbleError as e:
                self._result(f"Sent {sent}, then: {e}" if sent else str(e), sent)
                raise
            self._result(f"Sent {sent} play{'s' if sent != 1 else ''}" if sent else "Nothing to send", sent)
            return sent

    def _result(self, text, n):
        with self.lock:
            self.last_result = {"when": int(time.time()), "text": text, "sent": n}
            self.save()

    def _submit(self, user, pw_hash, batch):
        for attempt in range(2):
            sid, _np, url = self._ensure_session(user, pw_hash, renew=attempt > 0)
            data = {"s": sid}
            for i, p in enumerate(batch):
                data.update({f"a[{i}]": p["artist"], f"t[{i}]": p["title"], f"i[{i}]": str(p["ts"]),
                             f"o[{i}]": "P", f"r[{i}]": "", f"l[{i}]": str(p["length"]),
                             f"b[{i}]": p["album"], f"n[{i}]": str(p["track_nr"] or ""), f"m[{i}]": ""})
            lines = _http(url, data)
            status = lines[0] if lines else ""
            if status == "OK":
                return
            if status == "BADSESSION":
                self.session = None
                continue
            raise ScrobbleError(f"Last.fm refused the plays: {status or 'empty answer'}")
        raise ScrobbleError("Last.fm keeps rejecting the session; try again later.")

    def now_playing(self, user, pw_hash, t):
        """Best effort "now playing" notice; errors are ignored."""
        if not user or not pw_hash:
            return
        try:
            for attempt in range(2):
                sid, np, _url = self._ensure_session(user, pw_hash, renew=attempt > 0)
                lines = _http(np, {"s": sid, "a": t.get("artist") or "", "t": t.get("title") or "",
                                   "b": t.get("album") or "", "l": str(int((t.get("tracklen") or 0) / 1000)),
                                   "n": str(t.get("track_nr") or ""), "m": ""})
                if lines and lines[0] == "BADSESSION":
                    self.session = None
                    continue
                return
        except ScrobbleError:
            pass
