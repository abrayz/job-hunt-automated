"""Loader for the self-contained local web review console served at http://127.0.0.1:8787/ui."""

from __future__ import annotations

from pathlib import Path

_DASHBOARD_PATH = Path(__file__).resolve().parent / "dashboard.html"


def render_dashboard_html() -> str:
    """Return the self-contained local web review dashboard HTML."""
    return _DASHBOARD_PATH.read_text(encoding="utf-8")
