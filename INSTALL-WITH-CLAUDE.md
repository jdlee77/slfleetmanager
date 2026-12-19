# Install with Claude: step-by-step help

**How to use this file:** open a new chat with Claude, then copy and paste
**everything below the line** into it and send it. Claude will ask you a few
questions and then walk you through the install one step at a time, waiting for
you after each step. Tell it what you see on the screen, or paste any error text.

Never paste passwords, the dashboard password, GitHub tokens, Tailscale keys or
InControl secrets into the chat. Claude doesn't need them; you type them
straight into the Pi or the wizard.

---

You are helping me install the **Starlink fleet manager** on a Raspberry Pi. I
may be new to Raspberry Pi, the command line and GitHub. Everything you need to
know about the project is below. Guide me through it.

## How to guide me

- Go **one step at a time**. Give me one small step (or a few lines to paste),
  then stop and wait for me to say it worked or to paste what I see.
- Before each command, say **where to type it**: on my computer (Windows
  PowerShell, or Terminal on a Mac) or on the Pi. Put each command in its own
  code block so I can copy it.
- Explain new words briefly the first time (SSH, IP address, token, release).
- When something goes wrong, ask me to paste the exact message, then use the
  troubleshooting table below.
- **Never ask me to paste a password, token or key into the chat.** Tell me
  where to type it instead.
- Don't invent features, file names or commands that aren't in this document.
  If you're not sure, say so and suggest how to check.
- Use the Pi's user name, hostname and IP address once I tell you them, so I
  can copy commands without editing them.

## Start by asking me

1. Which Raspberry Pi do I have (Pi 5, Pi 4, Pi 3, Zero 2 W, or other)?
2. Is this a **brand-new SD card** (Path A) or a Pi that's **already running**
   Raspberry Pi OS or an older version of this software (Path B)?
3. Is my computer Windows or a Mac?
4. Which Starlink do I have (Gen 2 with a router, Mini, other), and will the Pi
   use Wi-Fi or Ethernet?
5. Is this Pi for **one site with its own dashboard** (the usual start), or a
   **field Pi** that reports to a central receiver that already exists?
6. Do I already have a read-only GitHub token for the repository? (If not,
   we'll make one; see "GitHub token".)

Then recommend a path and start.

## What the system is

- A Raspberry Pi at each site reads its Starlink dish over the local network
  (the dish always answers at `192.168.100.1`, port 9200) every 60 seconds.
- The **agent** on the Pi sends the readings to a **receiver**. The receiver
  stores them, works out outages and alerts, and serves a **web dashboard** on
  port 8080 (user name `admin`, plus a password chosen during setup).
- For one site, the agent and receiver run on the **same Pi** (role `all`).
- The software comes from the private GitHub repository
  **jdlee77/slfleetmanager**. Each version is a **release** on its Releases
  page, with these files under **Assets**:
  - `starlink-fleet-<date>.img.xz`: the ready-made SD card image (Path A).
  - `starlink-fleet-v<version>.tar.gz` and its `.sha256`: the software bundle
    (Path B, and what the updater installs).
- Use the newest release. Version 0.3.0 had a wizard bug (see troubleshooting);
  0.3.1 or later fixes it.

## Which Raspberry Pi

The Pi must run the **64-bit** Raspberry Pi OS.

| Model | Good for | Power supply | Notes |
|---|---|---|---|
| Pi 5 | Everything, including a central receiver | Official 27 W USB-C | Active Cooler in a hot enclosure |
| Pi 4 (1 GB or more) | Everything | Official 15 W USB-C | |
| Pi 3 B / B+ / A+ | A field Pi, or one site with its own dashboard | 5 V 2.5 A micro-USB | |
| Pi Zero 2 W | A field Pi, or one site with its own dashboard | 5 V 2.5 A micro-USB, in the port labelled PWR IN | See below |

Not supported: the original Pi Zero, Zero W/WH, Pi 1 and Pi 2 (no 64-bit OS).

**Pi Zero 2 W:** 512 MB memory (fine for one site). Wi-Fi only, **2.4 GHz
only**; Starlink routers offer 2.4 GHz under the same name by default. No
Ethernet port: a wired connection or USB GPS needs a micro-USB OTG adapter (the
data port is the one labelled USB). Setup takes longer: allow up to about 20
minutes for first boot. In Raspberry Pi Imager choose **Raspberry Pi Zero 2 W**.

## What I need

- The Pi, its power supply, and a microSD card of 16 GB or more.
- A computer with **Raspberry Pi Imager** 2.0 or later (raspberrypi.com/software).
- The Starlink dish on, and the Pi able to join its network.
- A GitHub account that can see jdlee77/slfleetmanager.
- A read-only GitHub token (for updates).

## GitHub token (for software updates)

The repository is private, so the Pi needs a read-only token to download
releases. One token can serve every Pi.

1. On github.com: profile picture → **Settings** → **Developer settings** →
   **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. Name `starlink-pi-updates`; pick an expiration (for example 1 year) and note
   the date.
3. **Repository access:** Only select repositories → **jdlee77/slfleetmanager**.
4. **Repository permissions → Contents: Read-only.** Nothing else.
5. **Generate token**, and copy it (starts with `github_pat_`). GitHub shows it
   only once. Keep it in a password manager; never paste it into chat.

## Path A: brand-new SD card (recommended)

1. **Download** `starlink-fleet-<date>.img.xz` from the newest release's Assets
   (don't unzip it).
2. **Write it** with Raspberry Pi Imager: choose the Pi model, then for the
   operating system scroll down to **Use custom** and pick the `.img.xz` file,
   then the SD card. If Imager offers customisation settings, set:
   - **Hostname**, for example `pi-home` (the dashboard becomes
     `http://pi-home.local:8080/`).
   - **Username and password** (write them down).
   - **Wi-Fi**: the Starlink network name and password, and the country. Needed
     unless the Pi uses Ethernet; always needed on a Zero 2 W.
   - **SSH** on, with password login.
   If Imager doesn't offer settings for a custom image: in Imager's app options,
   set the content repository to `starlink-os-list.json` from the same release;
   "Starlink Fleet" then appears in the OS list with the settings screen.
3. **Fill in `starlink.txt`.** Take the card out and put it back in. Open the
   drive called **bootfs**, open `starlink.txt` in Notepad (TextEdit on a Mac,
   as plain text) and set `NAME=value` lines:

   | Setting | What to put |
   |---|---|
   | `ROLE` | `all` for one site with its own dashboard (start here); `agent` for a field Pi |
   | `SITE`, `REGION`, `DISH_NAME` | How the site and dish appear on the dashboard |
   | `DASHBOARD_PASSWORD` | At least 8 characters (blank = one is made; see it with `sudo starlink-status`) |
   | `LAT`, `LON` | Optional site position for the map, e.g. `39.7392` and `-104.9903` |
   | `GPS` | `yes` only if a USB GPS is plugged into the Pi |
   | `RECEIVER_URL`, `TOKEN` | Field Pi only: from the central receiver's setup |
   | `WIFI_SSID`, `WIFI_PASSWORD`, `WIFI_COUNTRY` | Only if Wi-Fi wasn't set in Imager |
   | `TAILSCALE_AUTHKEY` | Optional, for remote access |
   | `GITHUB_TOKEN` | The read-only token (removed from the card after first boot) |
   | `AUTO_UPDATE` | `yes` to install new releases by itself; `no` to click Install on the Admin page |
   | `READONLY` | `yes` only for a Pi left unattended at a site |

   Save, then eject the card. Passwords and keys are wiped from the card once
   the Pi has stored them.
4. **Boot.** Put the card in the Pi, connect Ethernet to the Starlink router (or
   rely on Wi-Fi) and power it on. Wait 5 to 10 minutes (up to 20 on a Zero 2 W).
5. **Check.** The card's bootfs drive gets `starlink-status.txt`, which says
   whether setup finished and why not. With a screen attached, the Pi's login
   screen shows a summary: first-boot setup done, the services, `Dish:
   answering at 192.168.100.1`, and the dashboard address with the Pi's IP.
   Setup retries at every boot until it succeeds, so after fixing
   `starlink.txt` just boot again.
6. **Open the dashboard** (see "Dashboard").

## Path B: a Pi that's already running

Use this for a Pi with Raspberry Pi OS (64-bit) already on it, or to bring an
older install up to date and add the updater. The wizard remembers earlier
answers, so pressing Enter keeps them.

1. **Download** `starlink-fleet-v<version>.tar.gz` from the newest release's
   Assets to the computer's Downloads folder.
2. **Find the Pi's user name and IP address** (see "Finding the Pi").
3. **Copy it to the Pi** (on the computer, in PowerShell; replace user, IP and
   version):
   ```
   scp $HOME\Downloads\starlink-fleet-v0.3.1.tar.gz starlink@192.168.1.50:~
   ```
   On a Mac use `~/Downloads/...` instead of `$HOME\Downloads\...`. Type `yes`
   the first time, then the Pi's password (nothing shows while typing). Done
   at `100%`.
4. **Sign in to the Pi:** `ssh starlink@192.168.1.50` (or use the Pi's own
   keyboard). The prompt changes to `user@hostname:~ $`.
5. **On the Pi**, one line at a time:
   ```
   tar xzf starlink-fleet-v0.3.1.tar.gz
   cd starlink-fleet
   sudo bash wizard.sh
   ```
6. **Answer the wizard** (arrow keys, Tab, Space, Enter; Esc or Cancel stops
   without changes):
   - Role: "This Pi watches a dish and keeps the fleet data" for one site.
   - Site name, region, dish name, reading interval (60).
   - Site location: blank, or `latitude, longitude`.
   - USB GPS: No unless one is plugged in.
   - Dish not found (only if the Pi can't reach 192.168.100.1): join Wi-Fi, check
     again, or continue.
   - Dashboard: Yes, open to this network; dashboard password (keep the current
     one if asked).
   - Tailscale: optional (useful for field Pis).
   - Software updates: No is fine (I'll click Install, or update field Pis from
     the central dashboard's Admin page); Yes if I want it to install by itself.
   - GitHub access: paste the token (hidden), or leave blank and add it later on
     the Admin page.
   - Read-only SD card: No while testing.
   - **Confirm**: check the summary, then Yes. Installing takes a few minutes
     (longer on a Zero 2 W).
7. The last screen, **Setup complete**, should show `Dish: answering` and
   `Receiver: receiving readings from this site`.

## Finding the Pi

- **User name:** what was set in Imager. On the Pi's screen it's before the `@`
  in the prompt, e.g. `starlink@raspberrypi:~ $`.
- **IP address:** on the Pi's login screen (the Dashboard line, e.g.
  `http://192.168.1.50:8080/`), or run `hostname -I` on the Pi (first number),
  or look in the Starlink app under Network.
- Prefer the IP address: Windows often can't find `.local` names.

## Which window?

| The line starts with | Typing on | Commands that go here |
|---|---|---|
| `PS C:\Users\name>` | the computer (PowerShell) | `scp`, `ssh`, `Test-NetConnection` |
| `user@hostname:~ $` | the Pi | `tar`, `cd`, `hostname -I`, anything with `sudo` |

## Dashboard

- Open `http://<Pi IP>:8080/` (or `http://<hostname>.local:8080/`) from a phone
  or computer on the same network. Sign in as **admin** with the dashboard
  password. After an install or update, press **Ctrl + F5** to reload fully.
- It shows summary tiles, the terminals list, a detail panel with charts, a map,
  connection history, outages and activity, and an **Export** menu (CSV).
- **Map position:** select the terminal, then **Set on map** and click the map
  (or paste coordinates) and **Save**. Other sources, in order: dish GPS (needs
  location access in the Starlink app, Settings → Advanced; not on every plan),
  a USB GPS on the Pi, a Peplink router's GPS, or the fixed LAT/LON.
- **Needs attention** (v0.4.0 and later): the terminal list puts the most urgent
  first with reasons (offline, failed update, firmware behind the fleet's newest
  or unchanged for 30 days, old Pi software, no map position). Offline terminals
  show what they reported when last seen.
- **Custodian:** in a terminal's details, **Add custodian** stores the on-site
  contact; **Message for custodian** writes a note to copy into a text or email.
- **SITREP** (top of the page): a plain-text status report to copy into a
  briefing.
- **Email notifications** (v0.6.0 and later): **Admin → Email notifications**.
  Tick *Send email notifications*, put the admin emails one per line, and the
  mail account to send from. For Gmail: server `smtp.gmail.com`, port 587,
  STARTTLS, my Gmail address, and an *app password* (Google Account → Security →
  2-Step Verification → App passwords; walk me through it, but I type it only
  into the dashboard, never into this chat) → **Save password** → **Save** →
  **Send test email**. Firmware 30 days out of date is a warning and 60 days is
  critical; both email the admins and the custodian. In each terminal's details,
  **Emails** sets *Always on* or *Incident only* (no offline emails) and custodian
  reminders or mute.
- It's plain HTTP: fine at home; for remote access use Tailscale, never open
  port 8080 to the internet.

## Software updates (Admin page)

1. Dashboard → **Admin** → Software card. It shows the installed version, the
   latest release and whether a token is saved.
2. No token yet? Paste it under **GitHub access token** → **Save token**.
3. **Check for updates** → read **What's new** → **Install v…** → OK. The
   dashboard restarts (usually under a minute) and reconnects by itself.
4. If the new version doesn't come up healthy, the old one is restored by itself
   and the badge says **failed, rolled back**; open **Update log**.
5. Optional: tick **Install new releases automatically**.

**Field Pis** (v0.5.0 or newer) are updated from the central dashboard: **Admin**
→ *Field Pis and connectors* → **Update to v…** on one Pi, or **Update all field
Pis**. Each Pi picks the request up the next time it sends readings (usually within
a minute), installs from GitHub, and the table shows *requested → installing → up to
date*, or why it failed (**Try again** / **Cancel**). Each field Pi needs internet
and its own GitHub token while the repository is private.

A field Pi on v0.4.0 or older shows *too old to take updates from here*: update it
once over SSH with `sudo starlink-update install` (or turn on automatic updates on
it). A read-only card must have read-only mode turned off first.

**Publishing a new release** (repository owner): GitHub → Releases → Draft a new
release → tag `v<version>` matching the `VERSION` file (e.g. `v0.3.1`), target
`main` → Publish. Wait for the "Build SD card image" run in the Actions tab to
go green; it attaches the bundle and image. If no run starts, run that workflow
by hand on the tag (Run workflow → Tags).

## Later: more sites

- One Pi per dish (every dish uses 192.168.100.1).
- For several sites, put the receiver on an always-on machine (Pi 4/5 or a small
  server), choosing "This machine is the central receiver only", and connect the
  field Pis over Tailscale. Each field Pi's wizard asks for the receiver address
  and token that the receiver's wizard shows.
- Field Pi: install Tailscale, turn on read-only mode on the final run, power
  the Pi and dish from the same source, use a vented weatherproof enclosure.
- Peplink sites can skip the Pi: the InControl connector on the receiver Pi reads
  Starlink status from InControl 2 (`incontrol/README.md`).

## Troubleshooting

| What I see | Cause | Fix |
|---|---|---|
| `ssh`/`scp`: *Could not resolve hostname* or *Unknown error* | Computer can't find the `.local` name | Use the Pi's IP address |
| *connect to host … port 22* | SSH off on the Pi | At the Pi's keyboard: `sudo systemctl enable --now ssh` |
| `scp` without a user signs in as the wrong user | Windows sends its own user name | Always write `user@IP` |
| *Sudo is disabled on this machine* | A Pi command typed in PowerShell | Type it on the Pi |
| `scp` on the Pi: *No such file or directory* | A computer command typed on the Pi | Run `scp` in PowerShell on the computer |
| `scp`: file not found on the computer | Not downloaded, or a different version number | Check the file name in Downloads and match it |
| Wizard closes just before **Confirm** | Bug in v0.3.0 when USB GPS is off | Use 0.3.1+. Or in `starlink-fleet` run: `sed -i 's/echo ", USB GPS first")/echo ", USB GPS first" \|\| true)/; s/echo ", open to this network")/echo ", open to this network" \|\| true)/' wizard.sh` then the wizard again |
| Wizard: **Dish not found** | Pi not on the dish's network | Join the Starlink Wi-Fi in the wizard, or plug in Ethernet, then Check again |
| Wizard: can't reach the internet | First install downloads packages | Connect the Pi to internet and rerun |
| Zero 2 W won't join Wi-Fi | Network is 5 GHz only | Use the combined or 2.4 GHz network |
| No **Admin** link on the dashboard | Pi runs a version before 0.3.0 | Do Path B with the newest bundle, then Ctrl + F5 |
| Admin: *No token saved* / *GitHub refused the access token* | Token missing, expired or wrong | Make a new token and **Save token** |
| Admin: *Can't see jdlee77/slfleetmanager* | Token lacks access | Token must include the repo with Contents: Read-only |
| Admin: *has no releases yet* / *release has no starlink-fleet-…* | Not published, or the build hasn't finished | Publish the release; wait for the green Actions run |
| Admin: *The SD card is read-only* | Read-only mode on | `sudo raspi-config nonint do_overlayfs 1`, reboot, update, then `... do_overlayfs 0` and reboot |
| Admin: **failed, rolled back** | New version didn't start | Old version restored; read **Update log** |
| Field Pi: *too old to take updates from here* | It runs v0.4.0 or older | Once over SSH on that Pi: `sudo starlink-update install` |
| Field Pi: *failed: … access token* | No GitHub token on that Pi | On that Pi: `sudo starlink-update set-token`, paste, Enter; then **Try again** |
| Field Pi stays *requested* | It isn't reporting in | Check it's online (Last reading); it picks the request up when it reports |
| Terminal **Offline** but dish works | Agent stopped reporting | `systemctl status starlink-agent` on the Pi; check power and network |
| Pi reboots by itself | Weak power or heat | Official supply; `vcgencmd get_throttled` should say `throttled=0x0` |
| `pip` fails / wrong architecture | 32-bit OS | `uname -m` must print `aarch64`; reflash with 64-bit |

## Useful commands on the Pi

| Command | Shows |
|---|---|
| `sudo starlink-status` | SD card image installs: setup summary, dashboard address (and a generated password) |
| `hostname -I` | The Pi's IP address |
| `journalctl -u starlink-agent -u starlink-receiver -f` | Live logs (Ctrl+C to stop) |
| `systemctl status starlink-receiver --no-pager` | Is the dashboard service running |
| `cat /opt/starlink-setup/VERSION` | Installed version |
| `sudo starlink-update status` | Installed and latest version, last update result |
| `sudo starlink-update check` | Ask GitHub now |
| `sudo journalctl -u starlink-update -n 50` | Updater log |
| `sudo bash /opt/starlink-setup/wizard.sh` | Rerun the wizard to change settings |
| `tail -n 50 /var/log/starlink-setup.log` | The wizard's install log |

More detail is in `README.md`, `image/README.md` and `incontrol/README.md` in
the repository.
