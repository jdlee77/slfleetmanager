# Starlink fleet SD card image

A ready-made SD card for a Raspberry Pi 5, 4, 3 or Zero 2 W: Raspberry Pi OS Lite (64-bit)
with the Starlink agent, receiver and web dashboard already on it. You write it
with Raspberry Pi Imager, fill in one settings file, and boot. The Pi sets
itself up on first boot, with no internet needed for the Starlink parts.

## 1. Get the image

- **From a release:** download `starlink-fleet-<date>.img.xz` from the
  repository's Releases page.
- **From a build:** in the repository's Actions tab, open the latest
  "Build SD card image" run and download `starlink-fleet-image`. It's a .zip:
  unzip it to get the `.img.xz`.

The `.sha256` file next to it holds the checksum, if you want to check the download.

## 2. Write it with Raspberry Pi Imager

1. Open Raspberry Pi Imager (version 2.0 or later) and choose your model, for
   example **Raspberry Pi 5** or **Raspberry Pi Zero 2 W**.
2. For the operating system, scroll to the bottom and choose **Use custom**, then
   pick the `.img.xz` file. There's no need to unpack it.
3. Choose your SD card.
4. If Imager offers customisation settings, use them:
   - **Hostname**, for example `pi-home`. This becomes the dashboard address,
     `http://pi-home.local:8080/`.
   - **Username and password**, so you can log in over SSH later.
   - **Wi-Fi**, only if the Pi won't be on Ethernet: the Starlink router's
     network (or the Mini's). A Zero 2 W has no Ethernet port and joins
     2.4 GHz Wi-Fi only.
   - **SSH** turned on.
5. Write the card.

**If Imager doesn't offer customisation for a custom image:** load the
repository file instead. In Imager's app options, set the content repository to
`starlink-os-list.json` from the same release. "Starlink Fleet" then appears in
Imager's operating system list, and Imager handles it like the standard
Raspberry Pi OS, settings screen included.

## 3. Fill in starlink.txt

Take the card out and put it back in. A drive called **bootfs** appears. Open
`starlink.txt` on it in Notepad and set at least:

| Setting | What to put |
|---|---|
| `ROLE` | `all` for a Pi that keeps its own data and dashboard (start here); `agent` for a field Pi that reports to a central receiver |
| `SITE`, `DISH_NAME` | How this site and dish appear on the dashboard |
| `DASHBOARD_PASSWORD` | At least 8 characters. Leave it blank and one is made for you; see it with `sudo starlink-status` over SSH |
| `RECEIVER_URL`, `TOKEN` | Field Pi only: from the central receiver's setup |
| `WIFI_SSID`, `WIFI_PASSWORD` | Only if you didn't set Wi-Fi in Imager and the Pi isn't on Ethernet |
| `READONLY` | `yes` for a Pi left unattended at a site |
| `LAT`, `LON` | Optional: the site's position for the map, if the dish doesn't share its own (e.g. `39.7392` and `-104.9903`) |
| `GPS` | `yes` if a USB GPS receiver is plugged into the Pi (needs internet on first boot) |
| `GITHUB_TOKEN` | Read-only GitHub token so the Pi can see new releases (the repository is private). Removed from the card once set up |
| `AUTO_UPDATE` | `yes` to install new releases by itself (checked daily); otherwise install from the dashboard's Admin page |

Save the file and eject the card. Passwords and keys are wiped from the card
once the Pi has stored them.

## 4. Boot

Plug the Pi into the Starlink router with Ethernet (or rely on the Wi-Fi you
set), then power it on. The first boot takes about 5 to 10 minutes.

When it's done, open `http://<hostname>.local:8080/` from a phone or computer
on the same network and sign in as **admin** with the dashboard password. If
`.local` names don't work on your computer, use the Pi's IP address from your
router's device list.

To see how setup went without logging in, put the card back in your computer
and open **starlink-status.txt** on the bootfs drive. If setup didn't finish,
it says why. Fix `starlink.txt` and boot again: setup retries at every boot
until it succeeds.

Over SSH:

| Task | Command |
|---|---|
| Show the setup state, dashboard address and a generated password | `sudo starlink-status` |
| Change settings later | `sudo /opt/starlink-setup/wizard.sh` |
| Follow the logs | `journalctl -u starlink-firstboot -u starlink-agent -u starlink-receiver -f` |
| Full setup log | `/var/log/starlink-setup.log` |

## Build the image yourself

On Linux (Debian or Ubuntu), from the repository folder:

```bash
sudo apt install curl xz-utils e2fsprogs mtools python3-pip
image/build-image.sh
```

It downloads the latest Raspberry Pi OS Lite (64-bit) and checks its checksum,
adds the files without mounting anything (no root needed), and writes
`image/out/`. Set `RELEASE_URL` to the address the image will be downloaded from,
so `starlink-os-list.json` points at it.

## What's in the image

| Path | What it is |
|---|---|
| `/boot/firmware/starlink.txt` | The settings you fill in |
| `/opt/starlink-setup/` | The agent, receiver, dashboard, setup wizard, and the Python packages for an offline install |
| `/usr/local/sbin/starlink-firstboot` | Runs once at first boot: reads `starlink.txt` and runs the wizard unattended |
| `/etc/systemd/system/starlink-firstboot.service` | Starts it after Imager's own first-boot settings have finished |
| `/usr/local/sbin/starlink-status` | Shows the state of the setup |

Everything else is the standard Raspberry Pi OS Lite image.
