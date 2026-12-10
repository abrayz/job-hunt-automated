"""Warning-only Git pre-commit check for lifecycle documentation hygiene.

Detects staged application-code changes and warns (without blocking commits) if
neither PROJECT_STATUS.md nor TECHNICAL_RECOMMENDATIONS.md is also staged.
"""

from __future__ import annotations

import subprocess

LIFECYCLE_DOCS = frozenset({"PROJECT_STATUS.md", "TECHNICAL_RECOMMENDATIONS.md"})
DOC_ONLY_EXACT = frozenset({".gitignore", ".gitattributes"})
DOC_ONLY_PREFIXES = (".agents/", ".githooks/", "docs/")
DOC_ONLY_SUFFIXES = (".md", ".txt")


def normalize_path(path_str: str) -> str:
    cleaned = path_str.strip().strip('"').replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def is_doc_or_customization_only(rel_path: str) -> bool:
    norm = normalize_path(rel_path)
    if not norm:
        return True
    if norm in LIFECYCLE_DOCS or norm in DOC_ONLY_EXACT:
        return True
    if any(norm.startswith(prefix) for prefix in DOC_ONLY_PREFIXES):
        return True
    if norm.lower().endswith(DOC_ONLY_SUFFIXES):
        return True
    return False


def get_staged_files() -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMRD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return [normalize_path(line) for line in proc.stdout.splitlines() if line.strip()]


def main() -> int:
    staged = get_staged_files()
    if not staged:
        return 0

    app_files = [p for p in staged if not is_doc_or_customization_only(p)]
    if not app_files:
        return 0

    lifecycle_staged = [p for p in staged if p in LIFECYCLE_DOCS]
    if lifecycle_staged:
        print(
            "[pre-commit doc-check] OK: staged application changes include "
            + ", ".join(lifecycle_staged)
            + "."
        )
        return 0

    preview = ", ".join(app_files[:10])
    extra = f" (+{len(app_files) - 10} more)" if len(app_files) > 10 else ""
    print(
        "[pre-commit doc-check] WARNING: staged application changes "
        f"({preview}{extra}) do not include PROJECT_STATUS.md or "
        "TECHNICAL_RECOMMENDATIONS.md."
    )
    print(
        "[pre-commit doc-check] Reminder: verify whether PROJECT_STATUS.md or "
        "TECHNICAL_RECOMMENDATIONS.md needs an update (proceeding without blocking)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
