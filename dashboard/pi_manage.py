"""Runtime health and the small-screen recovery action for the private console."""

import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path


SYSTEM_UNITS = ("pi-magpie.service", "pi-display.service", "pi-mihomo.service", "tailscaled.service")
DASHBOARD_UNIT = "jz07u-dashboard.service"
UNIT_FIELDS = "Id,ActiveState,LoadState,MainPID,Restart,User"


def command(*args):
    try:
        return subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=2).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def units(*names, user=False):
    scope = ("--user",) if user else ()
    output = command("systemctl", *scope, "show", f"--property={UNIT_FIELDS}", *names)
    result = {}
    for section in output.strip().split("\n\n"):
        fields = dict(line.split("=", 1) for line in section.splitlines() if "=" in line)
        if fields.get("Id"):
            result[fields["Id"]] = fields
    return result


def read_cpu():
    ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(ticks), sum(ticks[3:5])


def wireless():
    try:
        connected = Path("/sys/class/net/wlan0/carrier").read_text().strip() == "1"
    except OSError:
        connected = False
    if not connected:
        return {"connected": False}
    scan = command("nmcli", "-t", "-e", "no", "-f", "IN-USE,SSID", "dev", "wifi", "list",
                   "ifname", "wlan0", "--rescan", "no")
    addresses = json.loads(command("ip", "-j", "-4", "addr", "show", "dev", "wlan0") or "[]")
    wireless_rows = Path("/proc/net/wireless").read_text().splitlines()
    quality = next((line.split(":", 1)[1].split() for line in wireless_rows
                    if line.lstrip().startswith("wlan0:")), [])
    return {
        "connected": True,
        "ssid": next((line[2:] for line in scan.splitlines() if line.startswith("*:")), None),
        "ip": next((item["local"] for link in addresses for item in link.get("addr_info", [])
                    if item.get("scope") == "global"), None),
        "dbm": int(float(quality[2])) if len(quality) > 2 else None,
    }


class PiStatus:
    def __init__(self):
        self.cpu = read_cpu()
        self.lock = threading.Lock()
        self.next_sample = 0
        self.cached = None

    def read(self):
        with self.lock:
            if time.monotonic() < self.next_sample:
                return self.cached
            total, idle = read_cpu()
            elapsed = total - self.cpu[0]
            cpu = round(100 * (1 - (idle - self.cpu[1]) / elapsed)) if elapsed > 0 else None
            self.cpu = total, idle
            memory = {k: int(v.split()[0]) for k, _, v in
                      (line.partition(":") for line in Path("/proc/meminfo").read_text().splitlines())
                      if k in ("MemTotal", "MemAvailable")}
            tailscale = json.loads(command("tailscale", "status", "--json", "--peers=false") or "{}")
            ts_online = tailscale.get("BackendState") == "Running" and bool((tailscale.get("Self") or {}).get("Online"))
            services = units(*SYSTEM_UNITS) | units(DASHBOARD_UNIT, user=True)
            status = {unit: ("unavailable" if fields.get("LoadState") == "not-found"
                             else fields.get("ActiveState", "unknown"))
                      for unit, fields in services.items()}
            self.cached = {
                "cpu": cpu, "ram_used": round((memory["MemTotal"] - memory["MemAvailable"]) / 1024),
                "ram_total": round(memory["MemTotal"] / 1024),
                "temp": int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000,
                "uptime": int(float(Path("/proc/uptime").read_text().split()[0])),
                "wifi": wireless(), "tailscale": ts_online, "services": status,
                "display_instance": services.get("pi-display.service", {}).get("MainPID"),
                "sampled_at": round(time.time()),
            }
            self.next_sample = time.monotonic() + 2
            return self.cached

    def restart_display(self):
        unit = "pi-display.service"
        with self.lock:
            before = units(unit).get(unit, {})
            pid = int(before.get("MainPID") or "0")
            if (pid <= 1 or before.get("ActiveState") != "active"
                    or before.get("User") != "pi" or before.get("Restart") != "always"):
                return False
            # A pidfd pins the running instance while systemd confirms it is the display.
            fd = os.pidfd_open(pid)
            try:
                if units(unit).get(unit, {}).get("MainPID") != str(pid):
                    return False
                signal.pidfd_send_signal(fd, signal.SIGTERM)
            finally:
                os.close(fd)
            self.next_sample = 0
            return True
