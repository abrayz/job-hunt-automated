"""Deterministic contact PII redaction and local re-hydration for candidate privacy."""

from __future__ import annotations

import re
from collections.abc import ItemsView, Iterator, KeysView, ValuesView

from pydantic import BaseModel, Field

_LINKEDIN_URL_RE = re.compile(
    r"(?:https?://)?(?:[A-Za-z0-9-]+\.)?linkedin\.com/(?:in|pub)/[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+",
    re.IGNORECASE,
)
_GITHUB_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})?(?:/[A-Za-z0-9._-]+)?/?",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_CANDIDATE_RE = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[\s.-]?(?:\(?\d{1,5}\)?[\s.-]?){1,5}\d{2,6}"
    r"|\(\d{2,5}\)[\s.-]?\d{3,5}[\s.-]?\d{3,5}"
    r"|(?:\b0[\s.-]?)?\d{3,5}[\s.-]\d{3,5}[\s.-]\d{3,5}"
    r"|(?:\b0[\s.-]?)?[6-9]\d{4}[\s.-]?\d{5}"
    r"|\b0?\d{10,12}\b)(?!\w)"
)
_DATE_RANGE_GUARD_RE = re.compile(
    r"(?:\b(?:19|20)\d{2}\s*[-–/]\s*(?:19|20)\d{2}\b|\b(?:19|20)\d{2}[-/]\d{2}\b)"
)
_TRAILING_URL_PUNCT = ".,;)>]}"


class PIIRedactionMap(BaseModel):
    """Reversible placeholder-to-original mapping for local document rendering."""

    mapping: dict[str, str] = Field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.mapping)

    def __bool__(self) -> bool:
        return bool(self.mapping)

    def __contains__(self, key: object) -> bool:
        return key in self.mapping

    def __getitem__(self, key: str) -> str:
        return self.mapping[key]

    def __iter__(self) -> Iterator[str]:  # type: ignore[override]
        return iter(self.mapping)

    def get(self, key: str, default: str | None = None) -> str | None:
        return self.mapping.get(key, default)

    def items(self) -> ItemsView[str, str]:
        return self.mapping.items()

    def keys(self) -> KeysView[str]:
        return self.mapping.keys()

    def values(self) -> ValuesView[str]:
        return self.mapping.values()


def _is_valid_phone(raw: str) -> bool:
    stripped = raw.strip()
    if not stripped:
        return False
    if " - " in stripped and not stripped.startswith("+"):
        return False
    if _DATE_RANGE_GUARD_RE.search(stripped):
        return False
    digit_count = sum(ch.isdigit() for ch in stripped)
    if stripped.startswith("+") or "(" in stripped:
        return 8 <= digit_count <= 15
    return 10 <= digit_count <= 13


def _strip_url_trailing_punct(url: str) -> tuple[str, str]:
    trimmed = url
    suffix = ""
    while trimmed and trimmed[-1] in _TRAILING_URL_PUNCT:
        suffix = trimmed[-1] + suffix
        trimmed = trimmed[:-1]
    return trimmed, suffix


def redact_contact_pii(
    text: str,
    *,
    full_name: str | None = None,
) -> tuple[str, PIIRedactionMap]:
    """Deterministically replace candidate contact PII with reversible placeholders."""
    if not text:
        return ("", PIIRedactionMap())

    placeholder_to_original: dict[str, str] = {}
    url_lookup: dict[str, str] = {}
    email_lookup: dict[str, str] = {}
    phone_lookup: dict[str, str] = {}

    def _replace_profile_url(match: re.Match[str]) -> str:
        raw_match = match.group(0)
        core_url, trailing = _strip_url_trailing_punct(raw_match)
        if not core_url:
            return raw_match
        norm_key = core_url.lower()
        placeholder = url_lookup.get(norm_key)
        if placeholder is None:
            placeholder = f"[PROFILE_URL_{len(url_lookup) + 1}]"
            url_lookup[norm_key] = placeholder
            placeholder_to_original[placeholder] = core_url
        return f"{placeholder}{trailing}"

    redacted = _LINKEDIN_URL_RE.sub(_replace_profile_url, text)
    redacted = _GITHUB_URL_RE.sub(_replace_profile_url, redacted)

    def _replace_email(match: re.Match[str]) -> str:
        original = match.group(0)
        norm_key = original.lower()
        placeholder = email_lookup.get(norm_key)
        if placeholder is None:
            placeholder = f"[EMAIL_{len(email_lookup) + 1}]"
            email_lookup[norm_key] = placeholder
            placeholder_to_original[placeholder] = original
        return placeholder

    redacted = _EMAIL_RE.sub(_replace_email, redacted)

    def _replace_phone(match: re.Match[str]) -> str:
        original = match.group(0)
        if not _is_valid_phone(original):
            return original
        digits_key = "".join(ch for ch in original if ch.isdigit())
        placeholder = phone_lookup.get(digits_key)
        if placeholder is None:
            placeholder = f"[PHONE_{len(phone_lookup) + 1}]"
            phone_lookup[digits_key] = placeholder
            placeholder_to_original[placeholder] = original.strip()
        return placeholder

    redacted = _PHONE_CANDIDATE_RE.sub(_replace_phone, redacted)

    cleaned_name = (full_name or "").strip()
    if cleaned_name:
        parts = [re.escape(part) for part in cleaned_name.split()]
        name_re = re.compile(r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)", re.IGNORECASE)
        if name_re.search(redacted):
            placeholder_to_original["[CANDIDATE_NAME]"] = cleaned_name
            redacted = name_re.sub("[CANDIDATE_NAME]", redacted)

    return (redacted, PIIRedactionMap(mapping=placeholder_to_original))


def rehydrate_contact_pii(text: str, mapping: PIIRedactionMap) -> str:
    """Restore local PII placeholders in rendered output using PIIRedactionMap."""
    if not text or not mapping.mapping:
        return text
    restored = text
    for placeholder in sorted(mapping.mapping.keys(), key=len, reverse=True):
        restored = restored.replace(placeholder, mapping.mapping[placeholder])
    return restored
