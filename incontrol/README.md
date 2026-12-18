# Peplink InControl connector

Reads Starlink status for every Peplink router in your InControl 2 account and sends it to
the receiver, so those dishes show up on the dashboard next to the Pi-monitored ones.
Sites with a Peplink router don't need a Pi. It runs on the receiver Pi, uses only the
Python standard library, and only makes outbound HTTPS calls to `api.ic.peplink.com`.

## Before you start

* **Set each router's Starlink WAN as Starlink.** In the router (or InControl's device
  settings): Network → WAN → the Starlink port → connection type **Starlink**. Peplink only
  collects dish details for WANs set up this way. A plain Ethernet WAN with "Starlink" in its
  name still shows up, but only as link up / down.
* **Create API credentials.** InControl 2 → Account Information → Client Application →
  New Client. Note the client ID and secret. Keep them out of chat and email.

## Install

On the receiver Pi (the SD card image already has this folder in `/opt/starlink-setup`):

```bash
cd /opt/starlink-setup/incontrol
sudo ./install.sh
sudo nano /etc/starlink-incontrol/config.toml      # client_id, client_secret (and token, if blank)
```

When the receiver runs on the same Pi, the installer fills in a receiver token for you.

## Check what InControl reports

Peplink doesn't publish the fields in its Starlink status, so the connector finds them by
name. Before starting the service, see what your account returns:

```bash
cd /tmp && sudo -u starlink-incontrol starlink-incontrol --discover ic.json
```

It lists every router, the Starlink objects found and their field names (no values), and
which reading fields it could fill. `ic.json` holds the full responses, including serial
numbers and IP addresses, and only you can read it: share the printed field names rather
than the file. Then try one poll without sending anything:

```bash
sudo -u starlink-incontrol starlink-incontrol --once
```

## Start

```bash
sudo systemctl enable --now starlink-incontrol
journalctl -u starlink-incontrol -f
```

## Config (`/etc/starlink-incontrol/config.toml`)

| Setting | Default | Meaning |
|---|---|---|
| `interval_s` | 60 | Seconds between polls (minimum 30). InControl's status refreshes about every minute. |
| `site_from` | `group` | Dashboard site: the router's InControl group (`group`) or the router's name (`device`). |
| `region_from` | `org` | Dashboard region: the InControl organization name (`org`) or none (`none`). |
| `incontrol.client_id`, `client_secret` | | From InControl's Client Application page. |
| `incontrol.org_ids` | all | Only these organization IDs. |
| `incontrol.device_detail` | `auto` | Fetch a router's detail when its list entry has a Starlink WAN but no dish data (`auto`), for every router (`always`), or never. |
| `receiver.url`, `receiver.token` | local receiver | Where to send readings. |

## How it maps InControl to the dashboard

| Dashboard | From InControl |
|---|---|
| Terminal | The dish ID if Peplink reports one, else `peplink-<router serial>-<WAN id>` |
| Name | Router name + WAN name, e.g. "Truck 7 BR1 Starlink" |
| Site / region | Router group / organization (see config) |
| State, latency, drop rate, throughput, obstruction, uptime, software, alerts | The router's Starlink status object, matched by field name |
| Location | The dish's GPS if reported, else the router's GPS or location in InControl. A pin set on the dashboard's map wins over both. |
| Online / offline | A router InControl lists as offline sends nothing, so after 3 missed polls the receiver marks its dishes offline with "Agent not reporting". |

Obstruction given as a percent (e.g. `2.5`) is converted to a fraction. Throughput given as
text with `Mbps` or `kbps` is converted to bits per second.

## Limits

* InControl allows 20 API calls per second per organization. The connector makes one call
  for the device list per organization each poll, plus one per router only when it needs the
  detail, paced to about 15 a second. It waits and retries on "rate limit exceeded".
* The access token lasts about two days; it's kept in `/var/lib/starlink-incontrol/token.json`
  (mode 600) and refreshed automatically.
* InControl's own data is up to a minute or two old, so short dropouts can be missed.
* Peplink's API terms ask that the API isn't disclosed to third parties: keep the
  credentials and `--discover` output inside your organization.
