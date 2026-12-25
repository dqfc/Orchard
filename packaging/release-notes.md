Orchard 1.0.1 fixes starting Orchard on Ubuntu 26.04, and adds an apt repository for Debian and Ubuntu.

**Changes**
- **Ubuntu 26.04:** Orchard 1.0.0 failed to start there because it needed an older libxml2 (`libxml2.so.2`) than 26.04 ships. Orchard no longer uses libxml2 at all: the iPod's device-info file is now read with GLib.
- **apt repository:** install and get updates with `apt` from the [dqfc apt repository](https://github.com/dqfc/apt) instead of downloading the `.deb` by hand. See the instructions below.
- **Website:** https://dqfc.github.io/Orchard

**Install with apt** (Debian 13+, Ubuntu 24.04+)
```
sudo wget -O /etc/apt/keyrings/dqfc.gpg https://dqfc.github.io/apt/dqfc.gpg
echo "deb [signed-by=/etc/apt/keyrings/dqfc.gpg arch=amd64] https://dqfc.github.io/apt stable main" | sudo tee /etc/apt/sources.list.d/dqfc.list
sudo apt update && sudo apt install orchard
```

**Downloads**
- **Linux** (Ubuntu 24.04+ / Debian 13+): `orchard_1.0.1_amd64.deb`. Install with `sudo apt install ./orchard_1.0.1_amd64.deb`, or use the apt repository above.
- **Windows** 10/11 (64-bit): `Orchard-1.0.1-windows-x64.zip`. Unzip and run `Orchard\Orchard.exe`. SmartScreen may warn the app is unrecognised: **More info → Run anyway**.
- **macOS** 12+: `Orchard-1.0.1-macos-arm64.dmg` (Apple silicon) or `Orchard-1.0.1-macos-intel.dmg` (Intel). The app isn't signed, so the first time right-click it and choose **Open**. The Mac builds are added to this release as they finish, so they may appear a while after the others.

Each build ran Orchard's self-test before release: it converted a FLAC and an MKV, wrote a signed database to a pretend iPod classic and read it back.
