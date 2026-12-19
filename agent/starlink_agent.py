#!/usr/bin/env python3
"""Starlink field agent.

Reads each configured Starlink dish over its local gRPC interface every
`interval_s` seconds and sends the readings to a central receiver over
HTTPS. Readings are queued in memory (and optionally on disk) while the link
is down, then sent once it returns.

Runs as a systemd service (Type=notify) and pings the systemd watchdog after
every cycle, so a hung agent is restarted automatically.

Usage:
    starlink_agent.py --config /etc/starlink-agent/config.toml
    starlink_agent.py --config config.toml --once        # one cycle, print readings
    starlink_agent.py --config config.toml --simulate    # fake dish, for testing
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import logging
import os
import random
import re
import signal
import socket
import sys
import time
import tomllib
import urllib.error
import urllib.request
import zlib

AGENT_VERSION = "0.5.0"
log = logging.getLogger("starlink-agent")


# ---------------------------------------------------------------- systemd

def sd_notify(message: str) -> None:
    """Tell systemd we're alive. Does nothing when not run under systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(message.encode())
    except OSError as e:
        log.debug("sd_notify failed: %s", e)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------- dish readers

class DishReader:
    """Reads one dish through the starlink-grpc-core library."""

    LOCATION_EVERY_S = 600  # location changes rarely; don't ask every cycle

    def __init__(self, name: str, target: str):
        import starlink_grpc  # imported here so --simulate works without it
        self.sg = starlink_grpc
        self.name = name
        self.target = target
        self.ctx = starlink_grpc.ChannelContext(target=target)
        self.last_id: str | None = None
        self.location: dict | None = None
        self.location_at = 0.0

    def read(self) -> dict:
        reading = {"dish_name": self.name, "target": self.target, "ts": utc_now(), "reachable": False,
                   "terminal_id": self.last_id}
        try:
            result = self.sg.status_data(context=self.ctx)
        except self.sg.GrpcError as e:
            log.warning("[%s] no answer from %s: %s", self.name, self.target, e)
            self.ctx.close()  # reconnect cleanly next cycle
            reading["error"] = str(e)[:300]
            return reading

        status, _obstruction, alerts = result[0], result[1], result[2]
        update_detail = result[3] if len(result) > 3 else {}
        self.last_id = status.get("id") or self.last_id
        reading.update(
            reachable=True,
            terminal_id=self.last_id,
            hardware_version=status.get("hardware_version"),
            software_version=status.get("software_version"),
            state=status.get("state"),
            uptime_s=status.get("uptime"),
            latency_ms=status.get("pop_ping_latency_ms"),
            drop_rate=status.get("pop_ping_drop_rate"),
            downlink_bps=status.get("downlink_throughput_bps"),
            uplink_bps=status.get("uplink_throughput_bps"),
            fraction_obstructed=status.get("fraction_obstructed"),
            currently_obstructed=status.get("currently_obstructed"),
            snr_above_noise_floor=status.get("is_snr_above_noise_floor"),
            gps_sats=status.get("gps_sats"),
            software_update_state=status.get("software_update_state"),
            software_update_progress=update_detail.get("software_update_progress"),
            alerts=sorted(k.removeprefix("alert_") for k, v in (alerts or {}).items() if v is True),
        )

        if time.monotonic() - self.location_at > self.LOCATION_EVERY_S or self.location is None:
            self.location_at = time.monotonic()
            try:
                loc = self.sg.location_data(context=self.ctx)
                if loc.get("latitude") is not None:
                    self.location = {"lat": loc["latitude"], "lon": loc["longitude"], "alt": loc.get("altitude"),
                                     "loc_source": "dish"}
                else:
                    log.info("[%s] location not shared: turn on local location access in the Starlink app", self.name)
            except self.sg.GrpcError as e:
                log.info("[%s] location unavailable: %s", self.name, e)
        if self.location:
            reading.update(self.location)
        return reading


class SimulatedDish:
    """A fake dish for testing the pipeline without hardware."""

    def __init__(self, name: str, target: str):
        self.name, self.target = name, target
        self.tid = f"ut-sim-{zlib.crc32(name.encode()):08x}"
        self.uptime = random.randint(3600, 500000)
        self.down = False

    def read(self) -> dict:
        self.uptime += 60
        if random.random() < 0.03:
            self.down = not self.down
        base = {"dish_name": self.name, "target": self.target, "ts": utc_now(), "terminal_id": self.tid}
        if self.down:
            return {**base, "reachable": False, "error": "simulated outage"}
        obstructed = random.random() < 0.1
        return {**base, "reachable": True, "hardware_version": "rev4_prod1", "software_version": "2026.12.09.mr53120",
                "state": "CONNECTED", "uptime_s": self.uptime, "latency_ms": random.uniform(24, 45) * (2.5 if obstructed else 1),
                "drop_rate": random.uniform(0, 0.02), "downlink_bps": random.uniform(5e6, 2.5e8), "uplink_bps": random.uniform(1e6, 3e7),
                "fraction_obstructed": 0.04 if obstructed else random.uniform(0, 0.01), "currently_obstructed": obstructed,
                "software_update_state": "IDLE", "alerts": [], "lat": 39.74, "lon": -104.99, "loc_source": "dish"}


# ---------------------------------------------------------------- other location sources

class Gpsd:
    """Position from gpsd, e.g. a USB GPS receiver plugged into the Pi."""

    FIX_MAX_AGE_S = 600  # keep using the last fix this long if gpsd loses it

    def __init__(self, address: str):
        host, _, port = address.rpartition(":")
        self.host, self.port = host or "127.0.0.1", int(port or 2947)
        self.fix: dict | None = None
        self.fix_at = 0.0
        self.warned = False

    def _query(self, timeout: float = 3.0) -> dict | None:
        deadline = time.monotonic() + timeout
        with socket.create_connection((self.host, self.port), timeout=timeout) as s:
            s.sendall(b'?WATCH={"enable":true,"json":true}\n')
            buf = b""
            while time.monotonic() < deadline:
                s.settimeout(max(0.1, deadline - time.monotonic()))
                try:
                    chunk = s.recv(4096)
                except socket.timeout:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("class") == "TPV" and (msg.get("mode") or 0) >= 2 \
                            and msg.get("lat") is not None and msg.get("lon") is not None:
                        return {"lat": msg["lat"], "lon": msg["lon"], "alt": msg.get("altMSL", msg.get("alt")),
                                "loc_source": "gps"}
        return None

    def position(self) -> dict | None:
        try:
            fix = self._query()
        except OSError as e:
            fix = None
            if not self.warned:
                log.warning("GPS: can't reach gpsd at %s:%s (%s)", self.host, self.port, e)
                self.warned = True
        if fix:
            if self.fix is None:
                log.info("GPS: fix at %.5f, %.5f", fix["lat"], fix["lon"])
            self.fix, self.fix_at, self.warned = fix, time.monotonic(), False
        elif self.fix and time.monotonic() - self.fix_at > self.FIX_MAX_AGE_S:
            log.info("GPS: no fix for %d minutes", self.FIX_MAX_AGE_S // 60)
            self.fix = None
        return self.fix


def fixed_position(entry: dict) -> dict | None:
    """lat/lon typed into the config, for a site that doesn't move."""
    lat, lon = entry.get("lat"), entry.get("lon")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and -90 <= lat <= 90 and -180 <= lon <= 180:
        return {"lat": float(lat), "lon": float(lon), "loc_source": "fixed"}
    return None


def add_location(reading: dict, gps_fix: dict | None, fixed: dict | None) -> dict:
    """Fill a reading's position when the dish didn't share one: Pi GPS first, then the fixed one."""
    if reading.get("lat") is None:
        for p in (gps_fix, fixed):
            if p:
                reading.update(p)
                break
    return reading


# ---------------------------------------------------------------- queue + sender

class Outbox:
    """Readings waiting to be sent. Kept in memory, optionally mirrored to a spool file."""

    def __init__(self, max_items: int, spool_path: str | None):
        self.q: collections.deque = collections.deque(maxlen=max_items)
        self.spool_path = spool_path
        if spool_path and os.path.exists(spool_path):
            try:
                with open(spool_path) as f:
                    for line in f:
                        if line.strip():
                            self.q.append(json.loads(line))
                log.info("loaded %d queued readings from %s", len(self.q), spool_path)
            except (OSError, ValueError) as e:
                log.warning("could not read spool %s: %s", spool_path, e)

    def add(self, items):
        self.q.extend(items)

    def save(self):
        if not self.spool_path:
            return
        tmp = self.spool_path + ".tmp"
        try:
            with open(tmp, "w") as f:
                for r in self.q:
                    f.write(json.dumps(r) + "\n")
            os.replace(tmp, self.spool_path)
        except OSError as e:
            log.warning("could not write spool %s: %s", self.spool_path, e)


def post_batch(url: str, token: str, payload: dict, timeout: float) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": f"starlink-agent/{AGENT_VERSION}",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 300:
            raise urllib.error.HTTPError(url, resp.status, "unexpected status", resp.headers, None)
        try:
            reply = json.loads(resp.read(65536) or b"{}")
        except ValueError:
            reply = {}
    return reply if isinstance(reply, dict) else {}


def flush(outbox: Outbox, cfg: dict, agent_meta: dict) -> tuple[int, dict | None]:
    """Send queued readings oldest first, in batches. Returns how many were sent, and
    the update the receiver asked for in its last reply (or None)."""
    sent, order = 0, None
    batch_size = int(cfg.get("batch_size", 200))
    while outbox.q:
        batch = [outbox.q[i] for i in range(min(batch_size, len(outbox.q)))]
        try:
            reply = post_batch(cfg["receiver_url"], cfg["token"], {"agent": agent_meta, "readings": batch},
                               float(cfg.get("http_timeout_s", 15)))
            order = reply.get("update") if isinstance(reply.get("update"), dict) else order
        except urllib.error.HTTPError as e:
            if e.code in (400, 413, 422):
                log.error("receiver rejected a batch (%s); dropping %d readings", e.code, len(batch))
            else:
                log.warning("receiver error %s; %d readings queued", e.code, len(outbox.q))
                break
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            log.warning("cannot reach receiver (%s); %d readings queued", getattr(e, "reason", e), len(outbox.q))
            break
        for _ in batch:
            outbox.q.popleft()
        sent += len(batch)
    return sent, order


# ---------------------------------------------------------------- remote updates

UPDATER_STATUS = "/var/lib/starlink-update/status.json"
UPDATE_REQUEST = "/var/lib/starlink-agent/update-request.json"


def updater_status(path: str) -> dict | None:
    """What this Pi's updater last said (its status.json is world-readable and holds no secrets),
    trimmed to what the central dashboard shows. None when there's no updater."""
    try:
        with open(path) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict):
        return None
    last = st.get("last_result") if isinstance(st.get("last_result"), dict) else None
    out = {"state": st.get("state"), "message": str(st.get("message") or "")[:300], "installed": st.get("installed"),
           "auto_install": bool(st.get("auto_install")), "token_set": bool(st.get("token_set")),
           "target": st.get("target"), "updated_at": st.get("updated_at"),
           "last_result": {k: last.get(k) for k in ("tag", "ok", "at")} if last else None}
    return {k: (v[:60] if isinstance(v, str) and k != "message" else v) for k, v in out.items()}


class UpdateOrders:
    """Passes an update the central dashboard asked for to this Pi's updater, once per order.

    The receiver repeats the order in every reply until this Pi reports the new version, so
    the id of the last order handed over is kept next to the request file."""

    def __init__(self, request_path: str):
        self.request_path = request_path
        self.seen_path = os.path.join(os.path.dirname(request_path), "update-order-id")
        try:
            with open(self.seen_path) as f:
                self.seen = f.read().strip()
        except OSError:
            self.seen = ""

    def handle(self, order: dict | None) -> bool:
        if not order:
            return False
        oid, tag = order.get("id"), order.get("tag")
        if not (isinstance(oid, str) and re.fullmatch(r"[A-Za-z0-9]{8,64}", oid)
                and isinstance(tag, str) and re.fullmatch(r"v?\d+(\.\d+){0,3}[A-Za-z0-9.\-]*", tag)):
            log.warning("ignored a malformed update order from the receiver")
            return False
        if oid == self.seen:
            return False
        try:
            tmp = self.request_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"action": "install", "tag": tag, "id": oid,
                           "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}, f)
            os.replace(tmp, self.request_path)   # starlink-update.path sees it and runs the updater
            with open(self.seen_path, "w") as f:
                f.write(oid + "\n")
        except OSError as e:
            log.warning("could not pass the update to the updater (%s)", e)
            return False
        self.seen = oid
        log.info("the receiver asked for software %s; handed to the updater", tag)
        return True


# ---------------------------------------------------------------- main loop

def load_config(path: str) -> dict:
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    for key in ("receiver_url", "token", "site"):
        if not cfg.get(key):
            sys.exit(f"config {path}: '{key}' is required")
    if not cfg.get("dish"):
        cfg["dish"] = [{"name": "dish", "target": "192.168.100.1:9200"}]
    return cfg


def main() -> None:
    p = argparse.ArgumentParser(description="Starlink field agent")
    p.add_argument("--config", default="/etc/starlink-agent/config.toml")
    p.add_argument("--once", action="store_true", help="run one cycle, print readings, don't send")
    p.add_argument("--simulate", action="store_true", help="use fake dishes instead of real ones")
    p.add_argument("--verbose", "-v", action="store_true")
    a = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s" if sys.stderr.isatty() else "%(levelname)s %(message)s")

    cfg = load_config(a.config)
    interval = max(10, int(cfg.get("interval_s", 60)))
    Reader = SimulatedDish if (a.simulate or cfg.get("simulate")) else DishReader
    dishes = [Reader(d["name"], d.get("target", "192.168.100.1:9200")) for d in cfg["dish"]]
    fixed = {d.name: fixed_position(entry) or fixed_position(cfg) for d, entry in zip(dishes, cfg["dish"])}
    gps = Gpsd(cfg["gpsd"]) if cfg.get("gpsd") else None
    agent_meta = {"agent_id": cfg.get("agent_id") or socket.gethostname(), "site": cfg["site"],
                  "region": cfg.get("region", ""), "version": AGENT_VERSION, "interval_s": interval,
                  "remote_update": True}
    status_path = cfg.get("updater_status_path", UPDATER_STATUS)

    if a.once:
        fix = gps.position() if gps else None
        for d in dishes:
            print(json.dumps({**agent_meta, **add_location(d.read(), fix, fixed[d.name])}, indent=2, default=str))
        return

    spool = cfg.get("spool_path")  # e.g. /var/lib/starlink-agent/outbox.jsonl
    outbox = Outbox(int(cfg.get("max_queued", 20000)), spool)
    orders = UpdateOrders(cfg.get("update_request_path", UPDATE_REQUEST))
    stop = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    signal.signal(signal.SIGINT, lambda *_: stop.update(now=True))

    sd_notify("READY=1")
    log.info("agent %s started: site=%s dishes=%s interval=%ss receiver=%s", AGENT_VERSION, cfg["site"],
             ",".join(d.name for d in dishes), interval, cfg["receiver_url"])
    cycles = 0
    while not stop["now"]:
        started = time.monotonic()
        readings = []
        fix = gps.position() if gps else None
        for d in dishes:
            try:
                readings.append({**add_location(d.read(), fix, fixed[d.name]), "interval_s": interval})
            except Exception:  # never let one bad reading kill the agent
                log.exception("[%s] unexpected error reading dish", d.name)
        outbox.add(readings)
        agent_meta["updater"] = updater_status(status_path)
        sent, order = flush(outbox, cfg, agent_meta)
        if agent_meta["updater"] is not None:   # no updater on this Pi: nothing to hand an order to
            orders.handle(order)
        cycles += 1
        if spool and (outbox.q or cycles % 10 == 0):
            outbox.save()
        sd_notify(f"WATCHDOG=1\nSTATUS=sent {sent}, queued {len(outbox.q)}")
        log.debug("cycle done: sent=%d queued=%d", sent, len(outbox.q))
        while not stop["now"] and time.monotonic() - started < interval:
            time.sleep(0.5)
    outbox.save()
    sd_notify("STOPPING=1")
    log.info("agent stopped with %d readings queued", len(outbox.q))


if __name__ == "__main__":
    main()
