from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Iterator, Optional
from zoneinfo import ZoneInfo

from pricing import calculate_cost, is_gpt_model
from diagnostics import assess


UTC = timezone.utc

REQUEST_COLUMNS = (
    "source_id",
    "source_row",
    "request_time",
    "ingested_at",
    "person_id",
    "client_os",
    "caller_key_id",
    "caller_key_name",
    "agent",
    "requested_model",
    "model",
    "provider",
    "provider_account",
    "effort",
    "input_tokens",
    "output_tokens",
    "cache_write_tokens",
    "cache_write_5m_tokens",
    "cache_write_1h_tokens",
    "cache_write_30m_tokens",
    "cache_write_12h_tokens",
    "cache_read_tokens",
    "reasoning_tokens",
    "cost_usd",
    "duration_ms",
    "ttft_ms",
    "http_status",
    "error",
    "result",
    "kind",
    "route_id",
    "request_id",
    "error_type",
    "error_message",
    "rejected",
    "tries",
    "handed_on",
    "tier_asked",
    "tier_served",
    "is_image",
)

REQUEST_FLAGS = ("error", "rejected", "handed_on", "is_image")

INTEGER_FIELDS = {
    "input_tokens",
    "output_tokens",
    "cache_write_tokens",
    "cache_read_tokens",
    "reasoning_tokens",
    "duration_ms",
    "ttft_ms",
    "http_status",
    "tries",
}


def utc_iso(value: Optional[datetime] = None) -> str:
    current = value or datetime.now(UTC)
    return current.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value: str) -> Optional[str]:
    text = (value or "").strip()
    if not text:
        return None
    text = re.sub(r"(\.[0-9]{6})[0-9]+(?=Z|[+-]|$)", r"\1", text)
    text = re.sub(r"\.([0-9]{1,5})(?=Z|[+-]|$)", lambda match: "." + match[1].ljust(6, "0"), text)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return utc_iso(parsed)


def to_int(value: Any) -> Optional[int]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def to_float(value: Any) -> Optional[float]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_bool(value: Any) -> Optional[bool]:
    text = str(value or "").strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    return None


def classify_result(status: Optional[int], error: Optional[bool], error_type: str = "") -> str:
    normalized_type = (error_type or "").strip().lower()
    if status == 499 or "agent_canceled" in normalized_type:
        return "canceled"
    if error is True:
        return "failed"
    if status is None:
        return "unknown"
    if 200 <= status < 300:
        return "success"
    if status >= 400:
        return "failed"
    return "unknown"


def sanitize_error(value: str, limit: int = 600) -> str:
    import re

    text = (value or "").replace("\x00", " ").strip()
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[已隐藏邮箱]", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_\-.]{8,}\b", "[已隐藏密钥]", text)
    text = re.sub(r"(?i)(authorization|api[-_ ]?key|token)\s*[:=]\s*\S+", r"\1=[已隐藏]", text)
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def _request_values(source_id: str, source_row: int, row: dict[str, Any], attempted_at: str) -> tuple[Any, ...]:
    values = {**row, "source_id": source_id, "source_row": source_row, "ingested_at": attempted_at}
    for column in REQUEST_FLAGS:
        if values.get(column) is not None:
            values[column] = int(bool(values[column]))
    return tuple(values.get(column) for column in REQUEST_COLUMNS)


class UsageStore:
    def __init__(
        self, database_path: str, timezone_name: str = "Asia/Shanghai",
        *, source_ids: Optional[tuple[str, ...]] = None,
    ) -> None:
        self.database_path = database_path
        self.tz = ZoneInfo(timezone_name)
        self.source_ids = source_ids
        os.makedirs(os.path.dirname(database_path), exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS sources (
                    source_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    last_attempt TEXT,
                    last_success TEXT,
                    snapshot_start TEXT,
                    snapshot_end TEXT,
                    row_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT
                );
                CREATE TABLE IF NOT EXISTS gateway_usage_cursors (
                    source_id TEXT PRIMARY KEY REFERENCES sources(source_id) ON DELETE CASCADE,
                    cursor TEXT NOT NULL,
                    last_source_row INTEGER NOT NULL
                );

                -- Older releases replace snapshots and update last_success without knowing the cursor.
                CREATE TRIGGER IF NOT EXISTS invalidate_gateway_cursor
                AFTER UPDATE OF last_success ON sources
                BEGIN
                    DELETE FROM gateway_usage_cursors WHERE source_id = NEW.source_id;
                END;

                CREATE TABLE IF NOT EXISTS request_rows (
                    source_id TEXT NOT NULL,
                    source_row INTEGER NOT NULL,
                    request_time TEXT NOT NULL,
                    ingested_at TEXT NOT NULL,
                    person_id TEXT,
                    client_os TEXT,
                    caller_key_id TEXT,
                    caller_key_name TEXT,
                    agent TEXT,
                    requested_model TEXT,
                    model TEXT,
                    provider TEXT,
                    effort TEXT,
                    input_tokens INTEGER,
                    output_tokens INTEGER,
                    cache_write_tokens INTEGER,
                    cache_write_5m_tokens INTEGER,
                    cache_write_1h_tokens INTEGER,
                    cache_read_tokens INTEGER,
                    reasoning_tokens INTEGER,
                    cost_usd REAL,
                    duration_ms INTEGER,
                    ttft_ms INTEGER,
                    http_status INTEGER,
                    error INTEGER,
                    result TEXT NOT NULL,
                    kind TEXT,
                    route_id TEXT,
                    request_id TEXT,
                    error_type TEXT,
                    error_message TEXT,
                    rejected INTEGER,
                    tries INTEGER,
                    handed_on INTEGER,
                    tier_asked TEXT,
                    tier_served TEXT,
                    is_image INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (source_id, source_row)
                );

                CREATE INDEX IF NOT EXISTS request_time_idx
                ON request_rows(request_time);
                CREATE INDEX IF NOT EXISTS person_time_idx
                ON request_rows(person_id, request_time);
                CREATE INDEX IF NOT EXISTS source_time_idx
                ON request_rows(source_id, request_time);
                CREATE INDEX IF NOT EXISTS caller_key_idx
                ON request_rows(caller_key_id);

                CREATE TABLE IF NOT EXISTS route_timings (
                    source_id TEXT NOT NULL,
                    process_id TEXT NOT NULL,
                    route_id TEXT NOT NULL,
                    request_time TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    timing_json TEXT NOT NULL,
                    PRIMARY KEY (source_id, process_id, route_id)
                );
                CREATE INDEX IF NOT EXISTS route_timings_lookup_idx
                ON route_timings(source_id, route_id);
                CREATE TABLE IF NOT EXISTS client_diagnostics (
                    id TEXT PRIMARY KEY,
                    event_time TEXT NOT NULL,
                    person_id TEXT NOT NULL,
                    client_os TEXT NOT NULL,
                    record_json TEXT NOT NULL
                );
                """
            )
            existing_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(request_rows)").fetchall()
            }
            for column in ("cache_write_5m_tokens", "cache_write_1h_tokens", "cache_write_30m_tokens", "cache_write_12h_tokens"):
                if column not in existing_columns:
                    connection.execute(f"ALTER TABLE request_rows ADD COLUMN {column} INTEGER")
            if "provider_account" not in existing_columns:
                connection.execute("ALTER TABLE request_rows ADD COLUMN provider_account TEXT")
            if "feed_id" not in existing_columns:
                connection.execute("ALTER TABLE request_rows ADD COLUMN feed_id TEXT")
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS request_feed_id_idx "
                "ON request_rows(source_id, feed_id) WHERE feed_id IS NOT NULL"
            )
            connection.commit()

    def import_diagnostics(self, records: list[dict[str, Any]]) -> int:
        rows = []
        for record in records:
            serialized = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            identity = hashlib.sha256(serialized.encode()).hexdigest()
            rows.append((identity, record["time"], record["person_id"], record["client_os"], serialized))
        with self.connect() as connection:
            before = connection.total_changes
            connection.executemany("INSERT OR IGNORE INTO client_diagnostics VALUES (?, ?, ?, ?, ?)", rows)
            count = connection.total_changes - before
            connection.commit()
        return count

    def diagnostic_records(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT record_json FROM client_diagnostics ORDER BY event_time DESC LIMIT 200"
            ).fetchall()
        records = [json.loads(row[0]) for row in rows]
        return [{**record, "assessment": assess(record)} for record in records]

    def save_route_timings(self, source_id: str, process_id: Any, routes: list[dict[str, Any]]) -> None:
        rows = []
        for route in routes:
            if not isinstance(route, dict) or route.get("done") is not True or route.get("id") is None or not route.get("time") or process_id is None:
                continue
            fields = ("ms", "ttft", "firstText", "flow", "queued", "status")
            timing = {key: route.get(key) for key in fields if isinstance(route.get(key), (int, float))}
            timing["tries"] = []
            for attempt in route.get("tries") or []:
                if not isinstance(attempt, dict):
                    continue
                details = {key: attempt.get(key) for key in ("model", "served", "sentBy") if isinstance(attempt.get(key), str)}
                order = next((item for item in route.get("order") or []
                              if item.get("id") == attempt.get("id") and item.get("model") == attempt.get("model")), None)
                if order and order.get("account"):
                    details["account"] = order["account"]
                details.update({key: attempt.get(key) for key in fields if isinstance(attempt.get(key), (int, float))})
                net = attempt.get("net")
                if isinstance(net, dict):
                    details["net"] = {key: net[key] for key in ("own", "before", "pool", "dns", "connect", "tls", "send", "wait", "head")
                                      if isinstance(net.get(key), (int, float))}
                timing["tries"].append(details)
            rows.append((source_id, str(process_id), str(route["id"]), route["time"], utc_iso(),
                         json.dumps(timing, ensure_ascii=False, separators=(",", ":"))))
        if rows:
            with self.connect() as connection:
                connection.executemany(
                    """INSERT INTO route_timings VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id, process_id, route_id) DO UPDATE SET
                    recorded_at=excluded.recorded_at, timing_json=excluded.timing_json""", rows,
                )
                connection.commit()

    def register_sources(self, sources: Iterable[dict[str, Any]]) -> None:
        with self.connect() as connection:
            for source in sources:
                connection.execute(
                    """
                    INSERT INTO sources(source_id, label)
                    VALUES (?, ?)
                    ON CONFLICT(source_id) DO UPDATE SET label = excluded.label
                    """,
                    (source["id"], source["label"]),
                )
            connection.commit()

    def replace_snapshot(
        self,
        source_id: str,
        rows: list[dict[str, Any]],
        attempted_at: str,
    ) -> None:
        clean_rows = [_request_values(source_id, index, row, attempted_at) for index, row in enumerate(rows, 1)]
        timestamps = [row["request_time"] for row in rows]

        with self.connect() as connection:
            connection.execute("DELETE FROM request_rows WHERE source_id = ?", (source_id,))
            if clean_rows:
                placeholders = ",".join("?" for _ in REQUEST_COLUMNS)
                connection.executemany(
                    f"INSERT INTO request_rows ({','.join(REQUEST_COLUMNS)}) VALUES ({placeholders})",
                    clean_rows,
                )
            connection.execute(
                """
                UPDATE sources
                SET last_attempt = ?, last_success = ?,
                    snapshot_start = ?, snapshot_end = ?, row_count = ?, error = NULL
                WHERE source_id = ?
                """,
                (
                    attempted_at,
                    attempted_at,
                    min(timestamps) if timestamps else None,
                    max(timestamps) if timestamps else None,
                    len(clean_rows),
                    source_id,
                ),
            )
            connection.commit()

    def gateway_cursor(self, source_id: str) -> Optional[str]:
        with self.connect() as connection:
            result = connection.execute(
                "SELECT cursor FROM gateway_usage_cursors WHERE source_id = ?", (source_id,)
            ).fetchone()
        return result["cursor"] if result else None

    def apply_gateway_feed(
        self,
        source_id: str,
        previous_cursor: Optional[str],
        next_cursor: str,
        rows: Iterable[dict[str, Any]],
        deleted: Iterable[str],
        attempted_at: str,
        cutoff: str,
        *,
        replace: bool = False,
    ) -> bool:
        """Commit the deltas and their checkpoint together, retaining detail IDs on updates."""
        retained = [row for row in rows if row["request_time"] >= cutoff]
        if any(not isinstance(row.get("feed_id"), str) or not row["feed_id"] for row in retained):
            raise ValueError("网关用量记录缺少稳定标识")
        with self.connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            checkpoint = connection.execute(
                "SELECT cursor, last_source_row FROM gateway_usage_cursors WHERE source_id = ?", (source_id,)
            ).fetchone()
            current_cursor = checkpoint["cursor"] if checkpoint else None
            if current_cursor != previous_cursor or (not current_cursor and not replace):
                raise RuntimeError("网关用量同步游标已变化")
            last_source_row = checkpoint["last_source_row"] if checkpoint else connection.execute(
                "SELECT COALESCE(MAX(source_row), 0) FROM request_rows WHERE source_id = ?", (source_id,)
            ).fetchone()[0]

            before = connection.total_changes
            if replace:
                connection.execute("DELETE FROM request_rows WHERE source_id = ?", (source_id,))
            connection.executemany(
                "DELETE FROM request_rows WHERE source_id = ? AND feed_id = ?",
                ((source_id, identity) for identity in deleted),
            )
            if retained:
                fields = tuple(column for column in REQUEST_COLUMNS if column not in {"source_id", "source_row"})
                columns = ",".join((*REQUEST_COLUMNS, "feed_id"))
                placeholders = ",".join("?" for _ in range(len(REQUEST_COLUMNS) + 1))
                updates = ",".join(f"{column}=excluded.{column}" for column in fields)
                comparisons = [column for column in fields if column != "ingested_at"]
                old_values = ",".join(f"request_rows.{column}" for column in comparisons)
                new_values = ",".join(f"excluded.{column}" for column in comparisons)
                connection.executemany(
                    f"INSERT INTO request_rows ({columns}) VALUES ({placeholders}) "
                    f"ON CONFLICT(source_id, feed_id) WHERE feed_id IS NOT NULL DO UPDATE SET {updates} "
                    f"WHERE ({old_values}) IS NOT ({new_values})",
                    ((*_request_values(source_id, number, row, attempted_at), row["feed_id"])
                     for number, row in enumerate(retained, last_source_row + 1)),
                )
                last_source_row += len(retained)
            connection.execute(
                "DELETE FROM request_rows WHERE source_id = ? AND request_time < ?", (source_id, cutoff)
            )
            changed = connection.total_changes > before
            if changed:
                bounds = connection.execute(
                    """
                    SELECT MIN(request_time), MAX(request_time), COUNT(*)
                    FROM request_rows WHERE source_id = ?
                    """,
                    (source_id,),
                ).fetchone()
                connection.execute(
                    "UPDATE sources SET snapshot_start = ?, snapshot_end = ?, row_count = ? WHERE source_id = ?",
                    (*bounds, source_id),
                )
            connection.execute(
                "UPDATE sources SET last_attempt = ?, last_success = ?, error = NULL WHERE source_id = ?",
                (attempted_at, attempted_at, source_id),
            )
            # The last_success trigger invalidates the previous checkpoint inside this transaction.
            connection.execute(
                "INSERT INTO gateway_usage_cursors (source_id, cursor, last_source_row) VALUES (?, ?, ?)",
                (source_id, next_cursor, last_source_row),
            )
        return changed

    def record_failure(self, source_id: str, attempted_at: str, error: str) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE sources SET last_attempt = ?, error = ? WHERE source_id = ?",
                (attempted_at, sanitize_error(error), source_id),
            )
            connection.commit()

    def source_status(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT source_id, label, last_attempt, last_success,
                       snapshot_start, snapshot_end, row_count, error
                FROM sources ORDER BY source_id
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def range_start(self, range_name: str, now: Optional[datetime] = None) -> str:
        current = now or datetime.now(UTC)
        if range_name == "today":
            local_now = current.astimezone(self.tz)
            start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            return utc_iso(start.astimezone(UTC))
        days = {"24h": 1, "7d": 7, "30d": 30}.get(range_name, 1)
        return utc_iso(current.astimezone(UTC) - timedelta(days=days))

    def _where(
        self,
        range_name: str | None,
        person_id: str | tuple[str, ...] = "",
        source_id: str = "",
        result: str = "",
    ) -> tuple[str, list[Any]]:
        clauses = []
        params: list[Any] = []
        if range_name is not None:
            clauses.append("request_time >= ?")
            params.append(self.range_start(range_name))
        if self.source_ids is not None:
            # Removed sources can still have saved snapshots in the database.
            clauses.append("source_id IN (" + ",".join("?" for _ in self.source_ids) + ")")
            params.extend(self.source_ids)
        if person_id == "unassigned":
            clauses.append("person_id IS NULL")
        elif isinstance(person_id, tuple):
            clauses.append("person_id IN (" + ",".join("?" for _ in person_id) + ")")
            params.extend(person_id)
        elif person_id:
            clauses.append("person_id = ?")
            params.append(person_id)
        if source_id:
            clauses.append("source_id = ?")
            params.append(source_id)
        if result:
            clauses.append("result = ?")
            params.append(result)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), params

    def latest_request_times(
        self, person_ids: tuple[str, ...], *, gpt_only_people: set[str] | None = None,
    ) -> dict[str, str]:
        latest: dict[str, str] = {}
        for (person_id, _), request_time in self.latest_device_request_times(
            person_ids, gpt_only_people=gpt_only_people
        ).items():
            latest[person_id] = max(latest.get(person_id, ""), request_time)
        return latest

    def latest_device_request_times(
        self, person_ids: tuple[str, ...], *, gpt_only_people: set[str] | None = None,
    ) -> dict[tuple[str, str], str]:
        if not person_ids:
            return {}
        where, params = self._where(None, person_ids)
        with self.connect() as connection:
            if gpt_only_people:
                connection.create_function("is_gpt_model", 1, is_gpt_model, deterministic=True)
                placeholders = ",".join("?" for _ in gpt_only_people)
                where += (
                    f" AND (person_id NOT IN ({placeholders})"
                    " OR is_gpt_model(COALESCE(NULLIF(model, ''), requested_model)))"
                )
                params.extend(sorted(gpt_only_people))
            rows = connection.execute(
                "SELECT person_id, COALESCE(NULLIF(client_os, ''), 'unknown') AS device_os,"
                " MAX(request_time) FROM request_rows"
                + where + " GROUP BY person_id, device_os",
                params,
            ).fetchall()
        return {(person_id, device_os): request_time for person_id, device_os, request_time in rows}

    def query_requests(
        self,
        range_name: str,
        person_id: str | tuple[str, ...] = "",
        source_id: str = "",
        result: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        where, params = self._where(range_name, person_id, source_id, result)
        safe_size = min(max(int(page_size), 1), 200)
        safe_page = max(int(page), 1)
        offset = (safe_page - 1) * safe_size
        with self.connect() as connection:
            total = connection.execute(
                "SELECT COUNT(*) FROM request_rows" + where, params
            ).fetchone()[0]
            rows = connection.execute(
                "SELECT * FROM request_rows"
                + where
                + " ORDER BY request_time DESC, source_id, source_row DESC LIMIT ? OFFSET ?",
                params + [safe_size, offset],
            ).fetchall()
        return {
            "rows": [self._public_row(dict(row)) for row in rows],
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
            "pages": max(1, (total + safe_size - 1) // safe_size),
        }

    def all_filtered(
        self,
        range_name: str,
        person_id: str | tuple[str, ...] = "",
        source_id: str = "",
        result: str = "",
    ) -> list[dict[str, Any]]:
        where, params = self._where(range_name, person_id, source_id, result)
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM request_rows"
                + where
                + " ORDER BY request_time DESC, source_id, source_row DESC",
                params,
            ).fetchall()
        return [self._public_row(dict(row)) for row in rows]

    def request_detail(self, source_id: str, source_row: int) -> Optional[dict[str, Any]]:
        if self.source_ids is not None and source_id not in self.source_ids:
            return None
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM request_rows
                WHERE source_id = ? AND source_row = ?
                """,
                (source_id, source_row),
            ).fetchone()
            if row and row["route_id"]:
                candidates = connection.execute(
                    "SELECT request_time, timing_json FROM route_timings WHERE source_id=? AND route_id=? ORDER BY recorded_at DESC",
                    (source_id, row["route_id"]),
                ).fetchall()
                for candidate in candidates:
                    try:
                        request_time = datetime.fromisoformat(row["request_time"].replace("Z", "+00:00"))
                        trace_value = re.sub(r"(\.\d{6})\d+", r"\1", candidate["request_time"])
                        trace_time = datetime.fromisoformat(trace_value.replace("Z", "+00:00"))
                        if abs((request_time - trace_time).total_seconds()) <= 30:
                            result = self._public_row(dict(row))
                            result["route_timing"] = json.loads(candidate["timing_json"])
                            return result
                    except (ValueError, TypeError):
                        continue
        result = self._public_row(dict(row)) if row else None
        if result is not None:
            result["route_timing"] = None
        return result

    def summary(
        self,
        people: list[dict[str, Any]],
        range_name: str,
        person_id: str | tuple[str, ...] = "",
        source_id: str = "",
        result: str = "",
        *,
        gpt_only_people: set[str] | None = None,
    ) -> dict[str, Any]:
        where, params = self._where(range_name, person_id, source_id, result)
        columns = ("person_id, client_os, result, model, requested_model, provider, source_id, request_time, "
                   "is_image, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, "
                   "cache_write_5m_tokens, cache_write_1h_tokens, cache_write_30m_tokens, cache_write_12h_tokens, "
                   "reasoning_tokens, duration_ms, cost_usd")
        with self.connect() as connection:
            rows = connection.execute("SELECT " + columns + " FROM request_rows" + where, params).fetchall()
        metrics = {person["id"]: self._empty_metrics() for person in people}
        metrics["unassigned"] = self._empty_metrics()
        total = self._empty_metrics()
        trend: dict[str, dict[str, Any]] = {}
        by_source: dict[str, dict[str, Any]] = defaultdict(self._empty_metrics)
        by_machine: dict[tuple[str, str], dict[str, Any]] = defaultdict(
            self._empty_metrics
        )
        by_machine_model: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        by_model: dict[str, int] = defaultdict(int)
        local_days = {}

        for entry in rows:
            row = dict(entry)
            model_name = row["model"] or row["requested_model"] or "未知"
            if (
                gpt_only_people and row.get("person_id") in gpt_only_people
                and not is_gpt_model(model_name)
            ):
                continue
            bucket = metrics.get(row.get("person_id") or "unassigned", metrics["unassigned"])
            self._add_metrics(bucket, row)
            self._add_metrics(total, row)
            self._add_metrics(by_source[row["source_id"]], row)
            machine_key = (row.get("person_id") or "unassigned", row.get("client_os") or "unknown")
            self._add_metrics(by_machine[machine_key], row)
            model_key = (machine_key[0], machine_key[1], row.get("provider") or "", model_name)
            model_bucket = by_machine_model.get(model_key)
            if model_bucket is None:
                model_bucket = self._empty_model_metrics(model_name, row["provider"] or "")
                by_machine_model[model_key] = model_bucket
            self._add_model_metrics(model_bucket, row)
            by_model[model_name] += 1
            hour = row["request_time"][:13]
            day = local_days.get(hour)
            if day is None:
                day = self._local_day(row["request_time"])
                local_days[hour] = day
            if day not in trend:
                trend[day] = dict(date=day, success=0, failed=0, canceled=0, unknown=0)
            trend[day][row["result"]] += 1

        for bucket in [
            *metrics.values(),
            total,
            *by_source.values(),
            *by_machine.values(),
        ]:
            bucket["success_rate"] = self._success_rate(bucket)

        trend_rows = self._trend_with_empty_days(range_name, trend)
        machines = []
        for (person_machine_id, client_os), machine_metrics in by_machine.items():
            models = [
                model
                for (person_model_id, model_client_os, _, _), model in by_machine_model.items()
                if person_model_id == person_machine_id and model_client_os == client_os
            ]
            models.sort(
                key=lambda model: (
                    -(
                        model["input_tokens"]
                        + model["output_tokens"]
                        + model["cache_read_tokens"]
                        + model["cache_write_tokens"]
                    ),
                    model["model"],
                )
            )
            machine_costs: dict[str, float] = {}
            for model in models:
                for currency, amount in model["costs"].items():
                    machine_costs[currency] = round(
                        machine_costs.get(currency, 0) + amount,
                        10,
                    )
            machine_metrics["models"] = models
            machine_metrics["costs"] = machine_costs
            machine_metrics["costs_max"] = {
                "USD": round(sum(model["costs_max"].get("USD", 0) for model in models), 10)
            } if machine_costs else {}
            machine_metrics["uncertain_price_requests"] = sum(model["uncertain_price_requests"] for model in models)
            machines.append(
                {
                    "person_id": person_machine_id,
                    "client_os": client_os,
                    **machine_metrics,
                }
            )
        return {
            "totals": total,
            "people": metrics,
            "sources": dict(by_source),
            "machines": machines,
            "trend": trend_rows,
            "models": [
                {"model": model, "requests": count}
                for model, count in sorted(by_model.items(), key=lambda item: (-item[1], item[0]))[:8]
            ],
        }

    def export_csv(
        self,
        range_name: str,
        person_id: str | tuple[str, ...] = "",
        source_id: str = "",
        result: str = "",
    ) -> str:
        rows = self.all_filtered(range_name, person_id, source_id, result)
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "时间",
                "人员",
                "客户端系统",
                "工位机系统",
                "请求模型",
                "实际模型",
                "回答账号",
                "结果",
                "HTTP 状态",
                "耗时 ms",
                "输入 Token",
                "输出 Token",
                "缓存读取 Token",
                "日志估算金额 USD",
                "GPT 标准价下限 USD",
                "GPT 标准价上限 USD",
                "GPT 计价说明",
                "错误类型",
                "错误信息",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    self._csv_safe(row.get("request_time")),
                    self._csv_safe(row.get("person_name")),
                    self._csv_safe(row.get("client_os")),
                    self._csv_safe(row.get("source_id")),
                    self._csv_safe(row.get("requested_model")),
                    self._csv_safe(row.get("served_model") or row.get("requested_model")),
                    self._csv_safe(row.get("provider_account")),
                    self._csv_safe(row.get("result")),
                    self._csv_safe(row.get("http_status")),
                    self._csv_safe(row.get("duration_ms")),
                    self._csv_safe(row.get("input_tokens")),
                    self._csv_safe(row.get("output_tokens")),
                    self._csv_safe(row.get("cache_read_tokens")),
                    self._csv_safe(row.get("cost_usd")),
                    row["pricing"].get("amount_min"),
                    row["pricing"].get("amount_max"),
                    self._csv_safe(row["pricing"].get("reason") or "已按官方标准价计算"),
                    self._csv_safe(row.get("error_type")),
                    self._csv_safe(row.get("error_message")),
                ]
            )
        return "\ufeff" + output.getvalue()

    def _public_row(self, row: dict[str, Any]) -> dict[str, Any]:
        row.pop("feed_id", None)
        row["pricing"] = calculate_cost(row)
        row["served_model"] = row.pop("model", None)
        row["error"] = None if row.get("error") is None else bool(row["error"])
        row["rejected"] = None if row.get("rejected") is None else bool(row["rejected"])
        row["handed_on"] = None if row.get("handed_on") is None else bool(row["handed_on"])
        row["is_image"] = bool(row.get("is_image"))
        return row

    def _empty_metrics(self) -> dict[str, Any]:
        return {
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
            "estimated_cost_usd": 0.0,
            "cost_records": 0,
            "costs": {},
            "last_request_at": None,
        }

    def _empty_model_metrics(self, model: str, provider: str) -> dict[str, Any]:
        return {
            "model": model,
            "provider": provider or "未知",
            "requests": 0,
            "image_requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cache_write_5m_tokens": 0,
            "cache_write_1h_tokens": 0,
            "reasoning_tokens": 0,
            "priced_requests": 0,
            "unpriced_requests": 0,
            "costs": {},
            "costs_max": {},
            "uncertain_price_requests": 0,
            "pricing_sources": [],
            "pricing_reasons": [],
            "last_request_at": None,
        }

    def _add_metrics(self, bucket: dict[str, Any], row: dict[str, Any]) -> None:
        bucket["requests"] += 1
        bucket[row["result"]] += 1
        bucket["image_requests"] += int(row.get("is_image") or 0)
        for field in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "cache_write_5m_tokens",
            "cache_write_1h_tokens",
            "reasoning_tokens",
        ):
            bucket[field] += int(row.get(field) or 0)
        if row.get("duration_ms") is not None:
            bucket["duration_ms_total"] += int(row["duration_ms"])
            bucket["duration_count"] += 1
        if row.get("cost_usd") is not None:
            bucket["estimated_cost_usd"] += float(row["cost_usd"])
            bucket["cost_records"] += 1
        current = row.get("request_time")
        if current and (not bucket["last_request_at"] or current > bucket["last_request_at"]):
            bucket["last_request_at"] = current

    def _add_model_metrics(self, bucket: dict[str, Any], row: dict[str, Any]) -> None:
        bucket["requests"] += 1
        bucket["image_requests"] += int(row.get("is_image") or 0)
        for field in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "cache_write_5m_tokens",
            "cache_write_1h_tokens",
            "reasoning_tokens",
        ):
            bucket[field] += int(row.get(field) or 0)
        pricing = calculate_cost(row)
        if pricing["available"]:
            bucket["priced_requests"] += 1
            currency = pricing["currency"]
            bucket["costs"][currency] = round(
                bucket["costs"].get(currency, 0) + pricing["amount"],
                10,
            )
            bucket["costs_max"][currency] = round(
                bucket["costs_max"].get(currency, 0) + pricing["amount_max"], 10
            )
            if not pricing["exact"]:
                bucket["uncertain_price_requests"] += 1
                if pricing["reason"] not in bucket["pricing_reasons"]:
                    bucket["pricing_reasons"].append(pricing["reason"])
            if pricing["source"] not in bucket["pricing_sources"]:
                bucket["pricing_sources"].append(pricing["source"])
        else:
            bucket["unpriced_requests"] += 1
            reason = pricing["reason"]
            if reason not in bucket["pricing_reasons"]:
                bucket["pricing_reasons"].append(reason)
        current = row.get("request_time")
        if current and (not bucket["last_request_at"] or current > bucket["last_request_at"]):
            bucket["last_request_at"] = current

    def _success_rate(self, bucket: dict[str, Any]) -> Optional[float]:
        denominator = bucket["success"] + bucket["failed"]
        if denominator == 0:
            return None
        return round(bucket["success"] / denominator * 100, 1)

    def _local_day(self, request_time: str) -> str:
        parsed = datetime.fromisoformat(request_time.replace("Z", "+00:00"))
        return parsed.astimezone(self.tz).date().isoformat()

    def _trend_with_empty_days(
        self,
        range_name: str,
        trend: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        today = datetime.now(self.tz).date()
        days = 1 if range_name in {"24h", "today"} else (7 if range_name == "7d" else 30)
        day_count = days
        result = []
        for offset in range(day_count - 1, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            result.append(
                trend.get(
                    day,
                    {
                        "date": day,
                        "success": 0,
                        "failed": 0,
                        "canceled": 0,
                        "unknown": 0,
                    },
                )
            )
        return result

    def _csv_safe(self, value: Any) -> str:
        if value is None:
            return ""
        text = str(value)
        if text.startswith(("=", "+", "-", "@", "\t", "\r")):
            return "'" + text
        return text


def find_csv_header(lines: list[str]) -> int:
    for index, line in enumerate(lines):
        if line.startswith("time,agent,requested_model,"):
            return index
    raise ValueError("Magpie 输出中未找到 usage CSV 表头")


def parse_usage_csv(raw: bytes) -> list[dict[str, str]]:
    if not raw.strip():
        raise ValueError("Magpie usage 返回了空输出")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030")
    lines = text.splitlines()
    header_index = find_csv_header(lines)
    reader = csv.DictReader(lines[header_index:])
    required = {
        "time",
        "agent",
        "requested_model",
        "provider",
        "model",
        "status",
        "error",
        "caller_key_id",
        "caller_key_name",
    }
    missing = required.difference(reader.fieldnames or [])
    if missing:
        raise ValueError("Magpie usage CSV 缺少字段: " + ", ".join(sorted(missing)))
    return [dict(row) for row in reader]
