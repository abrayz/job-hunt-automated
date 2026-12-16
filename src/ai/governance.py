"""Human-approved AI routing governance with proposal generation and rollback history."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import yaml

from ai.evaluation import EvaluationReport, ModelComparisonRow
from ai.router import ProviderModelTarget, TaskRouteConfig
from core.contracts import utc_now_iso
from database.repositories.ai_runs import AIRunRepository


def _format_opt_float(value: float | None, precision: int = 4) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{precision}f}"


class RoutingGovernanceService:
    """Manages benchmark-backed routing proposals, human approvals, and version rollbacks."""

    def __init__(
        self,
        ai_run_repo: AIRunRepository,
        routing_config_path: Path = Path("config/model_routing.yaml"),
    ) -> None:
        self.ai_run_repo = ai_run_repo
        self.routing_config_path = Path(routing_config_path)

    def _load_yaml_raw(self) -> dict[str, Any]:
        if not self.routing_config_path.exists():
            raise FileNotFoundError(
                f"Routing configuration file not found: {self.routing_config_path}"
            )
        raw = yaml.safe_load(self.routing_config_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError(
                f"Expected mapping at root of routing config: {self.routing_config_path}"
            )
        return raw

    def _write_yaml_raw(self, config_dict: dict[str, Any]) -> None:
        self.routing_config_path.parent.mkdir(parents=True, exist_ok=True)
        rendered = yaml.safe_dump(config_dict, sort_keys=False, allow_unicode=True)
        self.routing_config_path.write_text(rendered, encoding="utf-8")

    def generate_proposal_from_report(
        self,
        report: EvaluationReport,
        *,
        current_routing_version: str,
        current_provider: str,
        current_model: str,
        min_quality_gain: float = 0.05,
        min_pass_rate: float = 0.85,
    ) -> dict[str, Any] | None:
        """Create a pending_approval proposal only if a challenger strictly beats baseline."""
        cur_ver = current_routing_version.strip()
        cur_prov = current_provider.strip()
        cur_mod = current_model.strip()
        if not cur_ver or not cur_prov or not cur_mod:
            raise ValueError(
                "current_routing_version, current_provider, and current_model are required."
            )
        if not (0.0 <= min_pass_rate <= 1.0):
            raise ValueError("min_pass_rate must be between 0.0 and 1.0.")
        if min_quality_gain < 0.0:
            raise ValueError("min_quality_gain must be non-negative.")

        baseline: ModelComparisonRow | None = next(
            (
                row
                for row in report.models
                if row.provider_id == cur_prov and row.model_id == cur_mod
            ),
            None,
        )
        if baseline is None or baseline.sample_count == 0:
            return None

        baseline_samples = {
            o.sample_id
            for o in report.outcomes
            if o.provider_id == cur_prov and o.model_id == cur_mod
        }
        if not baseline_samples:
            return None

        eps = 1e-9
        for cand in report.models:
            if cand.provider_id == cur_prov and cand.model_id == cur_mod:
                continue

            cand_samples = {
                o.sample_id
                for o in report.outcomes
                if o.provider_id == cand.provider_id and o.model_id == cand.model_id
            }
            if cand.sample_count != baseline.sample_count or cand_samples != baseline_samples:
                continue

            if cand.pass_rate + eps < min_pass_rate or cand.avg_quality_score is None:
                continue

            baseline_scored = sum(
                1
                for o in report.outcomes
                if o.provider_id == cur_prov
                and o.model_id == cur_mod
                and o.quality_score is not None
            )
            cand_scored = sum(
                1
                for o in report.outcomes
                if o.provider_id == cand.provider_id
                and o.model_id == cand.model_id
                and o.quality_score is not None
            )
            if cand_scored < baseline_scored:
                continue

            if cand.pass_rate + eps < baseline.pass_rate:
                continue

            if baseline.avg_quality_score is None:
                quality_gain = cand.avg_quality_score
                beats = (
                    quality_gain + eps >= min_quality_gain
                    and cand.pass_rate > baseline.pass_rate + eps
                )
            else:
                quality_gain = cand.avg_quality_score - baseline.avg_quality_score
                strictly_better = (
                    cand.pass_rate > baseline.pass_rate + eps or quality_gain > eps
                )
                beats = strictly_better and (quality_gain + eps >= min_quality_gain)

            if not beats:
                continue

            rationale = (
                f"Evaluation {report.evaluation_id or report.evaluation_name} "
                f"(dataset v{report.dataset_version}, "
                f"n={baseline.sample_count} equivalent samples): "
                f"challenger {cand.provider_id}:{cand.model_id} achieved "
                f"pass_rate={cand.pass_rate:.4f}, "
                f"avg_quality={_format_opt_float(cand.avg_quality_score)}, "
                f"avg_latency_ms={_format_opt_float(cand.avg_latency_ms, 1)} "
                f"vs baseline {baseline.provider_id}:{baseline.model_id} "
                f"pass_rate={baseline.pass_rate:.4f}, "
                f"avg_quality={_format_opt_float(baseline.avg_quality_score)}, "
                f"avg_latency_ms={_format_opt_float(baseline.avg_latency_ms, 1)} "
                f"(quality_gain={quality_gain:+.4f})."
            )
            proposal_id = self.ai_run_repo.create_routing_proposal(
                task_name=report.task_name,
                current_routing_version=cur_ver,
                proposed_provider=cand.provider_id,
                proposed_model=cand.model_id,
                rationale=rationale,
            )
            return {
                "proposal_id": proposal_id,
                "status": "pending_approval",
                "task_name": report.task_name,
                "current_routing_version": cur_ver,
                "proposed_provider": cand.provider_id,
                "proposed_model": cand.model_id,
                "rationale": rationale,
                "evaluation_id": report.evaluation_id,
                "quality_gain": round(quality_gain, 4),
                "baseline": baseline.model_dump(),
                "challenger": cand.model_dump(),
            }

        return None

    def approve_proposal(
        self,
        proposal_id: str,
        *,
        approved_by: str,
        new_version: str,
        apply_to_yaml: bool = False,
    ) -> dict[str, Any]:
        """Approve a pending proposal, persist a new routing version, and optionally update YAML."""
        actor = approved_by.strip()
        target_new_ver = new_version.strip()
        if not actor:
            raise ValueError("approved_by is required to approve a routing proposal.")
        if not target_new_ver:
            raise ValueError("new_version is required to approve a routing proposal.")

        proposal = self.ai_run_repo.get_routing_proposal(proposal_id)
        if proposal is None:
            raise KeyError(f"Routing proposal not found: {proposal_id}")
        if proposal["status"] != "pending_approval":
            raise ValueError(
                f"Proposal {proposal_id} is not pending_approval (was {proposal['status']})"
            )
        if self.ai_run_repo.get_routing_version(target_new_ver) is not None:
            raise ValueError(f"Routing version already exists: {target_new_ver}")

        versions = self.ai_run_repo.list_routing_versions(limit=1)
        seed_baseline: tuple[str, dict[str, Any]] | None = None
        if versions:
            base_dict = copy.deepcopy(versions[0]["config"])
        else:
            base_dict = self._load_yaml_raw()
            baseline_ver = str(
                proposal["current_routing_version"]
                or base_dict.get("routing_version")
                or "1.0.0"
            ).strip()
            if target_new_ver == baseline_ver:
                raise ValueError(f"Routing version already exists: {target_new_ver}")
            if self.ai_run_repo.get_routing_version(baseline_ver) is None:
                seed_baseline = (baseline_ver, copy.deepcopy(base_dict))

        new_config = copy.deepcopy(base_dict)
        tasks = new_config.setdefault("tasks", {})
        if not isinstance(tasks, dict):
            raise ValueError("Routing configuration 'tasks' field must be a mapping.")

        task_name = str(proposal["task_name"])
        validated_target = ProviderModelTarget.model_validate(
            {
                "provider": str(proposal["proposed_provider"]),
                "model": str(proposal["proposed_model"]),
            }
        ).model_dump()
        existing_task = tasks.get(task_name)
        if isinstance(existing_task, dict):
            existing_task["preferred"] = validated_target
        else:
            tasks[task_name] = TaskRouteConfig(
                preferred=ProviderModelTarget.model_validate(validated_target)
            ).model_dump()

        new_config["routing_version"] = target_new_ver
        new_config["updated_at_utc"] = utc_now_iso()

        approval_res = self.ai_run_repo.approve_routing_proposal(
            proposal_id=proposal_id,
            approved_by=actor,
            new_version=target_new_ver,
            new_config_dict=new_config,
            seed_baseline=seed_baseline,
        )

        if apply_to_yaml:
            self._write_yaml_raw(new_config)

        return {
            **approval_res,
            "task_name": task_name,
            "proposed_provider": validated_target["provider"],
            "proposed_model": validated_target["model"],
            "applied_to_yaml": bool(apply_to_yaml),
            "config": new_config,
        }

    def reject_proposal(
        self,
        proposal_id: str,
        *,
        rejected_by: str,
        reason: str,
    ) -> dict[str, Any]:
        """Reject a pending routing proposal with mandatory reviewer and reason."""
        return self.ai_run_repo.reject_routing_proposal(
            proposal_id,
            rejected_by=rejected_by,
            reason=reason,
        )

    def rollback(
        self,
        target_version: str,
        *,
        approved_by: str,
        new_version: str,
        apply_to_yaml: bool = False,
    ) -> dict[str, Any]:
        """Restore a prior routing version snapshot as a new audited routing version."""
        result = self.ai_run_repo.rollback_routing_version(
            target_version=target_version,
            approved_by=approved_by,
            new_version=new_version,
        )
        restored_config = json.loads(result["config_json"])
        if apply_to_yaml:
            yaml_payload = copy.deepcopy(restored_config)
            yaml_payload["routing_version"] = result["new_version"]
            yaml_payload["updated_at_utc"] = result["created_at_utc"]
            self._write_yaml_raw(yaml_payload)

        return {
            **result,
            "applied_to_yaml": bool(apply_to_yaml),
            "config": restored_config,
        }
