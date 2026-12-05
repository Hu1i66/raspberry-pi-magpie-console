from __future__ import annotations

import io
import json
import math
import base64
import copy
import http.client
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from store import (
    UsageStore,
    classify_result,
    parse_bool,
    parse_time,
    parse_usage_csv,
    sanitize_error,
    to_float,
    to_int,
    utc_iso,
)


SSH_OPTIONS = [
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=5",
    "-o",
    "ServerAliveInterval=15",
    "-o",
    "ServerAliveCountMax=3",
]

CODEX_WINDOWS = {"5 hours": "five_hour", "7 days": "seven_day"}

def pi_ssh(action):
    return ["dbclient", "-T", "-i", "/var/lib/sp970-network-console/pi-admin-key",
            "pi@192.0.2.10", action]


def gateway_request(source, path, timeout=20):
    options = source["gateway"]
    if options.get("transport") == "workstation-push":
        print(path, flush=True)
        header = sys.stdin.buffer.readline(80).split()
        code, size = map(int, header)
        if not 0 <= size <= 8_000_000:
            raise ValueError("Invalid workstation feed page size")
        body = sys.stdin.buffer.read(size)
        if len(body) != size:
            raise EOFError("Incomplete workstation feed page")
        reader = io.BytesIO(body)
        if code != 200:
            raise urllib.error.HTTPError(path, code, "Workstation feed", {}, reader)
        return reader
    if options.get("transport") == "local":
        return io.BytesIO(local_gateway_read(source, path))
    if options.get("transport") == "pi-ssh":
        result = subprocess.run(pi_ssh("dashboard-read"), input=path.encode(), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout, check=True)
        code, body = result.stdout.split(b"\n", 1)
        reader = io.BytesIO(body)
        if code != b"200":
            raise urllib.error.HTTPError(path, int(code), "Pi gateway", {}, reader)
        return reader
    token = Path(options["token_file"]).read_text().strip()
    request = urllib.request.Request(options["url"] + path, headers={"Authorization": "Bearer " + token})
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)

def local_gateway_read(source, path):
    live = source["live"]
    connection = http.client.HTTPConnection(live["target_host"], live["target_port"], timeout=18,
                                            source_address=("127.0.0.1", 0))
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"网关 HTTP {response.status}")
        return response.read()
    finally:
        connection.close()


def parse_codex_pool(stdout: bytes) -> list[dict[str, Any]]:
    data = json.loads(stdout)
    if isinstance(data, dict):
        data = data.get("data")
    if not isinstance(data, list):
        raise ValueError("额度命令未返回账号列表")

    accounts = []
    for entry in data:
        if entry["provider"] != "codex" or entry.get("kind", "subscription") != "subscription":
            continue
        account = entry.get("user") or entry.get("name")
        plan = entry.get("plan")
        windows = {}
        for window in entry.get("windows") or []:
            key = CODEX_WINDOWS.get(window["name"].lower())
            if key is None:
                continue
            remaining = window.get("remaining")
            windows[key] = {
                "remaining": remaining if type(remaining) in (int, float) and 0 <= remaining <= 100 else None,
                "resets_at": parse_time(window.get("resetsAt")),
            }
        accounts.append({
            "account": account if isinstance(account, str) else None,
            "plan": plan if isinstance(plan, str) else None,
            "windows": windows,
        })
    return accounts


PYTHON_LIVE_SCRIPT = r"""
import http.client
import hashlib
import json
import time

TARGET_HOST = {target_host}
TARGET_PORT = {target_port}

def clip(value, limit=240):
    if value is None:
        return None
    text = str(value)
    return text[:limit]

def safe_id(value):
    text = clip(value)
    if not text:
        return text
    if "@" in text:
        return "account:" + hashlib.sha256(text.lower().encode("utf-8")).hexdigest()[:6]
    return text

def session_ref(route):
    parent = route.get("parentSession") if not route.get("parentMatched") else None
    session = parent or route.get("session")
    if isinstance(session, str) and session.strip():
        return hashlib.sha256(session.strip().encode("utf-8")).hexdigest()
    return None

def numeric_map(value):
    if not isinstance(value, dict):
        return None
    allowed = {{
        "input", "output", "input_tokens", "output_tokens", "cacheRead",
        "cache_read", "cacheWrite", "cache_write", "reasoning", "total",
        "cached", "created", "prompt", "completion"
    }}
    result = {{}}
    for key, item in value.items():
        if key in allowed and isinstance(item, (int, float)):
            result[key] = item
    return result or None

def sanitize_route(route):
    orders = []
    for item in (route.get("order") or []):
        if not isinstance(item, dict):
            continue
        who = str(item.get("who") or "").strip()
        account = clip(who) or None
        orders.append({{
            "id": safe_id(item.get("id")),
            "provider": clip(item.get("provider")),
            "name": clip(item.get("name")),
            "plan": clip(item.get("plan")),
            "model": clip(item.get("model")),
            "routing": clip(item.get("routing")),
            "account": account,
            "used": item.get("used") if isinstance(item.get("used"), (int, float)) else None,
            "rank": item.get("rank") if isinstance(item.get("rank"), (int, float)) else None,
        }})
    tries = []
    for item in (route.get("tries") or []):
        if not isinstance(item, dict):
            continue
        net = item.get("net") if isinstance(item.get("net"), dict) else {{}}
        tries.append({{
            "id": safe_id(item.get("id")),
            "model": clip(item.get("model")),
            "start": clip(item.get("start")),
            "done": item.get("done") if isinstance(item.get("done"), bool) else None,
            "status": item.get("status") if isinstance(item.get("status"), int) else None,
            "ms": item.get("ms") if isinstance(item.get("ms"), (int, float)) else None,
            "ttft": item.get("ttft") if isinstance(item.get("ttft"), (int, float)) else None,
            "firstText": item.get("firstText") if isinstance(item.get("firstText"), (int, float)) else None,
            "flow": item.get("flow") if isinstance(item.get("flow"), (int, float)) else None,
            "queued": item.get("queued") if isinstance(item.get("queued"), (int, float)) else None,
            "sentBy": clip(item.get("sentBy")),
            "served": clip(item.get("served")),
            "net": {{
                key: net.get(key)
                for key in ("own", "asks", "before", "pool", "dns", "connect", "tls", "send", "wait", "head")
                if isinstance(net.get(key), (int, float))
            }} or None,
        }})
    return {{
        "id": route.get("id"),
        "seq": route.get("seq"),
        "time": clip(route.get("time")),
        "callerKey": clip(route.get("callerKey")),
        "callerKeyName": clip(route.get("callerKeyName")),
        "session_ref": session_ref(route),
        "agent": clip(route.get("agent")),
        "model": clip(route.get("model")),
        "provider": clip(route.get("provider")),
        "served": clip(route.get("served")),
        "done": route.get("done") if isinstance(route.get("done"), bool) else None,
        "status": route.get("status") if isinstance(route.get("status"), int) else None,
        "ms": route.get("ms") if isinstance(route.get("ms"), (int, float)) else None,
        "ttft": route.get("ttft") if isinstance(route.get("ttft"), (int, float)) else None,
        "firstText": route.get("firstText") if isinstance(route.get("firstText"), (int, float)) else None,
        "flow": route.get("flow") if isinstance(route.get("flow"), (int, float)) else None,
        "queued": route.get("queued") if isinstance(route.get("queued"), (int, float)) else None,
        "bytes": route.get("bytes") if isinstance(route.get("bytes"), (int, float)) else None,
        "contentAt": clip(route.get("contentAt")),
        "tokens": numeric_map(route.get("tokens")),
        "usage": numeric_map(route.get("usage")),
        "order": orders,
        "tries": tries,
    }}

def emit(payload):
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), flush=True)

current_after = None
while True:
    connection = None
    try:
        connection = http.client.HTTPConnection(
            TARGET_HOST,
            TARGET_PORT,
            timeout=35,
            source_address=("127.0.0.1", 0),
        )
        path = "/v1/magpie/trace"
        if current_after is not None:
            path += "?after=" + str(current_after) + "&wait=1"
        connection.request("GET", path)
        response = connection.getresponse()
        raw = response.read()
        if response.status != 200:
            raise RuntimeError("trace HTTP " + str(response.status))
        data = json.loads(raw)
        if isinstance(data.get("seq"), int):
            current_after = data["seq"]
        emit({{
            "ok": True,
            "event": "trace",
            "now": data.get("now"),
            "pid": data.get("pid"),
            "seq": data.get("seq"),
            "ids": data.get("ids") or [],
            "routes": [sanitize_route(route) for route in (data.get("routes") or []) if isinstance(route, dict)],
        }})
    except Exception as error:
        emit({{"ok": False, "event": "error", "error": clip(type(error).__name__ + ": " + str(error), 300)}})
        time.sleep(2)
    finally:
        if connection is not None:
            connection.close()
"""


POWERSHELL_LIVE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Net.Http
$base = __BASE_URL__
$client = [System.Net.Http.HttpClient]::new()
$client.Timeout = [TimeSpan]::FromSeconds(35)
$after = $null

function Safe-Id($value) {
    if ($null -eq $value) { return $null }
    $text = [string]$value
    if ($text.Contains('@')) {
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try {
            $hash = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($text.ToLowerInvariant()))
            return 'account:' + ([BitConverter]::ToString($hash).Replace('-', '').ToLowerInvariant()).Substring(0, 6)
        } finally { $sha.Dispose() }
    }
    return $text
}

function Session-Ref($route) {
    $session = $route.session
    if ($route.parentSession -and -not $route.parentMatched) { $session = $route.parentSession }
    if ($session -isnot [string] -or [string]::IsNullOrWhiteSpace($session)) { return $null }
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($session.Trim()))
        return [BitConverter]::ToString($hash).Replace('-', '').ToLowerInvariant()
    } finally { $sha.Dispose() }
}

function Emit-Json($value) {
    [Console]::Out.WriteLine(($value | ConvertTo-Json -Depth 14 -Compress))
    [Console]::Out.Flush()
}

while ($true) {
    try {
        $url = "$base/v1/magpie/trace"
        if ($null -ne $after) {
            $url += "?after=$after&wait=1"
        }
        $raw = $client.GetStringAsync($url).GetAwaiter().GetResult()
        $data = $raw | ConvertFrom-Json
        if ($null -ne $data.seq) {
            $after = [int64]$data.seq
        }
        $routes = @()
        foreach ($route in @($data.routes)) {
            if ($null -eq $route) { continue }
            $orders = @()
            foreach ($item in @($route.order)) {
                if ($null -eq $item) { continue }
                $orders += [ordered]@{
                    id = (Safe-Id $item.id)
                    provider = $item.provider
                    name = $item.name
                    plan = $item.plan
                    model = $item.model
                    routing = $item.routing
                    account = $item.who
                    used = $item.used
                    rank = $item.rank
                }
            }
            $tries = @()
            foreach ($item in @($route.tries)) {
                if ($null -eq $item) { continue }
                $tries += [ordered]@{
                    id = (Safe-Id $item.id)
                    model = $item.model
                    start = $item.start
                    done = $item.done
                    status = $item.status
                    ms = $item.ms
                    ttft = $item.ttft
                    firstText = $item.firstText
                    flow = $item.flow
                    queued = $item.queued
                    sentBy = $item.sentBy
                    served = $item.served
                    net = if ($item.net) { [ordered]@{
                        own = $item.net.own; asks = $item.net.asks; before = $item.net.before
                        pool = $item.net.pool; dns = $item.net.dns; connect = $item.net.connect
                        tls = $item.net.tls; send = $item.net.send; wait = $item.net.wait; head = $item.net.head
                    } } else { $null }
                }
            }
            $routes += [ordered]@{
                id = $route.id
                seq = $route.seq
                time = $route.time
                callerKey = $route.callerKey
                callerKeyName = $route.callerKeyName
                session_ref = (Session-Ref $route)
                agent = $route.agent
                model = $route.model
                provider = $route.provider
                served = $route.served
                done = $route.done
                status = $route.status
                ms = $route.ms
                ttft = $route.ttft
                firstText = $route.firstText
                flow = $route.flow
                queued = $route.queued
                bytes = $route.bytes
                contentAt = $route.contentAt
                order = $orders
                tries = $tries
            }
        }
        Emit-Json ([ordered]@{
            ok = $true
            event = 'trace'
            now = $data.now
            pid = $data.pid
            seq = $data.seq
            ids = @($data.ids)
            routes = $routes
        })
    }
    catch {
        Emit-Json ([ordered]@{
            ok = $false
            event = 'error'
            error = ('trace request failed: ' + $_.Exception.Message)
        })
        Start-Sleep -Seconds 2
    }
}
"""


class DataCollector:
    def __init__(
        self,
        config: dict[str, Any],
        store: UsageStore,
        database_path: str,
    ) -> None:
        self.config = config
        self.store = store
        self.database_path = database_path
        self._usage_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._stop = threading.Event()
        self._refresh_wake = threading.Event()
        self._remote_wake = threading.Event()
        self._local_sources = tuple(source for source in config.get("sources", [])
                                    if source.get("usage_log") and not source.get("snapshot_only"))
        self._remote_sources = tuple(source for source in config.get("sources", [])
                                     if not source.get("usage_log") and not source.get("snapshot_only"))
        self._status_data: dict[str, Any] = {
            "tailscale": {"state": "unknown", "devices": {}, "error": None},
            "unified_gateway": {"reachable": None, "status": None, "error": None},
            "updated_at": None,
            "codex_pool": {"state": "loading", "source_id": None, "read_at": None, "accounts": []},
            "collection": {
                "refresh_id": 0, "completed_refresh_id": 0, "refreshing": False,
                "usage_revision": 0, "remote_refreshing": False,
                "last_refresh_started": None, "last_refresh_finished": None,
                "usage_refresh_seconds": config["app"]["usage_refresh_seconds"],
                "refresh_error": None,
            },
        }
        self._thread: Optional[threading.Thread] = None
        self._remote_thread: Optional[threading.Thread] = None
        self._usage_process: Optional[subprocess.Popen] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        if self._local_sources:
            self._remote_thread = threading.Thread(target=self._run_remote, name="workstation-collector", daemon=True)
            self._remote_thread.start()
        self._thread = threading.Thread(target=self._run, name="data-collector", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._refresh_wake.set()
        self._remote_wake.set()
        process = self._usage_process
        if process is not None and process.poll() is None:
            process.terminate()

    def trigger_refresh(self) -> dict[str, Any]:
        with self._status_lock:
            collection = self._status_data["collection"]
            if not collection["refreshing"]:
                collection["refresh_id"] += 1
                collection["refreshing"] = True
                collection["refresh_error"] = None
                self._refresh_wake.set()
            return {"refresh_id": collection["refresh_id"], "queued_at": utc_iso()}

    @property
    def usage_revision(self) -> int:
        with self._status_lock:
            return self._status_data["collection"]["usage_revision"]

    def status(self) -> dict[str, Any]:
        with self._status_lock:
            return copy.deepcopy(self._status_data)

    def refresh_sources_now(self) -> None:
        self.store.register_sources(self.config["sources"])

    def _run(self) -> None:
        if self._local_sources:
            while not self._stop.is_set():
                self._refresh_usage()
                self._refresh_wake.wait(int(self.config["app"]["usage_refresh_seconds"]))
            return
        next_status = 0.0
        next_usage = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            application = self.config["app"]
            manual_refresh = self._refresh_wake.is_set()
            if now >= next_status or manual_refresh:
                self._refresh_status()
                next_status = time.monotonic() + int(application["status_refresh_seconds"])
            if (now >= next_usage or manual_refresh) and not self._stop.is_set():
                self._refresh_usage()
                next_usage = time.monotonic() + int(application["usage_refresh_seconds"])
            wake_at = min(next_status, next_usage)
            self._refresh_wake.wait(max(0.5, min(wake_at - time.monotonic(), 5.0)))

    def _run_remote(self) -> None:
        next_status = 0.0
        interval = int(self.config["app"]["status_refresh_seconds"])
        while not self._stop.is_set():
            if time.monotonic() >= next_status or self._remote_wake.is_set():
                self._refresh_status()
                next_status = time.monotonic() + interval
            if self._remote_wake.is_set() and not self._stop.is_set():
                try:
                    for source in self._remote_sources:
                        if self._stop.is_set():
                            break
                        self._collect_source(source)
                except Exception as error:
                    print(f"Magpie 工位机采集暂时失败：{type(error).__name__}", file=sys.stderr)
                finally:
                    with self._status_lock:
                        self._remote_wake.clear()
                        self._status_data["collection"]["remote_refreshing"] = False
            self._remote_wake.wait(max(0.1, next_status - time.monotonic()))

    def _refresh_status(self) -> None:
        tailscale = self._tailscale_status()
        unified = self._probe_unified_gateway()
        with self._status_lock:
            self._status_data.update({
                "tailscale": tailscale,
                "unified_gateway": unified,
                "updated_at": utc_iso(),
            })

    def _tailscale_status(self) -> dict[str, Any]:
        command = [
            self.config["app"].get("tailscale_binary", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
            "status",
            "--json",
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=10,
                check=False,
            )
            if completed.returncode != 0:
                raise RuntimeError(
                    completed.stderr.decode("utf-8", "replace").strip() or "Tailscale status 失败"
                )
            payload = json.loads(completed.stdout.decode("utf-8"))
            devices: dict[str, dict[str, Any]] = {}
            for peer in [payload.get("Self") or {}, *(payload.get("Peer") or {}).values()]:
                for ip in peer.get("TailscaleIPs") or []:
                    devices[ip] = {
                        "hostname": peer.get("HostName"),
                        "online": bool(peer.get("Online")),
                        "last_seen": peer.get("LastSeen"),
                    }
            return {
                "state": payload.get("BackendState", "unknown"),
                "devices": devices,
                "error": None,
            }
        except Exception as error:
            return {"state": "error", "devices": {}, "error": sanitize_error(str(error))}

    def _probe_unified_gateway(self) -> dict[str, Any]:
        url = self.config["unified_gateway"].rstrip("/") + "/v1/models"
        request = urllib.request.Request(url, headers={"User-Agent": "MagpieDashboard/1.0"})
        try:
            # Tailscale addresses must bypass HTTP proxies.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=8) as response:
                return {"reachable": True, "status": response.status, "error": None}
        except urllib.error.HTTPError as error:
            reachable = error.code in {401, 403}
            return {
                "reachable": reachable,
                "status": error.code,
                "error": None if reachable else f"HTTP {error.code}",
            }
        except Exception as error:
            target = urlsplit(url)
            service_ip = self.config.get("unified_gateway_probe_ip")
            if service_ip and target.scheme == "http":
                # Some SIM resolvers send the tailnet service name to loopback.
                # Its TailVIP preserves the original Host and uses the same service.
                connection = http.client.HTTPConnection(service_ip, target.port or 80, timeout=5)
                try:
                    connection.request("GET", target.path, headers={"Host": target.netloc})
                    status = connection.getresponse().status
                    reachable = 200 <= status < 300 or status in {401, 403}
                    return {"reachable": reachable, "status": status, "via": "tailvip",
                            "error": None if reachable else f"HTTP {status}"}
                except (OSError, http.client.HTTPException) as direct_error:
                    return {"reachable": False, "status": None, "via": "tailvip",
                            "error": sanitize_error(str(direct_error))}
                finally:
                    connection.close()
            return {"reachable": False, "status": None, "error": sanitize_error(str(error))}

    def _refresh_usage(self) -> None:
        if not self._usage_lock.acquire(blocking=False):
            return
        error_message = None
        try:
            with self._status_lock:
                self._refresh_wake.clear()
                collection = self._status_data["collection"]
                if not collection["refreshing"]:
                    collection["refresh_id"] += 1
                collection.update(refreshing=True, last_refresh_started=utc_iso(), refresh_error=None)
            if self._local_sources:
                self._refresh_codex_pool(self._local_sources)
            else:
                self._refresh_codex_pool()
            for source in self._local_sources or self.config["sources"]:
                if self._stop.is_set():
                    break
                self._collect_source(source)
        except Exception as error:
            error_message = "采集暂时失败"
            print(f"Magpie 采集暂时失败：{type(error).__name__}", file=sys.stderr)
        finally:
            with self._status_lock:
                collection.update(completed_refresh_id=collection["refresh_id"], refreshing=False,
                                  last_refresh_finished=utc_iso(), refresh_error=error_message)
                if self._local_sources and self._remote_sources and not self._stop.is_set():
                    collection["remote_refreshing"] = True
                    self._remote_wake.set()
            self._usage_lock.release()

    def _refresh_codex_pool(self, sources=None) -> None:
        with self._status_lock:
            devices = self._status_data["tailscale"]["devices"]
        status = "offline"
        for source in self.config["sources"] if sources is None else sources:
            if source.get("snapshot_only"):
                continue
            command = source.get("codex_quota_command")
            local = source.get("codex_quota_argv")
            local_http = source.get("local_quota")
            if not (local or local_http) and not devices.get(source["tailscale_ip"], {}).get("online"):
                continue
            try:
                if local or command:
                    stdout = self._read_command(
                        local or ["ssh", *SSH_OPTIONS, source["ssh_alias"], command], timeout=15
                    )
                elif local_http:
                    stdout = local_gateway_read(source, "/v1/magpie/quotas?provider=codex")
                elif source.get("gateway"):
                    with gateway_request(source, "/v1/magpie/quotas?provider=codex") as response:
                        stdout = response.read(2_000_000)
                else:
                    continue
                if self._stop.is_set():
                    return
                accounts = parse_codex_pool(stdout)
            except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
                status = "error"
                continue
            with self._status_lock:
                self._status_data["codex_pool"] = {
                    "state": "ready",
                    "source_id": source["id"],
                    "read_at": utc_iso(),
                    "accounts": accounts,
                }
            return
        with self._status_lock:
            self._status_data["codex_pool"]["state"] = status

    def _read_command(self, command: list[str], timeout: int) -> bytes:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._usage_process = process
        try:
            if self._stop.is_set():
                process.terminate()
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        finally:
            self._usage_process = None
        if process.returncode != 0:
            error = stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(error or f"采集命令退出码 {process.returncode}")
        return stdout

    def _collect_source(self, source: dict[str, Any]) -> None:
        if source.get("snapshot_only"):
            return
        attempted_at = utc_iso()
        local_command = source.get("usage_argv")
        try:
            if source.get("gateway"):
                with self._status_lock:
                    tailscale = self._status_data["tailscale"]
                    device = tailscale["devices"].get(source.get("tailscale_ip"))
                    offline = tailscale["state"] == "Running" and device is not None and not device.get("online")
                if offline:
                    raise RuntimeError("设备已离线 · 显示上次同步")
                if self._sync_gateway_usage(source, attempted_at):
                    with self._status_lock:
                        self._status_data["collection"]["usage_revision"] += 1
                return
            elif source.get("usage_log"):
                rows = []
                skipped = 0
                cutoff = utc_iso(datetime.now(timezone.utc) - timedelta(days=30))
                with Path(source["usage_log"]).expanduser().open("rb") as handle:
                    for number, line in enumerate(handle, 1):
                        if self._stop.is_set():
                            return
                        if not line.endswith(b"\n"):
                            break
                        try:
                            item = json.loads(line.lstrip(b"\x00").decode("utf-8"))
                            stamp = parse_time(item.get("t"))
                            if not stamp:
                                raise ValueError("missing timestamp")
                            key_name = item.get("callerKeyName")
                            legacy_ip = source.get("legacy_caller_ips", {}).get(key_name)
                            excluded = key_name in source.get("excluded_key_names", [])
                            if stamp < cutoff or (excluded and (not legacy_ip or item.get("client_ip") != legacy_ip)):
                                continue
                            if item.get("source") in {"probe", "log", "reported", "mcp", "search"}:
                                continue
                            row = self._normalize_gateway_row(source, item)
                            for value in row.values():
                                if isinstance(value, str):
                                    value.encode("utf-8")
                                elif isinstance(value, int) and not -(2**63) <= value < 2**63:
                                    raise ValueError("integer out of range")
                                elif isinstance(value, float) and not math.isfinite(value):
                                    raise ValueError("non-finite number")
                                elif isinstance(value, (dict, list)):
                                    raise ValueError("expected scalar")
                        except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                            if not skipped:
                                first_bad = number
                            skipped += 1
                            continue
                        rows.append(row)
                if skipped:
                    message = f"{source['id']} 用量日志跳过 {skipped} 行，首个异常在第 {first_bad} 行"
                    if not rows:
                        raise ValueError(message)
                    print(message, file=sys.stderr, flush=True)
            else:
                command = local_command or ["ssh", *SSH_OPTIONS, source["ssh_alias"], source["usage_command"]]
                stdout = self._read_command(command, timeout=35)
                parsed = parse_usage_csv(stdout)
                if local_command:
                    parsed = [row for row in parsed if row.get("source") != "log"]
                if source.get("excluded_key_names"):
                    parsed = [row for row in parsed if row.get("caller_key_name") not in source["excluded_key_names"]]
                rows = [self._normalize_usage_row(source, row) for row in parsed]
            if self._stop.is_set():
                return
            self.store.replace_snapshot(source["id"], rows, attempted_at)
            with self._status_lock:
                self._status_data["collection"]["usage_revision"] += 1
        except Exception as error:
            if not self._stop.is_set():
                self.store.record_failure(source["id"], attempted_at, str(error))

    def _normalize_gateway_row(self, source, item):
        fields = {
            "time": "t", "caller_key_id": "callerKeyId", "caller_key_name": "callerKeyName",
            "requested_model": "req", "served_model": "served", "provider_account": "providerAccount",
            "provider_key_name": "providerKeyName", "input_tokens": "in", "output_tokens": "out",
            "cache_read_tokens": "cache_read", "cache_write_tokens": "cache_write",
            "reasoning_tokens": "reasoning", "duration_ms": "ms", "ttft_ms": "ttft_ms",
            "error_type": "err_type", "error_message": "err", "request_id": "rid", "cost_usd": "cost",
        }
        raw = {**item, **{name: item.get(field) for name, field in fields.items()},
               "error": bool(item.get("err"))}
        for name, value in raw.items():
            if value == 0 and type(value) is int:
                raw[name] = "0"
        return self._normalize_usage_row(source, raw)

    def _sync_gateway_usage(self, source, attempted_at):
        source_id = source["id"]
        previous = self.store.gateway_cursor(source_id)
        cutoff = self.store.range_start("30d")
        current = previous or "start"
        try:
            feed = self._read_gateway_feed(source, current, cutoff)
        except urllib.error.HTTPError as error:
            with error:
                try:
                    code = json.loads(error.read(4096)).get("error", {}).get("code")
                except (ValueError, AttributeError):
                    code = None
            if not previous or error.code not in {400, 410} or code not in {
                "cursor_reset", "cursor_expired", "cursor_invalid", "cursor_filter_changed",
            }:
                raise
            current = "start"
            feed = self._read_gateway_feed(source, current, cutoff)
        if feed is None or self._stop.is_set():
            return False
        next_cursor, changes = feed
        return self.store.apply_gateway_feed(
            source_id, previous, next_cursor,
            [row for row in changes.values() if row is not None],
            [identity for identity, row in changes.items() if row is None],
            attempted_at, cutoff, replace=current == "start",
        )

    def _read_gateway_feed(self, source, cursor, cutoff):
        # One unfiltered feed covers both origins and delivers tombstones even
        # when Magpie replaces a direct session record with a gateway record.
        origins = {"through": "gateway", "direct": "session", "reported": "reported"}
        allowed = {origins[via] for via in source["gateway"].get("usage_paths", ["through"])}
        changes = {}
        seen_cursors = {cursor}
        while not self._stop.is_set():
            query = urlencode({"cursor": cursor, "limit": 500})
            with gateway_request(source, "/v1/magpie/usage/requests?" + query) as response:
                page = json.load(response)
            next_cursor = page.get("next_cursor")
            if (not isinstance(next_cursor, str) or not next_cursor
                    or not isinstance(page.get("has_more"), bool)
                    or not isinstance(page.get("rows"), list) or not isinstance(page.get("deleted"), list)
                    or (page["has_more"] and next_cursor in seen_cursors)):
                raise ValueError("网关增量用量分页不完整")
            for item in page["rows"]:
                identity = item["id"]
                if not isinstance(identity, str) or not identity:
                    raise ValueError("网关用量记录缺少唯一标识")
                if item.get("origin") in allowed:
                    row = self._normalize_gateway_row(source, item)
                    if row["request_time"] >= cutoff:
                        changes[identity] = {**row, "feed_id": identity}
                        continue
                changes[identity] = None
            for item in page["deleted"]:
                identity = item["id"]
                if not isinstance(identity, str) or not identity:
                    raise ValueError("网关用量删除记录缺少唯一标识")
                changes[identity] = None
            if not page["has_more"]:
                return next_cursor, changes
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return None

    def _normalize_usage_row(
        self,
        source: dict[str, Any],
        raw: dict[str, str],
    ) -> dict[str, Any]:
        person, client_os = self._map_caller(
            source["id"],
            raw.get("caller_key_id", ""),
            raw.get("caller_key_name", ""),
        )
        requested_model = (raw.get("requested_model") or raw.get("model") or "").strip()
        served_model = (raw.get("served_model") or "").strip() or None
        if not served_model:
            served_model = (raw.get("model") or "").strip() or None
        status = to_int(raw.get("status"))
        error = parse_bool(raw.get("error"))
        error_type = (raw.get("error_type") or "").strip()
        request_time = parse_time(raw.get("time", ""))
        if not request_time:
            raise ValueError("usage CSV 含无法解析的时间")
        return {
            "source_id": source["id"],
            "request_time": request_time,
            "person_id": person["id"] if person else None,
            "client_os": client_os or None,
            "caller_key_id": raw.get("caller_key_id") or None,
            "caller_key_name": raw.get("caller_key_name") or None,
            "agent": raw.get("agent") or None,
            "requested_model": requested_model or None,
            "model": served_model or requested_model or None,
            "provider": raw.get("provider") or None,
            "provider_account": raw.get("provider_account") or raw.get("provider_key_name") or None,
            "effort": raw.get("effort") or None,
            "input_tokens": to_int(raw.get("input_tokens")),
            "output_tokens": to_int(raw.get("output_tokens")),
            "cache_write_tokens": to_int(raw.get("cache_write_tokens")),
            "cache_write_5m_tokens": to_int(raw.get("cache_write_5m_tokens")),
            "cache_write_1h_tokens": to_int(raw.get("cache_write_1h_tokens")),
            "cache_write_30m_tokens": to_int(raw.get("cache_write_30m_tokens")),
            "cache_write_12h_tokens": to_int(raw.get("cache_write_12h_tokens")),
            "cache_read_tokens": to_int(raw.get("cache_read_tokens")),
            "reasoning_tokens": to_int(raw.get("reasoning_tokens")),
            "cost_usd": to_float(raw.get("cost_usd")),
            "duration_ms": to_int(raw.get("duration_ms")),
            "ttft_ms": to_int(raw.get("ttft_ms")),
            "http_status": status,
            "error": error,
            "result": classify_result(status, error, error_type),
            "kind": raw.get("kind") or None,
            "route_id": str(raw["route_id"]) if raw.get("route_id") else None,
            "request_id": raw.get("request_id") or None,
            "error_type": error_type or None,
            "error_message": sanitize_error(raw.get("error_message") or "") or None,
            "rejected": parse_bool(raw.get("rejected")),
            "tries": to_int(raw.get("tries")),
            "handed_on": parse_bool(raw.get("handed_on")),
            "tier_asked": raw.get("tier_asked") or None,
            "tier_served": raw.get("tier_served") or None,
            "is_image": "gpt-image" in requested_model.lower() or "image" in served_model.lower()
            if served_model
            else "gpt-image" in requested_model.lower(),
        }

    def _map_caller(
        self,
        source_id: str,
        caller_key_id: str,
        caller_key_name: str,
    ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        key_id = (caller_key_id or "").strip()
        key_name = (caller_key_name or "").strip()
        for person in self.config["people"]:
            for key in person.get("keys", []):
                if (
                    key.get("unkeyed")
                    and not key_id
                    and not key_name
                    and key.get("source_id") == source_id
                ):
                    return person, key.get("client_os")
                if (key.get("id") and key["id"] == key_id) or (
                    key.get("name") and key["name"] == key_name
                ):
                    return person, key.get("client_os")
        return None, None


class LiveCollector:
    def __init__(self, config: dict[str, Any], store=None) -> None:
        self.config = config
        self.store = store
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._revision = 0
        self._workers: list[threading.Thread] = []
        self._processes: list[subprocess.Popen[str]] = []
        self._state: dict[str, dict[str, Any]] = {}
        self._visible_sources = {
            source["id"] for source in config["sources"] if source.get("show_live", True)
        }
        for source in config["sources"]:
            if source["id"] not in self._visible_sources:
                continue
            self._state[source["id"]] = {
                "state": "connecting",
                "error": None,
                "last_event_at": None,
                "last_trace_at": None,
                "pid": None,
                "seq": None,
                "routes": {},
            }

    def start(self) -> None:
        for source in self.config["sources"]:
            if source.get("snapshot_only") and source.get("live", {}).get("kind") != "workstation-frame":
                self._set_state(source["id"], "unavailable", "工位待接通")
                continue
            if source["id"] not in self._visible_sources:
                continue
            thread = threading.Thread(
                target=self._run_source,
                args=(source,),
                name=f"live-{source['id']}",
                daemon=True,
            )
            thread.start()
            self._workers.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for process in list(self._processes):
            if process.poll() is None:
                process.terminate()
        with self._condition:
            self._condition.notify_all()

    def snapshot(
        self,
        after: Optional[int] = None,
        wait_seconds: float = 0,
    ) -> dict[str, Any]:
        with self._condition:
            if (
                after is not None
                and after == self._revision
                and wait_seconds > 0
                and not self._stop.is_set()
            ):
                deadline = time.monotonic() + wait_seconds
                while (
                    after == self._revision
                    and not self._stop.is_set()
                ):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(remaining)
            sources = {}
            for source in self.config["sources"]:
                if source["id"] not in self._visible_sources:
                    continue
                state = self._state[source["id"]]
                routes = sorted(
                    state["routes"].values(),
                    key=lambda row: (row.get("seq") or 0, row.get("id") or 0),
                    reverse=True,
                )
                sources[source["id"]] = {
                    "label": source["label"],
                    "short_label": source["short_label"],
                    "state": state["state"],
                    "error": state["error"],
                    "last_event_at": state["last_event_at"],
                    "last_trace_at": state["last_trace_at"],
                    "pid": state["pid"],
                    "seq": state["seq"],
                    "routes": copy.deepcopy(routes),
                }
            revision = self._revision
        return {
            "object": "live_trace",
            "stopped": self._stop.is_set(),
            "updated_at": utc_iso(),
            "revision": revision,
            "sources": sources,
        }

    def _run_source(self, source: dict[str, Any]) -> None:
        if source.get("live", {}).get("kind") == "workstation-frame":
            self._read_workstation_frames(source)
            return
        reconnect = int(self.config["app"].get("live_reconnect_seconds", 5))
        while not self._stop.is_set():
            self._set_state(source["id"], "connecting", error=None)
            process: Optional[subprocess.Popen[str]] = None
            display = None
            next_display_connect = 0.0
            try:
                live = source.get("live") or {}
                if live.get("kind") == "gateway-events":
                    self._read_gateway_events(source)
                elif live.get("kind") == "pi-trace":
                    command = pi_ssh("dashboard-trace")
                    script = ""
                elif live.get("kind") == "python":
                    script = PYTHON_LIVE_SCRIPT.format(
                        target_host=json.dumps(live["target_host"]),
                        target_port=int(live["target_port"]),
                    )
                    if source.get("ssh_alias"):
                        command = ["ssh", *SSH_OPTIONS, source["ssh_alias"], "python3", "-u", "-"]
                    else:
                        command = [sys.executable, "-u", "-"]
                elif live.get("kind") == "powershell":
                    script = POWERSHELL_LIVE_SCRIPT.replace(
                        "__BASE_URL__", json.dumps(live["url"])
                    )
                    command = [
                        "ssh",
                        *SSH_OPTIONS,
                        source["ssh_alias"],
                        "powershell.exe",
                        "-NoLogo",
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-EncodedCommand",
                        base64.b64encode(
                            "[Console]::InputEncoding=[Text.Encoding]::UTF8; Invoke-Expression ([Console]::In.ReadToEnd())".encode("utf-16le")
                        ).decode("ascii"),
                    ]
                else:
                    self._set_state(source["id"], "unavailable", error="未配置实时采集方式")
                    self._stop.wait(reconnect)
                    continue

                if live.get("kind") == "gateway-events":
                    self._stop.wait(reconnect)
                    continue
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    bufsize=1,
                )
                self._processes.append(process)
                if process.stdin:
                    process.stdin.write(script)
                    process.stdin.close()
                self._set_state(source["id"], "connecting", error=None)
                if process.stdout:
                    for line in process.stdout:
                        if self._stop.is_set():
                            break
                        text = line.strip()
                        if not text.startswith("{"):
                            continue
                        try:
                            payload = json.loads(text)
                        except json.JSONDecodeError:
                            continue
                        self._apply_payload(source["id"], payload)
                        if source.get("display_caller"):
                            now = time.monotonic()
                            if (display is None or display.poll() is not None) and now >= next_display_connect:
                                next_display_connect = now + reconnect
                                try:
                                    display = subprocess.Popen(pi_ssh("display-remote"), stdin=subprocess.PIPE,
                                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                                    os.set_blocking(display.stdin.fileno(), False)
                                except OSError:
                                    display = None
                            if display is not None and display.poll() is None:
                                frame = self._display_frame(source, payload.get("ok"))
                                try:
                                    os.write(display.stdin.fileno(), frame)
                                except (BrokenPipeError, BlockingIOError):
                                    pass
                        if self.store and payload.get("ok"):
                            self.store.save_route_timings(source["id"], payload.get("pid"), payload.get("routes") or [])
            except Exception as error:
                self._set_state(
                    source["id"],
                    "stale",
                    error=sanitize_error(str(error)),
                )
            finally:
                if display is not None:
                    display.stdin.close()
                    if display.poll() is None:
                        display.terminate()
                        try:
                            display.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            display.kill()
                            display.wait()
                if process is not None:
                    if process.poll() is None:
                        process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    if process in self._processes:
                        self._processes.remove(process)
            if not self._stop.is_set():
                self._set_state(
                    source["id"],
                    "stale",
                    error="实时连接中断，正在重连",
                )
                self._stop.wait(reconnect)

    def _display_frame(self, source, healthy):
        with self._lock:
            state = self._state[source["id"]]
            rows = sorted((row for row in state["routes"].values()
                           if row.get("callerKeyName") == source["display_caller"] and not row.get("evicted")),
                          key=lambda row: (not row.get("done"), row.get("seq") or 0), reverse=True) if healthy else []
            routes = [
                {
                    "id": f"stick:{state['pid']}:{row['id']}",
                    "source": f"stick:{state['pid']}",
                    "sequence": row.get("seq") or 0,
                    "model": (row.get("model") or "")[:100],
                    "caller": "本机 Mac",
                    "gateway": "Magpie · SP970",
                    "answering": bool(row.get("contentAt") or row.get("firstText")),
                    "done": bool(row.get("done")),
                    "status": row.get("status"),
                    "time": row.get("time"),
                    "ms": row.get("ms"),
                }
                for row in rows[:8]
            ]
        return json.dumps(routes, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"

    def _read_workstation_frames(self, source):
        name = source["live"]["name"]
        path = Path(f"/dev/shm/magpie-display-{name}-{os.getuid()}.json")
        last = None
        while not self._stop.is_set():
            try:
                frame = json.loads(path.read_bytes())
                stamp = float(frame["at"])
                if not 0 <= time.monotonic() - stamp < 15:
                    raise ValueError("expired frame")
                if last != stamp:
                    rows = []
                    for row in frame["rows"]:
                        model = row.get("model")
                        provider = row.get("provider")
                        rows.append(dict(id=row["id"], seq=row["sequence"], time=row["time"], done=row["done"],
                                         callerKeyName=row["caller"], agent=row["agent"], model=model,
                                         status=row.get("status"), ms=row.get("ms"), effort=row.get("effort"),
                                         order=[dict(id=provider, name=provider, model=model)],
                                         tries=[dict(id=provider, model=model, done=row["done"])]))
                    self._apply_payload(source["id"], dict(ok=True, pid=name, seq=int(stamp*1000),
                        ids=[r["id"] for r in rows], routes=rows))
                last = stamp
            except (ValueError, TypeError, KeyError, OSError):
                if last != "offline":
                    self._set_state(source["id"], "stale", "等待工位机推送")
                last = "offline"
            self._stop.wait(2)

    def _read_gateway_events(self, source):
        source_id = source["id"]
        base = "/v1/magpie/route-events"
        with gateway_request(source, base + "/snapshot") as response:
            snapshot = json.load(response)
        cursor = snapshot["cursor"]
        epoch = cursor.rsplit(":", 1)[0]
        self._set_gateway_routes(source_id, epoch, snapshot["routes"], reset=True)
        with gateway_request(source, base + "?" + urlencode({"after": cursor}), timeout=30) as response:
            for line in response:
                if self._stop.is_set():
                    return
                if line.startswith(b"event: reset"):
                    return
                if line.startswith(b"data:"):
                    message = json.loads(line[5:])
                    if "route" in message:
                        self._set_gateway_routes(source_id, epoch, [message["route"]])

    def _set_gateway_routes(self, source_id, epoch, activities, reset=False):
        with self._lock:
            state = self._state[source_id]
            seq = (state["seq"] or 0) + 1
            active = set() if reset else {
                key for key, row in state["routes"].items() if not row.get("done") and not row.get("evicted")
            }
        routes = []
        for activity in activities:
            identity = str(activity["id"])
            phase = activity["phase"]
            if phase == "dropped":
                active.discard(identity)
                continue
            done = phase == "done"
            if done:
                active.discard(identity)
            else:
                active.add(identity)
            model = activity.get("model")
            provider = activity.get("provider")
            order = [{"id": provider, "provider": provider, "name": provider, "model": model}] if provider else []
            tries = [{"id": provider, "model": model, "ttft": activity.get("ttft_ms"),
                      "done": done or phase == "attempt_done", "status": activity.get("status")}]
            routes.append(dict(id=identity, seq=seq, time=activity["time"], agent=activity.get("agent"), caller_unknown=True,
                               model=model, done=done, status=activity.get("status"), ms=activity.get("ms"),
                               order=order, tries=tries if model else []))
        self._apply_payload(source_id, dict(ok=True, pid=epoch, seq=seq, ids=active, routes=routes))

    def _apply_payload(self, source_id: str, payload: dict[str, Any]) -> None:
        if source_id not in self._visible_sources:
            return
        with self._condition:
            state = self._state[source_id]
            state["last_event_at"] = utc_iso()
            if not payload.get("ok"):
                state["state"] = "stale"
                state["error"] = sanitize_error(payload.get("error") or "实时接口失败")
                self._revision += 1
                self._condition.notify_all()
                return
            pid = payload.get("pid")
            seq = payload.get("seq")
            old_pid = state["pid"]
            old_seq = state["seq"]
            if old_pid is not None and pid != old_pid:
                state["routes"] = {}
            if old_seq is not None and seq is not None and seq < old_seq:
                state["routes"] = {}
            state["pid"] = pid
            state["seq"] = seq
            current_ids = set(str(value) for value in (payload.get("ids") or []))
            for route in payload.get("routes") or []:
                if not isinstance(route, dict):
                    continue
                route_id = str(route.get("id"))
                route["source_id"] = source_id
                route["pid"] = pid
                route["evicted"] = False
                state["routes"][route_id] = route
            if "ids" in payload:
                for route_id, route in state["routes"].items():
                    if route_id not in current_ids and not route.get("done"):
                        route["evicted"] = True
            state["state"] = "live"
            state["error"] = None
            state["last_trace_at"] = payload.get("now") or utc_iso()
            if len(state["routes"]) > 180:
                active = {
                    key: route for key, route in state["routes"].items()
                    if route.get("done") is False and not route.get("evicted")
                }
                recent = sorted(
                    ((key, route) for key, route in state["routes"].items() if key not in active),
                    key=lambda item: item[1].get("seq") or 0,
                    reverse=True,
                )[:max(0, 180 - len(active))]
                state["routes"] = {**dict(recent), **active}
            self._revision += 1
            self._condition.notify_all()

    def _set_state(self, source_id: str, state_name: str, error: Optional[str]) -> None:
        if source_id not in self._visible_sources:
            return
        with self._condition:
            self._state[source_id]["state"] = state_name
            self._state[source_id]["error"] = error
            self._state[source_id]["last_event_at"] = utc_iso()
            self._revision += 1
            self._condition.notify_all()
