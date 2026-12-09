"""Repository for AI model runs, performance metrics, and routing governance."""

from __future__ import annotations

import json
import statistics
import uuid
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
                    job_id, application_id, application_package_id,
                    prompt_version, routing_version,
                    started_at_utc, completed_at_utc, latency_ms,
                    input_tokens, output_tokens, total_tokens,
                    estimated_cost, actual_cost, cost_currency, cost_type,
                    status, retry_count, fallback_used, fallback_reason,
                    validation_score, validation_status, error_category,
                    request_correlation_id, created_at_utc
                ) VALUES (
                    ?, ?, ?, ?,
                    ?, ?, ?,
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
    ) -> dict[str, Any]:
        """Approve a pending routing proposal and record rollback metadata."""
        if not approved_by.strip():
            raise ValueError("approved_by is required to approve a routing proposal")

        conn = self.db_manager.connect()
        row = conn.execute(
            "SELECT * FROM ai_routing_proposals WHERE id = ?;",
            (proposal_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Routing proposal not found: {proposal_id}")
        if row["status"] != "pending_approval":
            raise ValueError(
                f"Proposal {proposal_id} is not pending_approval (was {row['status']})"
            )

        now = utc_now_iso()
        with self.db_manager.transaction() as tx:
            tx.execute(
                """
                INSERT INTO ai_routing_versions (
                    version, config_json, approved_by, rollback_from_version, created_at_utc
                ) VALUES (?, ?, ?, ?, ?);
                """,
                (
                    new_version,
                    json.dumps(new_config_dict, sort_keys=True),
                    approved_by,
                    row["current_routing_version"],
                    now,
                ),
            )
            tx.execute(
                """
                UPDATE ai_routing_proposals
                SET status = 'approved',
                    approved_by = ?,
                    approved_at_utc = ?,
                    resulting_routing_version = ?
                WHERE id = ?;
                """,
                (approved_by, now, new_version, proposal_id),
            )
        return {
            "proposal_id": proposal_id,
            "status": "approved",
            "approved_by": approved_by,
            "new_version": new_version,
            "rollback_from_version": row["current_routing_version"],
        }
