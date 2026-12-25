# Orchard

**Website:** https://dqfc.github.io/Orchard

A native GTK 4 app for managing a click-wheel iPod, built for the **iPod classic** (6th/7th gen).
It uses `libgpod` (compiled in), so the database gets the hash58 signature the classic's firmware
requires, and album art is written in the sizes the iPod asks for. Music, movies, TV shows and other
video are converted to formats the iPod can play on the way over.

## Download

Get the build for your system from the [Releases](https://github.com/dqfc/Orchard/releases) page:

- **Linux** (Ubuntu 24.04+ / Debian 13+): add the [dqfc apt repository](https://github.com/dqfc/apt) so
  Orchard updates with the rest of your system:

  ```bash
  sudo wget -O /etc/apt/keyrings/dqfc.gpg https://dqfc.github.io/apt/dqfc.gpg
  echo "deb [signed-by=/etc/apt/keyrings/dqfc.gpg arch=amd64] https://dqfc.github.io/apt stable main" | sudo tee /etc/apt/sources.list.d/dqfc.list
  sudo apt update && sudo apt install orchard
  ```

  Or download `orchard_<version>_amd64.deb` and run `sudo apt install ./orchard_*.deb`. Then start
  Orchard from your app menu.
- **Windows** (10/11, 64-bit): unzip `Orchard-<version>-windows-x64.zip` anywhere and run
  `Orchard\Orchard.exe`. Windows SmartScreen may warn that the app is unrecognised: choose
  **More info → Run anyway**.
- **macOS** (12+, `arm64` for Apple silicon, `intel` for Intel Macs): open the `.dmg` and drag Orchard into Applications. The app isn't
  signed by Apple, so the first time right-click it and choose **Open**, or allow it under
  **System Settings → Privacy & Security**.

The Windows and macOS builds include ffmpeg and GStreamer; nothing else needs installing.

## What it does

- **Library**: add files or folders (they're indexed where they are, never moved). Browse by Songs
  or an Albums grid with cover art, search, play, and edit tags with Get Info (Ctrl+I).
- **iPod**: Music, Movies, TV Shows, Music Videos, Videos, Podcasts, Audiobooks, and Voice Memos;
  playlists (create, rename, reorder, delete); ratings; Copy to Computer.
- **Sending things to the iPod**: use **Add to iPod**, drag files onto the iPod in the sidebar,
  or use **Sync Library to iPod…**. Duplicates are skipped. Anything the iPod can't play gets
  converted on the way:
  - FLAC, hi-res and other lossless audio becomes Apple Lossless at 16-bit up to 48 kHz (or AAC, in Preferences)
  - OGG, Opus, WMA and HE-AAC become AAC-LC at 256 kbps
  - Video becomes H.264 Baseline (see below)
- **Photos**: albums are resized by libgpod for the screen and TV-out.
- **Notes / Contacts / Calendars**: .txt, .vcf and .ics files. The Recordings folder can be
  played or saved.
- **Summary page**: model, serial, firmware, and a capacity bar. Eject and Erase are here too.

## Plain videos

**Videos** is for clips that aren't movies, TV or music videos (phone videos, recordings, downloads).
A video is filed as a Movie only when it looks like one: a release-style name (1080p, BluRay…), a year
plus feature length, or over 75 minutes; a TV episode needs an S01E02-style name or show tags. Anything
else goes in Videos. Change it any time with Get Info or in the Convert dialog.

The iPod classic's firmware has no menu for these. On the iPod they're stored as Movies (so they show
under **Videos → Movies**) with "Home Video" written in a hidden field, so Orchard still knows which
ones they are.

To keep them apart from real movies, Orchard also keeps a **Videos** playlist on the iPod holding just
the plain videos, in title order (on the iPod: **Videos → Video Playlists → Videos**). It's updated after
every change and when the iPod connects, and removed when there are no plain videos. A playlist you made
yourself called "Videos" with anything other than videos in it is left alone. Turn it off in Preferences.

## Albums with featured artists

The iPod classic's Cover Flow splits an album by each track's own artist (it ignores the album
artist), so one track credited "Artist, Guest" shows up as a second "Some Album". After
every change and when the iPod connects, Orchard fixes this on the iPod the way the iTunes Store
writes such tracks: artist "Artist", title "Song (feat. Guest)", and it fills in a missing album
artist. This only touches tracks that split an album; albums by one artist, and different albums that
just share a name, are left alone. Your files and library keep their original tags, and Orchard still
knows the two forms are the same song. The library's album grid groups the same way.

## TheTVDB

Orchard can fill in TV episodes from [TheTVDB](https://thetvdb.com): the show's proper name, episode
title, synopsis, network, genre, air year, and the season poster as artwork (the series poster when a
season has none). It needs your own API key: sign in at thetvdb.com, get one from
<https://thetvdb.com/api-information>, and paste it into **Menu → TheTVDB…** (plus your subscriber PIN if
your key needs one). The key is kept in the desktop keyring.

- **Convert Video for iPod** looks episodes up as soon as they're added (untick that in the TheTVDB
  window), or press **Look Up Episodes**. Each row shows what it matched; you can still edit the boxes.
  The poster and synopsis are written into the converted .m4v too.
- **Episodes already in the library or on the iPod:** select them, right-click, **Get Episode Info from
  TheTVDB**.
- Matching uses the show name, season and episode, and the episode title from the file name: a file
  with the wrong numbers but a recognisable title (or a special with no episode number) lands on the
  right episode. When several shows share a name, the one that actually has that episode wins, and the
  choice is remembered. If a show is matched wrongly, fix its name in Get Info and look it up again.
- Answers are cached for a week in `~/.cache/orchard/tvdb`.

## Last.fm

**Menu → Last.fm…** asks for your Last.fm username and password. It uses the old Audioscrobbler 1.2.1
protocol, so you don't need an API key. Only an MD5 hash of the password is kept, in your desktop
keyring (or in `~/.config/orchard/lastfm-auth.json`, readable only by you, if there's no keyring).

- **iPod plays:** the iPod keeps a "Play Counts" file listing how many times each song was played
  since the last sync and when it was last played. Orchard copies those plays into a queue the moment
  the iPod connects, before it changes anything (the next database write clears that file). If a
  song was played more than once, the earlier plays are placed back to back before the last one.
  Only music and music videos are sent, not podcasts, audiobooks, TV shows, movies or voice memos.
- **Orchard plays:** a song counts once half of it, or 4 minutes, has played. "Now playing" is sent too.
- **Sending:** this happens automatically when the iPod connects, or with **Menu → Send Plays to
  Last.fm**. Anything that can't be sent stays queued in `~/.local/share/orchard/scrobbles.json`.
  Last.fm may ignore plays more than two weeks old, so connect the iPod regularly.

## The video format the iPod classic likes

The iPod reports these limits in `iPod_Control/Device/SysInfoExtended`:

| | |
|---|---|
| Container | `.m4v` / `.mp4` (MPEG-4, `M4V ` brand), max 4 GB per file |
| Video, option 1 | **H.264 Baseline Profile, Level 3.0**, up to **640×480**, ≤ 30 fps, 8-bit 4:2:0, ≤ ~2.5 Mbps |
| Video, option 2 | MPEG-4 Part 2 **Simple Profile**, up to 640×480 |
| Audio | **AAC-LC**, stereo, ≤ 48 kHz, ~128–160 kbps |

Many converters (WinX and others) produce MPEG-4 Simple Profile at 640×360 and ~1 Mbps. That works,
but H.264 Baseline looks noticeably better at the same size, so Orchard uses H.264 by default (you can
pick MPEG-4 in Preferences).

Use **Menu → Convert Video for iPod…** (Ctrl+Shift+V) to convert and tag files first (show, season,
episode, or movie title), or just drag an MKV onto the iPod and it converts automatically.
Episode numbers are picked up from names like `Show.Name.S01E04.1080p…mkv`.

**Speed:** on Linux, if there's an AMD or Intel graphics chip, it decodes and
resizes the video and the CPU only encodes the small picture. Files convert one at a time (ffmpeg
already uses every core for one file); Preferences → Conversions at once can raise that. If the
graphics chip can't decode a file, that file is converted on the CPU instead.

Equivalent ffmpeg command:

```bash
ffmpeg -i in.mkv -map 0:v:0 -map 0:a:0 \
  -vf "scale=w=640:h=480:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,format=yuv420p" \
  -fpsmax 30 -c:v libx264 -profile:v baseline -level:v 3.0 -b:v 2000k -maxrate 2500k -bufsize 4000k \
  -c:a aac -b:a 160k -ac 2 -ar 44100 -movflags +faststart -brand "M4V " out.m4v
```

## Using it on Windows and macOS

macOS and Windows mount the iPod by themselves (on Windows the iPod must be formatted for Windows,
i.e. FAT32). The iPod classic signs its database with its FireWire GUID. On Linux, libgpod's udev
helper stores it on the iPod; on macOS and Windows, Orchard reads it from the iPod's USB serial number
and saves it in `iPod_Control/Device/SysInfo` the first time.

Where Orchard keeps its library, settings and cache:

| | |
|---|---|
| Linux | `~/.local/share/orchard`, `~/.config/orchard`, `~/.cache/orchard` |
| macOS | `~/Library/Application Support/Orchard`, `~/Library/Caches/Orchard` |
| Windows | `%APPDATA%\Orchard`, `%LOCALAPPDATA%\Orchard\Cache` |

## Building from source

Linux (Debian/Ubuntu):

```bash
sudo apt install build-essential pkg-config libglib2.0-dev libgdk-pixbuf-2.0-dev zlib1g-dev \
  python3-gi python3-gi-cairo gir1.2-gtk-4.0 python3-pil python3-mutagen ffmpeg \
  libgtk-4-media-gstreamer gstreamer1.0-plugins-good gstreamer1.0-libav
./run-orchard
```

The C layer (`native/`) is built automatically on first run. `python3 -m orchard --self-test` checks
that everything works without an iPod. `packaging/linux/build-deb.sh` makes the .deb; the Windows
(MSYS2 UCRT64) and macOS (Homebrew on Apple silicon, conda-forge on Intel) builds use `packaging/orchard.spec` with PyInstaller. See
`.github/workflows/build.yml` for the exact steps on each system.

## Layout

- `native/ipodshim.c`: small C layer over libgpod (built automatically by `make`)
- `native/libgpod/`: libgpod 0.8.3 with Debian's patches, compiled into that layer (LGPL-2.1, see
  `native/libgpod/COPYING`). Its SQLite writer, needed only by the iPod nano 6G/7G, touch and
  iPhone, is left out.
- `orchard/osdeps.py`: the parts that differ between Linux, macOS and Windows
- `orchard/ipod.py`: ctypes bindings, device detection, eject, erase
- `orchard/media.py`: probing, iPod compatibility rules, conversion, artwork
- `orchard/device.py`: the iPod worker thread (every database write goes through it)
- `orchard/library.py`: local library index (`~/.local/share/orchard/library.json`)
- `orchard/app.py`, `orchard/widgets.py`: the GTK4 UI
- `site/`: the website. `.github/workflows/pages.yml` publishes it to GitHub Pages, then installs
  Orchard with apt the way the website says to and runs its self-test. The apt repository itself is
  [dqfc/apt](https://github.com/dqfc/apt): it picks up the .deb of each new release within an hour.

## Third-party software

The packaged builds include [libgpod](https://sourceforge.net/projects/gtkpod/) (LGPL-2.1),
[GTK](https://gtk.org) and [GStreamer](https://gstreamer.freedesktop.org) (LGPL),
[FFmpeg](https://ffmpeg.org) built with x264 (GPL), Python, PyGObject, Pillow and Mutagen. Their
sources are available from those projects, and from MSYS2 (Windows), Homebrew (Apple silicon Macs)
and conda-forge (Intel Macs), whose packages the builds use.
