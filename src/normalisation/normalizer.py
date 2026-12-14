"""Deterministic normalisation of raw untrusted job listings into NormalizedJob DTOs."""

from __future__ import annotations

import html
import re
import uuid
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlparse

from core.contracts import NormalizedJob, WorkMode, utc_now_iso
from deduplication.deduplicator import compute_dedup_key
from discovery.base import RawJobListing
from normalisation.locations import canonicalize_location

_BLOCK_TAGS = frozenset(
    {
        "p",
        "br",
        "div",
        "li",
        "ul",
        "ol",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "section",
        "article",
        "blockquote",
    }
)
_IGNORED_TAGS = frozenset({"script", "style", "noscript"})


class _PlainTextHTMLParser(HTMLParser):
    """Stdlib HTMLParser converting untrusted HTML into plain text without tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._ignore_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in _IGNORED_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth == 0 and tag_lower in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in _IGNORED_TAGS and self._ignore_depth > 0:
            self._ignore_depth -= 1
            return
        if self._ignore_depth == 0 and tag_lower in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._ignore_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw.splitlines()]
        non_empty = [line for line in lines if line]
        return "\n".join(non_empty)


def strip_html(raw_html: str | None) -> str:
    """Strip HTML tags/scripts safely from untrusted input and normalize whitespace."""
    if not raw_html:
        return ""
    # Unescape entity-encoded HTML once before parsing so <script>/<style> blocks are stripped.
    unescaped = html.unescape(raw_html)
    parser = _PlainTextHTMLParser()
    parser.feed(unescaped)
    parser.close()
    return parser.get_text()


def validate_source_url(url: str) -> str:
    """Validate that an untrusted source_url uses http/https with a non-empty netloc."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Disallowed or invalid source_url scheme: {cleaned!r}")
    return cleaned


_HYBRID_RE = re.compile(r"\bhybrid\b", re.IGNORECASE)
_REMOTE_HINT_RE = re.compile(
    r"\b(?:remote|work\s+from\s+home|wfh|telecommute|distributed)\b",
    re.IGNORECASE,
)
_REMOTE_NEGATION_RE = re.compile(
    r"\b(?:not\s+remote|no\s+remote|non[-\s]remote|remote\s+(?:access|troubleshooting|support|monitoring|management))\b",
    re.IGNORECASE,
)
_ONSITE_RE = re.compile(
    r"\b(?:on[-\s]?site|in[-\s]?office|work\s+from\s+office|wfo)\b",
    re.IGNORECASE,
)


def infer_work_mode(
    work_mode_hint: str | None,
    location: str | None,
    title: str,
    description: str,
) -> WorkMode:
    """Infer WorkMode conservatively from structured hints, location, title, and text."""
    if work_mode_hint:
        hint = work_mode_hint.strip().lower()
        if "hybrid" in hint:
            return WorkMode.HYBRID
        if "remote" in hint:
            return WorkMode.REMOTE
        if "onsite" in hint or "on-site" in hint or "office" in hint:
            return WorkMode.ONSITE

    header_text = " ".join(part for part in (location or "", title) if part)
    if _HYBRID_RE.search(header_text):
        return WorkMode.HYBRID
    if _REMOTE_HINT_RE.search(header_text) and not _REMOTE_NEGATION_RE.search(header_text):
        return WorkMode.REMOTE
    if _ONSITE_RE.search(header_text):
        return WorkMode.ONSITE

    if _HYBRID_RE.search(description):
        return WorkMode.HYBRID
    if _ONSITE_RE.search(description):
        return WorkMode.ONSITE
    cleaned_desc = _REMOTE_NEGATION_RE.sub(" ", description)
    if re.search(
        r"\b(?:fully\s+remote|100%\s+remote|remote[-\s]first|remote\s+(?:role|position|job|work)|work\s+from\s+home)\b",
        cleaned_desc,
        re.IGNORECASE,
    ):
        return WorkMode.REMOTE
    return WorkMode.UNSPECIFIED


_EXP_RANGE_RE = re.compile(
    r"(?:(?P<min1>\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(?P<max1>\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)"
    r"\s+(?:of\s+)?(?:[\w-]+\s+){0,3}(?:experience|exp)\b"
    r"|experience\s*[:\-]?\s*(?P<min2>\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(?P<max2>\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b)",
    re.IGNORECASE,
)
_EXP_SINGLE_RE = re.compile(
    r"(?:(?:minimum|at\s+least|min\.?)\s+(?P<min1>\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)"
    r"(?:\s+(?:of\s+)?(?:[\w-]+\s+){0,3}(?:experience|exp))?\b"
    r"|(?P<min2>\d+(?:\.\d+)?)\s*\+\s*(?:years?|yrs?)\s+(?:of\s+)?(?:[\w-]+\s+){0,3}(?:experience|exp)\b"
    r"|(?P<min3>\d+(?:\.\d+)?)\s*(?:years?|yrs?)\s+(?:of\s+)?(?:[\w-]+\s+){0,2}(?:experience|exp)\b"
    r"|experience\s*[:\-]?\s*(?:minimum|at\s+least|min\.?)?\s*(?P<min4>\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b)",
    re.IGNORECASE,
)


def extract_experience_years(text: str) -> tuple[float | None, float | None]:
    """Conservatively extract minimum and maximum required experience years."""
    if not text:
        return (None, None)

    range_match = _EXP_RANGE_RE.search(text)
    if range_match:
        low_s = range_match.group("min1") or range_match.group("min2")
        high_s = range_match.group("max1") or range_match.group("max2")
        low = float(low_s)
        high = float(high_s)
        if 0 <= low <= high <= 35:
            return (low, high)

    single_match = _EXP_SINGLE_RE.search(text)
    if single_match:
        val_s = (
            single_match.group("min1")
            or single_match.group("min2")
            or single_match.group("min3")
            or single_match.group("min4")
        )
        val = float(val_s)
        if 0 <= val <= 30:
            return (val, None)

    return (None, None)


_FOREIGN_CURRENCY_RE = re.compile(
    r"(?:USD|US\$|\$|EUR|€|GBP|£|CAD|AUD|SGD)\s*\d|\d[\d,]*\s*(?:USD|EUR|GBP|CAD|AUD|SGD)\b",
    re.IGNORECASE,
)
_INR_LPA_RANGE_RE = re.compile(
    r"(?:(?:₹|INR|Rs\.?)\s*)?"
    r"(?P<min>\d+(?:\.\d+)?)\s*(?:L|LPA|Lakhs?|Lacs?)?\s*(?:-|–|to)\s*"
    r"(?:(?:₹|INR|Rs\.?)\s*)?"
    r"(?P<max>\d+(?:\.\d+)?)\s*"
    r"(?:LPA\b|Lakhs?\s*(?:per\s+annum|p\.a\.|PA)?\b|Lacs?\s*(?:per\s+annum|p\.a\.|PA)?\b|L\s*(?:per\s+annum|p\.a\.|PA)\b)",
    re.IGNORECASE,
)
_INR_L_MARKED_RANGE_RE = re.compile(
    r"(?:₹|INR|Rs\.?)\s*(?P<min>\d+(?:\.\d+)?)\s*L\s*(?:-|–|to)\s*(?:₹|INR|Rs\.?)?\s*(?P<max>\d+(?:\.\d+)?)\s*L\b",
    re.IGNORECASE,
)
_INR_RUPEE_RANGE_RE = re.compile(
    r"(?:₹|INR|Rs\.?)\s*(?P<min>\d[\d,]{5,})\s*(?:-|–|to)\s*(?:₹|INR|Rs\.?)?\s*(?P<max>\d[\d,]{5,})",
    re.IGNORECASE,
)
_INR_UPTO_RE = re.compile(
    r"(?:up\s*to|upto|max(?:imum)?)\s*(?:₹|INR|Rs\.?)?\s*(?P<max>\d+(?:\.\d+)?)\s*(?:LPA\b|Lakhs?\b|Lacs?\b)",
    re.IGNORECASE,
)
_INR_MIN_PLUS_RE = re.compile(
    r"(?:₹|INR|Rs\.?)?\s*(?P<min>\d+(?:\.\d+)?)\s*\+\s*(?:LPA\b|Lakhs?\b|Lacs?\b)",
    re.IGNORECASE,
)
_INR_SINGLE_LPA_RE = re.compile(
    r"(?:(?:₹|INR|Rs\.?)\s*)?(?P<val>\d+(?:\.\d+)?)\s*(?:LPA\b|(?:Lakhs?|Lacs?)\s*(?:per\s+annum|p\.a\.|PA)\b)",
    re.IGNORECASE,
)


def extract_inr_lpa_salary(
    salary_raw: str | None,
    description: str,
) -> tuple[float | None, float | None]:
    """Extract INR LPA salary range only when explicit INR/LPA/Lakhs cues are present."""
    candidates = [part.strip() for part in (salary_raw or "", description) if part and part.strip()]
    for text in candidates:
        result = _parse_inr_from_text(text)
        if result != (None, None):
            return result
    return (None, None)


_INR_CURRENCY_OR_COMP_CONTEXT_RE = re.compile(
    r"₹|\b(?:INR|Rs\.?|LPA|per\s+annum|p\.a\.|salary|ctc|compensation|package|pay|remuneration|stipend)\b",
    re.IGNORECASE,
)


def _parse_inr_from_text(text: str) -> tuple[float | None, float | None]:
    for line in text.splitlines():
        if _FOREIGN_CURRENCY_RE.search(line) and not re.search(
            r"(?:₹|INR|Rs\.?|LPA|Lakhs?|Lacs?)", line, re.IGNORECASE
        ):
            continue
        if not _INR_CURRENCY_OR_COMP_CONTEXT_RE.search(line):
            continue

        for pattern in (_INR_LPA_RANGE_RE, _INR_L_MARKED_RANGE_RE):
            match = pattern.search(line)
            if match:
                low = float(match.group("min"))
                high = float(match.group("max"))
                if 1.0 <= low <= high <= 300.0:
                    return (low, high)

        rupee_match = _INR_RUPEE_RANGE_RE.search(line)
        if rupee_match:
            low = float(rupee_match.group("min").replace(",", "")) / 100_000.0
            high = float(rupee_match.group("max").replace(",", "")) / 100_000.0
            if 1.0 <= low <= high <= 300.0:
                return (round(low, 2), round(high, 2))

        upto_match = _INR_UPTO_RE.search(line)
        if upto_match:
            high = float(upto_match.group("max"))
            if 1.0 <= high <= 300.0:
                return (None, high)

        plus_match = _INR_MIN_PLUS_RE.search(line)
        if plus_match:
            low = float(plus_match.group("min"))
            if 1.0 <= low <= 300.0:
                return (low, None)

        single_match = _INR_SINGLE_LPA_RE.search(line)
        if single_match:
            val = float(single_match.group("val"))
            if 1.0 <= val <= 300.0:
                return (val, val)

    return (None, None)


_SKILL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS", re.compile(r"\b(?:aws|amazon web services)\b", re.IGNORECASE)),
    ("GCP", re.compile(r"\b(?:gcp|google cloud platform|google cloud)\b", re.IGNORECASE)),
    ("Azure", re.compile(r"\b(?:azure|microsoft azure)\b", re.IGNORECASE)),
    ("Kubernetes", re.compile(r"\b(?:kubernetes|k8s)\b", re.IGNORECASE)),
    ("EKS", re.compile(r"\beks\b", re.IGNORECASE)),
    ("GKE", re.compile(r"\bgke\b", re.IGNORECASE)),
    ("AKS", re.compile(r"\baks\b", re.IGNORECASE)),
    ("Docker", re.compile(r"\bdocker\b", re.IGNORECASE)),
    ("Terraform", re.compile(r"\bterraform\b", re.IGNORECASE)),
    ("OpenTofu", re.compile(r"\bopentofu\b", re.IGNORECASE)),
    ("Pulumi", re.compile(r"\bpulumi\b", re.IGNORECASE)),
    ("CloudFormation", re.compile(r"\bcloudformation\b", re.IGNORECASE)),
    ("Ansible", re.compile(r"\bansible\b", re.IGNORECASE)),
    ("Helm", re.compile(r"\bhelm\b", re.IGNORECASE)),
    ("ArgoCD", re.compile(r"\bargo\s?cd\b", re.IGNORECASE)),
    ("Flux", re.compile(r"\bfluxcd\b", re.IGNORECASE)),
    ("Jenkins", re.compile(r"\bjenkins\b", re.IGNORECASE)),
    ("GitHub Actions", re.compile(r"\bgithub actions\b", re.IGNORECASE)),
    ("GitLab CI", re.compile(r"\bgitlab\s*ci(?:/cd)?\b", re.IGNORECASE)),
    ("CI/CD", re.compile(r"\bci\s*/\s*cd\b|\bcicd\b", re.IGNORECASE)),
    ("Linux", re.compile(r"\blinux\b", re.IGNORECASE)),
    ("Python", re.compile(r"\bpython\b", re.IGNORECASE)),
    ("Go", re.compile(r"(?i:\bgolang\b)|\bGo\b")),
    ("Bash", re.compile(r"\bbash\b|\bshell scripting\b", re.IGNORECASE)),
    ("Prometheus", re.compile(r"\bprometheus\b", re.IGNORECASE)),
    ("Grafana", re.compile(r"\bgrafana\b", re.IGNORECASE)),
    ("Datadog", re.compile(r"\bdatadog\b", re.IGNORECASE)),
    ("OpenTelemetry", re.compile(r"\bopentelemetry\b|\botel\b", re.IGNORECASE)),
    ("ELK", re.compile(r"\belk\b|\belasticsearch\b", re.IGNORECASE)),
    ("Kafka", re.compile(r"\bkafka\b", re.IGNORECASE)),
    ("PostgreSQL", re.compile(r"\bpostgresql\b|\bpostgres\b", re.IGNORECASE)),
    ("Redis", re.compile(r"\bredis\b", re.IGNORECASE)),
    ("Nginx", re.compile(r"\bnginx\b", re.IGNORECASE)),
    ("Istio", re.compile(r"\bistio\b", re.IGNORECASE)),
    ("Envoy", re.compile(r"\benvoy\b", re.IGNORECASE)),
    ("Vault", re.compile(r"\bhashicorp vault\b|\bvault\b", re.IGNORECASE)),
    ("Packer", re.compile(r"\bpacker\b", re.IGNORECASE)),
    ("GitOps", re.compile(r"\bgitops\b", re.IGNORECASE)),
    ("DevSecOps", re.compile(r"\bdevsecops\b", re.IGNORECASE)),
)


def extract_skills(title: str, description: str) -> list[str]:
    """Deterministically extract canonical DevOps/Cloud/Platform/SRE skills."""
    combined = f"{title}\n{description}"
    found: list[str] = []
    for canonical, pattern in _SKILL_PATTERNS:
        if pattern.search(combined):
            found.append(canonical)
    return found


def parse_utc_timestamp(raw_ts: str | int | float | None) -> str | None:
    """Parse ISO-8601, RFC-2822, or epoch timestamps to ISO-8601 UTC string, or None."""
    if raw_ts is None:
        return None
    if isinstance(raw_ts, (int, float)):
        seconds = raw_ts / 1000.0 if raw_ts > 1e12 else float(raw_ts)
        try:
            dt = datetime.fromtimestamp(seconds, tz=UTC)
            return dt.isoformat().replace("+00:00", "Z")
        except (OSError, OverflowError, ValueError):
            return None

    text = str(raw_ts).strip()
    if not text:
        return None

    if re.fullmatch(r"\d{10,13}(?:\.\d+)?", text):
        return parse_utc_timestamp(float(text))

    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        else:
            dt = dt.astimezone(UTC)
        return dt.isoformat().replace("+00:00", "Z")
    except ValueError:
        pass

    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        else:
            dt = dt.astimezone(UTC)
        return dt.isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError):
        return None


def normalize_job(raw: RawJobListing, *, now_utc: str | None = None) -> NormalizedJob:
    """Convert an untrusted RawJobListing into a clean NormalizedJob contract."""
    timestamp = now_utc or utc_now_iso()
    source_url = validate_source_url(raw.source_url)
    title = strip_html(raw.title).replace("\n", " ").strip()
    company_name = strip_html(raw.company_name).replace("\n", " ").strip()
    raw_loc = strip_html(raw.location).replace("\n", " ").strip() if raw.location else None
    location = canonicalize_location(raw_loc)
    description = strip_html(raw.description_raw)
    work_mode = infer_work_mode(raw.work_mode_hint, location, title, description)

    min_exp, max_exp = extract_experience_years(f"{title}\n{description}")
    sal_min, sal_max = extract_inr_lpa_salary(raw.salary_raw, description)
    skills = extract_skills(title, description)
    published_at_utc = parse_utc_timestamp(raw.published_at_raw)
    dedup_key = compute_dedup_key(company_name, title, location, work_mode)

    return NormalizedJob(
        id=f"job_{uuid.uuid4().hex[:12]}",
        dedup_key=dedup_key,
        title=title,
        company_name=company_name,
        location=location,
        work_mode=work_mode,
        min_experience_years=min_exp,
        max_experience_years=max_exp,
        salary_min_inr_lpa=sal_min,
        salary_max_inr_lpa=sal_max,
        employment_type=raw.employment_type.strip() if raw.employment_type else None,
        required_skills=skills,
        description=description,
        source_name=raw.source_name,
        source_url=source_url,
        published_at_utc=published_at_utc,
        discovered_at_utc=timestamp,
        last_seen_at_utc=timestamp,
    )
