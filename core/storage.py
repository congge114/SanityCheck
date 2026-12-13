from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from core.models import (
    AgentId,
    DataSourceType, DiagnosticRunRecord, IPType, NetworkProbeReport, SnifferMetricEvent,
    SuiteMetadata, utc_now,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS diagnostic_runs (
    run_id TEXT PRIMARY KEY, status TEXT, started_at TEXT, completed_at TEXT,
    suite_id TEXT, tier TEXT, codex_model TEXT, sanity_score REAL, ip_score REAL,
    bench_score REAL, latency_score REAL, median_case_duration_ms REAL,
    attribution_code TEXT, payload_json TEXT
);
CREATE TABLE IF NOT EXISTS case_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, case_id TEXT, title TEXT,
    category TEXT, status TEXT, score REAL, duration_ms REAL, total_tokens INTEGER,
    validators_json TEXT,
    FOREIGN KEY (run_id) REFERENCES diagnostic_runs(run_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS ip_probes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, probed_at TEXT, ip TEXT, purity_score REAL,
    fraud_score REAL, data_source TEXT, proxy_effective INTEGER, gateway_status TEXT,
    payload_json TEXT
);
CREATE TABLE IF NOT EXISTS sniffer_events (
    event_id TEXT PRIMARY KEY, timestamp TEXT, mode TEXT, path TEXT,
    requested_model TEXT, echoed_model TEXT, http_status INTEGER, ttft_ms REAL,
    thinking_duration_ms REAL, total_duration_ms REAL, stream_chunks INTEGER,
    upstream_cf_ray TEXT, anomaly_flags_json TEXT
);
CREATE TABLE IF NOT EXISTS custom_suites (
    suite_id TEXT PRIMARY KEY, name TEXT, file_path TEXT, created_at TEXT,
    updated_at TEXT, metadata_json TEXT
);
CREATE INDEX IF NOT EXISTS case_results_run_idx ON case_results(run_id);
CREATE INDEX IF NOT EXISTS diagnostic_runs_tier_idx ON diagnostic_runs(tier, started_at);
CREATE INDEX IF NOT EXISTS sniffer_timestamp_idx ON sniffer_events(timestamp, event_id);
"""

_INIT_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, weakref.WeakValueDictionary[str, asyncio.Lock]
] = weakref.WeakKeyDictionary()
_INIT_MAX_ATTEMPTS = 20


def _init_lock(path: Path) -> asyncio.Lock:
    key = os.path.normcase(str(path.resolve()))
    loop = asyncio.get_running_loop()
    loop_locks = _INIT_LOCKS.get(loop)
    if loop_locks is None:
        loop_locks = weakref.WeakValueDictionary()
        _INIT_LOCKS[loop] = loop_locks
    lock = loop_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        loop_locks[key] = lock
    return lock


def _is_sqlite_busy(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    value = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return value.isoformat(timespec="microseconds")


class CorruptRunError(ValueError):
    """A saved diagnostic record cannot be decoded."""


def _parse_run_payload(payload_json: str) -> DiagnosticRunRecord:
    payload = json.loads(payload_json)
    if "score_result" in payload and (report := payload.get("network_report")) is not None:
        # Phase 1 persisted these values before the network enums were finalized.
        ip = report["ippure"]
        legacy_ip_types = {
            "residential": IPType.RESIDENTIAL_ISP.value,
            "datacenter": IPType.DATACENTER_IDC.value,
        }
        if ip.get("ip_type") in legacy_ip_types:
            ip["ip_type"] = legacy_ip_types[ip["ip_type"]]
        if ip.get("data_source") == "ippure":
            ip["data_source"] = DataSourceType.IPPURE_API.value
        if report.get("ip_composite_score") is None:
            report["ip_composite_score"] = 0.0
    return DiagnosticRunRecord.model_validate(payload)


class StorageManager:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        async with aiosqlite.connect(self.db_path, timeout=10) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA busy_timeout=10000")
            await db.execute("PRAGMA foreign_keys=ON")
            yield db

    async def init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with _init_lock(self.db_path):
            delay = 0.02
            for attempt in range(1, _INIT_MAX_ATTEMPTS + 1):
                try:
                    async with self._connect() as db:
                        async with db.execute("PRAGMA journal_mode") as query:
                            row = await query.fetchone()
                        if not row or str(row[0]).lower() != "wal":
                            await db.execute("PRAGMA journal_mode=WAL")
                        await db.executescript(_SCHEMA)
                        await self._apply_migrations(db)
                    return
                except sqlite3.OperationalError as exc:
                    if not _is_sqlite_busy(exc) or attempt == _INIT_MAX_ATTEMPTS:
                        raise
                    await asyncio.sleep(delay)
                    delay = min(delay * 1.5, 0.25)

    @staticmethod
    async def _apply_migrations(db: aiosqlite.Connection) -> None:
        # Lock before checking the schema so concurrent startups cannot add the same column.
        await db.execute("BEGIN IMMEDIATE")
        additions = {
            "ip_probes": {
                "routing_consistency_status": "TEXT", "auth_gateway_status": "TEXT",
            },
            "diagnostic_runs": {
                "agent_id": "TEXT DEFAULT 'codex'",
                "seed": "INTEGER",
                "reasoning_effort": "TEXT", "total_reasoning_tokens": "INTEGER DEFAULT 0",
                "median_reasoning_duration_ms": "REAL", "reasoning_bypass_count": "INTEGER DEFAULT 0",
                "standard_label": "TEXT", "dimensions_json": "TEXT",
                "effort_gradient_status": "TEXT",
                "tokenizer_status": "TEXT",
            },
            "case_results": {
                "reasoning_tokens": "INTEGER DEFAULT 0", "reasoning_duration_ms": "REAL DEFAULT 0",
                "reasoning_chars": "INTEGER DEFAULT 0", "reasoning_bypass_warning": "INTEGER DEFAULT 0",
            },
        }
        for table, fields in additions.items():
            columns = {row["name"] for row in await db.execute_fetchall(f"PRAGMA table_info({table})")}
            for column, definition in fields.items():
                if column not in columns:
                    await db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        await db.commit()

    async def save_run(self, record: DiagnosticRunRecord) -> None:
        benchmark = record.benchmark_report
        scores = record.sanity_result
        values = {
            "run_id": record.run_id,
            "agent_id": record.agent_id,
            "seed": record.seed,
            "status": record.status,
            "started_at": _timestamp(record.started_at),
            "completed_at": _timestamp(record.completed_at),
            "suite_id": record.suite_id,
            "tier": record.tier,
            "codex_model": record.codex_model,
            "sanity_score": scores.sanity_score if scores else None,
            "ip_score": scores.ip_component if scores else None,
            "bench_score": scores.benchmark_component if scores else None,
            "latency_score": scores.latency_component if scores else None,
            "median_case_duration_ms": None,
            "attribution_code": scores.attribution_code.value if scores else None,
            "payload_json": record.model_dump_json(),
            "reasoning_effort": None,
            "total_reasoning_tokens": 0,
            "median_reasoning_duration_ms": None,
            "reasoning_bypass_count": 0,
            "standard_label": scores.applied_standard.label if scores and scores.applied_standard else None,
            "effort_gradient_status": record.effort_gradient.gradient_status if record.effort_gradient else None,
            "dimensions_json": json.dumps([dimension.model_dump(mode="json") for dimension in scores.dimensions],
                                          ensure_ascii=False) if scores else None,
        }
        if benchmark is not None:
            values.update(
                suite_id=record.suite_id if record.suite_id is not None else benchmark.suite_id,
                codex_model=record.codex_model if record.codex_model is not None else benchmark.codex_model,
                bench_score=benchmark.weighted_score,
                median_case_duration_ms=benchmark.median_case_duration_ms,
                reasoning_effort=benchmark.reasoning_effort,
                total_reasoning_tokens=benchmark.total_reasoning_tokens,
                median_reasoning_duration_ms=benchmark.median_reasoning_duration_ms
                if "median_reasoning_duration_ms" in benchmark.model_fields_set else None,
                reasoning_bypass_count=len(benchmark.reasoning_bypass_cases),
            )
        cases = benchmark.case_results if benchmark else []
        async with self._connect() as db:
            await db.execute("""
                INSERT INTO diagnostic_runs (
                    run_id, status, started_at, completed_at, suite_id, tier, codex_model,
                    sanity_score, ip_score, bench_score, latency_score, median_case_duration_ms,
                    attribution_code, payload_json, reasoning_effort, total_reasoning_tokens,
                    median_reasoning_duration_ms, reasoning_bypass_count, agent_id, seed,
                    standard_label, dimensions_json, effort_gradient_status
                ) VALUES (
                    :run_id, :status, :started_at, :completed_at, :suite_id, :tier, :codex_model,
                    :sanity_score, :ip_score, :bench_score, :latency_score, :median_case_duration_ms,
                    :attribution_code, :payload_json, :reasoning_effort, :total_reasoning_tokens,
                    :median_reasoning_duration_ms, :reasoning_bypass_count, :agent_id, :seed,
                    :standard_label, :dimensions_json, :effort_gradient_status
                )
                ON CONFLICT(run_id) DO UPDATE SET
                    status=excluded.status, started_at=excluded.started_at,
                    completed_at=excluded.completed_at, suite_id=excluded.suite_id,
                    tier=excluded.tier, codex_model=excluded.codex_model,
                    sanity_score=excluded.sanity_score, ip_score=excluded.ip_score,
                    bench_score=excluded.bench_score, latency_score=excluded.latency_score,
                    median_case_duration_ms=excluded.median_case_duration_ms,
                    attribution_code=excluded.attribution_code, payload_json=excluded.payload_json,
                    reasoning_effort=excluded.reasoning_effort, total_reasoning_tokens=excluded.total_reasoning_tokens,
                    median_reasoning_duration_ms=excluded.median_reasoning_duration_ms,
                    reasoning_bypass_count=excluded.reasoning_bypass_count, agent_id=excluded.agent_id,
                    seed=excluded.seed, standard_label=excluded.standard_label,
                    dimensions_json=excluded.dimensions_json, effort_gradient_status=excluded.effort_gradient_status
            """, values)
            columns = await db.execute_fetchall("PRAGMA table_info(diagnostic_runs)")
            if any(row["name"] == "tokenizer_status" for row in columns):
                await db.execute(
                    "UPDATE diagnostic_runs SET tokenizer_status = ? WHERE run_id = ?",
                    (record.tokenizer_report.status if record.tokenizer_report else None, record.run_id),
                )
            await db.execute("DELETE FROM case_results WHERE run_id = ?", (record.run_id,))
            await db.executemany("""
                INSERT INTO case_results (
                    run_id, case_id, title, category, status, score,
                    duration_ms, total_tokens, validators_json, reasoning_tokens,
                    reasoning_duration_ms, reasoning_chars, reasoning_bypass_warning
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (record.run_id, case.case_id, case.title, case.category, case.status, case.score,
                 case.duration_ms, case.input_tokens + case.output_tokens,
                 json.dumps([entry.model_dump(mode="json") for entry in case.validator_results]),
                 case.reasoning_tokens, case.reasoning_duration_ms, case.reasoning_chars,
                 case.reasoning_bypass_warning)
                for case in cases
            ])
            await db.commit()

    async def get_run(self, run_id: str) -> DiagnosticRunRecord | None:
        async with self._connect() as db:
            async with db.execute(
                "SELECT payload_json FROM diagnostic_runs WHERE run_id = ?", (run_id,)
            ) as query:
                row = await query.fetchone()
        if row is None:
            return None
        return _parse_run_payload(row[0])

    async def get_runs(self, run_ids: list[str]) -> list[DiagnosticRunRecord | None]:
        if not run_ids:
            return []
        unique_ids = list(dict.fromkeys(run_ids))
        raw_by_id = {}
        # Keep one read snapshot across chunks, even with SQLite's older 999-variable limit.
        async with self._connect() as db:
            await db.execute("BEGIN")
            for offset in range(0, len(unique_ids), 999):
                chunk = unique_ids[offset:offset + 999]
                placeholders = ", ".join("?" for _ in chunk)
                rows = await db.execute_fetchall(
                    f"SELECT run_id, payload_json FROM diagnostic_runs WHERE run_id IN ({placeholders})",
                    chunk,
                )
                raw_by_id.update((row["run_id"], row["payload_json"]) for row in rows)
        if not raw_by_id:
            return [None for _ in run_ids]

        def _parse_batch() -> list[DiagnosticRunRecord | None]:
            parsed = {}
            for run_id, payload_json in raw_by_id.items():
                try:
                    parsed[run_id] = _parse_run_payload(payload_json)
                except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
                    raise CorruptRunError("Invalid diagnostic run payload") from exc
            return [parsed.get(run_id) for run_id in run_ids]

        return await asyncio.to_thread(_parse_batch)

    async def list_runs(
        self, tier: str | None = None, limit: int = 30, offset: int = 0, model: str | None = None,
        agent_id: AgentId | None = None, *, codex_model: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        filters = [(column, value) for column, value in (
            ("tier", tier), ("codex_model", model if model is not None else codex_model), ("agent_id", agent_id),
        )
                   if value is not None]
        where = "WHERE " + " AND ".join(f"{column} = ?" for column, _ in filters) if filters else ""
        params = tuple(value for _, value in filters)
        async with self._connect() as db:
            await db.execute("BEGIN")
            async with db.execute(f"SELECT COUNT(*) FROM diagnostic_runs {where}", params) as query:
                total = (await query.fetchone())[0]
            rows = await db.execute_fetchall(f"""
                SELECT run_id, status, started_at, completed_at, suite_id, tier, codex_model,
                       sanity_score, ip_score, bench_score, latency_score, median_case_duration_ms,
                       attribution_code, agent_id, seed
                FROM diagnostic_runs {where}
                ORDER BY started_at DESC, run_id DESC LIMIT ? OFFSET ?
            """, (*params, max(0, limit), max(0, offset)))
        return [dict(row) for row in rows], total

    async def get_baseline_samples(
        self, tier: str, codex_model: str | None = None, limit: int = 10, agent_id: AgentId = "codex",
        reasoning_effort: str | None = None,
    ) -> list[dict[str, float]]:
        model_filter = "AND codex_model = ?" if codex_model is not None else ""
        params = (tier, agent_id, codex_model) if codex_model is not None else (tier, agent_id)
        effort = (reasoning_effort or "").strip().lower()
        effort_filter = "AND LOWER(COALESCE(reasoning_effort, '')) = ?" if effort else ""
        if effort:
            params += (effort,)
        async with self._connect() as db:
            rows = await db.execute_fetchall(f"""
                SELECT bench_score, median_case_duration_ms, median_reasoning_duration_ms
                FROM diagnostic_runs
                WHERE tier = ? AND agent_id = ? AND status = 'completed' AND bench_score >= 50
                    {model_filter} {effort_filter}
                    AND NOT EXISTS (
                        SELECT 1 FROM case_results WHERE case_results.run_id = diagnostic_runs.run_id
                            AND case_results.status IN ('timeout', 'error')
                    )
                ORDER BY COALESCE(completed_at, started_at) DESC, run_id DESC LIMIT ?
            """, (*params, max(0, limit)))
        return [{key: float(value) for key, value in dict(row).items() if value is not None}
                for row in rows]

    async def get_recent_completed_runs(
        self, limit: int = 5, codex_model: str | None = None, agent_id: AgentId = "codex",
    ) -> list[dict[str, Any]]:
        model_filter = "AND codex_model = ?" if codex_model is not None else ""
        params = (agent_id, codex_model) if codex_model is not None else (agent_id,)
        async with self._connect() as db:
            rows = await db.execute_fetchall(f"""
                SELECT bench_score, ip_score, completed_at, (
                    SELECT COUNT(*) FROM case_results WHERE case_results.run_id = diagnostic_runs.run_id
                        AND case_results.status = 'timeout'
                ) AS timeout_cases, (
                    SELECT COUNT(*) FROM case_results WHERE case_results.run_id = diagnostic_runs.run_id
                        AND case_results.status = 'error'
                ) AS error_cases FROM diagnostic_runs
                WHERE status = 'completed' AND agent_id = ? {model_filter}
                ORDER BY COALESCE(completed_at, started_at) DESC, run_id DESC LIMIT ?
            """, (*params, max(0, limit)))
        return [dict(row) for row in rows]

    async def save_ip_probe(self, report: NetworkProbeReport) -> None:
        ip = report.ippure
        routing_status = report.domain_routing.status.value if report.domain_routing is not None else None
        auth_status = report.auth_gateway.status.value if report.auth_gateway is not None else None
        async with self._connect() as db:
            await db.execute("""
                INSERT INTO ip_probes (
                    probed_at, ip, purity_score, fraud_score, data_source,
                    proxy_effective, gateway_status, payload_json,
                    routing_consistency_status, auth_gateway_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (_timestamp(report.probed_at), ip.ip, ip.purity_score, ip.fraud_score,
                  ip.data_source.value, report.dual_channel.proxy_effective,
                  report.scoring_gateway.status.value, report.model_dump_json(), routing_status, auth_status))
            await db.commit()

    async def save_sniffer_event(self, event: SnifferMetricEvent) -> None:
        data = event.model_dump(mode="json", exclude={"anomaly_flags"})
        data.update(timestamp=_timestamp(event.timestamp), anomaly_flags_json=json.dumps(event.anomaly_flags))
        async with self._connect() as db:
            await db.execute("""
                INSERT OR REPLACE INTO sniffer_events (
                    event_id, timestamp, mode, path, requested_model, echoed_model, http_status,
                    ttft_ms, thinking_duration_ms, total_duration_ms, stream_chunks, upstream_cf_ray,
                    anomaly_flags_json
                ) VALUES (
                    :event_id, :timestamp, :mode, :path, :requested_model, :echoed_model, :http_status,
                    :ttft_ms, :thinking_duration_ms, :total_duration_ms, :stream_chunks, :upstream_cf_ray,
                    :anomaly_flags_json
                )
            """, data)
            await db.execute("""
                DELETE FROM sniffer_events WHERE event_id IN (
                    SELECT event_id FROM sniffer_events
                    ORDER BY timestamp DESC, event_id DESC LIMIT -1 OFFSET 2000
                )
            """)
            await db.commit()

    async def list_sniffer_events(self, limit: int = 50) -> list[SnifferMetricEvent]:
        async with self._connect() as db:
            rows = await db.execute_fetchall("""
                SELECT * FROM sniffer_events ORDER BY timestamp DESC, event_id DESC LIMIT ?
            """, (max(0, limit),))
        events = []
        for row in rows:
            data = dict(row)
            data["anomaly_flags"] = json.loads(data.pop("anomaly_flags_json"))
            events.append(SnifferMetricEvent.model_validate(data))
        return events

    async def upsert_custom_suite_meta(
        self, suite_id: str, name: str, file_path: Path, metadata: SuiteMetadata | dict[str, Any]
    ) -> None:
        timestamp = _timestamp(utc_now())
        metadata_json = metadata.model_dump_json() if isinstance(metadata, SuiteMetadata) else json.dumps(metadata)
        async with self._connect() as db:
            await db.execute("""
                INSERT INTO custom_suites (suite_id, name, file_path, created_at, updated_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(suite_id) DO UPDATE SET name=excluded.name, file_path=excluded.file_path,
                    updated_at=excluded.updated_at, metadata_json=excluded.metadata_json
            """, (suite_id, name, str(file_path), timestamp, timestamp, metadata_json))
            await db.commit()

    async def delete_custom_suite_meta(self, suite_id: str) -> None:
        async with self._connect() as db:
            await db.execute("DELETE FROM custom_suites WHERE suite_id = ?", (suite_id,))
            await db.commit()

    async def list_custom_suite_metas(self) -> list[dict[str, Any]]:
        async with self._connect() as db:
            rows = await db.execute_fetchall("""
                SELECT * FROM custom_suites ORDER BY updated_at DESC, suite_id DESC
            """)
        suites = []
        for row in rows:
            data = dict(row)
            data["metadata"] = json.loads(data.pop("metadata_json"))
            suites.append(data)
        return suites
