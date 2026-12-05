"""Advertise the local Magpie gateway when it is ready and has priority."""
import http.client
import json
import subprocess
import sys
import time

from magpie_watchdog import notify_watchdog

SERVICE = 'svc:magpie-workshop'


def ready(address):
    conn = http.client.HTTPConnection(address, timeout=3)
    try:
        conn.request('GET', '/v1/models')
        reply = conn.getresponse()
        return reply.status == 401 or (reply.status == 429 and b'too many failed authentications' in reply.read(2048))
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def active_pid(unit):
    result = subprocess.check_output(
        ["systemctl", "show", unit, "-p", "ActiveState", "-p", "MainPID"], timeout=3, text=True)
    properties = dict(line.split("=", 1) for line in result.splitlines() if "=" in line)
    if properties.get("ActiveState") == "active":
        return int(properties.get("MainPID") or 0)
    return 0


class Recovery:
    def __init__(self):
        self.failures = {}
        self.last_restart = {}

    def check(self, unit, healthy):
        pid = active_pid(unit)
        if healthy is not False or not pid:
            self.failures.pop(unit, None)
            return
        previous_pid, attempts = self.failures.get(unit, (0, 0))
        attempts = min(attempts + 1, 3) if pid == previous_pid else 1
        self.failures[unit] = (pid, attempts)
        now = time.monotonic()
        if (attempts == 3 and now - self.last_restart.get(unit, -120) >= 120
                and active_pid(unit) == pid):
            print(f"{unit}: local health check failed three times; restarting PID {pid}", flush=True)
            self.last_restart[unit] = now
            subprocess.run(["systemctl", "try-restart", "--no-block", unit], check=True, timeout=3)


def mihomo_ready():
    result = subprocess.run([
        "curl", "-q", "--noproxy", "*", "--unix-socket", "/home/pi/magpie-pi/mihomo/controller.sock",
        "--max-time", "2", "-fsS", "http://localhost/version",
    ], capture_output=True, timeout=3)
    return result.returncode == 0


def local_listener_address(address):
    # A missing tailnet address is a network event, not a hung gateway.
    host = address.rsplit(":", 1)[0]
    result = subprocess.check_output(["ip", "-j", "-4", "address", "show"], timeout=2)
    return any(item.get("local") == host for link in json.loads(result) for item in link.get("addr_info", ()))


def main():
    local = sys.argv[1] if len(sys.argv) > 1 else '192.0.2.10:18465'
    preferred = sys.argv[2:]
    previous = None
    consecutive = 0
    recovery = Recovery()
    while True:
        local_ready = ready(local)
        if not preferred:
            try:
                recovery.check("pi-magpie.service", local_ready if local_ready or local_listener_address(local) else None)
                recovery.check("pi-mihomo.service", mihomo_ready())
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                print(f"local recovery check: {type(exc).__name__}", flush=True)
        target = local_ready and not any(ready(address) for address in preferred)
        consecutive = min(consecutive + 1, 3) if previous == target else 1
        previous = target
        if consecutive >= 3:
            try:
                data = subprocess.check_output(['tailscale','debug','prefs'], timeout=5)
                advertised = SERVICE in (json.loads(data).get('AdvertiseServices') or [])
                if advertised != target:
                    action = 'advertise' if target else 'drain'
                    subprocess.run(['tailscale','serve',action,SERVICE], check=True, timeout=10)
            except (ValueError,OSError,subprocess.SubprocessError) as exc:
                print(type(exc).__name__,flush=True)
        notify_watchdog()
        time.sleep(8)


if __name__ == '__main__':
    main()
