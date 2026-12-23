"""Loader for the self-contained local web review console served at http://127.0.0.1:8787/ui."""

from __future__ import annotations

from pathlib import Path

_DASHBOARD_PATH = Path(__file__).resolve().parent / "dashboard.html"
_FALLBACK_DASHBOARD_PATH = Path("/app/src/api/dashboard.html")


def render_dashboard_html() -> str:
    """Return the self-contained local web review dashboard HTML."""
    path = _DASHBOARD_PATH if _DASHBOARD_PATH.exists() else _FALLBACK_DASHBOARD_PATH
    return path.read_text(encoding="utf-8")
