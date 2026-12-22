"""Deterministic and AI-assisted factual validation for tailored resumes and cover letters."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from ai.router import TaskRouter
from core.config import load_yaml_config
from core.contracts import CandidateProfile, SkillProficiency
from database.repositories.ai_runs import AIRunRepository
from matching.config import load_scoring_config
from matching.taxonomy import SkillTaxonomy
from resumes.parser import VerifiedFact
from resumes.pii import redact_contact_pii

_PII_PLACEHOLDER_RE = re.compile(
    r"\[(?:CANDIDATE_NAME|EMAIL|PHONE|PROFILE_URL)(?:_\d+)?\]"
)
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_MD_HEADING_PREFIX_RE = re.compile(r"(?m)^#{1,6}\s+(?:\d+(?:\.\d+)*\.?\s+)?")
_MD_LIST_NUM_PREFIX_RE = re.compile(r"(?m)^\s*\d+[.)]\s+")
_YEAR_MONTH_RE = re.compile(r"\b(?:19|20)\d{2}-\d{2}\b")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_DATE_RANGE_IN_TEXT_RE = re.compile(
    r"\b(?:19|20)\d{2}(?:-\d{2})?\s*[-–—/]\s*(?:(?:19|20)\d{2}(?:-\d{2})?|Present|Current)\b",
    re.IGNORECASE,
)
_GPA_DENOMINATOR_RE = re.compile(
    r"(\b\d+(?:\.\d+)?)\s*/\s*(?:10(?:\.0+)?|4(?:\.0+)?|100(?:\.0+)?)\b"
)
_TECH_VERSION_RE = re.compile(
    r"\b24/7\b"
    r"|\b(?:TLS|SSL|HTTP|HTTPS|OAuth|IPv|SHA|AES|UTF|ISO|SOC|PCI|RHEL|CentOS|"
    r"Ubuntu|Debian|Alpine|Python|Go|Java|Node\.?js|PostgreSQL|Postgres|MySQL|"
    r"Terraform|Kubernetes|Docker)\s*[-/]?\s*v?\d+(?:\.\d+)*"
    r"(?![\s-]*(?:years?|yrs?|months?|weeks?|days?|%|\+))\b"
    r"|\b(?!(?:cgpa|gpa|score|grade|ratio|by|to|of|at|in|on|from|with|over|"
    r"under|near|nearly|above|below|around|only|saved|cost)\b)"
    r"[A-Za-z][A-Za-z0-9._-]{1,20}\s+v?\d+\.\d+(?:\.\d+)*"
    r"(?![\s-]*(?:years?|yrs?|months?|weeks?|days?|%|\+|lpa|l\b))\b"
    r"|\bv\d+(?:\.\d+)+\b",
    re.IGNORECASE,
)
_METRIC_RE = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"(?P<currency>[$₹€£]\s*)?"
    r"(?P<number>\d[\d,]*(?:\.\d+)?)"
    r"(?P<plus>\+)?"
    r"(?:\s*(?P<unit>%|percent|x|k|m|b|cr|crore|lakh|lakhs|lpa|l|"
    r"ms|s|sec|secs|seconds?|min|mins|minutes?|hr|hrs|hours?|"
    r"days?|weeks?|months?|years?|yrs?|gb|tb|mb|kb))?"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

_TIME_UNIT_MAP: dict[str, str] = {
    "ms": "ms",
    "s": "s",
    "sec": "s",
    "secs": "s",
    "second": "s",
    "seconds": "s",
    "min": "min",
    "mins": "min",
    "minute": "min",
    "minutes": "min",
    "hr": "hr",
    "hrs": "hr",
    "hour": "hr",
    "hours": "hr",
    "day": "day",
    "days": "day",
    "week": "week",
    "weeks": "week",
    "month": "month",
    "months": "month",
}

_INFLATING_SKILL_LABEL_RE = re.compile(
    r"\b(?:production|core\s+production|practical|core\s+skills|primary\s+skills|"
    r"expert|advanced|mastery|proficient)\b",
    re.IGNORECASE,
)
_EXPOSURE_LEARNING_LABEL_RE = re.compile(
    r"\b(?:limited(?:\s+exposure)?|learning|ongoing\s+learning|familiarity|"
    r"exposure|sandbox|foundational|exploring|basic)\b",
    re.IGNORECASE,
)
_NON_PRODUCTION_QUALIFIER_RE = re.compile(
    r"\b(?:non-?production|not\s+(?:in\s+)?production|not\s+primary\s+production|"
    r"limited(?:\s+exposure)?|learning|currently\s+learning|ongoing\s+learning|"
    r"familiarity|exposure|sandbox|staging\s+only|self-?study|foundational|basic)\b",
    re.IGNORECASE,
)
_OWNERSHIP_OR_PROD_RE = re.compile(
    r"\b(?:production|prod|extensive|expert|expertise|mastery|proficient|"
    r"architected|spearheaded|owned|led|delivered|managed|seasoned|heavy)\b",
    re.IGNORECASE,
)
_SDLC_ENV_LIST_RE = re.compile(
    r"\b(?:dev|development|qa|test|testing|staging|uat|non-?prod)"
    r"(?:\s*[,/]\s*(?:dev|development|qa|test|testing|staging|uat|non-?prod))*"
    r",?\s+and\s+production(?:\s+environments?)?\b",
    re.IGNORECASE,
)
_PAREN_ANNOTATION_RE = re.compile(
    r"^(?:limited(?:\s+exposure)?|learning|currently\s+learning|ongoing\s+learning|"
    r"production|practical|familiarity|sandbox|exposure|basic|self-?study|"
    r"\d+(?:\.\d+)?\s*(?:years?|yrs?|months?|mos?))$",
    re.IGNORECASE,
)

_GENERIC_EXP_SUBHEADINGS = frozenset(
    {
        "achievements",
        "key achievements",
        "highlights",
        "responsibilities",
        "selected achievements",
        "impact",
    }
)
_FILLER_SKILL_TOKENS = frozenset(
    {
        "",
        "none",
        "n/a",
        "na",
        "production",
        "practical",
        "limited exposure",
        "learning",
        "ongoing learning",
        "familiarity",
    }
)
_ESCAPE_VALIDATION_TAGS_RE = re.compile(
    r"</?\s*(?P<tag>resume_draft|verified_facts|candidate_skills|"
    r"system|assistant|developer)\b(?:[^>\n]{0,80}>)?",
    re.IGNORECASE,
)


class ValidationIssue(BaseModel):
    """Single factual validation error or warning."""

    code: str
    severity: Literal["error", "warning"]
    message: str
    claim_text: str | None = None


class FactualValidationResult(BaseModel):
    """Structured factual validation outcome attached to generated resume drafts."""

    passed: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    cited_fact_ids: list[str] = Field(default_factory=list)
    missing_fact_ids: list[str] = Field(default_factory=list)
    inflated_skills: list[str] = Field(default_factory=list)
    unsupported_numbers: list[str] = Field(default_factory=list)
    unsupported_employers: list[str] = Field(default_factory=list)
    ai_model_run_id: str | None = None


class ResumeValidationAIOutput(BaseModel):
    """Expected JSON output schema for the resume_validation AI prompt."""

    passed: bool
    issues: list[str] = Field(default_factory=list)
    inflated_skills: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    confidence_score: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)


@lru_cache(maxsize=1)
def _default_taxonomy() -> SkillTaxonomy:
    for candidate_path in (
        Path(__file__).resolve().parents[2] / "config" / "scoring.yaml",
        Path("config/scoring.yaml"),
    ):
        if candidate_path.exists():
            return SkillTaxonomy.from_scoring_config(load_scoring_config(candidate_path))
    return SkillTaxonomy([])


def _resolve_prompts_dir(prompts_dir: Path | None) -> Path:
    if prompts_dir is not None:
        return prompts_dir
    module_prompts = Path(__file__).resolve().parents[2] / "config" / "prompts"
    if module_prompts.exists():
        return module_prompts
    return Path("config/prompts")


def _dedup_preserve(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _classify_section_name(heading: str) -> str:
    low = re.sub(r"[^a-z0-9\s&/]+", " ", heading.lower()).strip()
    if any(tok in low for tok in ("experience", "employment", "work history")):
        return "experience"
    if any(
        tok in low
        for tok in ("skill", "tech stack", "technical stack", "tools", "technologies")
    ):
        return "skills"
    if "education" in low or "academic" in low:
        return "education"
    if any(tok in low for tok in ("award", "certification", "honor", "honour", "license")):
        return "awards"
    if "summary" in low or "profile" in low or "objective" in low:
        return "summary"
    return "other"


def _split_markdown_sections(content_markdown: str) -> list[tuple[str, str, list[str]]]:
    """Return list of (section_kind, raw_heading, lines) preserving document order."""
    sections: list[tuple[str, str, list[str]]] = []
    current_kind = "header"
    current_heading = ""
    current_lines: list[str] = []
    seen_top_title = False

    for line in content_markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            sections.append((current_kind, current_heading, current_lines))
            current_heading = stripped[3:].strip()
            current_kind = _classify_section_name(current_heading)
            current_lines = []
            continue
        if stripped.startswith("# ") and not stripped.startswith("## "):
            title_text = stripped[2:].strip()
            if seen_top_title and _classify_section_name(title_text) != "other":
                sections.append((current_kind, current_heading, current_lines))
                current_heading = title_text
                current_kind = _classify_section_name(title_text)
                current_lines = []
                continue
            seen_top_title = True
        current_lines.append(line)

    sections.append((current_kind, current_heading, current_lines))
    return sections


def _compile_skill_patterns(skill_name: str, taxonomy: SkillTaxonomy) -> list[re.Pattern[str]]:
    canon = taxonomy.canonicalize(skill_name)
    candidates = [skill_name.strip()]
    if canon and canon.lower() != skill_name.strip().lower():
        candidates.append(canon)
    for entry in getattr(taxonomy, "_entries", []):
        if entry.canonical.lower() == canon.lower():
            candidates.extend(entry.aliases)
            candidates.extend(entry.case_sensitive_aliases)

    patterns: list[re.Pattern[str]] = []
    seen: set[str] = set()
    for alias in candidates:
        cleaned = re.sub(r"\s+", " ", alias.strip())
        if not cleaned or cleaned.lower() in seen:
            continue
        seen.add(cleaned.lower())
        parts = [re.escape(p) for p in cleaned.split(" ")]
        body = r"\s+".join(parts)
        prefix = r"(?<!\w)" if not cleaned[0].isalnum() else r"\b"
        suffix = r"(?!\w)" if not cleaned[-1].isalnum() else r"\b"
        flags = 0 if cleaned in ("Go", "AKV", "ADF") else re.IGNORECASE
        patterns.append(re.compile(f"{prefix}{body}{suffix}", flags))
    return patterns


def _check_employers_and_dates(
    sections: list[tuple[str, str, list[str]]],
    verified_facts: Sequence[VerifiedFact],
    candidate: CandidateProfile,
) -> tuple[list[ValidationIssue], list[str], set[str], set[str]]:
    issues: list[ValidationIssue] = []
    unsupported_employers: list[str] = []

    known_employers: set[str] = set()
    employer_years: dict[str, set[str]] = {}
    employer_year_months: dict[str, set[str]] = {}
    known_years: set[str] = set()
    known_year_months: set[str] = set()

    for exp in candidate.experiences:
        emp = exp.employer.strip()
        if not emp:
            continue
        emp_low = emp.lower()
        known_employers.add(emp_low)
        yr_set = employer_years.setdefault(emp_low, set())
        ym_set = employer_year_months.setdefault(emp_low, set())
        for text in [exp.start_date, exp.end_date or "", exp.summary, *exp.verified_achievements]:
            for ym in _YEAR_MONTH_RE.findall(text):
                known_year_months.add(ym)
                ym_set.add(ym)
            for yr in _YEAR_RE.findall(text):
                known_years.add(yr)
                yr_set.add(yr)

    for fact in verified_facts:
        if not fact.verified or fact.fact_category not in (
            "employer",
            "role",
            "achievement",
            "summary",
        ):
            continue
        meta_emp = str(fact.metadata.get("employer") or "").strip()
        if fact.fact_category == "employer":
            meta_emp = meta_emp or fact.fact_text.strip()
        if meta_emp:
            emp_low = meta_emp.lower()
            known_employers.add(emp_low)
            yr_set = employer_years.setdefault(emp_low, set())
            ym_set = employer_year_months.setdefault(emp_low, set())
        else:
            yr_set = None
            ym_set = None

        sources = [
            fact.fact_text,
            str(fact.metadata.get("start_date") or ""),
            str(fact.metadata.get("end_date") or ""),
        ]
        for text in sources:
            for ym in _YEAR_MONTH_RE.findall(text):
                known_year_months.add(ym)
                if ym_set is not None:
                    ym_set.add(ym)
            for yr in _YEAR_RE.findall(text):
                known_years.add(yr)
                if yr_set is not None:
                    yr_set.add(yr)

    exp_lines: list[str] = []
    for kind, _heading, lines in sections:
        if kind == "experience":
            exp_lines.extend(lines)

    for raw_line in exp_lines:
        stripped = raw_line.strip()
        if not stripped:
            continue

        is_subheading = stripped.startswith("###")
        heading_body = re.sub(r"^#{1,6}\s*", "", stripped).strip()
        is_bullet = stripped.startswith(("- ", "* ", "+ "))
        has_header_cue = bool(
            _DATE_RANGE_IN_TEXT_RE.search(stripped)
            or (
                not is_bullet
                and (
                    "|" in stripped
                    or " — " in stripped
                    or " – " in stripped
                    or " at " in stripped.lower()
                )
            )
            or (is_bullet and stripped.startswith(("- **", "* **")) and _YEAR_RE.search(stripped))
        )

        matched_employers = [
            emp
            for emp in known_employers
            if re.search(rf"(?<!\w){re.escape(emp)}(?!\w)", stripped.lower())
        ]

        if is_subheading:
            if heading_body.lower() not in _GENERIC_EXP_SUBHEADINGS and not matched_employers:
                unsupported_employers.append(heading_body)
                issues.append(
                    ValidationIssue(
                        code="unverified_employer_or_date",
                        severity="error",
                        message=f"Unverified employer in Experience heading: '{heading_body}'.",
                        claim_text=heading_body,
                    )
                )
        elif has_header_cue and not matched_employers:
            unsupported_employers.append(heading_body)
            issues.append(
                ValidationIssue(
                    code="unverified_employer_or_date",
                    severity="error",
                    message=f"Unverified employer in Experience role line: '{heading_body}'.",
                    claim_text=heading_body,
                )
            )

        line_yms = _YEAR_MONTH_RE.findall(stripped)
        line_yrs = _YEAR_RE.findall(stripped)
        for ym in line_yms:
            allowed_yms = (
                set().union(*(employer_year_months.get(emp, set()) for emp in matched_employers))
                if matched_employers
                else known_year_months
            )
            if ym not in allowed_yms:
                issues.append(
                    ValidationIssue(
                        code="unverified_employer_or_date",
                        severity="error",
                        message=f"Unverified date '{ym}' in Experience section.",
                        claim_text=ym,
                    )
                )
        for yr in line_yrs:
            allowed_yrs = (
                set().union(*(employer_years.get(emp, set()) for emp in matched_employers))
                if matched_employers
                else known_years
            )
            if yr not in allowed_yrs:
                issues.append(
                    ValidationIssue(
                        code="unverified_employer_or_date",
                        severity="error",
                        message=f"Unverified year '{yr}' in Experience section.",
                        claim_text=yr,
                    )
                )

    return issues, _dedup_preserve(unsupported_employers), known_years, known_year_months


def _parse_metric_tokens(
    text: str,
    *,
    strip_years: set[str] | None = None,
) -> list[tuple[str, float, str, bool]]:
    """Extract normalized metric signatures (raw_text, value, category, has_plus)."""
    cleaned = _PII_PLACEHOLDER_RE.sub(" ", text)
    cleaned = _URL_RE.sub(" ", cleaned)
    cleaned = _MD_HEADING_PREFIX_RE.sub("", cleaned)
    cleaned = _MD_LIST_NUM_PREFIX_RE.sub("", cleaned)
    cleaned = _GPA_DENOMINATOR_RE.sub(r"\1", cleaned)
    cleaned = _TECH_VERSION_RE.sub(" ", cleaned)
    cleaned = _YEAR_MONTH_RE.sub(" ", cleaned)
    cleaned = _DATE_RANGE_IN_TEXT_RE.sub(" ", cleaned)

    tokens: list[tuple[str, float, str, bool]] = []
    for match in _METRIC_RE.finditer(cleaned):
        raw = match.group(0).strip()
        num_str = match.group("number").replace(",", "")
        if (
            strip_years
            and num_str in strip_years
            and not match.group("currency")
            and not match.group("unit")
            and not match.group("plus")
        ):
            continue
        value = float(num_str)
        currency = (match.group("currency") or "").strip()
        unit = (match.group("unit") or "").strip().lower()
        has_plus = bool(match.group("plus"))

        if unit in ("%", "percent"):
            category = "percent"
        elif unit == "x":
            category = "multiplier"
        elif currency:
            scale = {"k": 1_000.0, "m": 1_000_000.0, "b": 1_000_000_000.0}.get(unit)
            if scale is not None:
                value *= scale
                category = f"currency:{currency}"
            else:
                category = f"currency:{currency}:{unit}" if unit else f"currency:{currency}"
        elif unit in ("years", "year", "yrs"):
            category = "years"
        elif unit in _TIME_UNIT_MAP:
            category = f"time:{_TIME_UNIT_MAP[unit]}"
        elif unit in ("kb", "mb", "gb", "tb"):
            category = f"storage:{unit}"
        elif unit in ("k", "m", "b", "cr", "crore", "lakh", "lakhs", "lpa", "l"):
            scale_map = {"k": 1_000.0}
            if unit in scale_map:
                value *= scale_map[unit]
                category = "count"
            else:
                category = f"scale:{unit}"
        else:
            category = "count"

        tokens.append((raw, value, category, has_plus))
    return tokens


def _check_grounded_metrics(
    sections: list[tuple[str, str, list[str]]],
    verified_facts: Sequence[VerifiedFact],
    candidate: CandidateProfile,
    known_exp_years: set[str],
) -> tuple[list[ValidationIssue], list[str]]:
    grounded_texts: list[str] = []
    education_award_years: set[str] = set()

    for fact in verified_facts:
        if not fact.verified:
            continue
        if fact.fact_category == "skill":
            # Never leak numeric skill.years_used integers into general metric grounding.
            continue
        cleaned_fact_txt = re.sub(r"\byears\s*=\s*\d+(?:\.\d+)?\b", "", fact.fact_text)
        grounded_texts.append(cleaned_fact_txt)
        if fact.fact_category in ("education", "award"):
            education_award_years.update(_YEAR_RE.findall(fact.fact_text))

    for exp in candidate.experiences:
        if exp.summary.strip():
            grounded_texts.append(exp.summary)
        grounded_texts.extend(a for a in exp.verified_achievements if a.strip())

    all_verified_years = known_exp_years | education_award_years
    grounded_tokens: list[tuple[str, float, str, bool]] = []
    for txt in grounded_texts:
        grounded_tokens.extend(
            _parse_metric_tokens(txt, strip_years=all_verified_years)
        )

    grounded_full_text = "\n".join(grounded_texts).lower()

    def _is_metric_grounded(val: float, category: str, has_plus: bool) -> bool:
        if category == "years" and candidate.total_experience_years is not None:
            if abs(val - float(candidate.total_experience_years)) < 1e-6:
                return True
        for _raw, g_val, g_cat, g_plus in grounded_tokens:
            if abs(val - g_val) > 1e-6:
                continue
            if category != g_cat:
                continue
            if has_plus and not g_plus:
                val_text = f"{val:g}"
                if not re.search(
                    rf"\b(?:over|more than|at least)\s+{re.escape(val_text)}\b",
                    grounded_full_text,
                ):
                    continue
            return True
        return False

    issues: list[ValidationIssue] = []
    unsupported_numbers: list[str] = []

    for _kind, _heading, lines in sections:
        section_text = "\n".join(lines)
        if not section_text.strip():
            continue
        for raw, val, category, has_plus in _parse_metric_tokens(
            section_text,
            strip_years=all_verified_years,
        ):
            if not _is_metric_grounded(val, category, has_plus):
                unsupported_numbers.append(raw)
                issues.append(
                    ValidationIssue(
                        code="ungrounded_metric",
                        severity="error",
                        message=f"Quantitative metric '{raw}' is not grounded in verified facts.",
                        claim_text=raw,
                    )
                )

    return issues, _dedup_preserve(unsupported_numbers)


_PRECEDING_EXPOSURE_PHRASE_RE = re.compile(
    r"\b(?:limited(?:\s+exposure)?|additional\s+exposure|ongoing\s+learning|"
    r"currently\s+learning|learning|familiarity|exposure|"
    r"foundational(?:\s+knowledge)?|basic(?:\s+knowledge)?)"
    r"\s+(?:to|with|in|of)\s+([^.;!\n]{0,50})$",
    re.IGNORECASE,
)


def _has_preceding_exposure_phrase(text: str, match_start: int) -> bool:
    leading = text[max(0, match_start - 85) : match_start]
    m = _PRECEDING_EXPOSURE_PHRASE_RE.search(leading)
    if not m:
        return False
    between = m.group(1)
    return not _OWNERSHIP_OR_PROD_RE.search(between)


def _has_adjacent_exposure_qualifier(
    text: str,
    match_start: int,
    match_end: int,
) -> bool:
    trailing = text[match_end : match_end + 45]
    if re.match(
        r"^\s*\([^)]*(?:limited(?:\s+exposure)?|learning|familiarity|"
        r"exposure|sandbox|basic|self-?study)[^)]*\)",
        trailing,
        re.IGNORECASE,
    ):
        return True
    return _has_preceding_exposure_phrase(text, match_start)


def _ci_wrap(expr: str, case_sensitive: bool) -> str:
    return f"(?i:{expr})" if case_sensitive else expr


def _build_direct_inflation_regex(pat: re.Pattern[str]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    pat_src = pat.pattern
    case_sensitive = (pat.flags & re.IGNORECASE) == 0
    flags = 0 if case_sensitive else re.IGNORECASE

    p1 = _ci_wrap(
        r"\b(?:production|prod)\s+(?:experience\s+(?:with|in)\s+|usage\s+of\s+)?",
        case_sensitive,
    )
    p2 = _ci_wrap(r"\bextensive\s+(?:experience\s+(?:with|in)\s+)?", case_sensitive)
    p3 = _ci_wrap(r"\bexpert\s+(?:in|with)\s+", case_sensitive)
    p4 = _ci_wrap(r"\bproficient\s+(?:in|with)\s+", case_sensitive)
    p5 = _ci_wrap(r"\barchitected\s+(?:production\s+|enterprise\s+)?", case_sensitive)
    p6 = _ci_wrap(r"\bmastery\s+(?:of|in)\s+", case_sensitive)
    p7 = _ci_wrap(
        r"\b(?:led|owned|delivered|managed|spearheaded)\s+(?:enterprise\s+|production\s+|global\s+)?",
        case_sensitive,
    )
    s1 = _ci_wrap(r"\s+in\s+production\b", case_sensitive)
    neg_p = _ci_wrap(r"\b(?:non-?production|not\s+(?:in\s+)?production)\s+", case_sensitive)

    direct_re = re.compile(
        f"(?:{p1}{pat_src}|{p2}{pat_src}|{p3}{pat_src}|{p4}{pat_src}"
        f"|{p5}{pat_src}|{p6}{pat_src}|{p7}{pat_src}|{pat_src}{s1})",
        flags,
    )
    negation_re = re.compile(f"{neg_p}{pat_src}", flags)
    return direct_re, negation_re


def _check_proficiency_inflation(
    sections: list[tuple[str, str, list[str]]],
    verified_facts: Sequence[VerifiedFact],
    candidate: CandidateProfile,
    taxonomy: SkillTaxonomy,
    *,
    require_exposure_qualifier_in_prose: bool = False,
) -> tuple[list[ValidationIssue], list[str]]:
    low_prof_skills: dict[str, tuple[str, SkillProficiency]] = {}

    for skill in candidate.skills:
        if skill.proficiency in (SkillProficiency.LIMITED_EXPOSURE, SkillProficiency.LEARNING):
            canon = taxonomy.canonicalize(skill.name)
            low_prof_skills[canon.lower()] = (canon, skill.proficiency)

    for fact in verified_facts:
        if fact.fact_category == "skill" and fact.proficiency in (
            SkillProficiency.LIMITED_EXPOSURE,
            SkillProficiency.LEARNING,
        ):
            raw_name = str(fact.metadata.get("skill_name") or "").strip()
            if not raw_name:
                raw_name = fact.fact_text.split("(", 1)[0].strip()
            if raw_name:
                canon = taxonomy.canonicalize(raw_name)
                low_prof_skills.setdefault(canon.lower(), (canon, fact.proficiency))

    if not low_prof_skills:
        return [], []

    skill_patterns = {
        key: _compile_skill_patterns(canon, taxonomy)
        for key, (canon, _prof) in low_prof_skills.items()
    }

    issues: list[ValidationIssue] = []
    inflated: list[str] = []

    verified_achievement_norms: set[str] = set()
    for fact in verified_facts:
        if fact.verified and fact.fact_category == "achievement":
            norm_f = re.sub(r"\s+", " ", fact.fact_text).strip().rstrip(".").lower()
            if norm_f:
                verified_achievement_norms.add(norm_f)
    for exp in candidate.experiences:
        for ach in exp.verified_achievements:
            norm_a = re.sub(r"\s+", " ", ach).strip().rstrip(".").lower()
            if norm_a:
                verified_achievement_norms.add(norm_a)

    for kind, heading, lines in sections:
        subheading = heading
        for raw_line in lines:
            stripped = raw_line.strip()
            if not stripped:
                continue
            if stripped.startswith("###"):
                subheading = stripped[3:].strip()
                continue

            line_no_md = re.sub(r"\*\*|\*", "", stripped)
            norm_bullet = re.sub(
                r"\s+",
                " ",
                re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line_no_md),
            ).strip().rstrip(".").lower()
            is_verbatim_verified_achievement = (
                kind != "skills" and norm_bullet in verified_achievement_norms
            )
            label_prefix = ""
            if ":" in line_no_md and kind == "skills":
                maybe_label, _rest = line_no_md.split(":", 1)
                if len(maybe_label.strip()) <= 45:
                    label_prefix = maybe_label.strip()

            in_inflating_heading = (
                bool(_INFLATING_SKILL_LABEL_RE.search(subheading))
                and not _EXPOSURE_LEARNING_LABEL_RE.search(subheading)
            )
            in_inflating_label = (
                bool(_INFLATING_SKILL_LABEL_RE.search(label_prefix))
                and not _EXPOSURE_LEARNING_LABEL_RE.search(label_prefix)
            )
            in_exposure_context = bool(
                _EXPOSURE_LEARNING_LABEL_RE.search(subheading)
                or _EXPOSURE_LEARNING_LABEL_RE.search(label_prefix)
            )

            for key, (canon, prof) in low_prof_skills.items():
                pats = skill_patterns[key]
                line_matches = [m for p in pats for m in p.finditer(line_no_md)]
                if not line_matches:
                    continue

                if kind == "skills":
                    if in_inflating_heading or in_inflating_label:
                        inflated.append(canon)
                        issues.append(
                            ValidationIssue(
                                code="proficiency_inflation",
                                severity="error",
                                message=(
                                    f"Skill '{canon}' ({prof.value}) placed under "
                                    "production/practical heading or label "
                                    f"('{label_prefix or subheading}')."
                                ),
                                claim_text=stripped,
                            )
                        )
                        continue
                    if not in_exposure_context and not all(
                        _has_adjacent_exposure_qualifier(line_no_md, m.start(), m.end())
                        for m in line_matches
                    ):
                        inflated.append(canon)
                        issues.append(
                            ValidationIssue(
                                code="proficiency_inflation",
                                severity="error",
                                message=(
                                    f"Skill '{canon}' ({prof.value}) listed in Skills "
                                    "section without an exposure/learning subheading or "
                                    "explicit qualifier."
                                ),
                                claim_text=stripped,
                            )
                        )
                        continue

                clauses = re.split(r"[.;\n!]+", line_no_md)
                for clause in clauses:
                    clause_matches = [m for p in pats for m in p.finditer(clause)]
                    if not clause_matches:
                        continue

                    direct_inflated = False
                    for pat in pats:
                        direct_re, negation_re = _build_direct_inflation_regex(pat)
                        if direct_re.search(clause) and not negation_re.search(clause):
                            direct_inflated = True
                            break

                    has_adj_qualifier = all(
                        _has_adjacent_exposure_qualifier(clause, m.start(), m.end())
                        for m in clause_matches
                    )
                    all_preceding_qualified = all(
                        _has_preceding_exposure_phrase(clause, m.start())
                        for m in clause_matches
                    )
                    has_clause_qualifier = bool(_NON_PRODUCTION_QUALIFIER_RE.search(clause))
                    clause_for_ownership = _SDLC_ENV_LIST_RE.sub(" ", clause)
                    has_ownership_or_prod = (
                        False
                        if is_verbatim_verified_achievement
                        else bool(_OWNERSHIP_OR_PROD_RE.search(clause_for_ownership))
                    )

                    # Catch "Architected production AWS EKS and ArgoCD (exposure) pipelines"
                    # where "and <skill>" conjoins it to a production/ownership noun phrase,
                    # unless explicitly scoped by a preceding exposure/learning phrase.
                    conjoined_to_prod = False
                    if not all_preceding_qualified:
                        for pat in pats:
                            case_sensitive = (pat.flags & re.IGNORECASE) == 0
                            flags = 0 if case_sensitive else re.IGNORECASE
                            conj_lead = _ci_wrap(
                                r"\b(?:production|prod|architected|led|owned|delivered|managed)\b",
                                case_sensitive,
                            )
                            conj_and = _ci_wrap(r"\b(?:and|&)\s+", case_sensitive)
                            conj_re = re.compile(
                                f"{conj_lead}[^.;\\n]{{0,50}}{conj_and}{pat.pattern}",
                                flags,
                            )
                            if conj_re.search(clause):
                                conjoined_to_prod = True
                                break

                    wider_inflated = (
                        has_ownership_or_prod
                        and (conjoined_to_prod or not (has_adj_qualifier and has_clause_qualifier))
                    )
                    missing_prose_qualifier = (
                        require_exposure_qualifier_in_prose
                        and not has_adj_qualifier
                        and not has_clause_qualifier
                    )
                    if direct_inflated or wider_inflated or missing_prose_qualifier:
                        inflated.append(canon)
                        issues.append(
                            ValidationIssue(
                                code="proficiency_inflation",
                                severity="error",
                                message=(
                                    f"Skill '{canon}' ({prof.value}) described with inflated "
                                    f"or unqualified claim: '{clause.strip()}'."
                                ),
                                claim_text=clause.strip(),
                            )
                        )
                        break

    return issues, _dedup_preserve(inflated)


def _build_verified_skill_context(
    candidate: CandidateProfile,
    verified_facts: Sequence[VerifiedFact],
    taxonomy: SkillTaxonomy,
) -> tuple[set[str], set[str], set[str]]:
    verified_keys: set[str] = set()
    unverified_declared_keys: set[str] = set()

    for skill in candidate.skills:
        raw_low = skill.name.strip().lower()
        canon_low = taxonomy.canonicalize(skill.name).lower()
        if skill.verified:
            if raw_low:
                verified_keys.add(raw_low)
            if canon_low:
                verified_keys.add(canon_low)
        else:
            if raw_low:
                unverified_declared_keys.add(raw_low)
            if canon_low:
                unverified_declared_keys.add(canon_low)

    unverified_declared_keys -= verified_keys

    evidenced_texts: list[str] = []
    for exp in candidate.experiences:
        if exp.summary.strip():
            evidenced_texts.append(exp.summary)
        evidenced_texts.extend(a for a in exp.verified_achievements if a.strip())
    for skill in candidate.skills:
        if skill.verified and skill.notes and skill.notes.strip():
            evidenced_texts.append(skill.notes)
    for fact in verified_facts:
        if fact.verified and fact.fact_category in (
            "summary",
            "achievement",
            "role",
            "education",
            "award",
        ):
            evidenced_texts.append(fact.fact_text)

    evidenced_prose_skills = {
        s.lower() for s in taxonomy.extract_from_text("\n".join(evidenced_texts))
    }
    return verified_keys, unverified_declared_keys, evidenced_prose_skills


def _extract_skill_items_with_parentheticals(item: str) -> list[str]:
    """Split a skill entry into base skill and any non-annotation parenthetical skills."""
    tokens: list[str] = []
    parens = re.findall(r"\(([^)]*)\)", item)
    base = re.sub(r"\([^)]*\)", "", item).strip().rstrip(".")
    base = re.sub(r"\s+", " ", base).strip()
    if base and base.lower() not in _FILLER_SKILL_TOKENS:
        tokens.append(base)

    for paren_body in parens:
        for part in re.split(r"[,;/|&]+", paren_body):
            cleaned_part = re.sub(r"\s+", " ", part.strip().rstrip(".")).strip()
            if (
                cleaned_part
                and cleaned_part.lower() not in _FILLER_SKILL_TOKENS
                and not _PAREN_ANNOTATION_RE.match(cleaned_part)
            ):
                tokens.append(cleaned_part)
    return tokens


def _check_unverified_skills(
    sections: list[tuple[str, str, list[str]]],
    verified_facts: Sequence[VerifiedFact],
    candidate: CandidateProfile,
    taxonomy: SkillTaxonomy,
) -> list[ValidationIssue]:
    verified_keys, unverified_declared_keys, evidenced_prose_skills = (
        _build_verified_skill_context(candidate, verified_facts, taxonomy)
    )

    def _is_verified_token(tok: str) -> bool:
        tok_low = tok.lower()
        canon_low = taxonomy.canonicalize(tok).lower()
        return tok_low in verified_keys or canon_low in verified_keys

    issues: list[ValidationIssue] = []
    seen_reported: set[tuple[str, str]] = set()

    def _emit_unverified(skill_label: str, context_label: str) -> None:
        key = (skill_label.lower(), context_label)
        if key in seen_reported:
            return
        seen_reported.add(key)
        issues.append(
            ValidationIssue(
                code="unverified_skill",
                severity="error",
                message=(
                    f"Skill '{skill_label}' in {context_label} is not a verified skill "
                    "in candidate profile."
                ),
                claim_text=skill_label,
            )
        )

    for kind, _heading, lines in sections:
        if kind == "skills":
            for raw_line in lines:
                stripped = raw_line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                cleaned = re.sub(r"^\s*(?:[-*+•]+|\d+[.)])\s+", "", stripped)
                cleaned = re.sub(r"\*\*|\*", "", cleaned).strip()
                if ":" in cleaned:
                    _prefix, rest = cleaned.split(":", 1)
                    cleaned = rest.strip()
                if not cleaned:
                    continue

                for tax_skill in taxonomy.extract_from_text(cleaned):
                    if not _is_verified_token(tax_skill):
                        _emit_unverified(tax_skill, "Skills section")

                raw_items = re.split(r"[,;|•]+", cleaned)
                for item in raw_items:
                    for token in _extract_skill_items_with_parentheticals(item):
                        if _is_verified_token(token):
                            continue
                        if re.search(r"\s+(?:and|&)\s+", token, re.IGNORECASE):
                            sub_tokens = [
                                part.strip()
                                for part in re.split(
                                    r"\s+(?:and|&)\s+", token, flags=re.IGNORECASE
                                )
                                if part.strip()
                            ]
                            if sub_tokens and all(_is_verified_token(sub) for sub in sub_tokens):
                                continue
                        _emit_unverified(token, "Skills section")
            continue

        if kind in ("summary", "experience", "other"):
            section_text = "\n".join(lines)
            for tax_skill in taxonomy.extract_from_text(section_text):
                low = tax_skill.lower()
                if low in verified_keys:
                    continue
                if low in unverified_declared_keys:
                    _emit_unverified(tax_skill, f"{kind} section")
                    continue
                if low not in evidenced_prose_skills:
                    _emit_unverified(tax_skill, f"{kind} section")

    return issues


def _validate_citations(
    cited_fact_ids: Sequence[str],
    verified_facts: Sequence[VerifiedFact],
) -> tuple[list[str], list[str], list[ValidationIssue]]:
    issues: list[ValidationIssue] = []
    cleaned_citations = _dedup_preserve([str(fid) for fid in cited_fact_ids])
    fact_map = {fact.id: fact for fact in verified_facts}

    if not cleaned_citations:
        issues.append(
            ValidationIssue(
                code="non_empty_citations",
                severity="error",
                message="Generated content must cite at least one verified source_fact_id.",
            )
        )

    missing_fact_ids: list[str] = []
    for fid in cleaned_citations:
        fact = fact_map.get(fid)
        if fact is None:
            missing_fact_ids.append(fid)
            issues.append(
                ValidationIssue(
                    code="unknown_source_fact_id",
                    severity="error",
                    message=f"Cited source_fact_id '{fid}' does not exist in verified_facts.",
                    claim_text=fid,
                )
            )
        elif not fact.verified:
            issues.append(
                ValidationIssue(
                    code="unverified_fact_cited",
                    severity="error",
                    message=f"Cited fact '{fid}' is marked unverified.",
                    claim_text=fid,
                )
            )
    return cleaned_citations, missing_fact_ids, issues


def validate_resume_claims(
    content_markdown: str,
    cited_fact_ids: Sequence[str],
    verified_facts: Sequence[VerifiedFact],
    candidate: CandidateProfile,
    *,
    taxonomy: SkillTaxonomy | None = None,
) -> FactualValidationResult:
    """Run all mandatory deterministic factual checks on a generated resume."""
    active_taxonomy = taxonomy or _default_taxonomy()
    cleaned_citations, missing_fact_ids, issues = _validate_citations(
        cited_fact_ids, verified_facts
    )
    sections = _split_markdown_sections(content_markdown)

    emp_issues, unsupported_employers, known_exp_years, _known_yms = _check_employers_and_dates(
        sections, verified_facts, candidate
    )
    issues.extend(emp_issues)

    metric_issues, unsupported_numbers = _check_grounded_metrics(
        sections, verified_facts, candidate, known_exp_years
    )
    issues.extend(metric_issues)

    inflation_issues, inflated_skills = _check_proficiency_inflation(
        sections, verified_facts, candidate, active_taxonomy
    )
    issues.extend(inflation_issues)

    issues.extend(_check_unverified_skills(sections, verified_facts, candidate, active_taxonomy))

    passed = not any(issue.severity == "error" for issue in issues)
    return FactualValidationResult(
        passed=passed,
        issues=issues,
        cited_fact_ids=cleaned_citations,
        missing_fact_ids=missing_fact_ids,
        inflated_skills=inflated_skills,
        unsupported_numbers=unsupported_numbers,
        unsupported_employers=unsupported_employers,
    )


def validate_cover_letter_claims(
    cover_letter_text: str,
    cited_fact_ids: Sequence[str],
    verified_facts: Sequence[VerifiedFact],
    candidate: CandidateProfile,
    *,
    taxonomy: SkillTaxonomy | None = None,
) -> FactualValidationResult:
    """Run deterministic factual validation on a generated cover letter."""
    active_taxonomy = taxonomy or _default_taxonomy()
    cleaned_citations, missing_fact_ids, issues = _validate_citations(
        cited_fact_ids, verified_facts
    )

    if not cover_letter_text or not cover_letter_text.strip():
        issues.append(
            ValidationIssue(
                code="empty_cover_letter",
                severity="error",
                message="Cover letter text must not be empty.",
            )
        )
        return FactualValidationResult(
            passed=False,
            issues=issues,
            cited_fact_ids=cleaned_citations,
            missing_fact_ids=missing_fact_ids,
        )

    known_exp_years: set[str] = set()
    for exp in candidate.experiences:
        for text in [exp.start_date, exp.end_date or "", exp.summary, *exp.verified_achievements]:
            known_exp_years.update(_YEAR_RE.findall(text))
    for fact in verified_facts:
        if fact.verified and fact.fact_category in ("employer", "role", "achievement", "summary"):
            known_exp_years.update(_YEAR_RE.findall(fact.fact_text))

    sections = [("summary", "Cover Letter", cover_letter_text.splitlines())]

    metric_issues, unsupported_numbers = _check_grounded_metrics(
        sections, verified_facts, candidate, known_exp_years
    )
    issues.extend(metric_issues)

    inflation_issues, inflated_skills = _check_proficiency_inflation(
        sections,
        verified_facts,
        candidate,
        active_taxonomy,
        require_exposure_qualifier_in_prose=True,
    )
    issues.extend(inflation_issues)

    issues.extend(_check_unverified_skills(sections, verified_facts, candidate, active_taxonomy))

    passed = not any(issue.severity == "error" for issue in issues)
    return FactualValidationResult(
        passed=passed,
        issues=issues,
        cited_fact_ids=cleaned_citations,
        missing_fact_ids=missing_fact_ids,
        inflated_skills=inflated_skills,
        unsupported_numbers=unsupported_numbers,
    )


def _resolve_model_run_id(ai_run_repo: AIRunRepository | None, correlation_id: str) -> str:
    if ai_run_repo is None:
        return correlation_id
    runs = ai_run_repo.get_runs_by_correlation(correlation_id)
    if not runs:
        return correlation_id
    successful = [r for r in runs if r.get("status") in ("success", "fallback_success")]
    chosen = successful[-1] if successful else runs[-1]
    return str(chosen["id"])


def validate_resume_with_ai(
    task_router: TaskRouter,
    content_markdown: str,
    verified_facts: Sequence[VerifiedFact],
    candidate: CandidateProfile,
    base_result: FactualValidationResult,
    *,
    ai_run_repo: AIRunRepository | None = None,
    prompts_dir: Path | None = None,
    job_id: str | None = None,
) -> FactualValidationResult:
    """Run independent AI factual audit with PII stripped; never overrides base failures."""
    redacted_md, _ = redact_contact_pii(content_markdown, full_name=candidate.full_name)
    safe_md = _ESCAPE_VALIDATION_TAGS_RE.sub(
        lambda m: f"[TAG_ESCAPED:{m.group('tag').lower()}]",
        redacted_md,
    )

    anonymized_skills = [
        {
            "name": s.name,
            "proficiency": s.proficiency.value,
            "years_used": s.years_used,
            "verified": s.verified,
        }
        for s in candidate.skills
    ]
    anonymized_facts: list[dict[str, Any]] = []
    for fact in verified_facts:
        fact_txt, _ = redact_contact_pii(fact.fact_text, full_name=candidate.full_name)
        anonymized_facts.append(
            {
                "id": fact.id,
                "category": fact.fact_category,
                "text": fact_txt,
                "proficiency": fact.proficiency.value if fact.proficiency else None,
                "verified": fact.verified,
            }
        )

    prompt_cfg = load_yaml_config(_resolve_prompts_dir(prompts_dir) / "resume_validation.yaml")
    prompt_version = str(prompt_cfg.get("prompt_version", "1.0.0"))
    system_prompt = str(prompt_cfg["system_prompt"]).strip()
    user_prompt = str(prompt_cfg["user_prompt_template"]).format(
        candidate_skills_json=json.dumps(anonymized_skills, indent=2),
        verified_facts_json=json.dumps(anonymized_facts, indent=2),
        deterministic_summary_json=json.dumps(
            {
                "deterministic_passed": base_result.passed,
                "issue_codes": [i.code for i in base_result.issues],
            }
        ),
        redacted_resume_markdown=safe_md,
    )

    context = {"prompt_version": prompt_version, "candidate_id": candidate.id}
    if job_id:
        context["job_id"] = job_id

    response = task_router.execute(
        "resume_validation",
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        response_schema=ResumeValidationAIOutput,
        context=context,
    )
    ai_out = ResumeValidationAIOutput.model_validate(response.content)
    model_run_id = _resolve_model_run_id(ai_run_repo, response.correlation_id)

    merged_issues = list(base_result.issues)
    for msg in ai_out.issues:
        cleaned = msg.strip()
        if cleaned:
            merged_issues.append(
                ValidationIssue(
                    code="ai_factual_audit",
                    severity="error" if not ai_out.passed else "warning",
                    message=cleaned,
                )
            )
    for claim in ai_out.unsupported_claims:
        cleaned = claim.strip()
        if cleaned:
            merged_issues.append(
                ValidationIssue(
                    code="ai_unsupported_claim",
                    severity="error",
                    message=f"AI auditor flagged unsupported claim: {cleaned}",
                    claim_text=cleaned,
                )
            )
    for skill in ai_out.inflated_skills:
        cleaned = skill.strip()
        if cleaned:
            merged_issues.append(
                ValidationIssue(
                    code="ai_proficiency_inflation",
                    severity="error",
                    message=f"AI auditor flagged inflated skill: {cleaned}",
                    claim_text=cleaned,
                )
            )

    if not ai_out.passed and not any(
        i.severity == "error" and i.code.startswith("ai_") for i in merged_issues
    ):
        merged_issues.append(
            ValidationIssue(
                code="ai_factual_audit",
                severity="error",
                message="AI factual auditor rejected resume draft.",
            )
        )

    merged_inflated = _dedup_preserve(
        [*base_result.inflated_skills, *ai_out.inflated_skills]
    )

    # Hard invariant: AI reviewer can NEVER flip deterministic passed=False into passed=True.
    final_passed = bool(
        base_result.passed
        and ai_out.passed
        and not ai_out.inflated_skills
        and not ai_out.unsupported_claims
        and not any(i.severity == "error" for i in merged_issues)
    )

    return base_result.model_copy(
        update={
            "passed": final_passed,
            "issues": merged_issues,
            "inflated_skills": merged_inflated,
            "ai_model_run_id": model_run_id,
        }
    )
