"""Mount the usage dashboard behind the SP970 console's access checks."""

import http.client
import json
import posixpath
import re
import subprocess
from socketserver import BaseRequestHandler
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import unquote, urlsplit


NATIVE_ROUTE_ADDON = """
<style>
  body:is(.window,.web) { background: #fff; }
  body:is(.window,.web) > :is(.top, .sidebar, .wincap),
  body:is(.window,.web) > main.view:not(#view-routing),
  #view-routing :is(.rt-togroups, .rt-toset) { display: none !important; }
  body.window #view-routing { padding: 0 10px 8px; }
  #view-routing :is(.rt-go[data-go]) { cursor: default; }
  #view-routing .rt-go[data-go]::after { content: none; }
</style>
<script>
(() => {
  const consoleOrigin = __CONSOLE_ORIGIN__;
  let active = true;
  addEventListener("message", event => {
    if (event.source !== parent || event.origin !== consoleOrigin || event.data?.type !== "sp970:route-visible") return;
    active = event.data.visible === true;
    window.magpieWindowVisibility?.(active);
  });
  addEventListener("focus", () => {
    if (!active) queueMicrotask(() => window.magpieWindowVisibility?.(false));
  });
  function blockSettingsLink(event) {
    if (!event.target.closest?.("#view-routing .rt-go[data-go]")) return;
    if (event.type === "keydown" && event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    event.stopPropagation();
  }
  document.addEventListener("click", blockSettingsLink, true);
  document.addEventListener("keydown", blockSettingsLink, true);
  const observer = new MutationObserver(() => {
    if (!document.querySelector("#view-routing:not([hidden]) .rt")) return;
    observer.disconnect();
    parent.postMessage({type:"sp970:route-ready"}, consoleOrigin);
  });
  observer.observe(document.documentElement, {subtree:true, childList:true, attributes:true, attributeFilter:["hidden"]});
})();
</script>
"""


def open_dashboard(directory, private):
    if not (directory / "app.py").is_file():
        return None
    sys.path.insert(0, str(directory))
    from app import DashboardState, load_config

    try:
        config = load_config(directory / "sp970.json")
        dashboard = DashboardState(config, private / "magpie-usage.sqlite3", standalone=False)
        dashboard.start()
        return dashboard
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Magpie 看板暂不可用：{type(error).__name__}", flush=True)
        return None


def compose_console(page, static):
    template = static.joinpath("index.html").read_text()

    def section(name):
        return template.split(f"<!-- magpie-{name} -->", 1)[1].split(f"<!-- /magpie-{name} -->", 1)[0]

    views = section("views").replace("现在有哪些请求在跑", "实时路由")
    views = views.replace("<!-- magpie-secondary -->", '<div class="magpie-secondary">', 1)
    views = views.replace("<!-- /magpie-secondary -->", "</div>", 1)
    views = views.replace("连不上的时候，卡在哪", "连接记录")
    views = views.replace("每一条请求", "请求日志")
    views = views.replace('<div class="live-sources" id="live-sources"></div>', """
        <div class="native-route-toolbar" id="native-route-toolbar" role="group" aria-label="路由数据来源" hidden>
          <button class="button" id="show-native-route" type="button" aria-pressed="true">树莓派原生</button>
          <button class="button" id="show-aggregate-route" type="button" aria-pressed="false">跨机器汇总</button>
        </div>
        <div class="native-route-panel" id="native-route-panel" hidden>
          <p id="native-route-status" role="status">正在打开树莓派的原生路由…</p>
          <iframe id="native-route-frame" title="Magpie 原生路由" sandbox="allow-scripts allow-same-origin" hidden></iframe>
        </div>
        <div class="live-sources" id="live-sources"></div>
    """, 1)
    tabs = section("tabs").replace("正在跑", "实时路由")
    fragment = f"""
      <div id="magpie-app" role="region" aria-label="Magpie 看板">
        {section("icons")}
        <div class="magpie-toolbar">
          {tabs}
          <div class="topbar-actions">
            <div class="sync-state"><span class="signal-dot"></span><span id="last-sync">正在读取</span></div>
            <button class="button button-secondary" type="button" id="refresh-button" data-magpie-admin hidden>
              <svg aria-hidden="true"><use href="#icon-refresh"></use></svg><span>刷新</span>
            </button>
            <a class="button button-secondary" id="native-magpie-link" target="_blank" rel="noopener noreferrer"
               data-magpie-admin hidden>Magpie 设置</a>
          </div>
        </div>
        <div class="magpie-content">{views}</div>
        {section("overlays")}
      </div>
    """
    page = page.replace("<!-- live-magpie -->", fragment, 1)
    page = page.replace("</head>", '<link rel="stylesheet" href="/magpie/console.css">\n</head>', 1)
    page = page.replace("</body>", '<script type="module" src="/magpie/app.js"></script>\n</body>', 1)
    shared = static.joinpath("style.css").read_text().replace(":root {", ":scope {", 1)
    style = f"@scope (#magpie-app) {{\n{shared}\n}}\n" + static.joinpath("console.css").read_text()
    return page, style


def dispatch(handler):
    subpath = handler.path[len("/magpie"):]
    path = urlsplit(subpath).path
    if handler.command == "GET" and path in {"", "/"}:
        return handler.send(302, "", headers=(("Location", "/#magpie"),))
    dashboard = getattr(handler.server, "magpie_dashboard", None)
    if dashboard is None:
        return handler.send_json({"error": "Magpie 看板暂不可用"}, 503)
    if handler.command == "GET" and path == "/console.css":
        return handler.send(200, handler.server.magpie_style, "text/css; charset=utf-8")
    if handler.command == "POST":
        allowed = {"/api/refresh", "/api/diagnostics/import"}
    else:
        allowed = {"/app.js", "/api/health", "/api/status",
                   "/api/summary", "/api/requests", "/api/live", "/api/export.csv", "/api/diagnostics"}
        if re.fullmatch(r"/route-logos/[a-z][a-z0-9-]*\.svg", path):
            allowed.add(path)
        if path.startswith("/api/requests/"):
            allowed.add(path)
    if path not in allowed:
        return handler.send(404, "Not found")
    from app import DashboardHandler

    class MountedDashboard(DashboardHandler):
        dashboard_mounted = True

        def _is_local(self):
            return True

    mounted = object.__new__(MountedDashboard)
    mounted.__dict__.update(handler.__dict__)
    # end_headers() replaces this list. Never share it with the persistent handler.
    mounted._headers_buffer = []
    mounted.dashboard = dashboard
    mounted.dashboard_admin = handler.trusted_peer()
    if handler.command == "POST":
        return mounted.do_POST(subpath)
    mounted.protocol_version = handler.protocol_version
    return mounted.do_GET(subpath)


class PiWebTunnel(BaseRequestHandler):
    """ConsoleServer restricts this listener to trusted peers on tailscale0."""
    def handle(self):
        try:
            subprocess.run(["dbclient","-T","-i","/var/lib/sp970-network-console/pi-admin-key",
                            "pi@192.0.2.10","native-web"], stdin=self.request, stdout=self.request,
                           stderr=subprocess.DEVNULL, timeout=100)
        except (OSError, subprocess.SubprocessError):
            pass


class NativeMagpieHandler(BaseHTTPRequestHandler):
    """Give trusted Tailscale peers access to the original loopback Web UI."""

    timeout = 15
    native_port = 18466
    startup_log = Path("/root/magpie-armv7-lab/run.log")
    forwarded_headers = {"accept", "accept-encoding", "content-type", "origin", "referer",
                         "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest", "user-agent", "last-event-id"}

    def web_key(self):
        with self.startup_log.open("rb") as log:
            startup = log.read(8192)
        match = re.search(rb"magpie web on http://127\.0\.0\.1:18466/\?k=([a-zA-Z0-9._~-]+)", startup)
        if not match:
            raise ValueError("Magpie Web is starting")
        return match[1]

    def do_GET(self):
        self.forward()

    def do_HEAD(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        host = self.headers.get("Host")
        target = urlsplit(self.path)
        if host != self.server.authority or not self.path.startswith("/") or target.netloc:
            return self.send_error(403)
        section = posixpath.normpath(unquote(target.path)).lstrip("/").split("/", 1)[0]
        if section in {"v1", "v1beta", "mcp", "_magpie"}:
            return self.send_error(404)
        origin = "http://" + host
        console_origin = getattr(self.server, "console_origin", None)
        route_embed = (self.command == "GET" and console_origin
                       and target.path == "/" and target.query == "view=routing&sp970=route")
        sent_origin = self.headers.get("Origin")
        if self.command == "POST" and sent_origin != origin:
            return self.send_error(403)
        if section == "api" and self.command != "POST":
            # Edge may omit Fetch Metadata on a plain HTTP Tailscale IP.
            referer = self.headers.get("Referer", "")
            if ((sent_origin and sent_origin != origin)
                    or not (sent_origin == origin or referer.startswith(origin + "/")
                            or self.headers.get("Sec-Fetch-Site") == "same-origin")):
                return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.send_error(400)
        if not 0 <= size <= 16_000_000 or self.headers.get("Transfer-Encoding"):
            return self.send_error(413)
        try:
            key = self.web_key()
        except (OSError, ValueError):
            return self.send_error(503, "Magpie Web is starting")
        headers = {name: value for name, value in self.headers.items() if name.lower() in self.forwarded_headers}
        if route_embed:
            headers = {name: value for name, value in headers.items() if name.lower() != "accept-encoding"}
        headers["Host"] = host
        headers["Cookie"] = "magpie_web_18466=" + key.decode("ascii")
        upstream = http.client.HTTPConnection("127.0.0.1", self.native_port, timeout=90)
        try:
            upstream.request(self.command, self.path, self.rfile.read(size) if size else None, headers)
            response = upstream.getresponse()
        except (OSError, http.client.HTTPException):
            upstream.close()
            return self.send_error(502)
        try:
            if route_embed and response.status == 200:
                body = response.read()
                addon = NATIVE_ROUTE_ADDON.replace("__CONSOLE_ORIGIN__", json.dumps(console_origin)).encode()
                if b"</head>" not in body:
                    return self.send_error(502, "Magpie routing page unavailable")
                body = body.replace(b"</head>", addon + b"</head>", 1)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "same-origin")
                self.send_header("X-Content-Type-Options", "nosniff")
                for policy in response.headers.get_all("Content-Security-Policy", ()):
                    self.send_header("Content-Security-Policy", policy)
                self.send_header("Content-Security-Policy", "frame-ancestors " + console_origin)
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() not in {"connection", "transfer-encoding", "keep-alive", "server", "date",
                                         "referrer-policy", "set-cookie"}:
                    self.send_header(name, value)
            self.send_header("Referrer-Policy", "same-origin")
            self.end_headers()
            if self.command != "HEAD":
                while chunk := response.read1(32_768):
                    self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
            pass
        finally:
            upstream.close()

    def log_message(self, *_):
        pass
