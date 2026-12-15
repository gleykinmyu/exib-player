#!/usr/bin/env python3
"""Read and apply hostname / IPv4 via NetworkManager."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import time
from typing import Any

HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_SKIP_IFACES = frozenset({"lo"})
_SKIP_IFACE_PREFIX = ("docker", "br-", "veth", "virbr")


def _run(cmd: list[str], timeout: float = 12) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _root(cmd: list[str], timeout: float = 20) -> subprocess.CompletedProcess[str]:
    if os.geteuid() == 0:
        return _run(cmd, timeout=timeout)
    return _run(["sudo", "-n", *cmd], timeout=timeout)


def _json_cmd(cmd: list[str]) -> Any:
    proc = _run(cmd)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def _hostname() -> str:
    try:
        return open("/etc/hostname", encoding="utf-8").read().strip() or "player-exib"
    except OSError:
        return os.uname().nodename


def _dns() -> list[str]:
    names: list[str] = []
    try:
        with open("/etc/resolv.conf", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "nameserver":
                    names.append(parts[1])
    except OSError:
        pass
    return names


def _nm_active() -> dict[str, dict[str, str]]:
    proc = _run(["nmcli", "-t", "-f", "UUID,TYPE,DEVICE,NAME", "connection", "show", "--active"])
    out: dict[str, dict[str, str]] = {}
    if proc.returncode != 0:
        return out
    for line in (proc.stdout or "").splitlines():
        parts = line.split(":")
        if len(parts) < 4:
            continue
        uuid, kind, device, name = parts[0], parts[1], parts[2], ":".join(parts[3:])
        if not device or device == "--" or kind == "loopback":
            continue
        method_p = _run(["nmcli", "-g", "ipv4.method", "connection", "show", uuid])
        method = (method_p.stdout or "").strip()
        out[device] = {"uuid": uuid, "name": name, "type": kind, "method": method}
    return out


def _split_nm(line: str) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if ch == ":":
            out.append("".join(cur))
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    out.append("".join(cur))
    return out


def _wifi_device() -> str:
    if os.path.isdir("/sys/class/net/wlan0"):
        return "wlan0"
    addrs = _json_cmd(["ip", "-j", "link", "show"]) or []
    for item in addrs:
        if isinstance(item, dict) and str(item.get("ifname") or "").startswith("wlan"):
            return str(item["ifname"])
    return "wlan0"


def _radio() -> dict[str, Any]:
    device = _wifi_device()
    proc = _run(["nmcli", "-t", "radio"])
    parts = (proc.stdout or "").strip().split(":")
    wifi_hw = parts[0] == "enabled" if parts else False
    wifi_on = parts[1] == "enabled" if len(parts) > 1 else False
    blocked = False
    if os.path.exists("/dev/rfkill"):
        rk = _run(["/usr/sbin/rfkill", "list", "wifi"])
        rk_out = rk.stdout or ""
        blocked = "Soft blocked: yes" in rk_out or "Hard blocked: yes" in rk_out
    show = _run(["nmcli", "-t", "-f", "GENERAL.STATE,GENERAL.CONNECTION", "device", "show", device])
    state = ""
    connection = ""
    for line in (show.stdout or "").splitlines():
        key, _, value = line.partition(":")
        if key == "GENERAL.STATE":
            state = value.strip()
        elif key == "GENERAL.CONNECTION":
            connection = value.strip()
    ssid = ""
    if connection:
        ssid_p = _run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", connection])
        ssid = (ssid_p.stdout or "").strip()
    return {
        "device": device,
        "hardware": wifi_hw,
        "radio": bool(wifi_on and not blocked),
        "blocked": blocked,
        "state": state,
        "connection": connection,
        "ssid": ssid,
    }


def _find_uuid(iface_name: str) -> str:
    active = _nm_active().get(iface_name) or {}
    if active.get("uuid"):
        return str(active["uuid"])
    proc = _run(["nmcli", "-t", "-f", "UUID,TYPE,DEVICE", "connection", "show"])
    fallback = ""
    want_wifi = iface_name.startswith("wlan")
    for line in (proc.stdout or "").splitlines():
        parts = _split_nm(line)
        if len(parts) < 3:
            continue
        uuid, kind, device = parts[0], parts[1], parts[2]
        if device == iface_name and uuid:
            return uuid
        if want_wifi and "wireless" in kind and uuid:
            fallback = uuid
    return fallback


def _connection_filename(uuid: str) -> str:
    if not uuid:
        return ""
    proc = _run(["nmcli", "-t", "-f", "UUID,FILENAME", "connection", "show"])
    prefix = uuid + ":"
    for line in (proc.stdout or "").splitlines():
        if line.startswith(prefix):
            return line[len(prefix) :]
    return ""


def _ensure_persistent_uuid(uuid: str, iface_name: str) -> str:
    """Clone a volatile (/run) profile onto persist so static IP survives reboot."""
    filename = _connection_filename(uuid)
    if filename and not filename.startswith("/run/"):
        return uuid
    name = f"exib-{iface_name}"
    existing = _run(["nmcli", "-g", "connection.uuid", "connection", "show", name])
    new_uuid = (existing.stdout or "").strip()
    if not new_uuid:
        cloned = _root(["nmcli", "connection", "clone", uuid, name])
        if cloned.returncode != 0:
            raise RuntimeError((cloned.stderr or cloned.stdout or "nmcli clone failed").strip())
        existing = _run(["nmcli", "-g", "connection.uuid", "connection", "show", name])
        new_uuid = (existing.stdout or "").strip()
    if not new_uuid:
        raise RuntimeError("не удалось сохранить профиль Ethernet на persist")
    pin = _root(
        [
            "nmcli",
            "connection",
            "modify",
            new_uuid,
            "connection.interface-name",
            iface_name,
            "connection.autoconnect",
            "yes",
            "connection.autoconnect-priority",
            "100",
        ]
    )
    if pin.returncode != 0:
        raise RuntimeError((pin.stderr or pin.stdout or "nmcli persist modify failed").strip())
    return new_uuid


def wifi_scan() -> dict[str, Any]:
    info = _radio()
    if not info.get("hardware"):
        raise ValueError("Wi‑Fi адаптер не найден")
    if not info.get("radio"):
        raise ValueError("сначала включите Wi‑Fi адаптер")
    device = str(info["device"])
    proc = _root(
        [
            "nmcli",
            "-t",
            "-f",
            "IN-USE,SSID,SIGNAL,SECURITY,BSSID",
            "device",
            "wifi",
            "list",
            "ifname",
            device,
            "--rescan",
            "yes",
        ],
        timeout=35,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "wifi scan failed").strip())
    networks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in (proc.stdout or "").splitlines():
        parts = _split_nm(line)
        if len(parts) < 4:
            continue
        in_use, ssid, signal, security = parts[0], parts[1], parts[2], parts[3]
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        try:
            sig = int(signal)
        except ValueError:
            sig = 0
        networks.append(
            {
                "ssid": ssid,
                "signal": sig,
                "security": security if security not in ("", "--") else "open",
                "active": in_use == "*",
            }
        )
    networks.sort(key=lambda item: (not item["active"], -int(item["signal"])))
    return snapshot() | {"ok": True, "networks": networks}


def _nm_err(proc: subprocess.CompletedProcess[str], secret: str = "") -> str:
    text = (proc.stderr or proc.stdout or "nmcli failed").strip()
    if secret:
        text = text.replace(secret, "****")
    return text


def _wifi_uuid_for_ssid(ssid: str) -> str:
    proc = _run(["nmcli", "-t", "-f", "UUID,TYPE", "connection", "show"])
    for line in (proc.stdout or "").splitlines():
        parts = _split_nm(line)
        if len(parts) < 2:
            continue
        uuid, kind = parts[0], parts[1]
        if "wireless" not in kind:
            continue
        got = _run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", uuid])
        if (got.stdout or "").strip() == ssid:
            return uuid
    return ""


def _wifi_scan_security(ssid: str, device: str) -> str:
    proc = _run(
        [
            "nmcli",
            "-t",
            "-f",
            "SSID,SECURITY",
            "device",
            "wifi",
            "list",
            "ifname",
            device,
            "--rescan",
            "no",
        ]
    )
    for line in (proc.stdout or "").splitlines():
        parts = _split_nm(line)
        if len(parts) >= 2 and parts[0] == ssid:
            sec = parts[1].strip()
            return "open" if sec in ("", "--") else sec
    return ""


def _wifi_key_mgmt(security: str, has_password: bool) -> str | None:
    sec = (security or "").replace("/", " ").replace("-", " ").upper()
    tokens = {tok for tok in sec.split() if tok and tok != "--"}
    if "WEP" in tokens:
        return "none"
    wpa3 = bool(tokens & {"SAE", "WPA3"})
    wpa2 = bool(tokens & {"WPA", "WPA1", "WPA2", "RSN", "PSK"})
    if wpa3 and not wpa2:
        return "sae"
    if wpa3 or wpa2:
        return "wpa-psk"
    if has_password:
        return "wpa-psk"
    if not tokens or tokens <= {"OPEN", "NONE"}:
        return None
    return "wpa-psk" if has_password else None


def _persist_wifi_uuid(uuid: str, ssid: str) -> str:
    filename = _connection_filename(uuid)
    if filename and not filename.startswith("/run/"):
        return uuid
    tmp = ("exib-" + (ssid or "wifi"))[:44]
    cloned = _root(["nmcli", "connection", "clone", uuid, tmp])
    if cloned.returncode != 0:
        raise RuntimeError(_nm_err(cloned))
    got = _run(["nmcli", "-g", "connection.uuid", "connection", "show", tmp])
    new_uuid = (got.stdout or "").strip()
    if not new_uuid:
        raise RuntimeError("не удалось сохранить профиль Wi‑Fi на persist")
    if uuid != new_uuid:
        _root(["nmcli", "connection", "delete", uuid])
    pin = _root(
        [
            "nmcli",
            "connection",
            "modify",
            new_uuid,
            "connection.id",
            ssid or tmp,
            "connection.interface-name",
            _wifi_device(),
            "connection.autoconnect",
            "yes",
        ]
    )
    if pin.returncode != 0:
        raise RuntimeError(_nm_err(pin))
    return new_uuid


def _wifi_connect(ssid: str, password: str, security: str, device: str) -> None:
    uuid = _wifi_uuid_for_ssid(ssid)
    key_mgmt = _wifi_key_mgmt(security or _wifi_scan_security(ssid, device), bool(password))
    if not uuid and not password and key_mgmt is not None:
        raise ValueError("укажите пароль")
    if not uuid:
        cmd = [
            "nmcli",
            "connection",
            "add",
            "type",
            "wifi",
            "ifname",
            device,
            "con-name",
            ssid,
            "ssid",
            ssid,
            "802-11-wireless.mode",
            "infrastructure",
            "connection.autoconnect",
            "yes",
            "ipv4.method",
            "auto",
        ]
        if key_mgmt:
            cmd.extend(["802-11-wireless-security.key-mgmt", key_mgmt])
            if key_mgmt == "none":
                cmd.extend(
                    [
                        "802-11-wireless-security.wep-key-type",
                        "key",
                        "802-11-wireless-security.wep-key0",
                        password,
                    ]
                )
            else:
                cmd.extend(["802-11-wireless-security.psk", password])
        added = _root(cmd)
        if added.returncode != 0:
            raise RuntimeError(_nm_err(added, password))
        uuid = _wifi_uuid_for_ssid(ssid)
        if not uuid:
            raise RuntimeError("профиль Wi‑Fi не создался")
    elif password:
        if not key_mgmt:
            key_mgmt = "wpa-psk"
        cmd = [
            "nmcli",
            "connection",
            "modify",
            uuid,
            "connection.interface-name",
            device,
            "connection.autoconnect",
            "yes",
            "802-11-wireless.ssid",
            ssid,
            "802-11-wireless-security.key-mgmt",
            key_mgmt,
        ]
        if key_mgmt == "none":
            cmd.extend(
                [
                    "802-11-wireless-security.wep-key-type",
                    "key",
                    "802-11-wireless-security.wep-key0",
                    password,
                ]
            )
        else:
            cmd.extend(["802-11-wireless-security.psk", password])
        modified = _root(cmd)
        if modified.returncode != 0:
            raise RuntimeError(_nm_err(modified, password))
    elif key_mgmt:
        pinned = _root(
            [
                "nmcli",
                "connection",
                "modify",
                uuid,
                "connection.interface-name",
                device,
                "connection.autoconnect",
                "yes",
                "802-11-wireless-security.key-mgmt",
                key_mgmt,
            ]
        )
        if pinned.returncode != 0:
            raise RuntimeError(_nm_err(pinned))
    uuid = _persist_wifi_uuid(uuid, ssid)
    up = _root(["nmcli", "--wait", "30", "connection", "up", uuid], timeout=40)
    if up.returncode != 0:
        raise RuntimeError(_nm_err(up, password))


def set_wifi(body: dict[str, Any]) -> dict[str, Any]:
    info = _radio()
    device = str(info["device"])
    if "enabled" in body:
        if bool(body.get("enabled")):
            if os.path.exists("/dev/rfkill"):
                rk = _root(["/usr/sbin/rfkill", "unblock", "wifi"])
                if rk.returncode != 0:
                    raise RuntimeError((rk.stderr or rk.stdout or "rfkill failed").strip())
            radio = _root(["nmcli", "radio", "wifi", "on"])
            if radio.returncode != 0:
                raise RuntimeError((radio.stderr or radio.stdout or "nmcli radio on failed").strip())
            for _ in range(12):
                time.sleep(0.35)
                now = _radio()
                if "unavailable" not in str(now.get("state") or "").lower():
                    break
            changed = ["wifi on"]
        else:
            radio = _root(["nmcli", "radio", "wifi", "off"])
            if radio.returncode != 0:
                raise RuntimeError((radio.stderr or radio.stdout or "nmcli radio off failed").strip())
            changed = ["wifi off"]
        return snapshot() | {"ok": True, "changed": changed}
    if body.get("disconnect"):
        proc = _root(["nmcli", "device", "disconnect", device])
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "disconnect failed").strip())
        return snapshot() | {"ok": True, "changed": [f"wifi disconnect {device}"]}
    ssid = str(body.get("ssid") or "").strip()
    if not ssid:
        raise ValueError("укажите имя сети")
    if "\x00" in ssid or "\n" in ssid or len(ssid.encode("utf-8")) > 32:
        raise ValueError("некорректный SSID")
    password = str(body.get("password") or "")
    if password and (len(password) < 8 or len(password) > 63):
        raise ValueError("пароль Wi‑Fi: 8–63 символа")
    security = str(body.get("security") or "").strip()
    _wifi_connect(ssid, password, security, device)
    return snapshot() | {"ok": True, "changed": [f"wifi {ssid}"]}


def snapshot() -> dict[str, Any]:
    if not shutil.which("ip"):
        return {
            "hostname": _hostname(),
            "interfaces": [],
            "wifi": {
                "device": "wlan0",
                "hardware": False,
                "radio": False,
                "blocked": False,
                "state": "",
                "connection": "",
                "ssid": "",
            },
            "error": "сетевые утилиты недоступны (для Docker на Pi: compose.pi.yaml)",
        }
    addrs = _json_cmd(["ip", "-j", "addr", "show"]) or []
    routes = _json_cmd(["ip", "-j", "route", "show", "default"]) or []
    gateways = {item.get("dev"): item.get("gateway") for item in routes if isinstance(item, dict)}
    nm = _nm_active()
    dns = _dns()
    interfaces: list[dict[str, Any]] = []
    for item in addrs:
        if not isinstance(item, dict):
            continue
        name = str(item.get("ifname") or "")
        if not name or name in _SKIP_IFACES or name.startswith(_SKIP_IFACE_PREFIX):
            continue
        flags = item.get("flags") or []
        inet = next(
            (
                a
                for a in (item.get("addr_info") or [])
                if isinstance(a, dict) and a.get("family") == "inet" and a.get("scope") == "global"
            ),
            None,
        )
        conn = nm.get(name) or {}
        method_raw = conn.get("method") or ""
        method = "static" if method_raw == "manual" else "dhcp"
        interfaces.append(
            {
                "name": name,
                "mac": item.get("address") or "",
                "state": "up" if "UP" in flags else "down",
                "operstate": item.get("operstate") or "",
                "address": (inet or {}).get("local") or "",
                "prefix": int((inet or {}).get("prefixlen") or 0),
                "gateway": gateways.get(name) or "",
                "dns": dns if inet else [],
                "method": method,
                "method_raw": method_raw or "unknown",
                "connection": conn.get("name") or "",
                "uuid": conn.get("uuid") or _find_uuid(name),
                "type": conn.get("type") or item.get("link_type") or "",
                "kind": "wifi" if name.startswith("wlan") or "wireless" in str(conn.get("type") or "") else "ethernet",
            }
        )
    return {"hostname": _hostname(), "interfaces": interfaces, "wifi": _radio()}


def _ipv4(value: str, label: str) -> str:
    text = (value or "").strip()
    try:
        return str(ipaddress.IPv4Address(text))
    except ipaddress.AddressValueError as exc:
        raise ValueError(f"некорректный {label}") from exc


def _persist_hostname(name: str) -> None:
    if not os.path.ismount("/persist"):
        return
    path = "/persist/hostname"
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(name + "\n")
        os.chmod(path, 0o644)
    except OSError:
        pass


def _apply_hostname(name: str) -> str | None:
    current = _hostname()
    if name == current:
        return None
    proc = _root(["hostnamectl", "hostname", name])
    if proc.returncode != 0:
        proc = _root(["hostname", name])
        if proc.returncode != 0:
            try:
                with open("/etc/hostname", "w", encoding="utf-8") as fh:
                    fh.write(name + "\n")
            except OSError as exc:
                err = (proc.stderr or proc.stdout or "hostname failed").strip()
                raise RuntimeError(err or str(exc)) from exc
    _persist_hostname(name)
    return name


def _apply_ipv4(iface: dict[str, Any], body: dict[str, Any]) -> str:
    uuid = iface.get("uuid") or _find_uuid(str(iface.get("name") or ""))
    if not uuid:
        raise ValueError(f"нет соединения NetworkManager для {iface.get('name')}")
    method = str(body.get("method") or "dhcp").strip().lower()
    iface_name = str(iface.get("name") or "")
    volatile = _connection_filename(str(uuid)).startswith("/run/")
    old_uuid = str(uuid)
    if method == "static" or not volatile:
        uuid = _ensure_persistent_uuid(str(uuid), iface_name or "eth0")
    if method in ("auto", "dhcp"):
        proc = _root(
            [
                "nmcli",
                "connection",
                "modify",
                uuid,
                "ipv4.method",
                "auto",
                "ipv4.addresses",
                "",
                "ipv4.gateway",
                "",
                "ipv4.dns",
                "",
                "ipv4.ignore-auto-dns",
                "no",
            ]
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "nmcli modify failed").strip())
        label = "dhcp"
    elif method == "static":
        address = _ipv4(str(body.get("address") or ""), "адрес")
        try:
            prefix = int(body.get("prefix") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("некорректный префикс") from exc
        if prefix < 8 or prefix > 32:
            raise ValueError("префикс должен быть от 8 до 32")
        gateway = _ipv4(str(body.get("gateway") or ""), "шлюз")
        dns_raw = body.get("dns")
        if isinstance(dns_raw, list):
            dns_list = [str(item) for item in dns_raw]
        else:
            dns_list = re.split(r"[,\s]+", str(dns_raw or ""))
        dns = [_ipv4(item, "DNS") for item in dns_list if item.strip()]
        if not dns:
            raise ValueError("укажите DNS")
        net = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
        if prefix <= 30 and ipaddress.IPv4Address(gateway) not in net:
            raise ValueError("шлюз не из этой подсети")
        proc = _root(
            [
                "nmcli",
                "connection",
                "modify",
                uuid,
                "ipv4.method",
                "manual",
                "ipv4.addresses",
                f"{address}/{prefix}",
                "ipv4.gateway",
                gateway,
                "ipv4.dns",
                " ".join(dns),
                "ipv4.ignore-auto-dns",
                "yes",
            ]
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "nmcli modify failed").strip())
        label = f"static {address}/{prefix}"
    else:
        raise ValueError("режим: dhcp или static")
    up = _root(["nmcli", "connection", "up", uuid])
    if up.returncode != 0:
        raise RuntimeError((up.stderr or up.stdout or "nmcli up failed").strip())
    if old_uuid != str(uuid) and _connection_filename(old_uuid).startswith("/run/"):
        _root(["nmcli", "connection", "delete", old_uuid])
    return label


def apply(body: dict[str, Any]) -> dict[str, Any]:
    hostname = str(body.get("hostname") or "").strip().lower()
    if hostname and (not HOST_RE.match(hostname) or hostname.replace("-", "").isdigit()):
        raise ValueError("некорректное имя хоста")
    changed: list[str] = []
    if hostname:
        renamed = _apply_hostname(hostname)
        if renamed:
            changed.append(f"hostname {renamed}")
    iface_name = str(body.get("interface") or body.get("name") or "").strip()
    if iface_name:
        current = snapshot()
        ifaces = {item["name"]: item for item in current["interfaces"]}
        iface = ifaces.get(iface_name)
        if not iface:
            raise ValueError("неизвестный интерфейс")
        method = str(body.get("method") or iface.get("method") or "dhcp").strip().lower()
        if method in ("auto", "dhcp"):
            if iface.get("method") != "dhcp":
                changed.append(_apply_ipv4(iface, {**body, "method": "dhcp"}))
        elif method == "static":
            address = _ipv4(str(body.get("address") or ""), "адрес")
            try:
                prefix = int(body.get("prefix") or 0)
            except (TypeError, ValueError) as exc:
                raise ValueError("некорректный префикс") from exc
            gateway = _ipv4(str(body.get("gateway") or ""), "шлюз")
            dns_raw = body.get("dns")
            if isinstance(dns_raw, list):
                dns_list = [str(item) for item in dns_raw]
            else:
                dns_list = re.split(r"[,\s]+", str(dns_raw or ""))
            dns = [_ipv4(item, "DNS") for item in dns_list if item.strip()]
            same = (
                iface.get("method") == "static"
                and iface.get("address") == address
                and int(iface.get("prefix") or 0) == prefix
                and iface.get("gateway") == gateway
                and list(iface.get("dns") or []) == dns
            )
            if not same:
                changed.append(_apply_ipv4(iface, {**body, "method": "static"}))
        else:
            raise ValueError("режим: dhcp или static")
    if not changed:
        return snapshot() | {"ok": True, "changed": []}
    return snapshot() | {"ok": True, "changed": changed}
