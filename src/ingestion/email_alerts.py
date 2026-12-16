"""ToS-compliant ingestion for job-alert emails and recruiter-reply outcome updates."""

from __future__ import annotations

import html
import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel

from core.contracts import ApplicationStatus, utc_now_iso
from core.timestamps import parse_utc_timestamp
from database.repositories.applications import ApplicationRepository, InvalidStatusTransitionError
from database.repositories.jobs import JobRepository
from discovery.base import RawJobListing
from ingestion.pipeline import DiscoveryConfig, DiscoveryRunSummary, SourceRunError
from normalisation import (
    is_excluded_company,
    is_india_or_remote_eligible,
    is_relevant_role,
    is_within_freshness,
    normalize_job,
    strip_html,
    validate_source_url,
)

_PORTAL_SIGNATURES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("linkedin", re.compile(r"linkedin\.com|jobalerts-noreply@linkedin", re.IGNORECASE)),
    ("naukri", re.compile(r"naukri\.com|naukrirecruiter|job-alerts@naukri", re.IGNORECASE)),
    ("instahyre", re.compile(r"instahyre\.com", re.IGNORECASE)),
    ("wellfound", re.compile(r"wellfound\.com|angel\.co", re.IGNORECASE)),
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_HTTP_URL_RE = re.compile(r"https?://[^\s<>'\"()]+", re.IGNORECASE)
_DISALLOWED_SCHEME_OR_MARKER = (
    "mailto:",
    "javascript:",
    "data:",
    "/track/",
    "unsubscribe",
    "optout",
    "opt-out",
    "manage-alerts",
    "notification-settings",
    "pixel.",
    "/pixel",
    "/open?",
)
_DISALLOWED_PATH_SEGMENTS_RE = re.compile(
    r"(?:^|/)(?:privacy(?:-policy)?|terms(?:-of-(?:service|use))?|legal)(?:/|\?|$)",
    re.IGNORECASE,
)
_AT_TITLE_RE = re.compile(
    r"^(?P<title>.+?)\s+(?:at|@)\s+(?P<company>[^(\n·|\-–]+?)"
    r"(?:\s*(?:[(\[·|]|\s[-–])\s*(?P<loc>[^)\]\n]+)\)?)?$"
)
_DASH_TITLE_RE = re.compile(
    r"^(?P<title>[^\-–|]{3,90}?)\s*(?:-|–|\|)\s*(?P<company>[^\-–|\n]{2,60}?)"
    r"(?:\s*(?:-|–|\||·)\s*(?P<loc>[^\n]{2,50}))?$"
)

# Order matters: check rejection before offer/interview (e.g., "Re: Your interview ...
# Unfortunately we are not moving forward"), and guard offer against "offer you an interview".
_OUTCOME_PATTERNS: tuple[tuple[str, str | None, str, re.Pattern[str]], ...] = (
    (
        "rejection",
        ApplicationStatus.CLOSED.value,
        "rejected_by_employer",
        re.compile(
            r"\b(?:not\s+moving\s+forward|other\s+candidates|decided\s+not\s+to\s+proceed|"
            r"unfortunately.*(?:position|role|application|proceed)|position\s+has\s+been\s+filled|"
            r"application\s+(?:was\s+)?unsuccessful)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "offer",
        ApplicationStatus.OFFER.value,
        "offer_extended",
        re.compile(
            r"\b(?:offer\s+letter|(?:pleased|happy|excited|delighted)\s+to\s+offer"
            r"(?!\s+(?:you\s+)?(?:an?\s+)?(?:interview|call|chat|slot|round|discussion|time))|"
            r"extending\s+(?:you\s+)?an\s+offer|congratulations.*\boffer\b)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "interview_invite",
        ApplicationStatus.INTERVIEW.value,
        "interview_scheduled",
        re.compile(
            r"\b(?:interview|technical\s+round|coding\s+round|schedule\s+a\s+call|"
            r"shortlisted\s+for|availability\s+for\s+(?:a\s+)?(?:call|chat|round))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "assessment",
        None,
        "online_assessment",
        re.compile(
            r"\b(?:coding\s+(?:test|challenge|assessment)|hackerrank|codility|take-home)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "recruiter_outreach",
        None,
        "recruiter_outreach",
        re.compile(
            r"\b(?:received\s+your\s+application|reviewing\s+your\s+profile|notice\s+period|"
            r"current\s+ctc|expected\s+ctc|share\s+your\s+updated\s+resume)\b",
            re.IGNORECASE,
        ),
    ),
)

_ACTIVE_SUBMITTED_STATUSES = frozenset(
    {
        ApplicationStatus.SUBMITTED.value,
        ApplicationStatus.INTERVIEW.value,
        ApplicationStatus.OFFER.value,
    }
)


class _AnchorExtractor(HTMLParser):
    """Extract (href, anchor_label, card_context) pairs safely from untrusted email HTML."""

    _SKIP_CONTENT_TAGS = frozenset({"script", "style", "head"})
    _BLOCK_TAGS = frozenset({"tr", "li", "article", "section", "div", "p", "td", "br", "hr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tokens: list[tuple[str, str, str]] = []
        self._skip_depth = 0
        self._current_href: str | None = None
        self._anchor_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in self._SKIP_CONTENT_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if lower in self._BLOCK_TAGS and self.tokens and self.tokens[-1][0] != "sep":
            self.tokens.append(("sep", "", ""))
        if lower == "a":
            href = ""
            for k, v in attrs:
                if k.lower() == "href" and v:
                    href = v.strip()
                    break
            self._current_href = href
            self._anchor_buf = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        if self._current_href is not None:
            self._anchor_buf.append(data)
        else:
            collapsed = re.sub(r"\s+", " ", data).strip()
            if collapsed:
                self.tokens.append(("text", collapsed, ""))

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in self._SKIP_CONTENT_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if lower == "a" and self._current_href is not None:
            label = re.sub(r"\s+", " ", "".join(self._anchor_buf)).strip()
            self.tokens.append(("anchor", self._current_href, label))
            self._current_href = None
            self._anchor_buf = []
        if lower in self._BLOCK_TAGS and self.tokens and self.tokens[-1][0] != "sep":
            self.tokens.append(("sep", "", ""))

    @property
    def links(self) -> list[tuple[str, str]]:
        return [(a, b) for kind, a, b in self.tokens if kind == "anchor"]

    def extract_anchor_cards(self) -> list[tuple[str, str, str]]:
        """Return (href, label, isolated_card_text) without cross-card bleed."""
        anchor_indices = [i for i, tok in enumerate(self.tokens) if tok[0] == "anchor"]
        results: list[tuple[str, str, str]] = []
        for idx_pos, tok_idx in enumerate(anchor_indices):
            _, href, label = self.tokens[tok_idx]
            next_anchor_idx = (
                anchor_indices[idx_pos + 1]
                if idx_pos + 1 < len(anchor_indices)
                else len(self.tokens)
            )
            chunks: list[str] = [label] if label else []
            for j in range(tok_idx + 1, next_anchor_idx):
                kind, txt, _ = self.tokens[j]
                if kind == "text" and txt:
                    chunks.append(txt)
                    if sum(len(c) for c in chunks) >= 600:
                        break
            card_text = re.sub(r"\s+", " ", " ".join(chunks)).strip()[:800]
            results.append((href, label, card_text))
        return results


class EmailAlertPayload(BaseModel):
    """Untrusted job-alert email payload forwarded by n8n Gmail Trigger."""

    sender: str = ""
    subject: str = ""
    body_text: str = ""
    body_html: str = ""
    received_at_utc: str | None = None
    message_id: str | None = None
    portal_hint: str | None = None


class RecruiterReplyPayload(BaseModel):
    """Untrusted recruiter reply email payload forwarded by n8n Gmail Trigger."""

    sender: str = ""
    subject: str = ""
    body_text: str = ""
    body_html: str = ""
    received_at_utc: str | None = None
    message_id: str | None = None
    application_id: str | None = None
    candidate_id: str = "default_candidate"


def detect_email_portal(sender: str, subject: str, body: str) -> str:
    """Identify known Indian job-alert portal or return 'email_alert'."""
    combined = f"{sender}\n{subject}\n{body[:2000]}"
    for portal, pattern in _PORTAL_SIGNATURES:
        if pattern.search(combined):
            return portal
    return "email_alert"


def _is_job_link_url(raw_url: str) -> str | None:
    if _CONTROL_CHAR_RE.search(raw_url):
        return None
    cleaned = html.unescape(raw_url).strip().rstrip(".,;)>]")
    if _CONTROL_CHAR_RE.search(cleaned):
        return None
    lower = cleaned.lower()
    if any(marker in lower for marker in _DISALLOWED_SCHEME_OR_MARKER):
        return None
    try:
        validated = validate_source_url(cleaned)
    except ValueError:
        return None
    parsed = urlparse(validated)
    host = (parsed.hostname or "").lower()
    if host.startswith("help."):
        return None
    if _DISALLOWED_PATH_SEGMENTS_RE.search(parsed.path or ""):
        return None
    if parsed.path in ("", "/") and not parsed.query:
        return None
    return validated


def _parse_header_line(
    line: str,
    *,
    default_company: str,
) -> tuple[str, str, str | None]:
    cleaned = re.sub(r"^\s*[-*•\d.)]+\s*", "", line).strip()
    at_match = _AT_TITLE_RE.match(cleaned)
    if at_match:
        return (
            at_match.group("title").strip(),
            at_match.group("company").strip(),
            at_match.group("loc").strip() if at_match.group("loc") else None,
        )
    dash_match = _DASH_TITLE_RE.match(cleaned)
    if dash_match:
        return (
            dash_match.group("title").strip(),
            dash_match.group("company").strip(),
            dash_match.group("loc").strip() if dash_match.group("loc") else None,
        )
    return (cleaned, default_company, None)


def parse_job_alert_email(payload: EmailAlertPayload) -> list[RawJobListing]:
    """Parse untrusted job-alert email HTML/text into deduplicatable RawJobListing items."""
    raw_text = payload.body_text.strip()
    if raw_text and "<" in raw_text and ">" in raw_text:
        raw_text = strip_html(raw_text)
    if payload.body_html.strip() and (not raw_text or len(raw_text) < 80):
        text_body = strip_html(payload.body_html)
    else:
        text_body = raw_text

    combined_for_detect = f"{text_body}\n{payload.body_html}"
    hint = (payload.portal_hint or "").strip().lower()
    portal = (
        hint
        if hint in {"linkedin", "naukri", "instahyre", "wellfound", "email_alert"}
        else detect_email_portal(payload.sender, payload.subject, combined_for_detect)
    )
    source_name = portal if portal == "email_alert" else f"email_{portal}"
    published_raw = parse_utc_timestamp(payload.received_at_utc) or utc_now_iso()

    listings: list[RawJobListing] = []
    seen_urls: set[str] = set()

    # Strategy 1: structured anchors in HTML body (card-isolated context)
    if payload.body_html.strip():
        extractor = _AnchorExtractor()
        extractor.feed(payload.body_html)
        extractor.close()
        cards = extractor.extract_anchor_cards()
        valid_candidates: list[tuple[str, str, str]] = []
        for raw_href, anchor_label, card_text in cards:
            safe_url = _is_job_link_url(raw_href)
            if safe_url is None or safe_url in seen_urls:
                continue
            label = anchor_label.strip()
            if len(label) < 4 or label.lower() in {"view job", "apply", "apply now", "click here"}:
                continue
            seen_urls.add(safe_url)
            valid_candidates.append((safe_url, label, card_text))

        for safe_url, label, card_text in valid_candidates:
            title, company, location = _parse_header_line(
                label, default_company=portal.capitalize()
            )
            if len(card_text) > len(label) + 8:
                description_raw = card_text
            elif len(valid_candidates) == 1 and raw_text:
                description_raw = raw_text
            else:
                description_raw = card_text or label or payload.subject
            listings.append(
                RawJobListing(
                    source_name=source_name,
                    company_name=company,
                    title=title,
                    location=location,
                    description_raw=description_raw,
                    source_url=safe_url,
                    published_at_raw=published_raw,
                    raw_payload={
                        "portal": portal,
                        "message_id": payload.message_id,
                        "subject": payload.subject[:200],
                    },
                )
            )

    # Strategy 2: plain-text job lines + nearby http/https URLs
    if not listings and text_body:
        lines = [ln.strip() for ln in text_body.splitlines() if ln.strip()]
        for idx, line in enumerate(lines):
            urls_in_line = _HTTP_URL_RE.findall(line)
            if urls_in_line:
                safe_url = _is_job_link_url(urls_in_line[0])
                if safe_url is None or safe_url in seen_urls:
                    continue
                header_candidate = _HTTP_URL_RE.sub("", line).strip(" :-|")
                if len(header_candidate) < 4 and idx > 0:
                    header_candidate = lines[idx - 1]
                if len(header_candidate) < 4:
                    continue
                title, company, location = _parse_header_line(
                    header_candidate, default_company=portal.capitalize()
                )
                seen_urls.add(safe_url)
                context_slice = "\n".join(lines[max(0, idx - 1) : min(len(lines), idx + 3)])
                listings.append(
                    RawJobListing(
                        source_name=source_name,
                        company_name=company,
                        title=title,
                        location=location,
                        description_raw=context_slice or text_body,
                        source_url=safe_url,
                        published_at_raw=published_raw,
                        raw_payload={
                            "portal": portal,
                            "message_id": payload.message_id,
                            "subject": payload.subject[:200],
                        },
                    )
                )

    return listings


def ingest_email_alert(
    payload: EmailAlertPayload,
    config: DiscoveryConfig,
    job_repository: JobRepository,
    *,
    now_utc: datetime | None = None,
) -> DiscoveryRunSummary:
    """Parse, filter, normalise, and deduplicate listings from a job-alert email."""
    raw_listings = parse_job_alert_email(payload)
    summary = DiscoveryRunSummary(dry_run=False)
    age_limit = config.freshness.max_age_hours
    run_ts = (
        now_utc.isoformat().replace("+00:00", "Z") if now_utc is not None else utc_now_iso()
    )

    for raw in raw_listings:
        summary.fetched += 1
        try:
            job = normalize_job(raw, now_utc=run_ts)
            if is_excluded_company(job.company_name, config.exclude_company_keywords):
                summary.filtered_out += 1
                continue
            if not is_relevant_role(
                job.title, config.target_role_keywords, config.exclude_title_keywords
            ):
                summary.filtered_out += 1
                continue
            if not is_india_or_remote_eligible(
                job.location, job.work_mode, job.description, config.india_location_keywords
            ):
                summary.filtered_out += 1
                continue
            if not is_within_freshness(job.published_at_utc, age_limit, now_utc=now_utc):
                summary.filtered_out += 1
                continue

            job_id, outcome = job_repository.upsert_job_with_source(
                job,
                external_job_id=raw.external_job_id,
                raw_payload=raw.raw_payload,
                ats_platform="email_alert",
            )
            if outcome == "new":
                summary.new_jobs += 1
                summary.persisted_job_ids.append(job_id)
            elif outcome == "duplicate_source_added":
                summary.duplicate_sources += 1
            elif outcome == "refreshed":
                summary.refreshed_jobs += 1
        except Exception as exc:
            summary.source_errors.append(
                SourceRunError(
                    source_name=raw.source_name,
                    category="invalid_listing",
                    message=str(exc),
                )
            )
    return summary


def classify_recruiter_reply(subject: str, body: str) -> dict[str, Any]:
    """Deterministically classify an untrusted recruiter reply email into outcome signals."""
    combined = f"{subject}\n{body}"
    for signal, suggested_status, employer_status, pattern in _OUTCOME_PATTERNS:
        if pattern.search(combined):
            return {
                "signal": signal,
                "suggested_status": suggested_status,
                "employer_response_status": employer_status,
            }
    return {
        "signal": "unknown",
        "suggested_status": None,
        "employer_response_status": "employer_reply_received",
    }


def _match_application(
    payload: RecruiterReplyPayload,
    app_repo: ApplicationRepository,
) -> dict[str, Any] | None:
    if payload.application_id:
        app = app_repo.get_application(payload.application_id.strip())
        if app is not None and app["status"] in _ACTIVE_SUBMITTED_STATUSES:
            return app
        return None

    candidates = app_repo.list_applications(payload.candidate_id, limit=100)
    haystack = f"{payload.sender}\n{payload.subject}\n{payload.body_text}".lower()
    active_apps = [app for app in candidates if app["status"] in _ACTIVE_SUBMITTED_STATUSES]
    for app in active_apps:
        company = str(app.get("company_name") or "").strip().lower()
        title = str(app.get("job_title") or "").strip().lower()
        if not company:
            continue
        company_pattern = re.compile(rf"(?<!\w){re.escape(company)}(?!\w)")
        if not company_pattern.search(haystack):
            continue
        if len(company) >= 4:
            return app
        if title and re.search(rf"(?<!\w){re.escape(title)}(?!\w)", haystack):
            return app
    return None


def _sanitize_note_text(text: str, *, max_len: int = 160) -> str:
    cleaned = _CONTROL_CHAR_RE.sub(" ", text)
    return re.sub(r"\s+", " ", cleaned).strip()[:max_len]


def _already_processed_message(
    app_repo: ApplicationRepository,
    application_id: str,
    marker: str,
) -> bool:
    conn = app_repo.db_manager.connect()
    fb = conn.execute(
        """
        SELECT 1 FROM application_feedback
        WHERE application_id = ? AND notes IS NOT NULL AND instr(notes, ?) > 0
        LIMIT 1;
        """,
        (application_id, marker),
    ).fetchone()
    if fb is not None:
        return True
    evt = conn.execute(
        """
        SELECT 1 FROM application_events
        WHERE application_id = ? AND instr(event_data_json, ?) > 0
        LIMIT 1;
        """,
        (application_id, marker),
    ).fetchone()
    return evt is not None


def process_recruiter_reply(
    payload: RecruiterReplyPayload,
    app_repo: ApplicationRepository,
) -> dict[str, Any]:
    """Match a recruiter reply to a submitted application and record employer_outcome."""
    body_text = payload.body_text.strip()
    if body_text and "<" in body_text and ">" in body_text:
        body_text = strip_html(body_text)
    if (not body_text or len(body_text) < 10) and payload.body_html.strip():
        body_text = strip_html(payload.body_html)

    classification = classify_recruiter_reply(payload.subject, body_text)
    matched_app = _match_application(
        payload.model_copy(update={"body_text": body_text}),
        app_repo,
    )
    if matched_app is None:
        return {
            "matched": False,
            "application_id": None,
            "classification": classification,
            "updated_status": None,
            "feedback_id": None,
            "deduplicated": False,
        }

    app_id = str(matched_app["id"])
    raw_msg_id = _CONTROL_CHAR_RE.sub("", (payload.message_id or "").strip())[:120]
    msg_marker = f"[msg:{raw_msg_id}]" if raw_msg_id else ""
    if msg_marker and _already_processed_message(app_repo, app_id, msg_marker):
        return {
            "matched": True,
            "application_id": app_id,
            "classification": classification,
            "updated_status": matched_app["status"],
            "feedback_id": None,
            "deduplicated": True,
        }

    suggested = classification["suggested_status"]
    resp_status = str(classification["employer_response_status"])
    clean_subject = _sanitize_note_text(payload.subject)
    note = f"{msg_marker} Recruiter reply subject: {clean_subject}".strip()

    if suggested and suggested != matched_app["status"]:
        try:
            updated = app_repo.update_application_status(
                app_id,
                new_status=suggested,
                employer_response_status=resp_status,
                notes=note,
            )
            return {
                "matched": True,
                "application_id": app_id,
                "classification": classification,
                "updated_status": updated["status"],
                "feedback_id": None,
                "deduplicated": False,
            }
        except InvalidStatusTransitionError:
            pass

    fb_id = app_repo.record_feedback(
        app_id,
        evidence_type="employer_outcome",
        outcome=resp_status,
        notes=note,
    )
    return {
        "matched": True,
        "application_id": app_id,
        "classification": classification,
        "updated_status": matched_app["status"],
        "feedback_id": fb_id,
        "deduplicated": False,
    }
