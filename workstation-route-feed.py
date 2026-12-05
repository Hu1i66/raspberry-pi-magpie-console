"""Ship only authenticated remote Magpie route metadata to the Pi display."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import time

FIELDS = ("id", "seq", "callerKeyName", "model", "effort", "agent", "provider", "contentAt", "done", "status", "time", "ms")


def snapshot():
    connection = http.client.HTTPConnection("192.0.2.13", 3425, timeout=2, source_address=("127.0.0.1", 0))
    try:
        connection.request("GET", "/v1/magpie/trace")
        with connection.getresponse() as response:
            if response.status != 200:
                raise OSError(f"trace HTTP {response.status}")
            trace = json.load(response)
    finally:
        connection.close()
    rows = [row for row in trace["routes"] if row.get("callerKeyName")]
    rows.sort(key=lambda row: (not row.get("done"), row.get("seq") or 0), reverse=True)
    return {"pid": trace["pid"], "routes": [
        {key: row.get(key) for key in FIELDS} for row in rows[:8]
    ]}


def main():
    home = Path(__file__).parent
    cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
           "-o", "ConnectTimeout=4", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
           "-o", f"UserKnownHostsFile={home/'known_hosts'}", "-o", "StrictHostKeyChecking=yes",
           "-i", str(home/"display-key"), "pi@192.0.2.10", "display-workstation"]
    process = None
    last = None
    last_sent = 0.0
    try:
        while True:
            now = time.monotonic()
            try:
                if process is None or process.poll() is not None:
                    if process is not None:
                        process.stdin.close()
                    process = subprocess.Popen(cmd, stdin=subprocess.PIPE)
                    os.set_blocking(process.stdin.fileno(), False)
                    last = None
                frame = json.dumps(snapshot(), ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
                if len(frame) <= 4096 and (frame != last or now - last_sent >= 3):
                    os.write(process.stdin.fileno(), frame)
                    last, last_sent = frame, now
            except (ValueError, OSError, KeyError, http.client.HTTPException):
                pass
            time.sleep(.7 if process and process.poll() is None else 3)
    finally:
        if process and process.poll() is None:
            process.terminate()


if __name__ == "__main__":
    main()
