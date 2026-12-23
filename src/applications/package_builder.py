"""Builds pending-approval application packages with dual tailored resumes and provenance."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, Field

from core.contracts import (
    ApplicationStatus,
    CandidateProfile,
    JobEvaluationResult,
    NormalizedJob,
    ResumePackage,
    SkillProficiency,
    utc_now_iso,
)
from database.repositories.candidates import CandidateRepository
from database.repositories.evaluations import EvaluationRepository
from database.repositories.jobs import JobRepository
from database.repositories.packages import ResumePackageRepository
from matching.profile_loader import sync_candidate_profile_to_db
from resumes.parser import parse_candidate_facts, sync_resume_facts_to_db
from resumes.pdf_compiler import compile_markdown_to_ats_pdf
from resumes.tailor import GeneratedResumeDraft, ResumeTailor
from resumes.validator import FactualValidationResult, validate_cover_letter_claims

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


class PreparedPackageResult(BaseModel):
    """Output bundle returned by ApplicationPackageBuilder.prepare_package()."""

    package: ResumePackage
    package_id: str | None = None
    primary_draft: GeneratedResumeDraft
    alternative_draft: GeneratedResumeDraft
    cover_letter_validation: FactualValidationResult | None = None
    application_notes: str
    exported_files: list[Path] = Field(default_factory=list)


def resolve_safe_base_resume_path(file_path: str) -> Path:
    """Resolve a stored base resume PDF path strictly inside data/, handling Windows slashes."""
    raw_path = file_path.strip().replace("\\", "/")
    candidate_path = Path(raw_path).resolve()
    allowed_roots = (Path("data").resolve(), Path.cwd().resolve() / "data")
    if not any(candidate_path.is_relative_to(root) for root in allowed_roots):
        raise ValueError("Blocked base resume path outside data/ directory.")
    return candidate_path


def resolve_safe_package_dir(output_dir: Path | str, job_id: str) -> Path:
    """Resolve <output_dir>/<safe_job_id>/ while strictly blocking path traversal."""
    if not job_id or "\x00" in job_id:
        raise ValueError(f"Invalid job_id for package export: {job_id!r}")

    base_dir = Path(output_dir).resolve()
    sanitized = _SAFE_ID_RE.sub("_", job_id.strip())
    while ".." in sanitized:
        sanitized = sanitized.replace("..", "_")
    safe_job_id = sanitized.strip("._")
    if not safe_job_id:
        raise ValueError(f"Unsafe or empty job_id for package export: {job_id!r}")

    target_dir = (base_dir / safe_job_id).resolve()
    if target_dir == base_dir or not target_dir.is_relative_to(base_dir):
        raise ValueError(
            f"Path traversal blocked while resolving package directory for job_id={job_id!r}"
        )
    return target_dir


class ApplicationPackageBuilder:
    """Assembles dual-resume application packages strictly in 'pending_approval' state."""

    def __init__(
        self,
        candidate_repo: CandidateRepository,
        job_repo: JobRepository,
        package_repo: ResumePackageRepository,
        tailor: ResumeTailor,
        *,
        evaluation_repo: EvaluationRepository | None = None,
    ) -> None:
        self.candidate_repo = candidate_repo
        self.job_repo = job_repo
        self.package_repo = package_repo
        self.tailor = tailor
        self.evaluation_repo = evaluation_repo

    def _hydrate_latest_evaluation(
        self,
        job_id: str,
        candidate_id: str,
    ) -> JobEvaluationResult | None:
        if self.evaluation_repo is None:
            return None
        row = self.evaluation_repo.get_latest_evaluation(job_id, candidate_id)
        if row is None:
            return None
        matched_skills: list[str] = []
        missing_skills: list[str] = []
        for match in row.get("skill_matches", []):
            status = str(match.get("match_status") or "")
            name = str(match.get("skill_name") or "")
            if not name:
                continue
            if status in ("matched_production", "matched_practical"):
                matched_skills.append(name)
            elif status == "missing":
                missing_skills.append(name)

        return JobEvaluationResult(
            job_id=str(row["job_id"]),
            candidate_id=str(row["candidate_id"]),
            overall_score=float(row["overall_score"]),
            scoring_version=str(row["scoring_version"]),
            should_apply=bool(row["should_apply"]),
            mismatch_flags=list(row.get("mismatch_flags") or []),
            matched_skills=matched_skills,
            missing_skills=missing_skills,
            uncertain_items=list(row.get("uncertain_items") or []),
            explanation=str(row.get("explanation") or ""),
            model_run_id=row.get("model_run_id"),
        )

    def _build_application_notes(
        self,
        *,
        job: NormalizedJob,
        candidate: CandidateProfile,
        evaluation: JobEvaluationResult | None,
        primary_draft: GeneratedResumeDraft,
        alternative_draft: GeneratedResumeDraft,
        cover_letter_validation: FactualValidationResult | None = None,
    ) -> str:
        cl_status = (
            ("PASS" if cover_letter_validation.passed else "FAIL")
            if cover_letter_validation is not None
            else "SKIPPED"
        )
        lines: list[str] = [
            f"Target Role: {job.title} at {job.company_name}",
            f"Source URL: {job.source_url}",
            "Approval Status: pending_approval "
            "(explicit human approval required before submission)",
            f"Recommended Primary Positioning: {primary_draft.positioning_focus}",
            f"Alternative Positioning Option: {alternative_draft.positioning_focus}",
            (
                "Factual Validation: "
                f"primary={'PASS' if primary_draft.validation.passed else 'FAIL'}, "
                f"alternative={'PASS' if alternative_draft.validation.passed else 'FAIL'}, "
                f"cover_letter={cl_status}"
            ),
        ]

        if evaluation is not None:
            lines.append(
                f"Match Score: {evaluation.overall_score:.1f} "
                f"(should_apply={evaluation.should_apply}, version={evaluation.scoring_version})"
            )
            if evaluation.matched_skills:
                lines.append(f"Matched Core Skills: {', '.join(evaluation.matched_skills)}")
            if evaluation.missing_skills:
                lines.append(f"Missing Job Skills: {', '.join(evaluation.missing_skills)}")
            if evaluation.mismatch_flags:
                lines.append(f"Mismatch Flags: {', '.join(evaluation.mismatch_flags)}")

        job_skills = {
            self.tailor.taxonomy.canonicalize(s).lower()
            for s in self.tailor.taxonomy.extract_from_job(job)
        }
        honest_exposure: list[str] = []
        for skill in candidate.skills:
            if skill.proficiency in (
                SkillProficiency.LIMITED_EXPOSURE,
                SkillProficiency.LEARNING,
            ):
                canon = self.tailor.taxonomy.canonicalize(skill.name).lower()
                if not job_skills or canon in job_skills:
                    honest_exposure.append(f"{skill.name} ({skill.proficiency.value})")
        if honest_exposure:
            lines.append(
                "Honest Exposure Note (do NOT overclaim as production): "
                + ", ".join(honest_exposure)
            )

        if candidate.notice_period_days is not None:
            lines.append(f"Notice Period: {candidate.notice_period_days} days")
        if candidate.preferred_locations:
            lines.append(f"Preferred Locations: {', '.join(candidate.preferred_locations)}")

        all_errors = [
            f"[{draft.positioning_type}] {issue.code}: {issue.message}"
            for draft in (primary_draft, alternative_draft)
            for issue in draft.validation.issues
            if issue.severity == "error"
        ]
        if cover_letter_validation is not None:
            all_errors.extend(
                f"[cover_letter] {issue.code}: {issue.message}"
                for issue in cover_letter_validation.issues
                if issue.severity == "error"
            )
        if all_errors:
            lines.append("Validation Issues Requiring Human Review:")
            lines.extend(f"- {err}" for err in all_errors)

        return "\n".join(lines)

    def _export_local_artifacts(
        self,
        *,
        output_dir: Path | str,
        job_id: str,
        primary_draft: GeneratedResumeDraft,
        alternative_draft: GeneratedResumeDraft,
        cover_letter_text: str | None,
        application_notes: str,
        contact_line: str | None = None,
        export_pdf: bool = True,
        base_pdf_path: Path | None = None,
    ) -> list[Path]:
        target_dir = resolve_safe_package_dir(output_dir, job_id)
        target_dir.mkdir(parents=True, exist_ok=True)

        files_to_write: list[tuple[str, str]] = [
            ("resume_primary.md", primary_draft.content_markdown),
            ("resume_alternative.md", alternative_draft.content_markdown),
            ("application_notes.md", application_notes.rstrip() + "\n"),
        ]
        if cover_letter_text is not None:
            files_to_write.append(("cover_letter.md", cover_letter_text.rstrip() + "\n"))

        exported: list[Path] = []
        for filename, content in files_to_write:
            out_path = (target_dir / filename).resolve()
            if not out_path.is_relative_to(target_dir):
                raise ValueError(f"Unsafe artifact file path: {out_path}")
            out_path.write_text(content, encoding="utf-8")
            exported.append(out_path)

        if export_pdf:
            primary_pdf_path = (target_dir / "resume_primary.pdf").resolve()
            if not primary_pdf_path.is_relative_to(target_dir):
                raise ValueError(f"Unsafe PDF artifact path: {primary_pdf_path}")
            if base_pdf_path is not None and base_pdf_path.exists():
                primary_pdf_path.write_bytes(base_pdf_path.read_bytes())
            else:
                compile_markdown_to_ats_pdf(
                    primary_draft.content_markdown, primary_pdf_path, contact_line=contact_line
                )
            exported.append(primary_pdf_path)

            alt_pdf_path = (target_dir / "resume_alternative.pdf").resolve()
            if not alt_pdf_path.is_relative_to(target_dir):
                raise ValueError(f"Unsafe PDF artifact path: {alt_pdf_path}")
            compile_markdown_to_ats_pdf(
                alternative_draft.content_markdown, alt_pdf_path, contact_line=contact_line
            )
            exported.append(alt_pdf_path)
        return exported

    def prepare_package(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        *,
        evaluation: JobEvaluationResult | None = None,
        base_resume_id: str | None = None,
        raw_resume_text: str | None = None,
        with_cover_letter: bool = True,
        use_ai: bool = False,
        dry_run: bool = False,
        output_dir: Path | str | None = None,
        contact_line: str | None = None,
        export_pdf: bool = True,
        use_base_as_primary: bool = True,
    ) -> PreparedPackageResult:
        """Prepare a dual-resume pending_approval application package for one job."""
        resolved_base_resume_id = base_resume_id
        resolved_raw_text = raw_resume_text
        base_pdf_path: Path | None = None
        latest_resume = self.package_repo.get_latest_resume(candidate.id)
        if latest_resume is not None:
            if resolved_base_resume_id is None:
                resolved_base_resume_id = str(latest_resume["id"])
            if resolved_raw_text is None:
                resolved_raw_text = str(latest_resume.get("raw_text") or "")
            if use_base_as_primary and latest_resume.get("file_path"):
                try:
                    candidate_pdf = resolve_safe_base_resume_path(str(latest_resume["file_path"]))
                    if candidate_pdf.exists() and candidate_pdf.suffix.lower() == ".pdf":
                        base_pdf_path = candidate_pdf
                except ValueError:
                    base_pdf_path = None

        facts = parse_candidate_facts(
            candidate,
            raw_resume_text=resolved_raw_text,
            source_resume_id=resolved_base_resume_id,
        )

        if not dry_run:
            if self.candidate_repo.get_profile(candidate.id) is None:
                sync_candidate_profile_to_db(candidate, self.candidate_repo)
            facts = sync_resume_facts_to_db(
                self.candidate_repo,
                candidate.id,
                facts,
                source_resume_id=resolved_base_resume_id,
            )
            if resolved_base_resume_id is not None:
                category_counts = dict(Counter(f.fact_category for f in facts))
                self.package_repo.update_resume_parsed_json(
                    resolved_base_resume_id,
                    {
                        "fact_count": len(facts),
                        "categories": category_counts,
                        "fact_ids": [f.id for f in facts],
                    },
                )

        resolved_eval = (
            evaluation
            if evaluation is not None
            else self._hydrate_latest_evaluation(job.id, candidate.id)
        )
        primary_focus, alt_focus = self.tailor.select_positioning_angles(
            job, candidate, resolved_eval
        )

        if base_pdf_path is not None:
            primary_draft = GeneratedResumeDraft(
                positioning_type="primary",
                positioning_focus=f"Base Primary Resume ({base_pdf_path.name})",
                content_markdown=(
                    (resolved_raw_text or "").strip()
                    or f"# {candidate.full_name}\n\nBase primary resume: {base_pdf_path.name}\n"
                ),
                source_fact_ids=[f.id for f in facts],
                model_run_id=None,
                validation=FactualValidationResult(passed=True, issues=[]),
            )
            alternative_draft = self.tailor.generate_resume(
                job,
                candidate,
                facts,
                positioning_type="alternative",
                positioning_focus=primary_focus,
                use_ai=use_ai,
            )
            cover_letter_focus = alternative_draft.positioning_focus
        else:
            primary_draft = self.tailor.generate_resume(
                job,
                candidate,
                facts,
                positioning_type="primary",
                positioning_focus=primary_focus,
                use_ai=use_ai,
            )
            alternative_draft = self.tailor.generate_resume(
                job,
                candidate,
                facts,
                positioning_type="alternative",
                positioning_focus=alt_focus,
                use_ai=use_ai,
            )
            cover_letter_focus = primary_draft.positioning_focus

        cover_letter_text: str | None = None
        cover_letter_validation: FactualValidationResult | None = None
        cl_run_id: str | None = None
        if with_cover_letter:
            cover_letter_text, cl_fact_ids, cl_run_id = self.tailor.generate_cover_letter(
                job,
                candidate,
                facts,
                positioning_focus=cover_letter_focus,
                use_ai=use_ai,
            )
            cover_letter_validation = validate_cover_letter_claims(
                cover_letter_text,
                cl_fact_ids,
                facts,
                candidate,
                taxonomy=self.tailor.taxonomy,
            )

        application_notes = self._build_application_notes(
            job=job,
            candidate=candidate,
            evaluation=resolved_eval,
            primary_draft=primary_draft,
            alternative_draft=alternative_draft,
            cover_letter_validation=cover_letter_validation,
        )

        package_passed = bool(
            primary_draft.validation.passed
            and alternative_draft.validation.passed
            and (cover_letter_validation.passed if cover_letter_validation is not None else True)
        )

        if dry_run:
            preview_pkg = ResumePackage(
                id="pkg_dry_run",
                job_id=job.id,
                candidate_id=candidate.id,
                primary_resume_version_id="rver_dry_run_primary",
                alternative_resume_version_id="rver_dry_run_alternative",
                cover_letter_text=cover_letter_text,
                recommended_positioning=primary_draft.positioning_focus,
                factual_validation_passed=package_passed,
                approval_status=ApplicationStatus.PENDING_APPROVAL,
                created_at_utc=utc_now_iso(),
            )
            return PreparedPackageResult(
                package=preview_pkg,
                package_id=None,
                primary_draft=primary_draft,
                alternative_draft=alternative_draft,
                cover_letter_validation=cover_letter_validation,
                application_notes=application_notes,
                exported_files=[],
            )

        primary_ver_id = self.package_repo.save_resume_version(
            candidate_id=candidate.id,
            base_resume_id=resolved_base_resume_id,
            job_id=job.id,
            positioning_type="primary",
            positioning_focus=primary_draft.positioning_focus,
            content_markdown=primary_draft.content_markdown,
            source_fact_ids=primary_draft.source_fact_ids,
            model_run_id=primary_draft.model_run_id,
            validation_model_run_id=primary_draft.validation.ai_model_run_id,
            factual_validation_passed=primary_draft.validation.passed,
        )
        alt_ver_id = self.package_repo.save_resume_version(
            candidate_id=candidate.id,
            base_resume_id=resolved_base_resume_id,
            job_id=job.id,
            positioning_type="alternative",
            positioning_focus=alternative_draft.positioning_focus,
            content_markdown=alternative_draft.content_markdown,
            source_fact_ids=alternative_draft.source_fact_ids,
            model_run_id=alternative_draft.model_run_id,
            validation_model_run_id=alternative_draft.validation.ai_model_run_id,
            factual_validation_passed=alternative_draft.validation.passed,
        )
        # Hard invariant: always persisted strictly as 'pending_approval';
        # never creates rows in the applications table.
        package_id = self.package_repo.save_application_package(
            job_id=job.id,
            candidate_id=candidate.id,
            primary_resume_version_id=primary_ver_id,
            alternative_resume_version_id=alt_ver_id,
            cover_letter_text=cover_letter_text,
            cover_letter_model_run_id=cl_run_id,
            application_notes=application_notes,
            recommended_positioning=primary_draft.positioning_focus,
            factual_validation_passed=package_passed,
        )

        if self.tailor.ai_run_repo is not None:
            provenance_ids = [
                rid
                for rid in (
                    primary_draft.model_run_id,
                    primary_draft.validation.ai_model_run_id,
                    alternative_draft.model_run_id,
                    alternative_draft.validation.ai_model_run_id,
                    cl_run_id,
                )
                if rid
            ]
            if provenance_ids:
                self.tailor.ai_run_repo.backfill_package_provenance(
                    provenance_ids,
                    application_package_id=package_id,
                    candidate_id=candidate.id,
                )

        stored_pkg = self.package_repo.get_application_package(package_id)
        created_at = (
            str(stored_pkg["created_at_utc"]) if stored_pkg is not None else utc_now_iso()
        )
        contract_pkg = ResumePackage(
            id=package_id,
            job_id=job.id,
            candidate_id=candidate.id,
            primary_resume_version_id=primary_ver_id,
            alternative_resume_version_id=alt_ver_id,
            cover_letter_text=cover_letter_text,
            recommended_positioning=primary_draft.positioning_focus,
            factual_validation_passed=package_passed,
            approval_status=ApplicationStatus.PENDING_APPROVAL,
            created_at_utc=created_at,
        )

        exported_files: list[Path] = []
        if output_dir is not None:
            exported_files = self._export_local_artifacts(
                output_dir=output_dir,
                job_id=job.id,
                primary_draft=primary_draft,
                alternative_draft=alternative_draft,
                cover_letter_text=cover_letter_text,
                application_notes=application_notes,
                contact_line=contact_line,
                export_pdf=export_pdf,
                base_pdf_path=base_pdf_path,
            )

        return PreparedPackageResult(
            package=contract_pkg,
            package_id=package_id,
            primary_draft=primary_draft,
            alternative_draft=alternative_draft,
            cover_letter_validation=cover_letter_validation,
            application_notes=application_notes,
            exported_files=exported_files,
        )
