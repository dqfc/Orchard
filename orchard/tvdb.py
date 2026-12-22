"""TheTVDB (api4.thetvdb.com, API v4) lookups for TV episodes: the official show
name, episode title, synopsis, network, genre, air year and season poster.

Needs your own API key from thetvdb.com (and, for keys that require it, your
subscriber PIN). Both are kept in the desktop keyring when there is one,
otherwise in a file only you can read. Answers are cached on disk for a week
so re-running a lookup or converting a whole season costs a handful of
requests."""
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from .library import CACHE, CONFIG

API_URL = os.environ.get("ORCHARD_TVDB_URL", "https://api4.thetvdb.com/v4").rstrip("/")
SITE = "https://thetvdb.com"
CACHE_DIR = os.path.join(CACHE, "tvdb")
AUTH_FILE = os.path.join(CONFIG, "tvdb-auth.json")
SHOWS_FILE = os.path.join(CONFIG, "tvdb-shows.json")   # your show name -> series id, once matched
TTL = 7 * 86400
TOKEN_TTL = 25 * 86400        # tokens last a month
TIMEOUT = 30
USER_AGENT = "Orchard/1.0 (iPod manager)"


class TVDBError(Exception):
    def __init__(self, msg, bad_key=False):
        super().__init__(msg)
        self.bad_key = bad_key


# ------------------------------------------------------------ credentials

def _schema():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret
    return Secret, Secret.Schema.new("app.orchard.TheTVDB", Secret.SchemaFlags.NONE,
                                     {"service": Secret.SchemaAttributeType.STRING})


def save_credentials(apikey, pin=""):
    blob = json.dumps({"apikey": apikey.strip(), "pin": (pin or "").strip()})
    try:
        Secret, schema = _schema()
        if Secret.password_store_sync(schema, {"service": "thetvdb"}, Secret.COLLECTION_DEFAULT,
                                      "TheTVDB API key for Orchard", blob, None):
            _drop(AUTH_FILE)
            return
    except Exception:  # noqa: BLE001 — no keyring; fall back to a private file
        pass
    fd = os.open(AUTH_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(blob)


def load_credentials():
    """(apikey, pin) or (None, None)."""
    blob = None
    try:
        Secret, schema = _schema()
        blob = Secret.password_lookup_sync(schema, {"service": "thetvdb"}, None)
    except Exception:  # noqa: BLE001
        pass
    if not blob:
        try:
            with open(AUTH_FILE) as f:
                blob = f.read()
        except OSError:
            return None, None
    try:
        d = json.loads(blob)
        return (d.get("apikey") or None), (d.get("pin") or "")
    except ValueError:
        return None, None


def forget_credentials():
    try:
        Secret, schema = _schema()
        Secret.password_clear_sync(schema, {"service": "thetvdb"}, None)
    except Exception:  # noqa: BLE001
        pass
    _drop(AUTH_FILE)
    _drop(os.path.join(CACHE_DIR, "token.json"))


def _drop(p):
    try:
        os.unlink(p)
    except OSError:
        pass


# ------------------------------------------------------------ matching helpers

def norm(s):
    """Loose form of a name for comparing: no accents, case, punctuation,
    leading "the", or trailing year like "(2005)"."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    s = re.sub(r"\(\s*(19|20)\d\d\s*\)\s*$", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    s = re.sub(r"^the ", "", s)
    return s


def _year_in(name):
    m = re.search(r"\((19\d\d|20\d\d)\)\s*$", name or "")
    return int(m.group(1)) if m else None


def _title_score(a, b):
    """0..1 similarity of two episode titles."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.85
    wa, wb = set(a.split()), set(b.split())
    return len(wa & wb) / max(len(wa | wb), 1) * 0.8


def _placeholder_title(t):
    """Titles that are really just "Episode 4" / "S01E04" / the show name."""
    return not t or bool(re.fullmatch(r"(episode|ep|part)\s*\d+|s\d+\s*e\d+|\d+", norm(t)))


# ------------------------------------------------------------ client

class TVDB:
    def __init__(self, apikey, pin="", lang="eng"):
        if not apikey:
            raise TVDBError("No TheTVDB API key. Add one in Menu → TheTVDB…", bad_key=True)
        self.apikey, self.pin, self.lang = apikey, pin or "", lang or "eng"
        self.token = None
        self.lock = threading.Lock()
        os.makedirs(CACHE_DIR, exist_ok=True)

    @classmethod
    def from_saved(cls, lang="eng"):
        key, pin = load_credentials()
        return cls(key, pin, lang)

    # -- HTTP
    def _http(self, method, path, body=None, token=None, raw=False):
        url = path if path.startswith("http") else API_URL + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Accept", "*/*" if raw else "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                payload = r.read()
        except urllib.error.HTTPError as e:
            msg = ""
            try:
                msg = json.loads(e.read().decode("utf-8", "replace")).get("message") or ""
            except Exception:  # noqa: BLE001
                pass
            e.tvdb_message = msg
            raise
        except (urllib.error.URLError, OSError) as e:
            raise TVDBError(f"Couldn't reach TheTVDB: {getattr(e, 'reason', e)}") from e
        return payload if raw else json.loads(payload.decode("utf-8"))

    def login(self, force=False):
        tok_file = os.path.join(CACHE_DIR, "token.json")
        if not force:
            try:
                with open(tok_file) as f:
                    t = json.load(f)
                if t.get("key") == self.apikey[-6:] and time.time() - t["at"] < TOKEN_TTL:
                    self.token = t["token"]
                    return self.token
            except (OSError, ValueError, KeyError):
                pass
        body = {"apikey": self.apikey}
        if self.pin:
            body["pin"] = self.pin
        try:
            r = self._http("POST", "/login", body)
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403):
                why = e.tvdb_message or "rejected"
                raise TVDBError(f"TheTVDB didn't accept the API key: {why}", bad_key=True) from e
            raise TVDBError(f"TheTVDB login failed (HTTP {e.code})") from e
        self.token = (r.get("data") or {}).get("token")
        if not self.token:
            raise TVDBError("TheTVDB login gave no token")
        fd = os.open(tok_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"token": self.token, "at": time.time(), "key": self.apikey[-6:]}, f)
        return self.token

    def get(self, path, params=None, cache=True):
        if params:
            path += "?" + urllib.parse.urlencode(params)
        cpath = os.path.join(CACHE_DIR, re.sub(r"[^A-Za-z0-9._-]+", "_", path.strip("/"))[:180] + ".json")
        if cache:
            try:
                if time.time() - os.path.getmtime(cpath) < TTL:
                    with open(cpath) as f:
                        return json.load(f)
            except (OSError, ValueError):
                pass
        with self.lock:
            if not self.token:
                self.login()
        for attempt in (1, 2):
            try:
                r = self._http("GET", path, token=self.token)
                break
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 1:
                    with self.lock:
                        self.login(force=True)
                    continue
                if e.code == 404:
                    r = {"data": None}
                    break
                raise TVDBError(f"TheTVDB error (HTTP {e.code}) {e.tvdb_message}".strip()) from e
        if cache:
            with open(cpath, "w") as f:
                json.dump(r, f)
        return r

    def image(self, url):
        """Bytes of an artwork URL (cached), or None."""
        if not url:
            return None
        if url.startswith("/"):
            url = "https://artworks.thetvdb.com" + url
        p = os.path.join(CACHE_DIR, "img_" + re.sub(r"[^A-Za-z0-9._-]+", "_", url.split("//", 1)[-1])[-150:])
        if os.path.exists(p) and os.path.getsize(p):
            with open(p, "rb") as f:
                return f.read()
        try:
            data = self._http("GET", url, raw=True)
        except Exception:  # noqa: BLE001
            return None
        with open(p, "wb") as f:
            f.write(data)
        return data

    # -- records
    def search_series(self, name):
        year = _year_in(name)
        q = re.sub(r"\s*\((19|20)\d\d\)\s*$", "", name).strip()
        params = {"query": q, "type": "series", "limit": 20}
        r = self.get("/search", params)
        out = []
        for d in r.get("data") or []:
            tr = d.get("translations") or {}
            out.append({"id": int(str(d.get("tvdb_id") or d.get("id") or "0").split("-")[-1] or 0),
                        "name": tr.get(self.lang) or d.get("name") or "",
                        "aliases": d.get("aliases") or [],
                        "year": int(d["year"]) if str(d.get("year") or "").isdigit() else None,
                        "network": d.get("network") or "",
                        "image": d.get("image_url") or ""})
        # exact (loose) name matches first, then the same year, keeping TheTVDB's relevance order
        n = norm(q)
        out.sort(key=lambda s: (not (norm(s["name"]) == n or any(norm(a) == n for a in s["aliases"])),
                                bool(year) and s["year"] != year))
        return [s for s in out if s["id"]]

    def series(self, sid):
        r = self.get(f"/series/{sid}/extended", {"meta": "translations", "short": "true"})
        d = r.get("data") or {}
        name, overview = d.get("name") or "", d.get("overview") or ""
        for t in ((d.get("translations") or {}).get("nameTranslations") or []):
            if t.get("language") == self.lang and t.get("name"):
                name = t["name"]
        for t in ((d.get("translations") or {}).get("overviewTranslations") or []):
            if t.get("language") == self.lang and t.get("overview"):
                overview = t["overview"]
        net = (d.get("originalNetwork") or {}).get("name") or (d.get("latestNetwork") or {}).get("name") or ""
        genres = [g.get("name") for g in d.get("genres") or [] if g.get("name")]
        posters = {}
        for s in d.get("seasons") or []:
            stype = ((s.get("type") or {}).get("type") or "official")
            if stype in ("official", "default") and s.get("image") and s.get("number") is not None:
                posters.setdefault(int(s["number"]), s["image"])
        return {"id": sid, "name": name, "overview": overview, "network": net,
                "genre": genres[0] if genres else "", "year": int(d["year"]) if str(d.get("year") or "").isdigit()
                else None, "image": d.get("image") or "", "season_posters": posters}

    def episodes(self, sid):
        eps, page = [], 0
        while page < 20:
            r = self.get(f"/series/{sid}/episodes/default/{self.lang}", {"page": page})
            d = r.get("data") or {}
            batch = d.get("episodes") or []
            eps += batch
            nxt = (r.get("links") or {}).get("next")
            if not batch or not nxt:
                break
            page += 1
        return [{"id": e.get("id"), "season": int(e.get("seasonNumber") or 0), "number": int(e.get("number") or 0),
                 "name": e.get("name") or "", "overview": e.get("overview") or "", "aired": e.get("aired") or "",
                 "image": e.get("image") or ""} for e in eps]

    # -- show memory
    @staticmethod
    def _shows():
        try:
            with open(SHOWS_FILE) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    @classmethod
    def remember_show(cls, local_name, sid):
        m = cls._shows()
        if sid:
            m[norm(local_name) or local_name] = int(sid)
        else:
            m.pop(norm(local_name) or local_name, None)
        with open(SHOWS_FILE, "w") as f:
            json.dump(m, f, indent=1)

    # -- the lookup
    def find_episode(self, show, season=0, episode=0, title=None):
        """Best TheTVDB match for one episode. Returns (series, episode) records;
        episode is None if the show matched but the episode didn't. Raises
        TVDBError if the show can't be found."""
        if not show:
            raise TVDBError("No show name")
        known = self._shows().get(norm(show))
        cands = [{"id": known}] if known else self.search_series(show)[:4]
        if not cands:
            raise TVDBError(f"No show called “{show}” on TheTVDB")
        best = None   # (score, series_id, episode)
        for c in cands:
            eps = self.episodes(c["id"])
            ep, score = _pick(eps, season, episode, title)
            # an exact show-name match is worth a little on its own (lists are sorted that way)
            score += 0.05 if c is cands[0] else 0
            if best is None or score > best[0]:
                best = (score, c["id"], ep)
            if score >= 1.0:
                break
        score, sid, ep = best
        if not known and score >= 0.5:
            self.remember_show(show, sid)
        return self.series(sid), ep

    def lookup(self, show, season=0, episode=0, title=None, want_art=True):
        """Fields to apply to a track (Orchard/iPod names), plus "_art" bytes and
        "_matched" text describing the match. Raises TVDBError on failure."""
        s, ep = self.find_episode(show, season, episode, title)
        if ep is None:
            where = f"S{season:02d}E{episode:02d}" if episode else (f"“{title}”" if title else "that episode")
            raise TVDBError(f"Found “{s['name']}” on TheTVDB but not {where}")
        out = {"tvshow": s["name"], "artist": s["name"], "season_nr": ep["season"], "episode_nr": ep["number"],
               "tvepisode": f"S{ep['season']:02d}E{ep['number']:02d}",
               "album": f"{s['name']}, Season {ep['season']}" if ep["season"] else f"{s['name']}, Specials"}
        if ep["name"]:
            out["title"] = ep["name"]
        if ep["overview"]:
            out["description"] = ep["overview"]
        if s["network"]:
            out["tvnetwork"] = s["network"]
        if s["genre"]:
            out["genre"] = s["genre"]
        if ep["aired"][:4].isdigit():
            out["year"] = int(ep["aired"][:4])
        out["_matched"] = f"{s['name']} {out['tvepisode']} “{ep['name'] or '?'}”"
        out["_tvdb"] = {"series": s["id"], "episode": ep["id"]}
        if want_art:
            from .media import _normalize_art
            raw = self.image(s["season_posters"].get(ep["season"]) or s["image"])
            out["_art"] = _normalize_art(raw) if raw else None
        return out


def _pick(eps, season, episode, title):
    """(episode, score) for the best of a series' episodes. Number match scores 1
    (0.6 if the title clearly disagrees); a title match alone scores up to 0.9 so
    misnumbered files and specials still land on the right episode."""
    by_num = {(e["season"], e["number"]): e for e in eps}
    real_title = title and not _placeholder_title(title)
    num = by_num.get((season, episode)) if episode else None
    if num:
        if real_title and num["name"] and _title_score(title, num["name"]) < 0.3:
            # the numbers say one thing, the title another: trust a strong title match
            alt = max(eps, key=lambda e: _title_score(title, e["name"]))
            if _title_score(title, alt["name"]) >= 0.85:
                return alt, 0.9
            return num, 0.6
        return num, 1.0
    if real_title:
        pool = [e for e in eps if e["season"] == season] or eps if season else eps
        for p in (pool, eps):
            alt = max(p, key=lambda e: _title_score(title, e["name"]), default=None)
            if alt and _title_score(title, alt["name"]) >= 0.5:
                return alt, 0.9 * _title_score(title, alt["name"])
    return None, 0.0
