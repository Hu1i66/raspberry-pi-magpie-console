"""Restricted console command, called by the stick over SSH."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit, parse_qs, urlencode, quote

ROOT = Path.home() / 'magpie-pi'
SETTINGS = ROOT / 'display/settings.json'
DISPLAY_REMOTE = Path('/dev/shm') / f'magpie-display-remote-{os.getuid()}.json'


DISPLAY_STATUS = DISPLAY_REMOTE.with_name(f"magpie-display-status-{os.getuid()}.json")


def receive_display_routes(path=DISPLAY_REMOTE):
    """Receive only display metadata on the stick's existing restricted SSH key."""
    while line := sys.stdin.buffer.readline(4096):
        rows = json.loads(line)
        if path == DISPLAY_STATUS:
            fields = {"down", "up", "delay", "temp", "signal", "today", "remaining", "estimated"}
            if not isinstance(rows, dict) or set(rows) != fields or any(
                value is not None and type(value) not in (int, float, bool) for value in rows.values()
            ):
                raise ValueError("display status")
        elif not isinstance(rows, list) or len(rows) > 8 or any(not isinstance(r, dict) for r in rows):
            raise ValueError('display routes')
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
            json.dump({'at': time.monotonic(), 'rows': rows}, out)
        os.replace(out.name, path)


def display_remote_routes():
    rows = []
    for path in (DISPLAY_REMOTE, *(DISPLAY_REMOTE.with_name(f"magpie-display-{node}-{os.getuid()}.json")
                                  for node in ("Ubuntu", "Win11"))):
        try:
            if path.stat().st_uid != os.getuid():
                continue
            data = json.loads(path.read_text())
            if time.monotonic() - data['at'] < 8:
                rows.extend(data['rows'])
        except (OSError, ValueError, KeyError):
            pass
    return rows


def settings():
    try:
        return json.loads(SETTINGS.read_text())
    except FileNotFoundError:
        return {'orientation': 'current', 'interval': 2}


def controller(path, *args):
    reply = subprocess.run(['curl','--fail','--silent','--max-time','5','--unix-socket',
                            str(ROOT/'mihomo/controller.sock'), *args, 'http://localhost'+path],
                           capture_output=True, check=True)
    return json.loads(reply.stdout) if reply.stdout else {}


def group():
    try:
        return controller('/proxies/Pi-OUT')
    except (ValueError, OSError, subprocess.SubprocessError):
        return {}


def proxy_node():
    return group().get('now')


def nodes(group_data):
    return [n for n in group_data.get('all', []) if not n.startswith(('Traffic:', 'Expire:'))]


def set_node(name):
    with (ROOT/'mihomo/selection.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = group()
        if name not in nodes(data):
            return '该代理节点当前不可选。'
        if data['now'] == name:
            return None
        try:
            delay = controller('/proxies/'+quote(name,safe='')+'/delay?'+urlencode({
                'timeout':4000, 'url':'https://chatgpt.com/robots.txt'}))
            if not delay.get('delay'):
                return '节点探测失败，已保留原节点。'
        except (OSError,ValueError,subprocess.SubprocessError):
            return '节点探测失败，已保留原节点。'
        def select(node):
            controller('/proxies/Pi-OUT','-X','PUT','--json',json.dumps({'name':node}))
        select(name)
        try:
            address = json.loads((ROOT/'bin/data/gateway.json').read_text())['addr']
            host, port = address.rsplit(':',1)
            conn = http.client.HTTPConnection(host,int(port),timeout=40,source_address=('127.0.0.1',0))
            try:
                conn.request('POST','/v1/responses',json.dumps({'model':'codex/gpt-6.2-sol',
                             'input':'Reply OK','stream':True}),{'Content-Type':'application/json'})
                reply = conn.getresponse()
                if reply.status != 200 or b'response.completed' not in reply.read(131072):
                    raise ValueError('model probe')
            finally:
                conn.close()
        except (ValueError,OSError,http.client.HTTPException):
            select(data['now'])
            return 'GPT 验证失败，已恢复原节点。'
        return None


def routes(include_completed=False):
    address = json.loads((ROOT/'bin/data/gateway.json').read_text())['addr']
    host, port = address.rsplit(':', 1)
    connection = http.client.HTTPConnection(host, int(port), timeout=2, source_address=('127.0.0.1', 0))
    try:
        connection.request('GET', '/v1/magpie/trace')
        response = connection.getresponse()
        if response.status != 200:
            raise OSError('trace unavailable')
        trace = json.load(response)
        rows = trace['routes']
        return [
            {
                'id': r.get('id'),
                'sequence': r.get('seq') or 0,
                'gateway_pid': trace.get('pid'),
                'model': r.get('model'),
                'fallback': (r.get('moved') or {}).get('to')
                if (r.get('moved') or {}).get('why') == 'pi_proxy_fallback' else None,
                'effort': r.get('effort'),
                'caller': r.get('callerKeyName'),
                'agent': r.get('agent'),
                'provider': r.get('provider'),
                'answering': bool(r.get('contentAt') or r.get('firstText')),
                'done': bool(r.get('done')),
                'status': r.get('status'),
                'time': r.get('time'),
                'ms': r.get('ms'),
            }
            for r in rows if include_completed or not r.get('done')
        ]
    finally:
        connection.close()


def network_status():
    addresses = subprocess.run(['ip', '-j', '-4', 'address', 'show', 'scope', 'global'],
                               capture_output=True, text=True, timeout=1, check=True)
    active = {link['ifname']: link for link in json.loads(addresses.stdout)}
    network = {}
    for interface, key in (('wlan0', 'wifi_ip'), ('tailscale0', 'tailscale_ip')):
        link = active.get(interface, {})
        if 'LOWER_UP' in link.get('flags', []):
            network[key] = next((address['local'] for address in link['addr_info']), None)
    if network.get('wifi_ip'):
        connection = subprocess.run(['nmcli', '-g', 'GENERAL.CONNECTION', 'dev', 'show', 'wlan0'],
                                    capture_output=True, text=True, timeout=1)
        if connection.returncode == 0:
            network['wifi_network'] = connection.stdout.strip().removeprefix('netplan-wlan0-')
    return network


def main():
    command = os.environ.get('SSH_ORIGINAL_COMMAND')
    if command == 'native-web':
        os.execv(sys.executable, [sys.executable, '-Bu', str(ROOT/'native_web.py')])
    if command == 'dashboard-trace':
        os.execv(sys.executable, [sys.executable, '-Bu', str(ROOT/'dashboard_trace.py')])
    if command == 'display-status':
        receive_display_routes(DISPLAY_STATUS)
        return
    if command == 'display-remote':
        receive_display_routes()
        return
    if command == 'workshop-advertisement':
        status = json.loads(subprocess.check_output(
            ['tailscale', 'status', '--json', '--peers=false'], timeout=1))
        prefs = json.loads(subprocess.check_output(['tailscale', 'debug', 'prefs'], timeout=1))
        node = status.get('Self') or {}
        service = 'svc:magpie-workshop'
        vip = '192.0.2.14'
        hosts = (node.get('CapMap') or {}).get('service-host') or ()
        advertised = (status.get('BackendState') == 'Running' and node.get('Online') is True
                      and service in (prefs.get('AdvertiseServices') or ())
                      and f'{vip}/32' in (node.get('AllowedIPs') or ())
                      and any(vip in (item.get(service) or ()) for item in hosts if isinstance(item, dict)))
        print(json.dumps({'advertised': advertised}))
        return
    if command == 'dashboard-read':
        path = sys.stdin.buffer.read(4097).decode()
        if path != '/v1/magpie/quotas?provider=codex':
            url = urlsplit(path)
            query = parse_qs(url.query, max_num_fields=2)
            if len(path)>4096 or url.path != '/v1/magpie/usage/requests' or set(query) != {'cursor','limit'} or query['limit'] != ['500'] or len(query['cursor']) != 1:
                raise ValueError('feed')
            path = url.path + '?' + urlencode({'cursor':query['cursor'][0], 'limit':500})
        address = json.loads((ROOT/'bin/data/gateway.json').read_text())['addr']
        host, port = address.rsplit(':', 1)
        conn = http.client.HTTPConnection(host,int(port),timeout=12,source_address=('127.0.0.1',0))
        try:
            conn.request('GET',path)
            response = conn.getresponse()
            sys.stdout.buffer.write(str(response.status).encode()+b'\n'+response.read())
        finally:
            conn.close()
        return
    if command != 'console':
        raise ValueError('command')
    payload = json.loads(sys.stdin.buffer.readline(513))
    if payload.get('action') == 'display':
        if set(payload) != {'action','orientation','interval'} or payload['orientation'] not in ('current','flipped') or payload['interval'] not in (1,2,5):
            raise ValueError('display settings')
        with tempfile.NamedTemporaryFile(mode='w', dir=SETTINGS.parent, delete=False) as out:
            json.dump({k:payload[k] for k in ('orientation','interval')}, out)
        os.replace(out.name, SETTINGS)
    elif payload.get('action') == 'proxy' and isinstance(payload.get('node'),str):
        error = set_node(payload['node'])
        if error:
            print(json.dumps({'error':error}))
            return
    elif payload != {'action':'status'}:
        raise ValueError('action')
    mem = {line.split(':')[0]:int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemTotal:', 'MemAvailable:'))}
    services = subprocess.run(['systemctl','is-active','pi-magpie','pi-mihomo','pi-display'],capture_output=True,text=True).stdout.splitlines()
    try:
        active = routes()
    except (ValueError,KeyError,OSError,http.client.HTTPException):
        active = None
    current_group = group()
    try:
        network = network_status()
    except (OSError, ValueError, subprocess.SubprocessError):
        network = None
    print(json.dumps({'display':settings(), 'node':current_group.get('now'), 'nodes':nodes(current_group),
                      'network':network,
                      'temperature':round(int(Path('/sys/class/thermal/thermal_zone0/temp').read_text())/1000),
                      'uptime':int(float(Path('/proc/uptime').read_text().split()[0])), 'services':services, 'memory':round((mem['MemTotal']-mem['MemAvailable'])/1024), 'capacity':round(mem['MemTotal']/1024), 'routes':active}))


if __name__ == '__main__':
    main()
