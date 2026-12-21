"""Repository for AI model runs, performance metrics, and routing governance."""

from __future__ import annotations

import json
import math
import sqlite3
import statistics
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from core.contracts import ModelRunRecord, utc_now_iso
from database.connection import DatabaseManager


class AIRunRepository:
    """Persists and queries AI model runs and routing versions/proposals."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    def record_run(self, record: ModelRunRecord) -> str:
        """Persist a single model invocation attempt into ai_model_runs."""
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_model_runs (
                    id, task_name, provider_id, model_id,
                    job_id, candidate_id, application_id, application_package_id,
                    prompt_version, routing_version,
                    started_at_utc, completed_at_utc, latency_ms,
                    input_tokens, output_tokens, total_tokens,
                    estimated_cost, actual_cost, cost_currency, cost_type,
                    status, retry_count, fallback_used, fallback_reason,
                    validation_score, validation_status, error_category,
                    request_correlation_id, created_at_utc
                ) VALUES (
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?
                );
                """,
                (
                    record.id,
                    record.task_name,
                    record.provider_id,
                    record.model_id,
                    record.job_id,
                    record.candidate_id,
                    record.application_id,
                    record.application_package_id,
                    record.prompt_version,
                    record.routing_version,
                    record.started_at_utc,
                    record.completed_at_utc,
                    record.latency_ms,
                    record.input_tokens,
                    record.output_tokens,
                    record.total_tokens,
                    record.estimated_cost,
                    record.actual_cost,
                    record.cost_currency,
                    record.cost_type.value,
                    record.status.value,
                    record.retry_count,
                    int(record.fallback_used),
                    record.fallback_reason,
                    record.validation_score,
                    record.validation_status,
                    record.error_category.value if record.error_category else None,
                    record.request_correlation_id,
                    record.created_at_utc,
                ),
            )
        return record.id

    def backfill_package_provenance(
        self,
        run_ids: Sequence[str],
        *,
        application_package_id: str,
        candidate_id: str | None = None,
    ) -> int:
        """Link previously recorded ai_model_runs rows to their saved application package."""
        cleaned = [str(rid).strip() for rid in run_ids if rid and str(rid).strip()]
        if not cleaned:
            return 0
        placeholders = ", ".join("?" for _ in cleaned)
        with self.db_manager.transaction() as conn:
            if candidate_id is not None and candidate_id.strip():
                cursor = conn.execute(
                    f"""
                    UPDATE ai_model_runs
                    SET application_package_id = ?,
                        candidate_id = COALESCE(candidate_id, ?)
                    WHERE id IN ({placeholders});
                    """,
                    (application_package_id, candidate_id.strip(), *cleaned),
                )
            else:
                cursor = conn.execute(
                    f"""
                    UPDATE ai_model_runs
                    SET application_package_id = ?
                    WHERE id IN ({placeholders});
                    """,
                    (application_package_id, *cleaned),
                )
            return int(cursor.rowcount)

    def get_runs_by_correlation(self, correlation_id: str) -> list[dict[str, Any]]:
        conn = self.db_manager.connect()
        rows = conn.execute(
            """
            SELECT * FROM ai_model_runs
            WHERE request_correlation_id = ?
            ORDER BY started_at_utc ASC, created_at_utc ASC;
            """,
            (correlation_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_runs(
        self,
        task_name: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if task_name:
            clauses.append("task_name = ?")
            params.append(task_name)
        if provider_id:
            clauses.append("provider_id = ?")
            params.append(provider_id)
        if model_id:
            clauses.append("model_id = ?")
            params.append(model_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        conn = self.db_manager.connect()
        rows = conn.execute(
            f"""
            SELECT * FROM ai_model_runs
            {where_sql}
            ORDER BY created_at_utc DESC
            LIMIT ?;
            """,
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def summarize_performance(self, task_name: str | None = None) -> list[dict[str, Any]]:
        """Aggregate quality, reliability, and efficiency metrics without inventing nulls."""
        conn = self.db_manager.connect()
        if task_name:
            rows = conn.execute(
                "SELECT * FROM ai_model_runs WHERE task_name = ?;",
                (task_name,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM ai_model_runs;").fetchall()

        grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for row in rows:
            item = dict(row)
            key = (item["task_name"], item["provider_id"], item["model_id"])
            grouped.setdefault(key, []).append(item)

        summaries: list[dict[str, Any]] = []
        for (task, provider, model), items in sorted(grouped.items()):
            total_runs = len(items)
            success_count = sum(
                1 for i in items if i["status"] in ("success", "fallback_success")
            )
            fallback_count = sum(1 for i in items if bool(i["fallback_used"]))
            failure_count = sum(1 for i in items if i["status"] == "failure")
            validation_failure_count = sum(
                1 for i in items if i["status"] == "validation_failure"
            )

            latencies = [i["latency_ms"] for i in items if i["latency_ms"] is not None]
            in_tokens = [i["input_tokens"] for i in items if i["input_tokens"] is not None]
            out_tokens = [i["output_tokens"] for i in items if i["output_tokens"] is not None]
            est_costs = [i["estimated_cost"] for i in items if i["estimated_cost"] is not None]
            val_scores = [i["validation_score"] for i in items if i["validation_score"] is not None]

            summaries.append(
                {
                    "task_name": task,
                    "provider_id": provider,
                    "model_id": model,
                    "total_runs": total_runs,
                    "success_count": success_count,
                    "fallback_count": fallback_count,
                    "failure_count": failure_count,
                    "validation_failure_count": validation_failure_count,
                    "success_rate": round(success_count / total_runs, 4),
                    "fallback_rate": round(fallback_count / total_runs, 4),
                    "avg_latency_ms": (
                        round(sum(latencies) / len(latencies), 2) if latencies else None
                    ),
                    "median_latency_ms": (
                        round(float(statistics.median(latencies)), 2) if latencies else None
                    ),
                    "avg_validation_score": (
                        round(sum(val_scores) / len(val_scores), 4) if val_scores else None
                    ),
                    "total_input_tokens": sum(in_tokens) if in_tokens else None,
                    "total_output_tokens": sum(out_tokens) if out_tokens else None,
                    "total_estimated_cost": round(sum(est_costs), 8) if est_costs else None,
                }
            )
        return summaries

    def save_routing_version(
        self,
        version: str,
        config_dict: dict[str, Any],
        approved_by: str | None = None,
        rollback_from_version: str | None = None,
    ) -> str:
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_routing_versions (
                    version, config_json, approved_by, rollback_from_version, created_at_utc
                ) VALUES (?, ?, ?, ?, ?);
                """,
                (
                    version,
                    json.dumps(config_dict, sort_keys=True),
                    approved_by,
                    rollback_from_version,
                    utc_now_iso(),
                ),
            )
        return version

    def get_routing_version(self, version: str) -> dict[str, Any] | None:
        conn = self.db_manager.connect()
        row = conn.execute(
            "SELECT * FROM ai_routing_versions WHERE version = ?;",
            (version,),
        ).fetchone()
        return dict(row) if row else None

    def get_routing_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        """Fetch a single routing proposal by ID."""
        conn = self.db_manager.connect()
        row = conn.execute(
            "SELECT * FROM ai_routing_proposals WHERE id = ?;",
            (proposal_id,),
        ).fetchone()
        return dict(row) if row else None

    def create_routing_proposal(
        self,
        task_name: str,
        current_routing_version: str,
        proposed_provider: str,
        proposed_model: str,
        rationale: str,
    ) -> str:
        """Create a pending routing proposal requiring explicit human approval."""
        proposal_id = f"prop_{uuid.uuid4().hex[:12]}"
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_routing_proposals (
                    id, task_name, current_routing_version,
                    proposed_provider, proposed_model, rationale,
                    status, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending_approval', ?);
                """,
                (
                    proposal_id,
                    task_name,
                    current_routing_version,
                    proposed_provider,
                    proposed_model,
                    rationale,
                    utc_now_iso(),
                ),
            )
        return proposal_id

    def approve_routing_proposal(
        self,
        proposal_id: str,
        approved_by: str,
        new_version: str,
        new_config_dict: dict[str, Any],
        *,
        seed_baseline: tuple[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Approve a pending routing proposal atomically and record rollback metadata."""
        actor = approved_by.strip()
        target_ver = new_version.strip()
        if not actor:
            raise ValueError("approved_by is required to approve a routing proposal")
        if not target_ver:
            raise ValueError("new_version is required to approve a routing proposal")

        if seed_baseline is not None and seed_baseline[0].strip() == target_ver:
            raise ValueError(f"Routing version already exists: {target_ver}")

        now = utc_now_iso()
        with self.db_manager.transaction() as tx:
            row = tx.execute(
                "SELECT * FROM ai_routing_proposals WHERE id = ?;",
                (proposal_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Routing proposal not found: {proposal_id}")
            if row["status"] != "pending_approval":
                raise ValueError(
                    f"Proposal {proposal_id} is not pending_approval (was {row['status']})"
                )

            existing = tx.execute(
                "SELECT 1 FROM ai_routing_versions WHERE version = ?;",
                (target_ver,),
            ).fetchone()
            if existing is not None:
                raise ValueError(f"Routing version already exists: {target_ver}")

            if seed_baseline is not None:
                base_ver = seed_baseline[0].strip()
                base_exists = tx.execute(
                    "SELECT 1 FROM ai_routing_versions WHERE version = ?;",
                    (base_ver,),
                ).fetchone()
                if base_exists is None:
                    tx.execute(
                        """
                        INSERT INTO ai_routing_versions (
                            version, config_json, approved_by, rollback_from_version, created_at_utc
                        ) VALUES (?, ?, 'baseline_yaml', NULL, ?);
                        """,
                        (base_ver, json.dumps(seed_baseline[1], sort_keys=True), now),
                    )

            latest_row = tx.execute(
                """
                SELECT version FROM ai_routing_versions
                ORDER BY created_at_utc DESC, rowid DESC
                LIMIT 1;
                """
            ).fetchone()
            rollback_from = (
                str(latest_row["version"])
                if latest_row is not None
                else str(row["current_routing_version"])
            )

            tx.execute(
                """
                INSERT INTO ai_routing_versions (
                    version, config_json, approved_by, rollback_from_version, created_at_utc
                ) VALUES (?, ?, ?, ?, ?);
                """,
                (
                    target_ver,
                    json.dumps(new_config_dict, sort_keys=True),
                    actor,
                    rollback_from,
                    now,
                ),
            )
            upd = tx.execute(
                """
                UPDATE ai_routing_proposals
                SET status = 'approved',
                    approved_by = ?,
                    approved_at_utc = ?,
                    resulting_routing_version = ?
                WHERE id = ? AND status = 'pending_approval';
                """,
                (actor, now, target_ver, proposal_id),
            )
            if upd.rowcount != 1:
                raise ValueError(f"Proposal {proposal_id} could not be transitioned to approved.")

            tx.execute(
                """
                INSERT INTO system_events (
                    id, event_level, component, message, metadata_json, created_at_utc
                ) VALUES (?, 'INFO', 'routing_governance', ?, ?, ?);
                """,
                (
                    f"sysevt_{uuid.uuid4().hex[:12]}",
                    f"Approved routing proposal {proposal_id} as version {target_ver}",
                    json.dumps(
                        {
                            "proposal_id": proposal_id,
                            "task_name": row["task_name"],
                            "new_version": target_ver,
                            "rollback_from_version": rollback_from,
                            "approved_by": actor,
                        },
                        sort_keys=True,
                    ),
                    now,
                ),
            )
        return {
            "proposal_id": proposal_id,
            "status": "approved",
            "approved_by": actor,
            "new_version": target_ver,
            "rollback_from_version": rollback_from,
        }

    def create_evaluation(self, name: str, task_name: str, dataset_version: str) -> str:
        """Create a persisted evaluation run header in ai_evaluations."""
        clean_name = name.strip()
        clean_task = task_name.strip()
        clean_ver = dataset_version.strip()
        if not clean_name:
            raise ValueError("Evaluation name must not be empty.")
        if not clean_task:
            raise ValueError("task_name must not be empty.")
        if not clean_ver:
            raise ValueError("dataset_version must not be empty.")

        eval_id = f"evalrun_{uuid.uuid4().hex[:12]}"
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_evaluations (
                    id, name, task_name, dataset_version, created_at_utc
                ) VALUES (?, ?, ?, ?, ?);
                """,
                (eval_id, clean_name, clean_task, clean_ver, utc_now_iso()),
            )
        return eval_id

    def record_evaluation_result(
        self,
        evaluation_id: str,
        model_run_id: str,
        sample_id: str,
        quality_score: float | None,
        passed: bool,
        notes: str | None = None,
    ) -> str:
        """Persist a single sample evaluation result linked to ai_model_runs."""
        clean_eval_id = evaluation_id.strip()
        clean_run_id = model_run_id.strip()
        clean_sample_id = sample_id.strip()
        if not clean_eval_id:
            raise ValueError("evaluation_id must not be empty.")
        if not clean_run_id:
            raise ValueError("model_run_id must not be empty.")
        if not clean_sample_id:
            raise ValueError("sample_id must not be empty.")

        normalized_score: float | None = None
        if quality_score is not None:
            if isinstance(quality_score, bool) or not isinstance(quality_score, (int, float)):
                raise ValueError("quality_score must be a finite float or None.")
            val = float(quality_score)
            if not math.isfinite(val) or val < 0.0 or val > 1.0:
                raise ValueError("quality_score must be between 0.0 and 1.0.")
            normalized_score = round(val, 4)

        res_id = f"evalres_{uuid.uuid4().hex[:12]}"
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_evaluation_results (
                    id, evaluation_id, model_run_id, sample_id,
                    quality_score, passed, notes, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    res_id,
                    clean_eval_id,
                    clean_run_id,
                    clean_sample_id,
                    normalized_score,
                    int(bool(passed)),
                    notes,
                    utc_now_iso(),
                ),
            )
        return res_id

    def get_evaluation_report(self, evaluation_id: str) -> dict[str, Any] | None:
        """Return evaluation metadata, per-model aggregate metrics, and sample outcomes."""
        conn = self.db_manager.connect()
        eval_row = conn.execute(
            "SELECT * FROM ai_evaluations WHERE id = ?;",
            (evaluation_id,),
        ).fetchone()
        if eval_row is None:
            return None

        joined_rows = conn.execute(
            """
            SELECT
                er.id AS result_id,
                er.evaluation_id,
                er.model_run_id,
                er.sample_id,
                er.quality_score,
                er.passed,
                er.notes,
                er.created_at_utc AS result_created_at_utc,
                mr.provider_id,
                mr.model_id,
                mr.status,
                mr.latency_ms,
                mr.input_tokens,
                mr.output_tokens,
                mr.total_tokens,
                mr.estimated_cost,
                mr.actual_cost,
                mr.cost_currency,
                mr.cost_type,
                mr.error_category,
                mr.request_correlation_id
            FROM ai_evaluation_results er
            JOIN ai_model_runs mr ON mr.id = er.model_run_id
            WHERE er.evaluation_id = ?
            ORDER BY er.created_at_utc ASC, er.rowid ASC;
            """,
            (evaluation_id,),
        ).fetchall()

        samples: list[dict[str, Any]] = []
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for raw in joined_rows:
            item = dict(raw)
            item["passed"] = bool(item["passed"])
            samples.append(item)
            key = (str(item["provider_id"]), str(item["model_id"]))
            grouped.setdefault(key, []).append(item)

        model_rows: list[dict[str, Any]] = []
        for (provider_id, model_id), items in grouped.items():
            sample_count = len(items)
            passed_count = sum(1 for i in items if i["passed"])
            pass_rate = round(passed_count / sample_count, 4) if sample_count else 0.0

            q_scores = [float(i["quality_score"]) for i in items if i["quality_score"] is not None]
            latencies = [int(i["latency_ms"]) for i in items if i["latency_ms"] is not None]
            in_tokens = [int(i["input_tokens"]) for i in items if i["input_tokens"] is not None]
            out_tokens = [int(i["output_tokens"]) for i in items if i["output_tokens"] is not None]
            est_costs = [
                float(i["estimated_cost"]) for i in items if i["estimated_cost"] is not None
            ]
            act_costs = [float(i["actual_cost"]) for i in items if i["actual_cost"] is not None]

            model_rows.append(
                {
                    "provider_id": provider_id,
                    "model_id": model_id,
                    "sample_count": sample_count,
                    "passed_count": passed_count,
                    "pass_rate": pass_rate,
                    "avg_quality_score": (
                        round(sum(q_scores) / len(q_scores), 4) if q_scores else None
                    ),
                    "avg_latency_ms": (
                        round(sum(latencies) / len(latencies), 2) if latencies else None
                    ),
                    "median_latency_ms": (
                        round(float(statistics.median(latencies)), 2) if latencies else None
                    ),
                    "total_input_tokens": sum(in_tokens) if in_tokens else None,
                    "total_output_tokens": sum(out_tokens) if out_tokens else None,
                    "total_estimated_cost": round(sum(est_costs), 8) if est_costs else None,
                    "total_actual_cost": round(sum(act_costs), 8) if act_costs else None,
                }
            )

        model_rows.sort(
            key=lambda r: (
                -r["pass_rate"],
                -(r["avg_quality_score"] if r["avg_quality_score"] is not None else -1.0),
                r["avg_latency_ms"] if r["avg_latency_ms"] is not None else float("inf"),
                r["provider_id"],
                r["model_id"],
            )
        )

        eval_meta = dict(eval_row)
        return {
            **eval_meta,
            "evaluation": eval_meta,
            "models": model_rows,
            "samples": samples,
        }

    def list_evaluations(
        self,
        task_name: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List recorded evaluation runs ordered from newest to oldest."""
        conn = self.db_manager.connect()
        clauses: list[str] = []
        params: list[Any] = []
        if task_name:
            clauses.append("e.task_name = ?")
            params.append(task_name.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = conn.execute(
            f"""
            SELECT
                e.*,
                COUNT(r.id) AS result_count
            FROM ai_evaluations e
            LEFT JOIN ai_evaluation_results r ON r.evaluation_id = e.id
            {where_sql}
            GROUP BY e.id
            ORDER BY e.created_at_utc DESC, e.rowid DESC
            LIMIT ?;
            """,
            tuple(params),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_routing_proposals(
        self,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List routing change proposals optionally filtered by status."""
        conn = self.db_manager.connect()
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = conn.execute(
            f"""
            SELECT * FROM ai_routing_proposals
            {where_sql}
            ORDER BY created_at_utc DESC, rowid DESC
            LIMIT ?;
            """,
            tuple(params),
        ).fetchall()
        return [dict(row) for row in rows]

    def reject_routing_proposal(
        self,
        proposal_id: str,
        rejected_by: str,
        reason: str,
    ) -> dict[str, Any]:
        """Explicitly reject a pending routing proposal with reviewer and reason."""
        actor = rejected_by.strip()
        clean_reason = reason.strip()
        if not actor:
            raise ValueError("rejected_by is required to reject a routing proposal.")
        if not clean_reason:
            raise ValueError("reason is required to reject a routing proposal.")

        now = utc_now_iso()
        with self.db_manager.transaction() as tx:
            row = tx.execute(
                "SELECT * FROM ai_routing_proposals WHERE id = ?;",
                (proposal_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Routing proposal not found: {proposal_id}")
            if row["status"] != "pending_approval":
                raise ValueError(
                    f"Proposal {proposal_id} is not pending_approval (was {row['status']})"
                )

            tx.execute(
                """
                UPDATE ai_routing_proposals
                SET status = 'rejected',
                    approved_by = ?,
                    approved_at_utc = ?
                WHERE id = ? AND status = 'pending_approval';
                """,
                (actor, now, proposal_id),
            )
            tx.execute(
                """
                INSERT INTO system_events (
                    id, event_level, component, message, metadata_json, created_at_utc
                ) VALUES (?, 'INFO', 'routing_governance', ?, ?, ?);
                """,
                (
                    f"sysevt_{uuid.uuid4().hex[:12]}",
                    f"Rejected routing proposal {proposal_id} for task {row['task_name']}",
                    json.dumps(
                        {
                            "proposal_id": proposal_id,
                            "task_name": row["task_name"],
                            "rejected_by": actor,
                            "reason": clean_reason,
                        },
                        sort_keys=True,
                    ),
                    now,
                ),
            )

        return {
            "proposal_id": proposal_id,
            "status": "rejected",
            "rejected_by": actor,
            "reason": clean_reason,
            "approved_by": actor,
            "approved_at_utc": now,
        }

    def list_routing_versions(self, limit: int = 50) -> list[dict[str, Any]]:
        """List routing version snapshots ordered from newest to oldest."""
        conn = self.db_manager.connect()
        rows = conn.execute(
            """
            SELECT * FROM ai_routing_versions
            ORDER BY created_at_utc DESC, rowid DESC
            LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["config"] = json.loads(item["config_json"])
            results.append(item)
        return results

    def rollback_routing_version(
        self,
        target_version: str,
        approved_by: str,
        new_version: str,
    ) -> dict[str, Any]:
        """Restore a prior routing version snapshot as a new audited routing version row."""
        target = target_version.strip()
        actor = approved_by.strip()
        new_ver = new_version.strip()
        if not target:
            raise ValueError("target_version is required for routing rollback.")
        if not actor:
            raise ValueError("approved_by is required for routing rollback.")
        if not new_ver:
            raise ValueError("new_version is required for routing rollback.")

        now = utc_now_iso()
        with self.db_manager.transaction() as tx:
            target_row = tx.execute(
                "SELECT * FROM ai_routing_versions WHERE version = ?;",
                (target,),
            ).fetchone()
            if target_row is None:
                raise KeyError(f"Target routing version not found: {target}")

            existing = tx.execute(
                "SELECT 1 FROM ai_routing_versions WHERE version = ?;",
                (new_ver,),
            ).fetchone()
            if existing is not None:
                raise ValueError(f"Routing version already exists: {new_ver}")

            latest_row = tx.execute(
                """
                SELECT version FROM ai_routing_versions
                ORDER BY created_at_utc DESC, rowid DESC
                LIMIT 1;
                """
            ).fetchone()
            rollback_from = str(latest_row["version"]) if latest_row is not None else target

            restored_dict = json.loads(str(target_row["config_json"]))
            if isinstance(restored_dict, dict):
                restored_dict["routing_version"] = new_ver
                restored_dict["updated_at_utc"] = now
            restored_json = json.dumps(restored_dict, sort_keys=True)

            tx.execute(
                """
                INSERT INTO ai_routing_versions (
                    version, config_json, approved_by, rollback_from_version, created_at_utc
                ) VALUES (?, ?, ?, ?, ?);
                """,
                (
                    new_ver,
                    restored_json,
                    actor,
                    rollback_from,
                    now,
                ),
            )
            tx.execute(
                """
                INSERT INTO system_events (
                    id, event_level, component, message, metadata_json, created_at_utc
                ) VALUES (?, 'INFO', 'routing_governance', ?, ?, ?);
                """,
                (
                    f"sysevt_{uuid.uuid4().hex[:12]}",
                    f"Rolled back routing configuration to {target} as {new_ver}",
                    json.dumps(
                        {
                            "target_version": target,
                            "new_version": new_ver,
                            "rollback_from_version": rollback_from,
                            "approved_by": actor,
                        },
                        sort_keys=True,
                    ),
                    now,
                ),
            )

        return {
            "version": new_ver,
            "new_version": new_ver,
            "target_version": target,
            "approved_by": actor,
            "rollback_from_version": rollback_from,
            "config_json": restored_json,
            "created_at_utc": now,
        }

    def record_system_event(
        self,
        event_level: str,
        component: str,
        message: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        """Persist an operational/audit event in system_events."""
        event_id = f"sysevt_{uuid.uuid4().hex[:12]}"
        payload = metadata if metadata is not None else {}
        with self.db_manager.transaction() as tx:
            tx.execute(
                """
                INSERT INTO system_events (
                    id, event_level, component, message, metadata_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    event_id,
                    event_level.strip().upper(),
                    component.strip(),
                    message.strip(),
                    json.dumps(payload, sort_keys=True),
                    utc_now_iso(),
                ),
            )
        return event_id

    def has_system_event_marker(self, component: str, marker: str) -> bool:
        """Check whether a specific marker token already exists in system_events."""
        row = self.db_manager.connect().execute(
            """
            SELECT 1 FROM system_events
            WHERE component = ? AND instr(message, ?) > 0
            LIMIT 1;
            """,
            (component.strip(), marker),
        ).fetchone()
        return row is not None

    def get_provider_cumulative_spend(self, provider_id: str) -> float:
        """Return total recorded spend (preferring actual_cost over estimated_cost)."""
        row = self.db_manager.connect().execute(
            """
            SELECT COALESCE(SUM(COALESCE(actual_cost, estimated_cost)), 0.0) AS spend
            FROM ai_model_runs
            WHERE provider_id = ?;
            """,
            (provider_id.strip().lower(),),
        ).fetchone()
        if row is None or row["spend"] is None:
            return 0.0
        return float(row["spend"])

    def get_daily_usage_by_provider_model(
        self,
        *,
        utc_date: str | None = None,
        provider_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Aggregate UTC-day request, quota, token, and cost telemetry per model (TR-012)."""
        target_date = (utc_date or utc_now_iso()[:10]).strip()
        clauses = ["substr(started_at_utc, 1, 10) = ?"]
        params: list[Any] = [target_date]
        if provider_id:
            clauses.append("provider_id = ?")
            params.append(provider_id.strip().lower())
        where_sql = " WHERE " + " AND ".join(clauses)
        rows = self.db_manager.connect().execute(
            f"""
            SELECT
                provider_id,
                model_id,
                COUNT(*) AS request_count,
                SUM(CASE WHEN status IN ('success', 'fallback_success') THEN 1 ELSE 0 END)
                    AS success_count,
                SUM(CASE WHEN error_category = 'rate_limit' THEN 1 ELSE 0 END)
                    AS rate_limit_count,
                SUM(CASE WHEN error_category = 'quota_exhausted' THEN 1 ELSE 0 END)
                    AS quota_exhausted_count,
                SUM(input_tokens) AS total_input_tokens,
                SUM(output_tokens) AS total_output_tokens,
                SUM(total_tokens) AS total_tokens,
                SUM(COALESCE(actual_cost, estimated_cost)) AS total_cost_usd
            FROM ai_model_runs
            {where_sql}
            GROUP BY provider_id, model_id
            ORDER BY request_count DESC, provider_id ASC, model_id ASC;
            """,
            params,
        ).fetchall()
        return [
            {
                "utc_date": target_date,
                "provider_id": row["provider_id"],
                "model_id": row["model_id"],
                "request_count": int(row["request_count"]),
                "success_count": int(row["success_count"] or 0),
                "rate_limit_count": int(row["rate_limit_count"] or 0),
                "quota_exhausted_count": int(row["quota_exhausted_count"] or 0),
                "total_input_tokens": (
                    int(row["total_input_tokens"])
                    if row["total_input_tokens"] is not None
                    else None
                ),
                "total_output_tokens": (
                    int(row["total_output_tokens"])
                    if row["total_output_tokens"] is not None
                    else None
                ),
                "total_tokens": (
                    int(row["total_tokens"]) if row["total_tokens"] is not None else None
                ),
                "total_cost_usd": (
                    round(float(row["total_cost_usd"]), 6)
                    if row["total_cost_usd"] is not None
                    else None
                ),
            }
            for row in rows
        ]

    @staticmethod
    def _parse_iso_dt(ts: str) -> datetime:
        cleaned = ts.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)

    def get_idempotency_response(
        self,
        idempotency_key: str,
        *,
        task_name: str,
        routing_version: str | None = None,
        now_utc: str | None = None,
    ) -> dict[str, Any] | None:
        """Fetch an unexpired persisted idempotency response scoped to task and version."""
        clean_key = idempotency_key.strip()
        clean_task = task_name.strip()
        if not clean_key or not clean_task:
            return None
        current_dt = self._parse_iso_dt(now_utc) if now_utc else datetime.now(UTC)
        try:
            row = self.db_manager.connect().execute(
                """
                SELECT task_name, routing_version, response_json, expires_at_utc
                FROM ai_idempotency_cache
                WHERE task_name = ? AND idempotency_key = ?;
                """,
                (clean_task, clean_key),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return None
            raise
        if row is None:
            return None
        if self._parse_iso_dt(str(row["expires_at_utc"])) <= current_dt:
            return None
        if routing_version is not None and str(row["routing_version"]) != routing_version:
            return None
        decoded = json.loads(str(row["response_json"]))
        return decoded if isinstance(decoded, dict) else None

    def save_idempotency_response(
        self,
        idempotency_key: str,
        *,
        task_name: str,
        routing_version: str,
        response_dict: dict[str, Any],
        ttl_seconds: int = 86400,
    ) -> None:
        """Persist a TaskRouter response under (task_name, idempotency_key) with TTL (TR-007)."""
        clean_key = idempotency_key.strip()
        clean_task = task_name.strip()
        if not clean_key or not clean_task:
            return
        now_dt = datetime.now(UTC)
        created_ts = now_dt.isoformat().replace("+00:00", "Z")
        expires_ts = (now_dt + timedelta(seconds=max(1, int(ttl_seconds)))).isoformat().replace(
            "+00:00", "Z"
        )
        try:
            with self.db_manager.transaction() as tx:
                tx.execute(
                    """
                    INSERT INTO ai_idempotency_cache (
                        task_name, idempotency_key, routing_version,
                        response_json, created_at_utc, expires_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(task_name, idempotency_key) DO UPDATE SET
                        routing_version = excluded.routing_version,
                        response_json = excluded.response_json,
                        created_at_utc = excluded.created_at_utc,
                        expires_at_utc = excluded.expires_at_utc;
                    """,
                    (
                        clean_task,
                        clean_key,
                        routing_version,
                        json.dumps(response_dict, ensure_ascii=False),
                        created_ts,
                        expires_ts,
                    ),
                )
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return
            raise
