"""Probing, tagging, artwork and conversion — tuned to what an iPod classic
(6th/7th gen) actually plays, as reported by its SysInfoExtended:

  Audio  MP3 ≤320k/48kHz · AAC-LC ≤48kHz · Apple Lossless 16-bit ≤48kHz ·
         WAV/AIFF 16-bit ≤48kHz · stereo max
  Video  H.264 Baseline ≤Level 3.0 ≤640×480 (≤5 Mbps), or MPEG-4 Simple
         Profile ≤640×480; AAC-LC stereo ≤48kHz audio; .m4v/.mp4
  Files  ≤4 GB each, ≤65534 tracks
"""
import hashlib
import io
import json
import os
import re
import subprocess
import threading

from . import ipod as I
from . import osdeps

AUDIO_EXT = {".mp3", ".m4a", ".m4b", ".aac", ".wav", ".aif", ".aiff", ".flac", ".ogg", ".oga",
             ".opus", ".wma", ".ape", ".wv", ".alac", ".mka", ".mpc", ".tta", ".dsf", ".aifc"}
VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".wmv", ".flv", ".mpg", ".mpeg",
             ".ts", ".m2ts", ".3gp", ".ogv", ".divx", ".vob"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
IPOD_SAFE_EXT = {".mp3", ".m4a", ".m4b", ".m4v", ".mp4", ".wav", ".aif", ".aiff"}

MAX_FILE_BYTES = 4 * 1024 ** 3 - 1

KIND_NAMES = {
    I.AUDIO: "Music", I.MOVIE: "Movie", I.TVSHOW: "TV Show", I.MUSICVIDEO: "Music Video",
    I.PODCAST: "Podcast", I.VIDEO_PODCAST: "Video Podcast", I.AUDIOBOOK: "Audiobook",
    I.ITUNES_U: "iTunes U", I.VOICE_MEMO: "Voice Memo", I.HOME_VIDEO: "Video",
}
VIDEO_KINDS = (I.MOVIE, I.TVSHOW, I.MUSICVIDEO, I.VIDEO_PODCAST, I.HOME_VIDEO)


def is_video_kind(mt):
    return bool(mt & (I.MOVIE | I.TVSHOW | I.MUSICVIDEO | I.HOME_VIDEO))


# yt-dlp's default "Title [VideoID].webm": an 11-character YouTube id in brackets at the end
WEB_ID = re.compile(r"[ ._\-]*\[(?=[A-Za-z0-9_-]*(?:[0-9_-]|[A-Z][a-z]|[a-z][A-Z]))([A-Za-z0-9_-]{11})\]$")


def _strip_web_id(base):
    m = WEB_ID.search(base)
    return (base[:m.start()], m.group(1)) if m else (base, None)


def _looks_like_movie(path, guess, duration):
    """Films usually announce themselves: a scene-style name (1080p, BluRay…), or a title
    with a year and feature length. Phone clips, short web downloads and other plain
    videos don't."""
    if guess.get("web_id"):   # downloaded web video: feature length makes it a movie, a clip stays a video
        return duration >= 75 * 60
    base = os.path.basename(path)
    if QUALITY_TOKENS.search(base.replace(".", " ").replace("_", " ")):
        return True
    if guess.get("year") and duration >= 40 * 60:
        return True
    return duration >= 75 * 60


def media_files_in(paths, exts=AUDIO_EXT | VIDEO_EXT):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for f in sorted(files):
                    if os.path.splitext(f)[1].lower() in exts and not f.startswith("._"):
                        out.append(os.path.join(root, f))
        elif os.path.splitext(p)[1].lower() in exts:
            out.append(p)
    return out


# ----------------------------------------------------------------- probing

def ffprobe(path):
    r = osdeps.run([osdeps.tool("ffprobe"), "-v", "error", "-print_format", "json", "-show_format",
                        "-show_streams", path], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"Can't read {os.path.basename(path)}: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout)


def _num_pair(v):
    """'3/12' → (3, 12); '3' → (3, 0)."""
    if not v:
        return 0, 0
    m = re.match(r"\s*(\d+)\s*(?:/\s*(\d+))?", str(v))
    if not m:
        return 0, 0
    return int(m.group(1)), int(m.group(2) or 0)


def _year(v):
    m = re.search(r"(1[89]\d\d|20\d\d)", str(v or ""))
    return int(m.group(1)) if m else 0


QUALITY_TOKENS = re.compile(
    r"\b(480p|576p|720p|1080p|2160p|4k|uhd|hdr|10bit|8bit|web[- .]?(dl|rip)?|bluray|blu[- .]?ray|brrip|"
    r"bdrip|dvdrip|hdtv|x26[45]|h\.?26[45]|hevc|avc|aac|ac3|ddp?5\.1|2ch|6ch|atmos|proper|repack|"
    r"extended|remastered|amzn|nf|dsnp|hulu|hmax)\b.*$", re.I)


def _clean_name(s):
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -")
    s = re.sub(r"^\[[^\]]*\]\s*(?=\S)", "", s)   # leading release-group tag: "[Group] Title"
    # drop brackets left dangling at either end, keep balanced ones ("Movie [Extended]")
    while True:
        t = s
        if s and s[0] in "([" and s.count(s[0]) > s.count(")]"["([".index(s[0])]):
            s = s[1:].strip(" -")
        if s and s[-1] in ")]" and s.count(s[-1]) > s.count("(["[")]".index(s[-1])]):
            s = s[:-1].strip(" -")
        if s == t:
            return s


def _split_show(show):
    """'The IT Crowd 2006 The Work Outing' -> ('The IT Crowd', 'The Work Outing', 2006):
    some releases put the episode title between the year and the episode number."""
    m = re.match(r"^(?P<show>.+?)[ ._(\[]+(?P<y>(?:19|20)\d\d)[)\]]?(?:[ ._\-]+(?P<extra>.*))?$", show)
    if m:
        return m.group("show"), m.group("extra") or "", int(m.group("y"))
    return show, "", 0


def parse_video_filename(path):
    """Guess TV-show / movie info from names like 'The.Paper.2025.S01E04.720p…',
    'Show 2006 Episode Title S02E01 1080p…', 'Show 1x04' or 'Show S05 Special Title'."""
    base, web_id = _strip_web_id(os.path.splitext(os.path.basename(path))[0])
    g = _parse_video_name(base)
    if web_id:
        g["web_id"] = web_id
        if g["kind"] != I.TVSHOW:   # web titles aren't "Film (Year)": keep the whole name
            g = {"kind": I.HOME_VIDEO, "title": _clean_name(base) or base, "web_id": web_id}
    return g


def _parse_video_name(base):
    m = (re.search(r"^(?P<show>.*?)[ ._\-]*(?<![A-Za-z])[Ss](?P<s>\d{1,2})[ ._]?[Ee](?P<e>\d{1,3})(?P<rest>.*)$", base)
         or re.search(r"^(?P<show>.*?)[ ._\-]+(?P<s>\d{1,2})x(?P<e>\d{2,3})(?P<rest>.*)$", base)
         or re.search(r"^(?P<show>.+?)[ ._\-]+[Ss](?P<s>\d{1,2})(?![\dEe])(?P<rest>.*)$", base))
    if m:
        show, extra, _y = _split_show(m.group("show"))
        rest = QUALITY_TOKENS.sub("", m.group("rest"))
        rest = re.sub(r"^[ ._\-]*(?:[Ee]\d{1,3}[ ._\-]*)*", "", rest)  # multi-episode tails
        title = _clean_name(rest) or _clean_name(QUALITY_TOKENS.sub("", extra))
        s = int(m.group("s"))
        e = int(m.groupdict().get("e") or 0)
        return {"kind": I.TVSHOW, "tvshow": _clean_name(show) or None, "season_nr": s,
                "episode_nr": e, "tvepisode": f"S{s:02d}E{e:02d}" if e else f"S{s:02d}",
                "title": title or (f"Episode {e}" if e else f"Season {s} Special")}
    my = re.search(r"^(?P<t>.+?)[ ._(\[]+(?P<y>(19|20)\d\d)\b", base)
    if my:
        return {"kind": I.MOVIE, "title": _clean_name(my.group("t")), "year": int(my.group("y"))}
    return {"kind": I.MOVIE, "title": _clean_name(QUALITY_TOKENS.sub("", base)) or base}


def probe(path):
    """Read a media file into a metadata dict (libgpod field names) plus a
    private '_probe' block describing the streams."""
    info = ffprobe(path)
    fmt = info.get("format", {})
    streams = info.get("streams", [])
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    vid = next((s for s in streams if s.get("codec_type") == "video"
                and not (s.get("disposition") or {}).get("attached_pic")), None)
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    # the track the file marks as default (DVD/Blu-ray rips often list commentary or dubs first)
    aud = next((s for s in auds if (s.get("disposition") or {}).get("default")), auds[0] if auds else None)
    if not vid and aud:   # ogg/opus keep their tags on the audio stream; in video files those are
        for k, v in (aud.get("tags") or {}).items():   # track labels like "English", not song tags
            tags.setdefault(k.lower(), v)
    art = next((s for s in streams if (s.get("disposition") or {}).get("attached_pic")), None)

    def t(*keys):
        for k in keys:
            v = tags.get(k)
            if v not in (None, ""):
                return str(v).strip()
        return None

    dur = float(fmt.get("duration") or (aud or vid or {}).get("duration") or 0)
    tn, tt = _num_pair(t("track", "tracknumber", "trck"))
    dn, dt = _num_pair(t("disc", "discnumber", "tpos"))
    tt = tt or _num_pair(t("totaltracks", "tracktotal"))[0]
    dt = dt or _num_pair(t("totaldiscs", "disctotal"))[0]
    ext = os.path.splitext(path)[1].lower()

    meta = {
        "title": t("title") or os.path.splitext(os.path.basename(path))[0],
        "artist": t("artist", "album_artist", "albumartist"),
        "album": t("album"),
        "albumartist": t("album_artist", "albumartist", "album artist", "tpe2"),
        "genre": t("genre"),
        "composer": t("composer"),
        "comment": t("comment"),
        "grouping": t("grouping"),
        "description": t("synopsis", "description"),
        "year": _year(t("date", "year", "tdrc", "originaldate")),
        "track_nr": tn, "tracks": tt, "cd_nr": dn, "cds": dt,
        "compilation": 1 if (t("compilation", "tcmp", "cpil") or "0") not in ("0", "false") else 0,
        "tracklen": int(dur * 1000),
        "bitrate": int(float(fmt.get("bit_rate") or (aud or {}).get("bit_rate") or 0) / 1000),
        "samplerate": int((aud or {}).get("sample_rate") or 0),
        "size": os.path.getsize(path),
        "sort_artist": t("sort_artist"), "sort_album": t("sort_album"),
        "sort_title": t("sort_name"), "sort_albumartist": t("sort_album_artist"),
        "tvshow": t("show"), "tvnetwork": t("network"), "tvepisode": t("episode_id"),
        "season_nr": _num_pair(t("season_number"))[0],
        "episode_nr": _num_pair(t("episode_sort"))[0],
        "podcasturl": t("purl", "podcast_url"),
        "category": t("category"),
        "bpm": _num_pair(t("tbpm", "bpm", "tmpo"))[0],
    }
    stik_raw = t("media_type", "stik")
    stik = _num_pair(stik_raw)[0]
    if vid:
        guess = parse_video_filename(path)
        if stik == 6:
            kind = I.MUSICVIDEO
        elif stik == 10 or meta["tvshow"] or guess["kind"] == I.TVSHOW:
            kind = I.TVSHOW
        elif stik == 9 or (stik_raw is None and _looks_like_movie(path, guess, dur)):
            kind = I.MOVIE
        else:
            kind = I.HOME_VIDEO   # iTunes' "Home Video" (stik 0), or an untagged clip
        if t("podcast") == "1" or meta["podcasturl"]:
            kind = I.VIDEO_PODCAST
        if kind == I.TVSHOW and guess["kind"] == I.TVSHOW:
            for k in ("tvshow", "season_nr", "episode_nr", "tvepisode"):
                meta[k] = meta[k] or guess[k]
            # Encoders like WinX stamp the source filename (or their own name) into tags.
            if not t("title") or _looks_like_filename(meta["title"]):
                meta["title"] = guess["title"]
            if meta["artist"] and "converter" in meta["artist"].lower():
                meta["artist"] = None
        elif kind in (I.MOVIE, I.HOME_VIDEO):
            if not t("title") or _looks_like_filename(meta["title"]):
                meta["title"] = guess["title"]
            meta["year"] = meta["year"] or guess.get("year", 0)
            if meta["artist"] and "converter" in meta["artist"].lower():
                meta["artist"] = None
        if kind == I.TVSHOW:
            meta["album"] = meta["album"] or (f"{meta['tvshow']}, Season {meta['season_nr']}"
                                              if meta["tvshow"] else None)
            meta["artist"] = meta["artist"] or meta["tvshow"]
    else:
        if ext == ".m4b" or stik == 2 or (meta["genre"] or "").lower() in ("audiobook", "audiobooks"):
            kind = I.AUDIOBOOK
        elif t("podcast") == "1" or meta["podcasturl"] or (meta["genre"] or "").lower() == "podcast":
            kind = I.PODCAST
        else:
            kind = I.AUDIO
    meta["mediatype"] = kind
    meta["_probe"] = {
        "format": fmt.get("format_name", ""),
        "video": _stream_brief(vid), "audio": _stream_brief(aud),
        "art_stream": art.get("index") if art else None,
        "duration": dur, "ext": ext, "bitrate": int(float(fmt.get("bit_rate") or 0)),
    }
    return meta


def _looks_like_filename(s):
    return bool(re.search(r"[._](S\d\dE\d\d|720p|1080p|x26[45]|WEB)", s or "", re.I))


def _stream_brief(s):
    if not s:
        return None
    return {k: s.get(k) for k in ("index", "codec_name", "profile", "level", "width", "height",
                                  "pix_fmt", "sample_rate", "channels", "bits_per_raw_sample",
                                  "bits_per_sample", "sample_fmt", "bit_rate", "r_frame_rate",
                                  "sample_aspect_ratio", "field_order")}


# ----------------------------------------------------------- compatibility

def _rate_ok(a):
    return int(a.get("sample_rate") or 0) <= 48000 and int(a.get("channels") or 0) <= 2


def _bits(a):
    for k in ("bits_per_raw_sample", "bits_per_sample"):
        try:
            v = int(a.get(k) or 0)
            if v:
                return v
        except ValueError:
            pass
    return 16 if (a.get("sample_fmt") or "").startswith("s16") else 24


def needs_conversion(meta):
    """Returns None if the iPod can play the file as-is, else a short reason."""
    p = meta["_probe"]
    a, v, ext, fmt = p["audio"], p["video"], p["ext"], p["format"]
    if v:
        if "mp4" not in fmt and "mov" not in fmt:
            return "container"
        vc = v.get("codec_name")
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        if w > 640 or h > 480:
            return f"{w}×{h} is larger than 640×480"
        if (v.get("pix_fmt") or "yuv420p") != "yuv420p":
            return "pixel format"
        if vc == "h264":
            prof = (v.get("profile") or "").lower()
            if "baseline" not in prof:
                return f"H.264 {v.get('profile')} profile (needs Baseline)"
            if int(v.get("level") or 0) > 30:
                return "H.264 level above 3.0"
        elif vc == "mpeg4":
            if "simple profile" != (v.get("profile") or "").lower():
                return f"MPEG-4 {v.get('profile')}"
        else:
            return f"{vc} video"
        if a and not (a.get("codec_name") == "aac" and (a.get("profile") or "LC") == "LC" and _rate_ok(a)):
            return "audio track"
        if int(p.get("bitrate") or 0) > 5_500_000:
            return "bitrate"
        if ext not in (".m4v", ".mp4"):
            return "remux"
        return None
    if not a:
        return "no audio"
    c = a.get("codec_name")
    if c == "mp3" and _rate_ok(a) and ext == ".mp3":
        return None
    if c == "aac" and (a.get("profile") or "LC") == "LC" and _rate_ok(a) and ext in (".m4a", ".m4b", ".mp4"):
        return None
    if c == "alac" and _rate_ok(a) and _bits(a) <= 16 and ext in (".m4a", ".mp4"):
        return None
    if c in ("pcm_s16le",) and _rate_ok(a) and ext == ".wav":
        return None
    if c in ("pcm_s16be",) and _rate_ok(a) and ext in (".aif", ".aiff"):
        return None
    return f"{c} {a.get('sample_rate')}Hz"


def is_lossless(meta):
    a = meta["_probe"]["audio"] or {}
    c = a.get("codec_name") or ""
    return c in ("flac", "alac", "ape", "wavpack", "tta", "mlp", "truehd") or c.startswith("pcm_") \
        or c.startswith("dsd")


# ----------------------------------------------------------------- artwork

ART_NAMES = ("cover", "folder", "front", "albumart", "album", "artwork", "thumb")


def _normalize_art(data, max_px=600):
    """Re-encode to a plain baseline JPEG (handles PNG/CMYK/progressive/huge)."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im = im.convert("RGB")
        im.thumbnail((max_px, max_px))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=90)
        return out.getvalue()
    except Exception:
        return None


def extract_artwork(path, meta=None):
    """Embedded art → folder image → (video) a frame. Returns JPEG bytes or None."""
    meta = meta or probe(path)
    p = meta["_probe"]
    data = None
    if p.get("art_stream") is not None:
        r = osdeps.run([osdeps.tool("ffmpeg"), "-v", "error", "-i", path, "-map", f"0:{p['art_stream']}",
                            "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "-"],
                           capture_output=True)
        if r.returncode == 0 and r.stdout:
            data = r.stdout
    if not data and not p.get("video"):
        d = os.path.dirname(path)
        try:
            imgs = [f for f in os.listdir(d) if os.path.splitext(f)[1].lower() in IMAGE_EXT]
        except OSError:
            imgs = []
        pick = None
        for name in ART_NAMES:
            pick = next((f for f in imgs if os.path.splitext(f)[0].lower().startswith(name)), None)
            if pick:
                break
        if not pick and len(imgs) == 1:
            pick = imgs[0]
        if pick:
            with open(os.path.join(d, pick), "rb") as f:
                data = f.read()
    if not data and p.get("video"):
        at = max(1.0, min(p.get("duration", 0) * 0.1, 300))
        r = osdeps.run([osdeps.tool("ffmpeg"), "-v", "error", "-ss", str(at), "-i", path, "-frames:v", "1",
                            "-vf", "scale=480:-2", "-f", "image2pipe", "-c:v", "png", "-"],
                           capture_output=True)
        if r.returncode == 0 and r.stdout:
            data = r.stdout
    return _normalize_art(data) if data else None


def load_image_file(path):
    with open(path, "rb") as f:
        return _normalize_art(f.read())


# -------------------------------------------------------------- conversion

class Cancelled(Exception):
    pass


def _target_rate(a):
    sr = int((a or {}).get("sample_rate") or 44100)
    if sr <= 48000:
        return sr if sr in (32000, 44100, 48000) else 44100
    return 44100 if sr % 44100 == 0 else 48000


def run_ffmpeg(args, duration, progress=None, cancel=None):
    """Run ffmpeg, reporting progress (0..1). Raises Cancelled / RuntimeError."""
    cmd = [osdeps.tool("ffmpeg"), "-y", "-v", "error", "-nostdin", "-progress", "pipe:1"] + args
    proc = osdeps.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    err = []
    threading.Thread(target=lambda: err.extend(proc.stderr.readlines()), daemon=True).start()
    out = args[-1] if args and args[-1] not in ("-", "pipe:1") else None

    def drop_partial():
        if out and os.path.isfile(out):
            try:
                os.unlink(out)
            except OSError:
                pass
    for line in proc.stdout:
        if cancel and cancel.is_set():
            proc.kill()
            proc.wait()
            drop_partial()
            raise Cancelled()
        if line.startswith("out_time_us=") and duration and progress:
            try:
                progress(min(1.0, int(line.split("=")[1]) / 1e6 / duration))
            except ValueError:
                pass
    proc.wait()
    if cancel and cancel.is_set():
        drop_partial()
        raise Cancelled()
    if proc.returncode != 0:
        drop_partial()
        raise RuntimeError("ffmpeg failed: " + "".join(err)[-400:])


def convert_audio(path, meta, out_dir, settings, progress=None, cancel=None):
    """Convert to ALAC (lossless sources, if enabled) or AAC-LC."""
    a = meta["_probe"]["audio"] or {}
    lossless = is_lossless(meta) and settings.get("lossless_target", "alac") == "alac"
    base = os.path.splitext(os.path.basename(path))[0]
    out = os.path.join(out_dir, hashlib.md5(path.encode()).hexdigest()[:8] + "-" + base[:60] + ".m4a")
    args = ["-i", path, "-map", "0:a:0", "-vn", "-map_metadata", "0", "-ac", "2", "-ar", str(_target_rate(a))]
    if lossless:
        args += ["-c:a", "alac", "-sample_fmt", "s16p"]
    else:
        args += ["-c:a", "aac", "-b:a", f"{settings.get('aac_bitrate', 256)}k"]
    run_ffmpeg(args + ["-f", "ipod", out], meta["_probe"]["duration"], progress, cancel)
    return out


VIDEO_PRESETS = {
    # Best quality per MB, plays on every iPod classic. Default.
    "h264": "H.264 Baseline 3.0 (recommended)",
    # Same as what WinX's iPod profile produced for you: MPEG-4 Part 2 Simple Profile.
    "mpeg4": "MPEG-4 Simple Profile (WinX-style)",
}
VIDEO_QUALITY = {"standard": (1200, 128), "high": (2000, 160), "max": (2500, 160)}


def convert_video(path, meta, out_path, settings, progress=None, cancel=None, remux_only=False):
    p = meta["_probe"]
    a = p["audio"]
    common_tags = []
    for key, val in (("title", meta.get("title")), ("show", meta.get("tvshow")),
                     ("season_number", meta.get("season_nr") or None),
                     ("episode_sort", meta.get("episode_nr") or None),
                     ("episode_id", meta.get("tvepisode")), ("network", meta.get("tvnetwork")),
                     ("artist", meta.get("artist")), ("album", meta.get("album")),
                     ("description", (meta.get("description") or "")[:255] or None),
                     ("synopsis", meta.get("description") if len(meta.get("description") or "") > 255 else None),
                     ("genre", meta.get("genre")), ("date", meta.get("year") or None),
                     ("media_type", {I.TVSHOW: 10, I.MOVIE: 9, I.MUSICVIDEO: 6,
                                     I.HOME_VIDEO: 0}.get(meta.get("mediatype")))):
        if val not in (None, ""):
            common_tags += ["-metadata", f"{key}={val}"]
    v = p["video"]
    vmap = f"0:{v['index']}" if v.get("index") is not None else "0:v:0"
    amap = (f"0:{a['index']}" if a.get("index") is not None else "0:a:0") if a else None
    if remux_only:
        args = ["-i", path, "-map", vmap, "-c:v", "copy"]
        if a:
            args += ["-map", amap, "-c:a", "copy"]
        run_ffmpeg(args + common_tags + ["-movflags", "+faststart", "-f", "mp4", out_path],
                   p["duration"], progress, cancel)
        return out_path
    vkbps, akbps = VIDEO_QUALITY.get(settings.get("video_quality", "high"), VIDEO_QUALITY["high"])
    vkbps = _fit_bitrate(vkbps, akbps if a else 0, p["duration"])
    tw, th = video_target_size(v)
    dev = vaapi_device() if settings.get("hw_decode", True) and _gpu_friendly(v) else None
    if dev:
        # The graphics chip decodes and resizes; the CPU only has to encode the small picture.
        pre = ["-init_hw_device", f"vaapi=va:{dev}", "-hwaccel", "vaapi", "-hwaccel_device", "va",
               "-hwaccel_output_format", "vaapi"]
        vf = f"scale_vaapi=w={tw}:h={th}:mode=hq:format=nv12,hwdownload,format=nv12,format=yuv420p,setsar=1"
    else:
        # bwdif only touches frames flagged interlaced (DVD/TV sources); the scale fixes
        # non-square pixels (anamorphic DVDs) so the picture isn't squashed.
        pre = []
        vf = f"bwdif=mode=send_frame:deint=interlaced,scale={tw}:{th}:flags=lanczos,setsar=1,format=yuv420p"
    args = pre + ["-i", path, "-map", vmap]
    if a:
        args += ["-map", amap]
    args += ["-vf", vf, "-fpsmax", "30"]
    if settings.get("video_codec", "h264") == "mpeg4":
        args += ["-c:v", "mpeg4", "-profile:v", "0", "-vtag", "mp4v", "-b:v", f"{vkbps}k",
                 "-maxrate", f"{int(vkbps * 1.6)}k", "-bufsize", f"{vkbps * 2}k", "-qmin", "2", "-mbd", "rd",
                 "-trellis", "2", "-flags", "+mv4+aic"]
    else:
        args += ["-c:v", "libx264", "-profile:v", "baseline", "-level:v", "3.0", "-preset", "medium",
                 "-b:v", f"{vkbps}k", "-maxrate", f"{int(vkbps * 1.25)}k", "-bufsize", f"{vkbps * 2}k",
                 "-x264-params", "ref=3"]
    if a:
        args += ["-c:a", "aac", "-b:a", f"{akbps}k", "-ac", "2", "-ar", "44100"]
    args += ["-map_metadata", "-1", "-map_chapters", "-1"] + common_tags
    args += ["-movflags", "+faststart", "-brand", "M4V ", "-f", "mp4", out_path]
    try:
        run_ffmpeg(args, p["duration"], progress, cancel)
    except RuntimeError:
        if not dev:
            raise
        # Some files the graphics chip can't decode after all: do it on the CPU instead.
        return convert_video(path, meta, out_path, dict(settings, hw_decode=False), progress, cancel)
    return out_path


# Codecs worth handing to the GPU. MPEG-2 (DVDs) is left to the CPU: it's cheap to decode
# and often interlaced, which the CPU path deinterlaces.
GPU_CODECS = {"hevc", "h264", "vp9", "av1"}
_vaapi = None
_vaapi_lock = threading.Lock()


def _gpu_friendly(v):
    return (v.get("codec_name") in GPU_CODECS
            and (v.get("field_order") or "progressive") in ("progressive", "unknown")
            and (v.get("pix_fmt") or "") in ("yuv420p", "yuvj420p", "yuv420p10le", "nv12", "p010le"))


def vaapi_device():
    """The render node of a graphics chip ffmpeg can decode and resize video on through
    VA-API (AMD/Intel), or None. Checked once per run."""
    global _vaapi
    with _vaapi_lock:
        if _vaapi is None:
            _vaapi = ""
            nodes = [] if not osdeps.IS_LINUX else sorted(n for n in os.listdir("/dev/dri") if n.startswith("renderD")) \
                if os.path.isdir("/dev/dri") else []
            for n in nodes:
                try:
                    drv = os.path.basename(os.readlink(f"/sys/class/drm/{n}/device/driver"))
                except OSError:
                    continue
                if drv not in ("amdgpu", "radeon", "i915", "xe"):
                    continue   # NVIDIA has no VA-API decoder, and waking a laptop's dGPU costs battery
                dev = f"/dev/dri/{n}"
                try:
                    r = osdeps.run([osdeps.tool("ffmpeg"), "-v", "error", "-init_hw_device", f"vaapi=va:{dev}",
                                        "-filter_hw_device", "va", "-f", "lavfi", "-i",
                                        "color=c=black:s=64x64:d=0.1", "-vf",
                                        "format=nv12,hwupload,scale_vaapi=w=32:h=32,hwdownload,format=nv12",
                                        "-f", "null", "-"], capture_output=True, timeout=20)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if r.returncode == 0:
                    _vaapi = dev
                    break
        return _vaapi or None


def parallel_jobs(settings, video=True):
    """How many conversions to run at once: one, unless Preferences says otherwise
    (running two was slower in real use, though a benchmark suggested otherwise)."""
    n = settings.get("convert_jobs", 0) or 0
    return max(1, int(n)) if n else 1


def video_target_size(v, max_w=640, max_h=480):
    """Display size of a video stream (honouring its pixel aspect ratio), fitted
    inside the iPod's 640×480 and rounded to even numbers."""
    w, h = int(v.get("width") or 640), int(v.get("height") or 480)
    sar = str(v.get("sample_aspect_ratio") or "1:1")
    try:
        sn, sd = (int(x) for x in sar.split(":"))
        dw = w * sn / sd if sn > 0 and sd > 0 else w
    except ValueError:
        dw = w
    f = min(max_w / dw, max_h / h, 1.0)
    even = lambda x: max(2, int(round(x / 2)) * 2)  # noqa: E731
    return min(even(dw * f), max_w), min(even(h * f), max_h)


def _fit_bitrate(vkbps, akbps, duration):
    """Lower the video bitrate when a long film would pass the iPod's 4 GB per-file limit."""
    if duration <= 0:
        return vkbps
    budget = MAX_FILE_BYTES * 0.96 * 8 / 1000 / duration - akbps - 16
    if budget < 250:
        raise RuntimeError(f"At {fmt_hours(duration)} this video can't fit in the iPod's 4 GB per-file "
                           f"limit at a watchable quality; split it into parts first.")
    return int(min(vkbps, budget))


def fmt_hours(sec):
    h, m = divmod(int(sec) // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def prepare_for_ipod(path, meta, settings, tmpdir, progress=None, cancel=None):
    """Return (file_to_copy, meta_for_it, converted?)"""
    reason = needs_conversion(meta)
    if reason is None:
        return path, meta, False
    if meta["_probe"]["video"]:
        out = os.path.join(tmpdir, hashlib.md5(path.encode()).hexdigest()[:8] + ".m4v")
        convert_video(path, meta, out, settings, progress, cancel, remux_only=(reason == "remux"))
    else:
        out = convert_audio(path, meta, tmpdir, settings, progress, cancel)
    new = probe(out)
    # keep the original tags/kind (they're better than what survived conversion)
    keep = {k: v for k, v in meta.items() if k not in ("size", "bitrate", "samplerate", "_probe", "tracklen")}
    new.update(keep)
    if new["size"] > MAX_FILE_BYTES:
        raise RuntimeError("Converted file is over the iPod's 4 GB per-file limit; "
                           "lower the video quality in Preferences.")
    return out, new, True


def filetype_for(meta):
    p = meta["_probe"]
    if p["video"]:
        return "MPEG-4 video file"
    c = (p["audio"] or {}).get("codec_name")
    return {"mp3": "MPEG audio file", "aac": "AAC audio file", "alac": "Apple Lossless audio file",
            "pcm_s16le": "WAV audio file", "pcm_s16be": "AIFF audio file"}.get(c, "Audio file")


def ipod_fields(meta):
    """Turn a probed (and possibly user-edited) meta dict into libgpod fields."""
    mt = meta.get("mediatype", I.AUDIO)
    p = meta["_probe"]
    out = {k: v for k, v in meta.items() if not k.startswith("_") and v not in (None, "")}
    out["filetype"] = filetype_for(meta)
    out["mediatype"] = mt
    c = (p["audio"] or {}).get("codec_name")
    out["type1"] = 0
    out["type2"] = 1 if c == "mp3" else 0
    if p["video"]:
        out["movie_flag"] = 1
    if mt & (I.PODCAST | I.AUDIOBOOK | I.MOVIE | I.TVSHOW | I.HOME_VIDEO):
        out["remember_playback_position"] = 1
        out["skip_when_shuffling"] = 1
    if mt & I.PODCAST:
        out["mark_unplayed"] = 2
        out["flag4"] = 1  # show description/date line in the Podcasts menu
    out.setdefault("artist", None)
    for k in ("year", "track_nr", "tracks", "cd_nr", "cds", "season_nr", "episode_nr", "bpm", "compilation"):
        if not out.get(k):
            out.pop(k, None)
    return out


def tmpdir():
    d = os.path.join(osdeps.CACHE_DIR, "convert")
    os.makedirs(d, exist_ok=True)
    return d


def embed_mp4_art(path, jpeg):
    """Put cover art into an .m4v/.mp4 so it survives re-adding the file later."""
    try:
        from mutagen.mp4 import MP4, MP4Cover
        f = MP4(path)
        f["covr"] = [MP4Cover(jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
        f.save()
        return True
    except Exception:  # noqa: BLE001
        return False
