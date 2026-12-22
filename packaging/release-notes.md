First release of Orchard, a native iPod manager for the iPod classic and other click-wheel iPods.

**Downloads**
- **Linux** (Ubuntu 24.04+ / Debian 13+): `orchard_1.0.0_amd64.deb`. Install with `sudo apt install ./orchard_1.0.0_amd64.deb`.
- **Windows** 10/11 (64-bit): `Orchard-1.0.0-windows-x64.zip`. Unzip and run `Orchard\Orchard.exe`. SmartScreen may warn the app is unrecognised: **More info → Run anyway**.
- **macOS** 12+: `Orchard-1.0.0-macos-arm64.dmg` (Apple silicon) or `Orchard-1.0.0-macos-intel.dmg` (Intel). The app isn't signed, so the first time right-click it and choose **Open**. The Mac builds are added to this release as they finish, so they may appear a while after the others.

**What it does**
- Music, movies, TV shows, music videos, plain videos, podcasts, audiobooks and voice memos on the iPod; playlists, ratings, photos, notes, contacts and calendars.
- Converts what the iPod can't play on the way over: FLAC to Apple Lossless, Ogg/Opus/WMA to AAC, and MKV/WebM/AVI and other video to H.264 the iPod classic plays.
- TV episode details and posters from TheTVDB (needs your own API key).
- Last.fm scrobbling of iPod and Orchard plays.
- Keeps albums with featured artists together in Cover Flow.

Each build ran Orchard's self-test before release: it converted a FLAC and an MKV, wrote a signed database to a pretend iPod classic and read it back.
