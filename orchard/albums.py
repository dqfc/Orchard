"""Keep albums with featured artists together.

The iPod (like iTunes) groups an album's tracks by album name plus *album artist*,
falling back to each track's own artist when the album artist is empty. So an
album by "Artist" with one track by "Artist, Guest" shows up as two albums
unless every track carries the same album artist. This works out the album
artist for tracks that are missing one."""
import collections
import re

from . import ipod as I

# "A, B", "A & B", "A feat. B", "A x B", "A with B", "A vs. B", "A / B"
_SPLIT = re.compile(r"\s*(?:,|;|&|\+|/|(?-i:\sx\s)|\band\b|\bwith\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\bvs\.?)\s*",
                    re.IGNORECASE)
_NOT_MUSIC = (I.MOVIE | I.TVSHOW | I.MUSICVIDEO | I.HOME_VIDEO | I.PODCAST | I.AUDIOBOOK | I.VOICE_MEMO
              | I.ITUNES_U)


def primary_artist(artist):
    """The lead artist of a credit: "Artist, Guest" → "Artist", "A feat. B" → "A"."""
    a = (artist or "").strip()
    parts = [p for p in _SPLIT.split(a) if p and p.strip()]
    return parts[0].strip() if parts else a


def _n(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _is_music(t):
    mt = int(t.get("mediatype") or 0) or I.AUDIO
    return bool(mt & I.AUDIO) and not mt & _NOT_MUSIC


def guess_album_artists(tracks, key):
    """tracks: dicts with album/artist/albumartist/mediatype. Returns {key(t): album artist}
    for the tracks that need one filled in so their album holds together. Albums whose
    tracks all have the same artist and no album artist are left alone (they already
    group fine), and two different albums that happen to share a name stay apart because
    tracks are only joined when they share a lead artist."""
    by_album = collections.defaultdict(list)
    for t in tracks:
        if _is_music(t) and (t.get("album") or "").strip() and not t.get("compilation"):
            by_album[_n(t["album"])].append(t)
    out = {}
    for group in by_album.values():
        clusters = collections.defaultdict(list)
        for t in group:
            clusters[_n(t.get("albumartist") or primary_artist(t.get("artist")))].append(t)
        for k, cl in clusters.items():
            if not k:
                continue
            missing = [t for t in cl if not (t.get("albumartist") or "").strip()]
            if not missing:
                continue
            given = [t["albumartist"].strip() for t in cl if (t.get("albumartist") or "").strip()]
            credits = collections.Counter((t.get("artist") or "").strip() for t in cl)
            if not given and len(credits) <= 1:
                continue      # one artist throughout: nothing is split
            if given:
                name = collections.Counter(given).most_common(1)[0][0]
            else:
                # the album's usual credit ("Artist" on 9 of 10 tracks), never a shortened one;
                # on a tie, the plain lead-artist credit if a track has it
                top = credits.most_common()
                best = [a for a, c in top if c == top[0][1]]
                name = next((a for a in best if _n(a) == k), best[0])
            for t in missing:
                out[key(t)] = name
    return out


_FEAT_IN_TITLE = re.compile(r"\s*[\(\[](?:feat\.?|ft\.?|featuring|with)\s[^\)\]]*[\)\]]\s*$", re.IGNORECASE)


def featured(artist):
    """Everyone after the lead: "Artist, Guest" → "Guest", "A feat. B & C" → "B & C"."""
    parts = [p.strip() for p in _SPLIT.split(artist or "") if p and p.strip()][1:]
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " & " + parts[-1]


def _guests(artist, lead):
    """The featured part of a credit that starts with the album artist: ("Simon and
    Garfunkel feat. X", "Simon and Garfunkel") → "X". None if it doesn't start with it."""
    a, l = re.sub(r"\s+", " ", artist.strip()), re.sub(r"\s+", " ", lead.strip())
    if _n(a) == _n(l) or not a.lower().startswith(l.lower()):
        return None
    rest = a[len(l):]
    m = re.match(_SPLIT.pattern, rest, re.IGNORECASE)
    if not m or not m.group(0):
        return None      # "Simon and Garfunkelson" isn't "Simon and Garfunkel" + a guest
    return featured("_lead_, " + rest[m.end():]) or None


def base_title(title):
    """Title without a trailing "(feat. …)", for matching the same song in both forms."""
    return _FEAT_IN_TITLE.sub("", title or "")


def plan_ipod_fixes(tracks):
    """{dbid: changes} that keep each album together on the iPod.

    1. Fill in a missing album artist (see guess_album_artists).
    2. The iPod classic's Cover Flow ignores the album artist and splits an album by
       each track's own artist, so a track credited "Artist, Guest" on an "Artist"
       album is shown the iTunes Store way: artist "Artist", title
       "Song (feat. Guest)". Only done where it actually splits an album."""
    key = lambda t: int(t["dbid"])  # noqa: E731
    changes = {d: {"albumartist": n} for d, n in guess_album_artists(tracks, key).items()}
    eff = {key(t): (changes.get(key(t), {}).get("albumartist") or t.get("albumartist") or "").strip()
           for t in tracks}
    groups = collections.defaultdict(list)
    for t in tracks:
        if _is_music(t) and (t.get("album") or "").strip() and eff[key(t)]:
            groups[(_n(t["album"]), _n(eff[key(t)]))].append(t)
    for (_al, aa), group in groups.items():
        if len({_n(t.get("artist")) for t in group}) < 2:
            continue
        for t in group:
            artist = (t.get("artist") or "").strip()
            feat = _guests(artist, eff[key(t)])
            if feat is None:
                continue
            ch = changes.setdefault(key(t), {})
            ch["artist"] = eff[key(t)]
            title = t.get("title") or ""
            if feat and "feat" not in title.lower():
                ch["title"] = f"{title} (feat. {feat})"
    return changes


def fix_ipod_album_artists(ip):
    """Apply plan_ipod_fixes to the iPod. Returns how many tracks changed."""
    changes = plan_ipod_fixes(ip.tracks())
    for dbid, ch in changes.items():
        ip.update_track(dbid, ch)
    return len(changes)
