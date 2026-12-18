#!/usr/bin/env python3
"""Peplink InControl 2 connector for the Starlink fleet receiver.

Polls InControl for every Peplink device you manage, finds its Starlink WAN
links, and sends each one to the receiver as a reading, the same way a Pi
agent does. No Pi is needed at sites with a Peplink router.

    starlink_incontrol.py --config config.toml              run (every interval_s)
    starlink_incontrol.py --config config.toml --once       one poll, print readings, don't send
    starlink_incontrol.py --config config.toml --discover   save what InControl returns, for checking fields

Where the dish data comes from:
  * InControl's device status (GET /rest/o/{org}/d?has_status=true, and the
    device detail /rest/o/{org}/d/{id}). Peplink routers with a WAN set up as
    Starlink report the dish there in a "starlink_status" object.
  * If a device has no Starlink object but a WAN interface named or typed
    Starlink, the connector reports that link's up/down state only.
Peplink doesn't document the Starlink object's fields, so they're matched by
name (see FIELDS). Run --discover against your account to see the real ones.

Standard library only (Python 3.11+).
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import logging
import os
import re
import signal
import socket
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request

VERSION = "0.3.0"
log = logging.getLogger("starlink-incontrol")

# Field names to look for in a Starlink object, most likely first. Matched
# case-insensitively, anywhere inside the object.
FIELDS = {
    "terminal_id": ["terminal_id", "dish_id", "ut_id", "utid", "device_id", "id"],
    "hardware_version": ["hardware_version", "hw_version", "hardware", "hw_ver"],
    "software_version": ["software_version", "sw_version", "firmware_version", "software", "sw_ver", "fw_ver"],
    "state": ["state", "dish_state", "connection_state", "status"],
    "uptime_s": ["uptime_s", "uptime_seconds", "uptime"],
    "latency_ms": ["pop_ping_latency_ms", "latency_ms", "pop_ping_latency", "ping_latency", "latency"],
    "drop_rate": ["pop_ping_drop_rate", "ping_drop_rate", "drop_rate", "packet_loss", "ping_loss"],
    "downlink_bps": ["downlink_throughput_bps", "downlink_bps", "download_bps", "downlink_throughput", "rx_bps"],
    "uplink_bps": ["uplink_throughput_bps", "uplink_bps", "upload_bps", "uplink_throughput", "tx_bps"],
    "fraction_obstructed": ["fraction_obstructed", "obstruction_fraction", "fraction_obstruction",
                            "obstruction_percent", "obstruction_pct", "obstruction"],
    "currently_obstructed": ["currently_obstructed", "is_obstructed", "obstructed"],
    "software_update_state": ["software_update_state", "update_state"],
    "alerts": ["alerts", "alert"],
    "lat": ["latitude", "lat"],
    "lon": ["longitude", "lon", "lng"],
}
CONNECTED_WORDS = {"connected", "online", "up", "ok", "normal"}


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------- InControl client

class InControlError(Exception):
    pass


class InControl:
    """Minimal InControl 2 API client: OAuth2 client credentials, token refresh, JSON calls."""

    def __init__(self, base: str, client_id: str, client_secret: str, token_path: str | None = None,
                 timeout: float = 20):
        self.base = base.rstrip("/")
        self.client_id, self.client_secret = client_id, client_secret
        self.token_path = token_path
        self.timeout = timeout
        self.token: dict = {}
        if token_path and os.path.exists(token_path):
            try:
                with open(token_path) as f:
                    self.token = json.load(f)
            except (OSError, ValueError):
                self.token = {}

    # -- tokens
    def _token_request(self, data: dict) -> None:
        body = urllib.parse.urlencode({"client_id": self.client_id, "client_secret": self.client_secret, **data}).encode()
        req = urllib.request.Request(self.base + "/api/oauth2/token", data=body, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded",
                                              "User-Agent": f"starlink-incontrol/{VERSION}"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                t = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise InControlError(f"InControl refused the sign-in ({e.code}): {_err_text(e)}") from None
        if not t.get("access_token"):
            raise InControlError(f"InControl sign-in returned no access token: {t}")
        t["expires_at"] = time.time() + float(t.get("expires_in") or 172799) - 300
        if not t.get("refresh_token") and self.token.get("refresh_token"):
            t["refresh_token"] = self.token["refresh_token"]
        self.token = t
        if self.token_path:
            try:
                tmp = self.token_path + ".tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump(t, f)
                os.replace(tmp, self.token_path)
            except OSError as e:
                log.debug("cannot save the token to %s: %s", self.token_path, e)

    def _ensure_token(self, force: bool = False) -> str:
        if not force and self.token.get("access_token") and time.time() < self.token.get("expires_at", 0):
            return self.token["access_token"]
        if self.token.get("refresh_token"):
            try:
                self._token_request({"grant_type": "refresh_token", "refresh_token": self.token["refresh_token"]})
                return self.token["access_token"]
            except InControlError as e:
                log.info("token refresh failed (%s); signing in again", e)
        self._token_request({"grant_type": "client_credentials"})
        log.info("signed in to InControl")
        return self.token["access_token"]

    # -- calls
    def get(self, path: str, params: dict | None = None):
        """GET a /rest path and return the envelope's data."""
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(4):
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._ensure_token(force=attempt == 1)}",
                                                       "Accept": "application/json",
                                                       "User-Agent": f"starlink-incontrol/{VERSION}"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    env = json.loads(resp.read())
                break
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 0:
                    continue  # token expired or revoked: sign in again once
                if e.code == 429 and attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise InControlError(f"GET {path} failed ({e.code}): {_err_text(e)}") from None
        if isinstance(env, dict) and "resp_code" in env:
            if env["resp_code"] != "SUCCESS":
                raise InControlError(f"GET {path}: {env.get('resp_code')} {env.get('message', '')}")
            return env.get("data")
        return env

    def organizations(self) -> list[dict]:
        return self.get("/rest/o") or []

    def devices(self, org_id) -> list[dict]:
        return self.get(f"/rest/o/{org_id}/d", {"has_status": "true"}) or []

    def device(self, org_id, device_id) -> dict:
        return self.get(f"/rest/o/{org_id}/d/{device_id}", {"has_status": "true"}) or {}


def _err_text(e: urllib.error.HTTPError) -> str:
    try:
        body = e.read().decode(errors="replace")[:300]
    except Exception:
        body = ""
    return body or str(e.reason)


# ---------------------------------------------------------------- finding Starlink in a device

def starlink_objects(obj, path: str = "") -> list[tuple[str, dict]]:
    """Every dict under a key containing 'starlink' (e.g. starlink_status), with its path."""
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else str(k)
            if "starlink" in str(k).lower() and isinstance(v, dict) and v:
                found.append((p, v))
            elif "starlink" in str(k).lower() and isinstance(v, list):
                found.extend((f"{p}[{i}]", x) for i, x in enumerate(v) if isinstance(x, dict) and x)
            else:
                found.extend(starlink_objects(v, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(starlink_objects(v, f"{path}[{i}]"))
    return found


def starlink_interfaces(device: dict) -> list[dict]:
    """WAN interfaces that are Starlink by type or name."""
    out = []
    for itf in device.get("interfaces") or []:
        if isinstance(itf, dict) and "starlink" in f"{itf.get('type', '')} {itf.get('name', '')}".lower():
            out.append(itf)
    return out


def _walk(obj):
    """(key, value) pairs anywhere inside obj."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k).lower(), v
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def pick(obj: dict, field: str):
    """The value for one of our fields, matched by FIELDS names. Scalar values only."""
    pairs = list(_walk(obj))
    for name in FIELDS[field]:
        for k, v in pairs:
            if k == name and v not in (None, "", []) and (field == "alerts" or not isinstance(v, (dict, list))):
                return v
    return None


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)", str(v))
    return float(m.group(1)) if m else None


def _fraction(v):
    """0.03, 3 (%) or '3%' -> 0.03."""
    n = _num(v)
    if n is None:
        return None
    return n / 100 if (n > 1 or (isinstance(v, str) and "%" in v)) else n


def _bps(v, key_hint: str = ""):
    n = _num(v)
    if n is None:
        return None
    if isinstance(v, str) and "mbps" in v.lower():
        return n * 1e6
    if isinstance(v, str) and "kbps" in v.lower():
        return n * 1e3
    return n


def _state(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    if s.lower() in CONNECTED_WORDS:
        return "CONNECTED"
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").upper() or None


def _alerts(v) -> list[str]:
    if isinstance(v, dict):
        return sorted(str(k).removeprefix("alert_") for k, on in v.items() if on is True)
    if isinstance(v, list):
        return sorted(str(x).removeprefix("alert_") for x in v if x)
    if isinstance(v, str) and v.strip():
        return [a.strip() for a in v.split(",") if a.strip()]
    return []


def device_location(device: dict):
    lat, lon = _num(device.get("latitude")), _num(device.get("longitude"))
    if lat is None:
        loc = device.get("location") or device.get("gps") or {}
        if isinstance(loc, dict):
            lat, lon = _num(loc.get("latitude") or loc.get("lat")), _num(loc.get("longitude") or loc.get("lon"))
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return None
    return lat, lon


def readings_for_device(device: dict, ts: str, interval_s: int) -> list[dict]:
    """Agent-style readings for every Starlink link on one Peplink device."""
    sn = device.get("sn") or str(device.get("id"))
    dev_name = device.get("name") or sn
    online = str(device.get("onlineStatus") or device.get("status") or "").lower()
    if online and online not in ("online", "on", "true", "1"):
        return []  # router offline: no data; the receiver marks its dishes offline after 3 missed polls
    itfs = starlink_interfaces(device)
    objs = starlink_objects(device)
    out = []
    base = {"ts": ts, "interval_s": interval_s, "source": "incontrol", "router": dev_name, "router_sn": sn}
    loc = device_location(device)

    for i, (path, obj) in enumerate(objs):
        itf = itfs[i] if i < len(itfs) else (itfs[0] if len(itfs) == 1 else {})
        tid = pick(obj, "terminal_id")
        if not (isinstance(tid, str) and tid.strip()):
            tid = None
        state = _state(pick(obj, "state"))
        itf_up = str(itf.get("status", "")).lower() == "connected" if itf else None
        if state is None and itf_up is not None:
            state = "CONNECTED" if itf_up else "NO_LINK"
        r = {**base,
             "dish_name": f"{dev_name} {itf.get('name') or 'Starlink'}".strip(),
             "terminal_id": tid or f"peplink-{sn}-{itf.get('id', i)}",
             "reachable": True, "state": state or "CONNECTED",
             "hardware_version": pick(obj, "hardware_version"),
             "software_version": pick(obj, "software_version"),
             "uptime_s": _num(pick(obj, "uptime_s")),
             "latency_ms": _num(pick(obj, "latency_ms")),
             "drop_rate": _fraction(pick(obj, "drop_rate")),
             "downlink_bps": _bps(pick(obj, "downlink_bps")),
             "uplink_bps": _bps(pick(obj, "uplink_bps")),
             "fraction_obstructed": _fraction(pick(obj, "fraction_obstructed")),
             "currently_obstructed": bool(pick(obj, "currently_obstructed")) if pick(obj, "currently_obstructed") is not None else None,
             "software_update_state": (str(pick(obj, "software_update_state")).upper() or None) if pick(obj, "software_update_state") else None,
             "alerts": _alerts(pick(obj, "alerts")),
             "incontrol_path": path}
        lat, lon = _num(pick(obj, "lat")), _num(pick(obj, "lon"))
        if lat is not None and lon is not None and not (lat == 0 and lon == 0):
            r.update(lat=lat, lon=lon, loc_source="dish")
        elif loc:
            r.update(lat=loc[0], lon=loc[1], loc_source="router")
        out.append(r)

    if not objs:
        # No dish details: report the Starlink WAN link's up/down only.
        for itf in itfs:
            up = str(itf.get("status", "")).lower() == "connected"
            r = {**base, "dish_name": f"{dev_name} {itf.get('name') or 'Starlink'}".strip(),
                 "terminal_id": f"peplink-{sn}-{itf.get('id', 'wan')}", "reachable": True,
                 "state": "CONNECTED" if up else _state(itf.get("status")) or "NO_LINK",
                 "alerts": [], "link_only": True}
            if loc:
                r.update(lat=loc[0], lon=loc[1], loc_source="router")
            out.append(r)
    return out


# ---------------------------------------------------------------- polling

def poll(ic: InControl, cfg: dict) -> list[tuple[dict, list[dict]]]:
    """[(agent_meta, readings)] for every device with Starlink, one entry per device."""
    interval = int(cfg["interval_s"])
    org_ids = cfg.get("org_ids") or []
    orgs = [o for o in ic.organizations() if not org_ids or str(o.get("id")) in org_ids]
    detail = cfg.get("device_detail", "auto")
    ts = utc_now()
    batches = []
    for org in orgs:
        devices = ic.devices(org["id"])
        log.debug("org %s: %d devices", org.get("name"), len(devices))
        for d in devices:
            if detail == "always" or (detail == "auto" and not starlink_objects(d) and starlink_interfaces(d)):
                try:
                    d = {**d, **(ic.device(org["id"], d["id"]) or {})}
                except InControlError as e:
                    log.warning("device %s detail: %s", d.get("name"), e)
                time.sleep(0.06)  # stay well under 20 requests per second
            readings = readings_for_device(d, ts, interval)
            if not readings:
                continue
            site = (d.get("group_name") if cfg.get("site_from", "group") == "group" else d.get("name")) or d.get("name")
            meta = {"agent_id": f"incontrol:{d.get('sn') or d.get('id')}", "site": site,
                    "region": org.get("name", "") if cfg.get("region_from", "org") == "org" else "",
                    "version": f"incontrol-{VERSION}", "interval_s": interval}
            batches.append((meta, readings))
    return batches


def send(cfg: dict, meta: dict, readings: list[dict]) -> None:
    body = json.dumps({"agent": meta, "readings": readings}).encode()
    req = urllib.request.Request(cfg["receiver_url"], data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {cfg['receiver_token']}",
        "User-Agent": f"starlink-incontrol/{VERSION}"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


def discover(ic: InControl, cfg: dict, out_path: str) -> None:
    """Save what InControl returns, and print the shape of every Starlink object found."""
    org_ids = cfg.get("org_ids") or []
    report = {"generated": utc_now(), "organizations": []}
    orgs = ic.organizations()
    print(f"Organizations: {len(orgs)}")
    for org in orgs:
        if org_ids and str(org.get("id")) not in org_ids:
            continue
        devices = ic.devices(org["id"])
        entry = {"id": org.get("id"), "name": org.get("name"), "devices": []}
        print(f"\n{org.get('name')} (id {org.get('id')}): {len(devices)} devices")
        for d in devices:
            try:
                detail = ic.device(org["id"], d["id"])
            except InControlError as e:
                detail = {"error": str(e)}
            time.sleep(0.06)
            objs = starlink_objects(d) + [(f"detail.{p}", o) for p, o in starlink_objects(detail)]
            itfs = starlink_interfaces(d) or starlink_interfaces(detail)
            entry["devices"].append({"list": d, "detail": detail})
            what = ", ".join(str(x) for x in (d.get("product_name"), d.get("onlineStatus") or d.get("status")) if x)
            print(f"  {d.get('name')} ({what}): "
                  f"{len(objs)} Starlink object(s), {len(itfs)} Starlink WAN(s)")
            for p, o in objs:
                print(f"    {p}:")
                for k, v in sorted(_shape(o).items()):
                    print(f"      {k}: {v}")
            for r in readings_for_device({**d, **(detail if isinstance(detail, dict) else {})}, utc_now(), int(cfg["interval_s"])):
                got = sorted(k for k, v in r.items() if v not in (None, [], "") and k not in
                             ("ts", "interval_s", "source", "router", "router_sn", "incontrol_path", "dish_name"))
                print(f"    -> reading for {r['dish_name']}: {', '.join(got)}")
        report["organizations"].append(entry)
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"\nFull responses saved to {out_path} (readable by you only). It holds serial numbers and IP addresses:")
    print("share the field names printed above rather than the file itself.")


def _shape(obj, prefix: str = "") -> dict:
    """Field path -> type name, without values."""
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (dict, list)) and v:
                out.update(_shape(v, p))
            else:
                out[p] = type(v).__name__
    elif isinstance(obj, list):
        out.update(_shape(obj[0], prefix + "[]"))
    return out


# ---------------------------------------------------------------- main

def load_config(path: str) -> dict:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    ic, rx = raw.get("incontrol", {}), raw.get("receiver", {})
    cfg = {
        "api_base": ic.get("api_base", "https://api.ic.peplink.com"),
        "client_id": ic.get("client_id", ""), "client_secret": ic.get("client_secret", ""),
        "org_ids": [str(x) for x in ic.get("org_ids", [])],
        "device_detail": ic.get("device_detail", "auto"),
        "receiver_url": rx.get("url", "http://127.0.0.1:8080/v1/readings"),
        "receiver_token": rx.get("token", ""),
        "interval_s": max(30, int(raw.get("interval_s", 60))),
        "site_from": raw.get("site_from", "group"), "region_from": raw.get("region_from", "org"),
        "token_path": raw.get("token_path", "/var/lib/starlink-incontrol/token.json"),
    }
    for k in ("client_id", "client_secret"):
        if not cfg[k] or cfg[k].startswith("CHANGE"):
            sys.exit(f"config {path}: incontrol.{k} is required")
    return cfg


def sd_notify(msg: str) -> None:
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg.encode(), addr)
    except OSError:
        pass


def main() -> None:
    p = argparse.ArgumentParser(description="Peplink InControl connector for the Starlink fleet receiver")
    p.add_argument("--config", default="/etc/starlink-incontrol/config.toml")
    p.add_argument("--once", action="store_true", help="poll once and print the readings; don't send")
    p.add_argument("--discover", nargs="?", const="incontrol-discover.json", metavar="FILE",
                   help="save InControl's responses and print the Starlink fields found")
    p.add_argument("--verbose", "-v", action="store_true")
    a = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s" if sys.stderr.isatty() else "%(levelname)s %(message)s")
    cfg = load_config(a.config)
    token_path = cfg["token_path"] if os.access(os.path.dirname(cfg["token_path"]) or ".", os.W_OK) else None
    ic = InControl(cfg["api_base"], cfg["client_id"], cfg["client_secret"], token_path)

    try:
        if a.discover:
            discover(ic, cfg, a.discover)
            return
        if a.once:
            for meta, readings in poll(ic, cfg):
                for r in readings:
                    print(json.dumps({**meta, **r}, indent=2, default=str))
            return
    except InControlError as e:
        sys.exit(str(e))

    if not cfg["receiver_token"]:
        sys.exit(f"config {a.config}: receiver.token is required")
    stop = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    signal.signal(signal.SIGINT, lambda *_: stop.update(now=True))
    pending: collections.deque = collections.deque(maxlen=5000)  # (meta, readings) waiting for the receiver
    sd_notify("READY=1")
    log.info("InControl connector %s started: %s, every %ss, receiver %s", VERSION, cfg["api_base"],
             cfg["interval_s"], cfg["receiver_url"])
    while not stop["now"]:
        started = time.monotonic()
        try:
            batches = poll(ic, cfg)
            pending.extend(batches)
            log.info("polled InControl: %d device(s) with Starlink, %d link(s)",
                     len(batches), sum(len(r) for _, r in batches))
        except (InControlError, urllib.error.URLError, OSError, ValueError) as e:
            log.warning("InControl poll failed: %s", e)
        sent = 0
        while pending:
            meta, readings = pending[0]
            try:
                send(cfg, meta, readings)
            except urllib.error.HTTPError as e:
                if e.code in (400, 413):
                    log.error("receiver rejected readings from %s (%s); dropping", meta["site"], e.code)
                    pending.popleft()
                    continue
                log.warning("receiver error %s; %d batch(es) queued", e.code, len(pending))
                break
            except (urllib.error.URLError, OSError) as e:
                log.warning("cannot reach receiver (%s); %d batch(es) queued", getattr(e, "reason", e), len(pending))
                break
            pending.popleft()
            sent += 1
        sd_notify(f"WATCHDOG=1\nSTATUS=sent {sent}, queued {len(pending)}")
        while not stop["now"] and time.monotonic() - started < cfg["interval_s"]:
            time.sleep(0.5)
    sd_notify("STOPPING=1")


if __name__ == "__main__":
    main()
