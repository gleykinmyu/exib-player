#!/usr/bin/env python3
"""Cheap CPU / RAM / NIC rates for the admin header."""

from __future__ import annotations

import os
import threading
import time
from typing import Any

_lock = threading.Lock()
_cpu: tuple[int, int] | None = None
_net: tuple[str, int, int, float] | None = None


def _cpu_times() -> tuple[int, int]:
    with open("/proc/stat", encoding="utf-8") as fh:
        parts = fh.readline().split()
    nums = [int(x) for x in parts[1:]]
    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
    return idle, sum(nums)


def _mem_mb() -> tuple[int, int]:
    total = 0
    avail = 0
    with open("/proc/meminfo", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("MemTotal:"):
                total = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail = int(line.split()[1])
            if total and avail:
                break
    total_mb = max(1, total // 1024)
    used_mb = max(0, (total - avail) // 1024)
    return used_mb, total_mb


def _default_iface() -> str:
    best = ""
    best_metric = 10**9
    try:
        with open("/proc/net/route", encoding="utf-8") as fh:
            next(fh)
            for line in fh:
                parts = line.split()
                if len(parts) < 8 or parts[1] != "00000000":
                    continue
                name = parts[0]
                if not name or name == "lo":
                    continue
                metric = int(parts[6])
                if metric < best_metric:
                    best_metric = metric
                    best = name
    except (OSError, ValueError):
        pass
    if best:
        return best
    if os.path.isdir("/sys/class/net/eth0"):
        return "eth0"
    return "wlan0"


def _iface_bytes(name: str) -> tuple[int, int] | None:
    try:
        with open("/proc/net/dev", encoding="utf-8") as fh:
            for line in fh:
                if ":" not in line:
                    continue
                iface, rest = line.split(":", 1)
                if iface.strip() != name:
                    continue
                cols = rest.split()
                return int(cols[0]), int(cols[8])
    except (OSError, ValueError, IndexError):
        return None
    return None


def snapshot() -> dict[str, Any]:
    global _cpu, _net
    now = time.monotonic()
    used_mb, total_mb = _mem_mb()
    iface = _default_iface()
    cpu_pct: int | None = None
    eth_mbps = "—"
    with _lock:
        idle, total = _cpu_times()
        prev = _cpu
        _cpu = (idle, total)
        if prev:
            di = idle - prev[0]
            dt = total - prev[1]
            if dt > 0:
                cpu_pct = max(0, min(100, round(100.0 * (1.0 - di / dt))))
        counters = _iface_bytes(iface)
        prev_net = _net
        if counters:
            rx, tx = counters
            if prev_net and prev_net[0] == iface:
                elapsed = max(0.2, now - prev_net[3])
                rx_mbps = max(0.0, (rx - prev_net[1]) * 8.0 / elapsed / 1_000_000)
                tx_mbps = max(0.0, (tx - prev_net[2]) * 8.0 / elapsed / 1_000_000)
                eth_mbps = f"{rx_mbps:.1f} / {tx_mbps:.1f}"
            _net = (iface, rx, tx, now)
    return {
        "iface": iface,
        "eth_mbps": eth_mbps,
        "cpu": cpu_pct,
        "ram_used": used_mb,
        "ram_total": total_mb,
    }
