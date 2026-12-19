# Starlink fleet manager (Raspberry Pi)

> **New to this? Install with Claude's help:** copy [`INSTALL-WITH-CLAUDE.md`](INSTALL-WITH-CLAUDE.md)
> into a new Claude chat and it walks you through the install one step at a time.

A Raspberry Pi at each site reads its Starlink dish over the local network and
sends the readings to a central receiver. The receiver works out outages,
reboots, firmware updates and alerts, serves a web dashboard, and exports the
CSV files the fleet dashboard prototype uses.

```
[Dish] --local gRPC--> [Pi agent] --HTTPS, outbound only--> [Receiver + SQLite] --> [Web dashboard / CSV]
```

| Folder | What it is |
|---|---|
| `agent/` | The agent, its config template, systemd service and Pi installer |
| `receiver/` | The central receiver (Python standard library only), its service and installer |
| `receiver/web/` | The web dashboard the receiver serves (no outside libraries or downloads) |
| `incontrol/` | Peplink InControl 2 connector: reads Starlink status from your Peplink routers, no Pi needed at those sites (see `incontrol/README.md`) |
| `image/` | Builds a ready-made SD card image for Raspberry Pi Imager (see `image/README.md`) |
| `updater/` | Software updates from GitHub releases: the root updater, its systemd units and installer |
| `tests/` | End-to-end tests with a fake dish: `python3 -m unittest discover -s tests -v` |

## Which Raspberry Pi

Any Raspberry Pi that runs the 64-bit Raspberry Pi OS:

| Model | Good for | Notes |
|---|---|---|
| Pi 5 (any memory) | Everything, including the central receiver | Official 27 W USB-C supply; Active Cooler in a hot enclosure |
| Pi 4 (1 GB or more) | Everything | Official 15 W USB-C supply |
| Pi 3 B / B+ / A+ | A field Pi, or one site with its own dashboard | 2.5 A micro-USB supply |
| Pi Zero 2 W | A field Pi, or one site with its own dashboard | 512 MB memory. Wi-Fi only, 2.4 GHz only: Ethernet or a USB GPS needs a micro-USB OTG adapter. 2.5 A micro-USB supply. First-boot setup takes longer |

Not supported: Pi Zero, Zero W and Pi 1/2, which can't run the 64-bit OS the
agent needs. A central receiver for many sites is best on a Pi 4 or 5 (or a
server). In Raspberry Pi Imager, pick your model; for the Zero 2 W choose
**Raspberry Pi Zero 2 W**.

## What the agent collects

From each dish, every 60 seconds by default: terminal ID, hardware and
firmware version, connection state or outage cause, latency, ping drop rate,
download and upload throughput, obstruction, active alerts, software update
state, time since reboot, and location (if you allow it in the Starlink app).

The dish does not report data usage or plan. Those come from the Starlink
Management API, or you can add them to the receiver's `terminals` table yourself.

## Easiest: the ready-made SD card

Write the Starlink fleet image with Raspberry Pi Imager, fill in `starlink.txt`
on the card, and boot: the Pi sets itself up, dashboard included. See
[`image/README.md`](image/README.md). The image is built by the "Build SD card
image" workflow in the Actions tab.

## Or: the setup wizard on an existing Pi

Copy `dist/starlink-setup.sh` to the Pi (or server) and run it:

```bash
sudo bash starlink-setup.sh
```

The wizard asks what the machine is for, then installs, connects and checks
everything. It asks for:

| Question | Asked when |
|---|---|
| Role: all-in-one Pi, field Pi (agent only), or central receiver | Always |
| Site name, region, dish name, reading interval | Agent roles |
| Wi-Fi network and password, if the dish isn't reachable | Agent roles, only if needed |
| Receiver address and token (tested before install) | Field Pi |
| How agents reach the receiver, and whether to turn on the firewall | Receiver |
| Install Tailscale, and an optional auth key | Always |
| Web dashboard on or off, and its password | All-in-one Pi and receiver |
| Make the SD card read-only | Agent roles |

Run it again with `sudo /opt/starlink-setup/wizard.sh` to change any answer; your
previous answers are the defaults. To see what it would do without changing
anything: `sudo DRY_RUN=1 bash starlink-setup.sh`. It logs to
`/var/log/starlink-setup.log`.

Rebuild `dist/starlink-setup.sh` after changing any file: `./build-installer.sh`.

## Web dashboard
<img width="1343" height="590" alt="2026-12-18_21-19-48" src="https://github.com/user-attachments/assets/bc00d400-7422-4f35-8322-4d1a23dce533" />


With the dashboard on, open `http://<pi-hostname>.local:8080/` from any phone or
computer on the same network and sign in as `admin` with the dashboard password.
It shows each dish's status, latency and throughput history (1 hour to 7 days),
a map, a 24-hour connection history, outages and activity, and refreshes every
30 seconds. The Export menu downloads the four CSV files.

### Needs attention, custodians and SITREP

- **Needs attention.** The terminal list puts the most urgent first, with the
  reasons on each row: offline (and for how long), a failed or unfinished
  firmware update, firmware out of date (30 or more days older than the newest
  any dish in the fleet runs is a warning, 60 or more is critical; Starlink names
  firmware by build date and publishes no "current" version, so the fleet's
  newest is the yardstick), no firmware update in 30 days, Pi software older than
  the latest release, and no map position. A terminal set to **Incident only**
  isn't flagged for being offline: that's its normal state between incidents.
  The **Needs attention** filter and summary tile count the warnings and
  critical ones.
- **Last seen.** An offline terminal's detail panel shows what the dish reported
  the last time it answered: latency, speeds, obstruction, alerts and firmware,
  with when that firmware was installed and the fleet's newest beside it.
- **Custodian.** Each terminal can have the person who looks after it on site:
  name, phone, email and notes, edited on the dashboard and included in
  `terminals.csv`. **Message for custodian** writes a plain-text note for them
  (what's wrong, what to do: power it on, leave it on overnight to update,
  restart it) to copy into a text or email. Nothing is sent by the system.
- **SITREP.** The button at the top writes a plain-text status report to copy
  into a briefing or email: counts by status and region, uptime and latency, the
  needs-attention list with custodians, and outages in the last 24 hours.

`terminals.csv` keeps the prototype's columns first and adds `needs_attention`,
the custodian columns and `deployment` (`always` or `incident`) after them.

### Email notifications

**Admin → Email notifications** emails the admins, and each terminal's custodian,
when a terminal needs attention. Turn it on there, give the admin addresses and a
mail account to send from (Gmail works: `smtp.gmail.com`, port 587, STARTTLS, and
an [app password](https://support.google.com/accounts/answer/185833)), then
**Send test email**. The password is kept in `/var/lib/starlink-receiver/smtp-password`,
readable only by the receiver.

| Problem | Admins | Custodian (default) |
|---|---|---|
| Firmware 30+ days out of date (warning) | yes | yes |
| Firmware 60+ days out of date (critical) | yes | yes |
| Firmware update failed | yes | no |
| Offline longer than 60 minutes, **always-on terminals only** | yes | no |
| A field Pi's software update failed | yes | – |

Each box can be turned on or off, and the day counts changed. How often:

- **Once when a problem starts, at once when it gets worse** (warning to critical),
  then a reminder every 7 days while it lasts (0 turns reminders off), and an email
  to the admins (and a thank-you to the custodian) when it clears.
- Everything due at the same time goes in **one email per person**. Custodians only
  get emails about their own terminals, only between 08:00 and 20:00 (the Pi's time),
  with **Reply-To** set to the admins.
- An optional **daily summary** to the admins at 07:00, sent only when something
  needs attention.

Per terminal, in its details under **Emails**: **Always on** or **Incident only**
(offline is normal, so no offline emails, but firmware reminders still go out so the
kit is ready when it's needed), **Email reminders to the custodian**, and **Mute all
emails**. Each terminal's events show every email sent. For texts, a phone's
email-to-text address can be added as an admin email, but carriers delay or drop
those; a cellular modem on the Pi would be the reliable way.

The page is plain HTTP, which is fine on your own network. Over the internet,
reach it through Tailscale or put HTTPS in front (see Step 8 of the setup guide).

To set or change the password by hand:

```bash
python3 /opt/starlink-receiver/starlink_receiver.py hash-password | sudo tee /etc/starlink-receiver/dashboard.pw
sudo chgrp starlink-receiver /etc/starlink-receiver/dashboard.pw && sudo chmod 640 /etc/starlink-receiver/dashboard.pw
sudo systemctl restart starlink-receiver
```

The receiver must listen beyond itself (`--host 0.0.0.0`) for other devices to
reach it; the wizard sets this when you turn the dashboard on.

## Locations on the map

The map places each dish from the first of these that has a position:

1. **A pin set on the dashboard.** Select a terminal, choose **Set on map** (or
   **Move pin**), then click the map or paste coordinates, and Save. A pin wins over
   everything below until you remove it. Zoom in with + or the mouse wheel, and drag
   to move.
2. **The dish's own GPS**, when the Starlink app's local location access is on
   (not offered on every plan).
3. **A GPS on the Pi**: a USB GPS receiver read through `gpsd`. Answer yes to the
   wizard's GPS question (or `GPS=yes` in `starlink.txt`), or set
   `gpsd = "127.0.0.1:2947"` in the agent config after `sudo apt install gpsd`.
   Good for vehicles and trailers.
4. **The router's GPS**, for Peplink routers through the InControl connector.
5. **A fixed position** from the wizard's location question (`LAT`/`LON` in
   `starlink.txt`, or `lat`/`lon` in the agent config).

The detail panel says which one is in use. The Streets button shows an
OpenStreetMap street map under the pins, which needs internet in the browser
and loads map pictures from openstreetmap.org. Turn it off for the plain outline.

## Software updates

Each Pi has an updater that checks this repository's GitHub releases once a day.
On the dashboard, **Admin** shows the installed and latest versions, the release
notes, an **Install** button, this Pi's health (temperature, memory, SD card,
services) and the version every field Pi reports, with buttons to update them.

Installing a release:

1. downloads `starlink-fleet-<tag>.tar.gz` and checks it against the release's `.sha256`,
2. backs up the installed programs, then runs the installers for the parts this Pi has,
3. restarts the services and checks they come back (the dashboard is away for under a
   minute), and restores the backup if they don't.

Settings and data (`/etc/starlink-*`, `/var/lib/starlink-*`) are never touched. The
dashboard itself never runs as root: it leaves a request file that
`starlink-update.path` hands to the updater.

The repository is private, so each Pi needs a read-only token: on github.com,
Settings → Developer settings → Fine-grained tokens, choose only this repository and
set **Contents** to **Read-only**. Paste it on the Admin page, in the wizard, as
`GITHUB_TOKEN` in `starlink.txt`, or with `sudo starlink-update set-token`.

### Updating field Pis from the dashboard

Field Pis have no dashboard of their own, and they're usually behind cellular, a
Peplink or a firewall, so the central dashboard can't connect to them. Instead it
answers them: on **Admin → Field Pis and connectors**, **Update to vX.Y.Z** (one Pi) or
**Update all field Pis** asks for the latest release, and the next time each Pi sends
readings (usually within a minute) the receiver's reply carries the request.

1. The agent hands the request to its Pi's updater, once (it writes
   `/var/lib/starlink-agent/update-request.json`, which `starlink-update.path` watches).
2. The updater installs only the latest release from GitHub whose SHA-256 matches, and
   rolls back if the services don't come back, exactly as **Install** does. The agent can't
   change the updater's settings or token, or ask for anything else.
3. The agent reports the updater's status with its readings, so the Admin page shows
   *requested → installing → up to date*, or why it failed (**Try again** or **Cancel**).
   The terminals' event logs record each step.

Each field Pi downloads from GitHub itself: it needs internet access and, while the
repository is private, its own token. Pis on v0.4.0 or older don't understand the
request yet: update those once with `sudo starlink-update install` over SSH, or turn on
automatic updates there (wizard, or `AUTO_UPDATE=yes` in `starlink.txt`), which installs
new releases by itself within a day. InControl connectors run on the receiver Pi and
update with it. A read-only SD card can't take updates until read-only mode is off.

| Task | Command |
|---|---|
| See the updater's state | `sudo starlink-update status` |
| Check now | `sudo starlink-update check` |
| Install the latest release | `sudo starlink-update install` |
| Follow an update | `journalctl -u starlink-update -f` |

**Publishing a release:** set the new number in `VERSION` (and `AGENT_VERSION` in the
agent and `VERSION` in the InControl connector; a test checks they match), merge to
`main`, then push a tag `v<VERSION>`. The workflow refuses a tag that doesn't match
`VERSION`, and attaches the update bundle and the SD card image to the release.

## Manual setup: everything on one Pi

For a single site, or to try it out, the receiver can run on the same Pi as the agent.

1. Flash **Raspberry Pi OS Lite (64-bit)**, turn on SSH and join the Starlink Wi-Fi (see step 2 below for details).
2. Copy this folder to the Pi, then run:

   ```bash
   cd starlink-agent
   sudo ./setup-single-pi.sh --site "Home" --region "Central" --dish-name "Gen2"
   ```

   It installs both services, creates the token, points the agent at the local receiver,
   starts everything and prints a reading from the dish.
3. After a few minutes, export the dashboard files:

   ```bash
   sudo ./export-csv.sh ~/fleet-export
   ```

If this Pi loses power, the receiver goes down with it, so the gap shows as an outage
starting from the last reading once the Pi is back. Move the receiver to an always-on
machine before you add field sites.

## 1. Set up the receiver

Run it on any always-on Linux machine you can reach from the field: a small
cloud VM, a server at the office, or a second Pi.

```bash
cd receiver
sudo ./install.sh
```

It prints an agent token. Copy it; every agent needs it.

The receiver listens on `127.0.0.1:8080`. Choose one way to reach it:

- **Tailscale (simplest).** Install Tailscale on the receiver and on each Pi.
  Change `--host 127.0.0.1` to `--host 0.0.0.0` in `/etc/systemd/system/starlink-receiver.service`,
  then set `receiver_url = "http://<receiver-tailscale-name>:8080/v1/readings"` on each agent.
  The connection is encrypted by Tailscale, and you also get remote SSH to every Pi.
- **Public HTTPS.** Point a domain at the machine and put Caddy in front:
  `fleet.example.com { reverse_proxy 127.0.0.1:8080 }`.
  Caddy obtains the certificate automatically.

Check it: `curl http://127.0.0.1:8080/healthz` prints `ok`.

## 2. Set up the Pi

1. Flash **Raspberry Pi OS Lite (64-bit)** with Raspberry Pi Imager. In its settings,
   set a hostname (e.g. `pi-home`), turn on SSH, and enter the Starlink Wi-Fi details.
2. Connect the Pi to the Starlink network. Wi-Fi works; Ethernet is steadier.
   A Gen 2 router has no Ethernet port, so it needs the Starlink Ethernet adapter.
3. Copy this folder to the Pi and install:

   ```bash
   scp -r starlink-agent pi@pi-home.local:
   ssh pi@pi-home.local
   cd starlink-agent/agent
   sudo ./install.sh
   ```

4. Edit `/etc/starlink-agent/config.toml`: set `receiver_url`, `token`, `site` and `region`.
5. Check the agent can read the dish before starting it:

   ```bash
   sudo -u starlink-agent /opt/starlink-agent/venv/bin/python /opt/starlink-agent/starlink_agent.py --config /etc/starlink-agent/config.toml --once
   ```

   You should see your dish's ID, firmware and latency. `"reachable": false` means the
   Pi can't reach `192.168.100.1`; check it's on the Starlink network.
6. Start it and watch the log:

   ```bash
   sudo systemctl start starlink-agent
   journalctl -u starlink-agent -f
   ```

7. For a site you'll leave unattended, make the SD card read-only last, once the config is final:

   ```bash
   sudo ./install.sh --readonly
   sudo reboot
   ```

   That protects the card from sudden power loss. Queued readings then live in memory,
   so they are lost if the Pi loses power during a link outage.

To try the whole chain without a dish, add `--simulate` to the `--once` command, or set
`simulate = true` in the config.

## How it handles field problems

| Problem | What happens |
|---|---|
| Starlink link drops | The agent keeps reading the dish and queues readings (up to `max_queued`), then sends them in order when the link returns. |
| Dish loses power or stops answering | Readings say the dish isn't answering; the receiver opens an outage with that cause. |
| Whole site loses power | Readings stop arriving. After 3 missed check-ins the receiver marks the terminal offline with "Agent not reporting", starting from its last reading. |
| Agent hangs | systemd restarts it when it misses its watchdog ping (5 minutes). |
| Pi freezes | The Pi's hardware watchdog reboots it within 15 seconds. |
| Sending the same reading twice | The receiver ignores duplicates. |

Starlink uses carrier-grade NAT, so nothing connects in to the Pi. The agent only makes
outbound connections. Use Tailscale if you need to log in to a Pi remotely.

## Peplink routers (InControl 2)

Sites with a Peplink router don't need a Pi: the InControl connector reads each router's
Starlink status from InControl 2 and sends it to the receiver like an agent would. It runs
on the receiver Pi. See `incontrol/README.md`.

## Two dishes

Every Starlink dish answers on `192.168.100.1`, so one Pi normally watches one dish.
For your Gen 2 and Mini, use one Pi on each dish's network, or move a Pi between them
and run `--once`. If both dishes really are reachable from one Pi on different addresses,
list each under its own `[[dish]]` block.

## Receiver output

All endpoints need `Authorization: Bearer <token>`:

- `/v1/terminals.csv` — current state of each terminal
- `/v1/hourly.csv` — hourly status per terminal for the last 24 hours
- `/v1/outages.csv` — outages in the last 24 hours, including ongoing ones
- `/v1/events.csv` — went offline, back online, rebooted, firmware updated, alerts, update failures

These match the columns of the fleet dashboard's sample files, so real data can
replace the samples without changing the page.

Degraded thresholds (latency over 60 ms, obstruction over 2%, ping loss over 5%, or any
alert) are at the top of `starlink_receiver.py`.
