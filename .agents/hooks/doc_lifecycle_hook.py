"""Antigravity lifecycle hook script for persistent project memory and doc checks.

Supports SessionStart, PreInvocation, and Stop events per Antigravity hooks.json
protojson contracts. Always fails open so broken environment state never blocks work.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

LIFECYCLE_DOCS = frozenset({"PROJECT_STATUS.md", "TECHNICAL_RECOMMENDATIONS.md"})
DOC_ONLY_EXACT = frozenset({".gitignore", ".gitattributes"})
DOC_ONLY_PREFIXES = (".agents/", ".githooks/", "docs/")
DOC_ONLY_SUFFIXES = (".md", ".txt")


def normalize_rel_path(path_str: str) -> str:
    """Normalize a Git porcelain path to forward-slash workspace-relative form."""
    cleaned = path_str.strip().strip('"').replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def is_lifecycle_doc(rel_path: str) -> bool:
    return normalize_rel_path(rel_path) in LIFECYCLE_DOCS


def is_doc_or_customization_only(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path)
    if not norm:
        return True
    if norm in DOC_ONLY_EXACT or norm in LIFECYCLE_DOCS:
        return True
    if any(norm.startswith(prefix) for prefix in DOC_ONLY_PREFIXES):
        return True
    if norm.lower().endswith(DOC_ONLY_SUFFIXES):
        return True
    return False


def resolve_repo_root(payload: dict[str, Any]) -> Path:
    """Locate repository root from payload cwd/workspacePaths or fallback to script parents."""
    candidates: list[Path] = []
    cwd_val = payload.get("cwd")
    if isinstance(cwd_val, str) and cwd_val.strip():
        candidates.append(Path(cwd_val))
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for item in ws_paths:
            if isinstance(item, str) and item.strip():
                candidates.append(Path(item))

    for candidate in candidates:
        resolved = candidate.resolve()
        for parent in (resolved, *resolved.parents):
            if (parent / ".git").exists():
                return parent
        if resolved.exists():
            return resolved

    return Path(__file__).resolve().parents[2]


def run_git(repo_root: Path, *args: str, strip_output: bool = True) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        out = proc.stdout.strip() if strip_output else proc.stdout.rstrip("\r\n")
        return proc.returncode, out
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def inspect_git_changes(repo_root: Path) -> dict[str, Any]:
    """Classify changed/untracked working-tree paths into app code vs lifecycle docs."""
    rc, status_out = run_git(repo_root, "status", "--porcelain", strip_output=False)
    if rc != 0:
        return {
            "git_ok": False,
            "changed_files": [],
            "app_files": [],
            "lifecycle_docs_changed": [],
            "fingerprint": "no-git",
        }

    changed: list[str] = []
    for raw_line in status_out.splitlines():
        if len(raw_line) < 4:
            continue
        path_part = raw_line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        norm = normalize_rel_path(path_part)
        if norm:
            changed.append(norm)

    changed = sorted(set(changed))
    lifecycle_changed = [p for p in changed if is_lifecycle_doc(p)]
    app_files = [p for p in changed if not is_doc_or_customization_only(p)]
    digest = hashlib.sha256("\n".join(changed).encode("utf-8")).hexdigest()[:12]
    return {
        "git_ok": True,
        "changed_files": changed,
        "app_files": app_files,
        "lifecycle_docs_changed": lifecycle_changed,
        "fingerprint": digest if changed else "clean",
    }


def _state_file(payload: dict[str, Any]) -> Path | None:
    artifact_dir = payload.get("artifactDirectoryPath")
    if not isinstance(artifact_dir, str) or not artifact_dir.strip():
        return None
    return Path(artifact_dir) / "scratch" / ".doc_lifecycle_hook_state.json"


def _load_state(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path: Path | None, state: dict[str, Any]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    except OSError:
        pass


def handle_session_start(payload: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    status_exists = (repo_root / "PROJECT_STATUS.md").exists()
    recs_exists = (repo_root / "TECHNICAL_RECOMMENDATIONS.md").exists()
    _, branch = run_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
    _, head_short = run_git(repo_root, "rev-parse", "--short", "HEAD")
    branch_label = branch or "unknown"
    head_label = head_short or "unknown"

    missing = [
        name
        for name, ok in (
            ("PROJECT_STATUS.md", status_exists),
            ("TECHNICAL_RECOMMENDATIONS.md", recs_exists),
        )
        if not ok
    ]
    missing_note = (
        f" Missing required lifecycle file(s): {', '.join(missing)}."
        if missing
        else ""
    )
    msg = (
        f"[Project Lifecycle Memory | branch={branch_label} @ {head_label}] "
        "Before substantial development, review PROJECT_STATUS.md (implemented state) "
        "and TECHNICAL_RECOMMENDATIONS.md (pending/deferred findings). Do not implement "
        "Proposed, Under Review, or Deferred recommendations without explicit human approval. "
        "Use the `project-lifecycle` skill when completing work." + missing_note
    )
    return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}


def handle_pre_invocation(payload: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    if int(payload.get("invocationNum") or 0) != 0:
        return {}

    status_exists = (repo_root / "PROJECT_STATUS.md").exists()
    recs_exists = (repo_root / "TECHNICAL_RECOMMENDATIONS.md").exists()
    changes = inspect_git_changes(repo_root)

    needs_doc_warning = (not status_exists) or (not recs_exists) or (
        bool(changes["app_files"]) and not changes["lifecycle_docs_changed"]
    )
    if not needs_doc_warning:
        return {}

    conv_id = str(payload.get("conversationId") or "default")
    fingerprint = f"{int(status_exists)}{int(recs_exists)}:{changes['fingerprint']}"
    state_path = _state_file(payload)
    state = _load_state(state_path)
    conv_state = state.get(conv_id, {})
    if isinstance(conv_state, dict) and conv_state.get("pre_fp") == fingerprint:
        return {}

    if isinstance(conv_state, dict):
        conv_state["pre_fp"] = fingerprint
    else:
        conv_state = {"pre_fp": fingerprint}
    state[conv_id] = conv_state
    _save_state(state_path, state)

    parts: list[str] = []
    if not status_exists or not recs_exists:
        parts.append(
            "One or both lifecycle docs (PROJECT_STATUS.md, TECHNICAL_RECOMMENDATIONS.md) "
            "are missing in the workspace root."
        )
    if changes["app_files"] and not changes["lifecycle_docs_changed"]:
        sample = ", ".join(changes["app_files"][:5])
        parts.append(
            f"Uncommitted application changes detected ({sample}) without updates to "
            "PROJECT_STATUS.md or TECHNICAL_RECOMMENDATIONS.md."
        )
    parts.append(
        "Remember to consult both docs and follow the `project-lifecycle` skill before finishing."
    )
    reminder_text = "[Lifecycle Reminder] " + " ".join(parts)
    return {
        "injectSteps": [{"systemMessage": {"systemMessage": reminder_text}}],
        "terminationBehavior": "",
    }


def handle_stop(payload: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    if payload.get("continuationActive"):
        return {"decision": "allow"}
    if int(payload.get("executionNum") or 0) > 0:
        return {"decision": "allow"}

    term_reason = str(payload.get("terminationReason") or "NO_TOOL_CALL")
    if term_reason != "NO_TOOL_CALL":
        return {"decision": "allow"}

    changes = inspect_git_changes(repo_root)
    if not changes["app_files"] or changes["lifecycle_docs_changed"]:
        return {"decision": "allow"}

    conv_id = str(payload.get("conversationId") or "default")
    fingerprint = changes["fingerprint"]
    state_path = _state_file(payload)
    state = _load_state(state_path)
    conv_state = state.get(conv_id, {})
    if isinstance(conv_state, dict) and conv_state.get("stop_fp") == fingerprint:
        return {"decision": "allow"}

    if isinstance(conv_state, dict):
        conv_state["stop_fp"] = fingerprint
    else:
        conv_state = {"stop_fp": fingerprint}
    state[conv_id] = conv_state
    _save_state(state_path, state)

    sample = ", ".join(changes["app_files"][:5])
    extra = f" (+{len(changes['app_files']) - 5} more)" if len(changes["app_files"]) > 5 else ""
    reason = (
        f"Application-code changes remain uncommitted ({sample}{extra}) without updates to "
        "PROJECT_STATUS.md or TECHNICAL_RECOMMENDATIONS.md. If development work completed, "
        "follow the `project-lifecycle` skill to verify and update the lifecycle docs (or "
        "confirm no doc update is needed before ending)."
    )
    return {"decision": "continue", "reason": reason}


def main() -> int:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        sys.stdout.write("{}")
        return 0

    if not isinstance(payload, dict):
        sys.stdout.write("{}")
        return 0

    event = str(payload.get("hookEventName") or "")
    repo_root = resolve_repo_root(payload)

    try:
        if event == "SessionStart":
            result = handle_session_start(payload, repo_root)
        elif event == "PreInvocation":
            result = handle_pre_invocation(payload, repo_root)
        elif event == "Stop":
            result = handle_stop(payload, repo_root)
        else:
            result = {}
    except Exception:
        result = {"decision": "allow"} if event == "Stop" else {}

    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
