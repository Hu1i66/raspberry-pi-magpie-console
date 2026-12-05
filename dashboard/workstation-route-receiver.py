"""Restricted SSH endpoint for the display-only Ubuntu and Win11 route feed."""
import json
import hmac
import os
from pathlib import Path
import re
import sys
import tempfile
import time

HOSTS = {"192.0.2.13": "Ubuntu", "192.0.2.12": "Win11"}


def main():
    peer = (os.environ.get("SSH_CONNECTION") or "").split()
    command = os.environ.get("SSH_ORIGINAL_COMMAND")
    windows = peer and peer[0] in ("192.0.2.12", "192.0.2.12")
    if windows and command == "push-usage-windows":
        binary = str(Path.home() / "jz07u-dashboard/receive_windows.py")
        os.execv("/usr/bin/timeout", ["timeout", "360", sys.executable, "-B", binary])
    if windows and command == "push-routes-windows":
        proof=sys.stdin.buffer.readline(100).strip()
        if not hmac.compare_digest(proof, (Path.home()/"jz07u-dashboard/state/push-proof").read_bytes().strip()):
            raise SystemExit("Invalid route identity")
        name="Win11"
    elif peer and peer[0] in HOSTS and command == "display-workstation":
        name=HOSTS[peer[0]]
    else:
        raise SystemExit("Only authenticated workstation updates are permitted")
    path = Path("/dev/shm") / f"magpie-display-{name}-{os.getuid()}.json"

    def short(value, length):
        return str(value or "")[:length]

    while line := sys.stdin.buffer.readline(8193):
        if len(line) > 8192 or not line.endswith(b"\n"):
            raise ValueError("route frame size")
        frame = json.loads(line)
        pid = frame["pid"]
        if not re.fullmatch(r"[0-9]+", str(pid)):
            raise ValueError("invalid gateway process")
        routes = frame["routes"]
        if not isinstance(routes, list) or len(routes) > 8:
            raise ValueError("route list")
        source = f"{name}:{pid}"
        items = []
        for row in routes:
            caller = short(row.get("callerKeyName"), 48)
            sequence = row.get("seq")
            if not caller or type(sequence) is not int:
                continue
            items.append({
                "id": f"{source}:{short(row.get('id'), 96)}", "source": source, "sequence": sequence,
                "caller": caller, "agent": short(row.get("agent"), 32),
                "provider": short(row.get("provider"), 32), "model": short(row.get("model"), 96),
                "effort": short(row.get("effort"), 16), "gateway": name, "answering": bool(row.get("contentAt")), "done": row.get("done") is True,
                "status": row.get("status") if type(row.get("status")) is int else None,
                "time": short(row.get("time"), 48),
                "ms": row.get("ms") if type(row.get("ms")) in (int, float) else None,
            })
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
            json.dump({"at": time.monotonic(), "rows": items}, out, allow_nan=False)
        os.replace(out.name, path)


if __name__ == "__main__":
    main()
