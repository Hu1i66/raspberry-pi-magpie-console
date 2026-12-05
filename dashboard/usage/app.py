from __future__ import annotations

import json
import mimetypes
import os
import sys
import signal
import secrets
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

from collector import DataCollector, LiveCollector
from diagnostics import validate_record
from store import UsageStore, classify_result, utc_iso


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
CONFIG_PATH = BASE_DIR / "config.json"
DATABASE_PATH = BASE_DIR / "data" / "usage.sqlite3"
UNASSIGNED = {"id": "unassigned", "name": "未归属"}


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        config = json.load(handle)
    validate_config(config)
    return config


def validate_config(config: dict[str, Any]) -> None:
    if not config.get("people"):
        raise ValueError("config.json 至少需要一名人员")
    people_ids = set()
    key_ids = set()
    key_names = set()
    for person in config["people"]:
        person_id = (person.get("id") or "").strip()
        if not person_id or person_id in people_ids:
            raise ValueError(f"人员 ID 为空或重复: {person_id!r}")
        people_ids.add(person_id)
        for key in person.get("keys") or []:
            key_id = (key.get("id") or "").strip()
            key_name = (key.get("name") or "").strip()
            if key_id and key_id in key_ids:
                raise ValueError(f"网关密钥 ID 重复映射: {key_id}")
            if key_name and key_name in key_names:
                raise ValueError(f"网关密钥名称重复映射: {key_name}")
            if key_id:
                key_ids.add(key_id)
            if key_name:
                key_names.add(key_name)
    grouped = set()
    for group_id, group in config.get("person_groups", {}).items():
        members = group["members"]
        if (
            not group_id or group_id in people_ids or group_id == "unassigned"
            or not members or len(set(members)) != len(members)
            or not set(members) <= people_ids or grouped.intersection(members)
            or not set(group.get("gpt_only_members", members)) <= set(members)
        ):
            raise ValueError(f"用量分组配置无效: {group_id}")
        grouped.update(members)
    source_ids = set()
    for source in config.get("sources") or []:
        source_id = (source.get("id") or "").strip()
        if not source_id or source_id in source_ids:
            raise ValueError(f"数据源 ID 为空或重复: {source_id!r}")
        source_ids.add(source_id)


class DashboardState:
    def __init__(self, config: dict[str, Any], database_path=None, *, standalone=True) -> None:
        self.config = config
        self.standalone = standalone
        database_path = database_path or DATABASE_PATH
        self.store = UsageStore(
            str(database_path), config["timezone"],
            source_ids=tuple(source["id"] for source in config["sources"]),
        )
        self.store.register_sources(config["sources"])
        self.data_collector = DataCollector(config, self.store, str(database_path))
        self.live_collector = LiveCollector(config, self.store)
        if standalone:
            self.control_token = secrets.token_urlsafe(32)
            token_path = BASE_DIR / "data" / "shutdown-token"
            token_path.touch(mode=0o600, exist_ok=True)
            token_path.chmod(0o600)
            token_path.write_text(self.control_token)
        self.started_at = utc_iso()
        self._people_by_id = {person["id"]: person for person in config["people"]}
        self._summary_lock = threading.Lock()
        self._summary_cache = {}

    def start(self) -> None:
        self.data_collector.start()
        self.live_collector.start()

    def stop(self) -> None:
        self.data_collector.stop()
        self.live_collector.stop()

    def status_payload(self) -> dict[str, Any]:
        collector_status = self.data_collector.status()
        if not self.standalone:
            collector_status["unified_gateway"]["probe_source"] = "树莓派"
        tailscale_devices = collector_status["tailscale"].get("devices", {})
        source_rows = {row["source_id"]: row for row in self.store.source_status()}
        source_configs = {source["id"]: source for source in self.config["sources"]}
        source_payload = {}
        for source_id, source in source_configs.items():
            row = source_rows.get(source_id, {})
            node = tailscale_devices.get(source.get("tailscale_ip", "")) or {}
            stale = bool(row.get("last_attempt") and row.get("last_attempt") != row.get("last_success"))
            if source.get("snapshot_only") and not source.get("push_usage"):
                availability = "offline" if node and not node.get("online") else "unknown"
            elif node.get("online"):
                availability = "online"
            elif collector_status["tailscale"].get("state") == "Running" and node:
                availability = "offline"
            else:
                availability = "unknown"
            source_payload[source_id] = {
                "id": source_id,
                "label": source["label"],
                "short_label": source["short_label"],
                "availability": availability,
                "last_attempt": row.get("last_attempt"),
                "last_success": row.get("last_success"),
                "snapshot_start": row.get("snapshot_start"),
                "snapshot_end": row.get("snapshot_end"),
                "row_count": row.get("row_count", 0),
                "error": "待接通 · 显示历史快照" if source.get("snapshot_only") and not source.get("push_usage") else row.get("error"),
                "stale": stale or bool(source.get("snapshot_only") and not source.get("push_usage")),
            }

        people = []
        for person in self.config["people"]:
            devices = []
            for device in person.get("devices") or []:
                live = tailscale_devices.get(device.get("tailscale_ip", ""))
                devices.append(
                    {
                        **device,
                        "online": None if live is None else bool(live.get("online")),
                        "last_seen": live.get("last_seen") if live else None,
                        "hostname": live.get("hostname") if live else None,
                    }
                )
            online_devices = [device for device in devices if device["online"] is True]
            known_offline = [device for device in devices if device["online"] is False]
            if online_devices:
                device_state = "online"
            elif known_offline and len(known_offline) == len(devices):
                device_state = "offline"
            else:
                device_state = "unknown"
            registered_client_systems = {
                device.get("client_os") for device in devices if device.get("client_os")
            }
            configured_client_systems = {
                key.get("client_os") for key in person.get("keys") or [] if key.get("client_os")
            }
            people.append(
                {
                    "id": person["id"],
                    "name": person["name"],
                    "enabled": bool(person.get("enabled", True)),
                    "is_self": bool(person.get("is_self", False)),
                    "device_state": device_state,
                    "devices": devices,
                    "unregistered_client_systems": sorted(
                        configured_client_systems.difference(registered_client_systems)
                    ),
                }
            )

        return {
            "generated_at": utc_iso(),
            "started_at": self.started_at,
            "tailscale": collector_status["tailscale"],
            "unified_gateway": collector_status["unified_gateway"],
            "codex_pool": collector_status["codex_pool"],
            "sources": source_payload,
            "people": people,
            "person_groups": self.config.get("person_groups", {}),
            "has_unassigned": self.store.query_requests(
                "30d", person_id="unassigned", page_size=1
            )["total"]
            > 0,
            "collection": collector_status["collection"],
        }

    def enrich_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for row in rows:
            person = self._people_by_id.get(row.get("person_id") or "")
            row["person_name"] = person["name"] if person else "未归属"
            source = next(
                (
                    source
                    for source in self.config["sources"]
                    if source["id"] == row.get("source_id")
                ),
                None,
            )
            row["source_name"] = source["label"] if source else row.get("source_id")
        return rows

    def person_filter(self, params: dict[str, str]) -> str | tuple[str, ...]:
        person = params.get("person", "")
        group = self.config.get("person_groups", {}).get(person)
        return tuple(group["members"]) if group else person

    def summary_payload(self, params: dict[str, str]) -> dict[str, Any]:
        query = (normalized_range(params.get("range"), self.config),
                 *(params.get(key, "") for key in ("person", "source", "result")),
                 params.get("include_disabled") == "1")
        with self._summary_lock:
            now = time.monotonic()
            cached = self._summary_cache.get(query)
            revision = self.data_collector.usage_revision
            if cached and now - cached[0] < 90 and cached[1] == revision:
                return cached[2]
            payload = self._summary_payload(params)
            if len(self._summary_cache) >= 24:
                self._summary_cache.pop(next(iter(self._summary_cache)))
            self._summary_cache[query] = (time.monotonic(), revision, payload)
            return payload

    def _summary_payload(self, params: dict[str, str]) -> dict[str, Any]:
        range_name = normalized_range(params.get("range"), self.config)
        person_filter = self.person_filter(params)
        source_filter = params.get("source", "")
        result_filter = params.get("result", "")
        include_disabled = params.get("include_disabled") == "1"
        people = [
            person
            for person in self.config["people"]
            if include_disabled or person.get("enabled", True)
        ]
        gpt_only_people = {
            member
            for group in self.config.get("person_groups", {}).values()
            if group.get("gpt_only")
            for member in group.get("gpt_only_members", group["members"])
        }
        payload = self.store.summary(
            people,
            range_name,
            person_filter,
            source_filter,
            result_filter,
            gpt_only_people=gpt_only_people,
        )
        for person in self.config["people"]:
            if person["id"] in payload["people"]:
                payload["people"][person["id"]]["name"] = person["name"]
                payload["people"][person["id"]]["enabled"] = bool(person.get("enabled", True))
        payload["people"]["unassigned"]["name"] = UNASSIGNED["name"]
        payload["people"]["unassigned"]["enabled"] = True
        machine_rows = {
            (row["person_id"], row["client_os"]): row for row in payload.get("machines", [])
        }
        configured_machines = []
        for person in people:
            if person_filter and person["id"] not in (
                (person_filter,) if isinstance(person_filter, str) else person_filter
            ):
                continue
            client_systems = sorted(
                {
                    key.get("client_os")
                    for key in person.get("keys", [])
                    if key.get("client_os")
                }
            )
            for client_os in client_systems:
                machine = machine_rows.pop(
                    (person["id"], client_os),
                    self._empty_machine(person, client_os),
                )
                machine["person_name"] = person["name"]
                machine["machine_name"] = (
                    person["name"]
                    if person.get("is_self")
                    else f"{person['name']} · {client_os_label(client_os)}"
                )
                machine["is_self"] = bool(person.get("is_self", False))
                configured_machines.append(machine)
        for machine in machine_rows.values():
            person = self._people_by_id.get(machine["person_id"])
            machine["person_name"] = person["name"] if person else UNASSIGNED["name"]
            machine["machine_name"] = (
                f"{machine['person_name']} · {client_os_label(machine['client_os'])}"
            )
            machine["is_self"] = bool(person and person.get("is_self"))
            configured_machines.append(machine)
        payload["machines"] = configured_machines
        payload["range"] = range_name
        if not person_filter:
            payload["latest_request_times"] = self.store.latest_request_times(
                tuple(person["id"] for person in people),
                gpt_only_people=gpt_only_people,
            )
        else:
            gpt_machines = [
                machine for machine in configured_machines if machine["person_id"] in gpt_only_people
            ]
            if gpt_machines:
                member_ids = tuple(sorted({machine["person_id"] for machine in gpt_machines}))
                latest = self.store.latest_device_request_times(
                    member_ids, gpt_only_people=gpt_only_people,
                )
                for machine in gpt_machines:
                    machine["last_request_at"] = latest.get((machine["person_id"], machine["client_os"]))
        return payload

    def _empty_machine(self, person: dict[str, Any], client_os: str) -> dict[str, Any]:
        return {
            "person_id": person["id"],
            "person_name": person["name"],
            "machine_name": (
                person["name"]
                if person.get("is_self")
                else f"{person['name']} · {client_os_label(client_os)}"
            ),
            "client_os": client_os,
            "is_self": bool(person.get("is_self", False)),
            "requests": 0,
            "success": 0,
            "failed": 0,
            "canceled": 0,
            "unknown": 0,
            "image_requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cache_write_5m_tokens": 0,
            "cache_write_1h_tokens": 0,
            "reasoning_tokens": 0,
            "duration_ms_total": 0,
            "duration_count": 0,
            "estimated_cost_usd": 0,
            "cost_records": 0,
            "costs": {},
            "last_request_at": None,
            "success_rate": None,
            "models": [],
        }

    def requests_payload(self, params: dict[str, str]) -> dict[str, Any]:
        payload = self.store.query_requests(
            normalized_range(params.get("range"), self.config),
            self.person_filter(params),
            params.get("source", ""),
            params.get("result", ""),
            int(params.get("page", "1")),
            int(params.get("page_size", "50")),
        )
        payload["rows"] = self.enrich_rows(payload["rows"])
        return payload

    def request_detail(self, source_id: str, source_row: int) -> Optional[dict[str, Any]]:
        row = self.store.request_detail(source_id, source_row)
        if row is None:
            return None
        return self.enrich_rows([row])[0]

    def export_csv(self, params: dict[str, str]) -> str:
        return self.store.export_csv(
            normalized_range(params.get("range"), self.config),
            self.person_filter(params),
            params.get("source", ""),
            params.get("result", ""),
        )

    def live_payload(
        self,
        after: Optional[int] = None,
        wait_seconds: float = 0,
    ) -> dict[str, Any]:
        payload = self.live_collector.snapshot(after, wait_seconds)
        people_by_key_id = {}
        people_by_key_name = {}
        people_by_unkeyed_source = {}
        for person in self.config["people"]:
            for key in person.get("keys") or []:
                if key.get("id"):
                    people_by_key_id[key["id"]] = (person, key)
                if key.get("name"):
                    people_by_key_name[key["name"]] = (person, key)
                if key.get("unkeyed") and key.get("source_id"):
                    people_by_unkeyed_source[key["source_id"]] = (person, key)
        for source_id, source in payload["sources"].items():
            source_config = next(
                item for item in self.config["sources"] if item["id"] == source_id
            )
            routes = []
            for route in source["routes"]:
                if route.get("callerKeyName") in source_config.get("excluded_key_names", []):
                    continue
                match = people_by_key_id.get(route.get("callerKey")) or people_by_key_name.get(
                    route.get("callerKeyName")
                )
                if (not match and not route.get("caller_unknown")
                        and not route.get("callerKey") and not route.get("callerKeyName")):
                    match = people_by_unkeyed_source.get(source_id)
                person, key = match if match else (None, None)
                result = self._route_result(route)
                routes.append(
                    {
                        **route,
                        "person_id": person["id"] if person else None,
                        "person_name": person["name"] if person else "未归属",
                        "client_os": key.get("client_os") if key else None,
                        "source_name": source_config["label"],
                        "source_short": source_config["short_label"],
                        "result": result,
                        "is_image": "image" in (route.get("model") or "").lower(),
                    }
                )
            source["routes"] = routes
            del source["pid"]
            del source["seq"]
        payload["people"] = [
            {"id": person["id"], "name": person["name"]} for person in self.config["people"]
        ]
        return payload

    def _route_result(self, route: dict[str, Any]) -> str:
        if route.get("evicted") and not route.get("done"):
            return "unknown"
        if route.get("done") is False:
            return "processing"
        status = route.get("status")
        if status is None:
            return "unknown"
        if status == 499:
            return "canceled"
        if 200 <= status < 300:
            return "success"
        return "failed"


def normalized_range(value: Optional[str], config: dict[str, Any]) -> str:
    return value if value in {"24h", "today", "7d", "30d"} else config["app"]["default_range"]


def client_os_label(value: str) -> str:
    return {
        "windows": "Windows",
        "ubuntu": "Ubuntu",
        "macos": "macOS",
        "linux": "Linux",
    }.get(value, value or "系统未知")


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "MagpieDashboard/1.0"
    dashboard: DashboardState
    dashboard_mounted = False
    dashboard_admin = False

    def do_GET(self, subpath=None) -> None:
        if not self._is_local():
            self._send_json({"error": "仅允许本机访问"}, HTTPStatus.FORBIDDEN)
            return
        parsed = urlsplit(self.path if subpath is None else subpath)
        path = parsed.path
        params = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
        try:
            if path == "/api/health":
                self._send_json({"ok": True, "now": utc_iso(), "service": "magpie-usage-dashboard"})
            elif path == "/api/control":
                if self.dashboard_mounted:
                    self._send_json({"error": "接口不存在"}, HTTPStatus.NOT_FOUND)
                else:
                    self._send_json({"token": self.dashboard.control_token})
            elif path == "/api/status":
                self._send_json(self.dashboard.status_payload())
            elif path == "/api/summary":
                self._send_json(self.dashboard.summary_payload(params))
            elif path == "/api/requests":
                self._send_json(self.dashboard.requests_payload(params))
            elif path == "/api/diagnostics":
                records = self.dashboard.store.diagnostic_records()
                records = [record for record in records if record.get("client_os") != "macos"]
                for record in records:
                    person = self.dashboard._people_by_id.get(record["person_id"])
                    record["person_name"] = person["name"] if person else "未登记"
                self._send_json({"records": records})
            elif path == "/api/live":
                after = int(params["after"]) if "after" in params else None
                wait_seconds = 25.0 if params.get("wait") == "1" else 0
                self._send_json(
                    self.dashboard.live_payload(
                        after=after,
                        wait_seconds=wait_seconds,
                    )
                )
            elif path == "/api/export.csv":
                body = self.dashboard.export_csv(params).encode("utf-8")
                filename = f"magpie-usage-{datetime.now().date().isoformat()}.csv"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
            elif path.startswith("/api/requests/"):
                parts = path.split("/")
                if len(parts) != 5:
                    self._send_json({"error": "接口不存在"}, HTTPStatus.NOT_FOUND)
                    return
                row = self.dashboard.request_detail(parts[3], int(parts[4]))
                if row is None:
                    self._send_json({"error": "请求记录不存在"}, HTTPStatus.NOT_FOUND)
                else:
                    self._send_json(row)
            else:
                self._serve_static(path)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (ValueError, TypeError) as error:
            self._send_json({"error": "请求参数无效"}, HTTPStatus.BAD_REQUEST)
        except Exception as error:
            print(f"GET {path} failed: {type(error).__name__}: {error}", file=sys.stderr)
            self._send_json({"error": "服务暂时无法完成请求"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self, subpath=None) -> None:
        if not self._is_local():
            self._send_json({"error": "仅允许本机访问"}, HTTPStatus.FORBIDDEN)
            return
        if not self._same_origin():
            self._send_json({"error": "拒绝跨站刷新请求"}, HTTPStatus.FORBIDDEN)
            return
        parsed = urlsplit(self.path if subpath is None else subpath)
        if self.dashboard_mounted:
            if parsed.path not in {"/api/refresh", "/api/diagnostics/import"}:
                self._send_json({"error": "接口不存在"}, HTTPStatus.NOT_FOUND)
                return
            if not self.dashboard_admin:
                self._send_json({"error": "仅允许受信设备执行此操作"}, HTTPStatus.FORBIDDEN)
                return
        if parsed.path == "/api/diagnostics/import":
            host = self.headers.get("Host", "")
            if (self.headers.get("Origin") != f"http://{host}"
                    or self.headers.get_content_type() != "application/json"
                    or (not self.dashboard_mounted and not secrets.compare_digest(
                        self.headers.get("X-Dashboard-Control", ""), self.dashboard.control_token))):
                self._send_json({"error": "拒绝跨站导入"}, HTTPStatus.FORBIDDEN)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 2_000_000:
                    raise ValueError("每次导入最多 2 MB")
                value = json.loads(self.rfile.read(size))
                if not isinstance(value, dict) or not isinstance(value.get("records"), list) or not 0 < len(value["records"]) <= 5000:
                    raise ValueError("每次导入 1–5000 条")
                people = set(self.dashboard._people_by_id)
                records = [validate_record(item, people) for item in value["records"]]
                count = self.dashboard.store.import_diagnostics(records)
                self._send_json({"ok": True, "imported": count})
            except (ValueError, TypeError, OverflowError) as error:
                self._send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/shutdown":
            host = self.headers.get("Host", "")
            if (self.headers.get("Origin") != f"http://{host}"
                    or self.headers.get_content_type() != "application/json"
                    or not secrets.compare_digest(self.headers.get("X-Dashboard-Control", ""), self.dashboard.control_token)):
                self._send_json({"error": "拒绝跨站关闭请求"}, HTTPStatus.FORBIDDEN)
                return
            self._send_json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if parsed.path == "/api/refresh":
            refresh = self.dashboard.data_collector.trigger_refresh()
            self._send_json({"ok": True, **refresh}, HTTPStatus.ACCEPTED)
            return
        self._send_json({"error": "接口不存在"}, HTTPStatus.NOT_FOUND)

    def do_HEAD(self) -> None:
        if not self._is_local():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        parsed = urlsplit(self.path)
        if parsed.path.startswith("/api/"):
            self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)
            return
        self._serve_static(parsed.path, head_only=True)

    def log_message(self, format: str, *args: Any) -> None:
        if self.command == "GET" and self.path.startswith("/api/"):
            return
        print(f"{self.address_string()} - {format % args}", file=sys.stderr)

    def _is_local(self) -> bool:
        address = self.client_address[0]
        host = self.headers.get("Host", "").lower()
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        return address in {"127.0.0.1", "::1"} and host in allowed

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return not self.dashboard_mounted
        host = self.headers.get("Host", "")
        return origin in {f"http://{host}", f"https://{host}"}

    def _serve_static(self, path: str, head_only: bool = False) -> None:
        relative = "index.html" if path == "/" else path.lstrip("/")
        requested = (STATIC_DIR / relative).resolve()
        try:
            requested.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self._send_json({"error": "文件不存在"}, HTTPStatus.NOT_FOUND)
            return
        if not requested.is_file():
            if "." not in requested.name:
                requested = STATIC_DIR / "index.html"
            else:
                self._send_json({"error": "文件不存在"}, HTTPStatus.NOT_FOUND)
                return
        content = requested.read_bytes()
        content_type = mimetypes.guess_type(str(requested))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {
            "application/javascript",
            "application/json",
        }:
            content_type += "; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        if not head_only:
            self.wfile.write(content)

    def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)


def create_server(config: dict[str, Any]) -> ThreadingHTTPServer:
    dashboard = DashboardState(config)
    DashboardHandler.dashboard = dashboard
    server = ThreadingHTTPServer(
        (config["app"]["host"], int(config["app"]["port"])),
        DashboardHandler,
    )
    server.dashboard_state = dashboard
    return server


def main() -> None:
    config = load_config(CONFIG_PATH)
    server = create_server(config)
    dashboard: DashboardState = server.dashboard_state
    def terminate(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    host, port = server.server_address[:2]
    print(f"Magpie 共享用量看板: http://{host}:{port}", flush=True)
    try:
        dashboard.start()
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        dashboard.stop()
        server.server_close()


if __name__ == "__main__":
    main()
