"""Three Tailscale listeners share the existing console's trusted Mac identity."""
import http.client
import json
import os
import threading
import subprocess
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'usage'))
sys.path.insert(0, str(Path.home() / 'magpie-pi'))
from app import DashboardHandler, DashboardState, load_config
from native_web import PiHandler
from mounted import compose_console
from pi_manage import PiStatus
from carrier_quota import QR as CARRIER_QR, STATE as CARRIER_STATE
from fallback_manage import policy as fallback_policy

PI = os.environ.get('MAGPIE_DASHBOARD_BIND', '127.0.0.1')
MAC = os.environ.get('MAGPIE_DASHBOARD_TRUSTED_IP', '127.0.0.1')
HOTSPOT = os.environ.get('JZ07U_BOARD', '192.168.75.1:8772')
HOTSPOT_HOST, HOTSPOT_PORT = HOTSPOT.rsplit(':', 1)
BOARD = 'http://' + HOTSPOT
PORTAL = f'http://{PI}:18773'
DASH = f'http://{PI}:18772'
STATIC = ROOT / 'usage/static'

class PrivateServer(ThreadingHTTPServer):
    allow_reuse_address = True
    def verify_request(self, request, address):
        return address[0] == MAC

def allowed(handler):
    return handler.headers.get('Host', '') == handler.server.authority

class Native(PiHandler):
    def web_key(self):
        try:
            name, separator, key = (ROOT / 'native-web.env').read_bytes().strip().partition(b'=')
        except FileNotFoundError:
            try:
                return super().web_key()
            except subprocess.SubprocessError as error:
                raise OSError('Magpie Web credential unavailable') from error
        if name != b'MAGPIE_WEB_KEY' or not separator or len(key) < 16:
            raise ValueError('Invalid Magpie Web credential')
        return key

    def send_header(self, key, value):
        if key.lower() == 'content-security-policy' and value.startswith('frame-ancestors ') and self.path == '/?view=routing&sp970=route':
            value = 'frame-ancestors ' + ' '.join((DASH, BOARD, PORTAL))
        super().send_header(key, value)

class Board(BaseHTTPRequestHandler):
    def forward(self):
        if not allowed(self):
            return self.send_error(403)
        if self.command == 'POST' and self.headers.get('Origin') != PORTAL:
            return self.send_error(403)
        target = urlsplit(self.path)
        if not self.path.startswith('/') or self.path.startswith('//') or target.netloc or target.scheme:
            return self.send_error(400)
        try:
            length = int(self.headers.get('Content-Length','0'))
        except ValueError:
            return self.send_error(400)
        if not 0 <= length <= 4_000_000 or self.headers.get('Transfer-Encoding'):
            return self.send_error(413)
        headers = {'Host': HOTSPOT}
        for key in ('Content-Type','X-JZ-Admin','Cookie','Authorization','Accept'):
            if key in self.headers:
                headers[key] = self.headers[key]
        if self.command == 'POST':
            headers['Origin'] = BOARD
        # Follow only a directly attached link to the JZ07U hotspot subnet.
        destination = int.from_bytes(socket.inet_aton(HOTSPOT_HOST), 'little')
        attached = any(int(row[1], 16) == destination & int(row[7], 16)
                       and row[2] == '00000000' and int(row[7],16) != 0
                       for line in Path('/proc/net/route').read_text().splitlines()[1:]
                       if len(row := line.split()) >= 8)
        if not attached:
            return self.offline()
        upstream = http.client.HTTPConnection(HOTSPOT_HOST, int(HOTSPOT_PORT), timeout=30)
        try:
            upstream.request(self.command,self.path,self.rfile.read(length) if length else None,headers)
            response = upstream.getresponse()
            content = response.read(16_000_001)
            if len(content)>16_000_000:
                return self.send_error(502)
            self.send_response(response.status)
            for key, val in response.getheaders():
                if key.lower() in ('content-type','content-security-policy','set-cookie','cache-control','location'):
                    self.send_header(key,val)
            self.send_header('Content-Length',str(len(content)))
            self.send_header('Referrer-Policy','same-origin')
            self.end_headers()
            self.wfile.write(content)
        except OSError:
            self.offline()
        finally:
            upstream.close()
    def offline(self):
        self.send_response(503)
        self.send_header('Cache-Control','no-store')
        if self.path.startswith('/api/'):
            body = json.dumps({'error':'树莓派当前无法连接 JZ07U 热点'},ensure_ascii=False).encode()
            self.send_header('Content-Type','application/json; charset=utf-8')
        else:
            body = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                    '<title>JZ07U 管理台</title><main style="margin:8vh auto;max-width:560px;padding:24px;font:16px/1.6 system-ui">'
                    '<h2>树莓派当前无法连接 JZ07U</h2><p>连接随身 Wi-Fi 热点后可直接打开设备管理台。'
                    '树莓派仍可独立管理。</p><a href="'+DASH+'/pi/">打开树莓派管理</a> · '
                    '<a href="'+DASH+'">打开 Magpie 看板</a> · '
                    '<a href="'+BOARD+'">热点本地管理台</a></main>').encode()
            self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    do_GET = do_POST = forward
    def log_message(self,*args):
        pass

class Page(DashboardHandler):
    dashboard_mounted = dashboard_admin = True
    def _is_local(self):
        return allowed(self)
    def do_HEAD(self):
        self.send_error(405)
    def do_GET(self):
        if not allowed(self):
            return self.send_error(403)
        path = urlsplit(self.path).path
        if path == '/':
            return self.asset(self.server.page,'text/html; charset=utf-8')
        if path == '/pi/api/status':
            try:
                return self.pi_json(200, self.pi_status.read())
            except (OSError, ValueError, KeyError):
                return self.pi_json(503, {'error': '树莓派状态暂不可读'})
        if path == '/pi/api/carrier':
            try:
                state_file=CARRIER_STATE/'status.json'
                record=json.loads(state_file.read_text())
                age=time.time()-state_file.stat().st_mtime
                if record.get('status')=='authorizing' and age>480:
                    record['status']='login_required'
                elif record.get('status')=='running' and age>70:
                    record['status']='unavailable'
                return self.pi_json(200,record)
            except (OSError,ValueError,AttributeError):
                return self.pi_json(200,{'status':'not_configured'})
        if path == '/pi/carrier-qr.png':
            try:
                if time.time()-CARRIER_QR.stat().st_mtime <= 10:
                    return self.asset(CARRIER_QR.read_bytes(),'image/png')
            except OSError:
                pass
            return self.send_error(404)
        if path == '/pi/api/fallback':
            try:
                return self.pi_json(200, fallback_policy())
            except (OSError, ValueError, KeyError, TypeError):
                return self.pi_json(503, {'error': '保底设置暂不可读'})
        pi_assets = {'/pi/': ('pi.html', 'text/html; charset=utf-8'),
                     '/pi/pi.css': ('pi.css', 'text/css; charset=utf-8'),
                     '/pi/pi.js': ('pi.js', 'text/javascript; charset=utf-8')}
        if path in pi_assets:
            name, mime = pi_assets[path]
            return self.asset((ROOT / name).read_bytes(), mime)
        if path == '/magpie/console.css':
            return self.asset(self.server.css,'text/css; charset=utf-8')
        if path == '/magpie/app.js':
            return self.asset((STATIC/'app.js').read_bytes(),'text/javascript; charset=utf-8')
        if path.startswith('/magpie/route-logos/'):
            name = path.rsplit('/',1)[-1]
            file = STATIC/'route-logos'/name
            if name.endswith('.svg') and file.is_file():
                return self.asset(file.read_bytes(),'image/svg+xml')
        if path.startswith('/magpie/api/'):
            return super().do_GET(self.path[len('/magpie'):])
        self.send_error(404)
    def do_POST(self):
        if self.path == '/pi/api/fallback':
            if not allowed(self) or self.headers.get('Origin') != DASH:
                return self.pi_json(403, {'error': '请从树莓派管理页面操作'})
            try:
                length = int(self.headers.get('Content-Length', 0))
                if self.headers.get('Transfer-Encoding') or not 0 < length <= 1024:
                    raise ValueError
                change = json.loads(self.rfile.read(length))
                if not isinstance(change, dict):
                    raise ValueError
                return self.pi_json(200, fallback_policy(change))
            except (ValueError, TypeError):
                return self.pi_json(400, {'error': '无效的保底设置'})
            except (OSError, KeyError):
                return self.pi_json(503, {'error': '保底设置暂不可用'})
        carrier_actions={'/pi/api/carrier/authorize':'jz-carrier-authorize.service',
                         '/pi/api/carrier/refresh':'jz-carrier-quota.service'}
        if self.path in carrier_actions:
            if not allowed(self) or self.headers.get('Origin') != DASH:
                return self.pi_json(403, {'error': '请从树莓派管理页面操作'})
            if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Length','0') != '0':
                return self.pi_json(400, {'error': '无效的操作参数'})
            try:
                subprocess.run(('systemctl','--user','start','--no-block',carrier_actions[self.path]),
                               check=True,timeout=3,capture_output=True)
            except (OSError,subprocess.SubprocessError):
                return self.pi_json(503,{'error':'树莓派暂时无法打开官网'})
            return self.pi_json(202,{'ok':True})
        if self.path == '/pi/api/restart-display':
            if not allowed(self) or self.headers.get('Origin') != DASH:
                return self.pi_json(403, {'error': '请从树莓派管理页面操作'})
            if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Length', '0') != '0':
                return self.pi_json(400, {'error': '无效的操作参数'})
            try:
                if self.pi_status.restart_display():
                    return self.pi_json(202, {'ok': True})
            except (OSError, ValueError):
                pass
            return self.pi_json(409, {'error': '屏幕暂不可重新加载'})
        if self.path not in ('/magpie/api/diagnostics/import','/magpie/api/refresh'):
            return self.send_error(404)
        super().do_POST(self.path[len('/magpie'):])
    def pi_json(self,status,data):
        return self.asset(json.dumps(data,ensure_ascii=False).encode(),'application/json; charset=utf-8',status)
    def asset(self,data,mime,status=200):
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Security-Policy',f"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-src http://{PI}:18469; frame-ancestors {BOARD} {PORTAL}; object-src 'none'")
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

def serve():
    os.umask(0o077)
    config=load_config(ROOT/'usage/config.json')
    Page.dashboard=DashboardState(config,ROOT/'state/usage.sqlite3',standalone=False)
    Page.pi_status=PiStatus()
    page,css=compose_console('<!doctype html><html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Magpie · JZ07U 管理台</title></head><body><main class="screen"><!-- live-magpie --></main></body></html>',STATIC)
    page=page.replace('id="magpie-app"','id="magpie-app" data-writable',1)
    for port,handler in ((18469,Native),(18773,Board),(18772,Page)):
        server=PrivateServer((PI,port),handler)
        server.authority=f'{PI}:{port}'
        server.console_origin=DASH
        server.page=page.encode()
        server.css=(css+'\nbody{margin:0;color:#161b28;font:14px/1.5 system-ui,sans-serif;background:#fff}#magpie-app{padding:14px}').encode()
        threading.Thread(target=server.serve_forever,daemon=True).start()
    Page.dashboard.start()
    threading.Event().wait()

if __name__=='__main__':
    serve()
