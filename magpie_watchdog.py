"""Send a progress heartbeat to systemd when the service is supervised."""
import os
import socket


def notify_watchdog():
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
            client.sendto(b"WATCHDOG=1", address)
    except OSError:
        pass
