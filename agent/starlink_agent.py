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
import signal
import socket
import sys
import time
import tomllib
import urllib.error
import urllib.request
import zlib

AGENT_VERSION = "0.1.0"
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
                    self.location = {"lat": loc["latitude"], "lon": loc["longitude"], "alt": loc.get("altitude")}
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
                "software_update_state": "IDLE", "alerts": [], "lat": 39.74, "lon": -104.99}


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


def post_batch(url: str, token: str, payload: dict, timeout: float) -> None:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": f"starlink-agent/{AGENT_VERSION}",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 300:
            raise urllib.error.HTTPError(url, resp.status, "unexpected status", resp.headers, None)


def flush(outbox: Outbox, cfg: dict, agent_meta: dict) -> int:
    """Send queued readings oldest first, in batches. Returns how many were sent."""
    sent = 0
    batch_size = int(cfg.get("batch_size", 200))
    while outbox.q:
        batch = [outbox.q[i] for i in range(min(batch_size, len(outbox.q)))]
        try:
            post_batch(cfg["receiver_url"], cfg["token"], {"agent": agent_meta, "readings": batch},
                       float(cfg.get("http_timeout_s", 15)))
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
    return sent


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
    agent_meta = {"agent_id": cfg.get("agent_id") or socket.gethostname(), "site": cfg["site"],
                  "region": cfg.get("region", ""), "version": AGENT_VERSION, "interval_s": interval}

    if a.once:
        for d in dishes:
            print(json.dumps({**agent_meta, **d.read()}, indent=2, default=str))
        return

    spool = cfg.get("spool_path")  # e.g. /var/lib/starlink-agent/outbox.jsonl
    outbox = Outbox(int(cfg.get("max_queued", 20000)), spool)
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
        for d in dishes:
            try:
                readings.append({**d.read(), "interval_s": interval})
            except Exception:  # never let one bad reading kill the agent
                log.exception("[%s] unexpected error reading dish", d.name)
        outbox.add(readings)
        sent = flush(outbox, cfg, agent_meta)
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
