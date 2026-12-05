"""Serve the native Pi Magpie UI only to the console's trusted Mac on Tailscale."""
import json
from types import SimpleNamespace
import sys
from functools import lru_cache
from pathlib import Path
import re
import subprocess

from magpie_dashboard import NativeMagpieHandler

ROOT = Path.home() / 'magpie-pi'


@lru_cache(maxsize=1)
def journal_key(pid):
    raw = subprocess.check_output(['journalctl','--boot','-u','pi-magpie.service',
                                   '_PID='+str(pid),'--grep=magpie web on','-n','1',
                                   '-o','cat','--no-pager'], timeout=3)
    found = re.search(rb'magpie web on http://127\.0\.0\.1:18466/\?k=([A-Za-z0-9._~-]+)', raw)
    if not found:
        raise ValueError('Web UI is starting')
    return found[1]


class PiHandler(NativeMagpieHandler):
    def web_key(self):
        pid = json.loads((ROOT/'bin/data/gateway.json').read_text())['pid']
        return journal_key(int(pid))


class TunnelHandler(PiHandler):
    def setup(self):
        self.rfile = sys.stdin.buffer
        self.wfile = sys.stdout.buffer

    def finish(self):
        self.wfile.flush()


if __name__ == '__main__':
    config = SimpleNamespace(authority='192.0.2.14:18469',console_origin='http://192.0.2.14:8772')
    TunnelHandler(None, ('127.0.0.1',0), config)
