# Local Data Directory

This directory holds local-only runtime artifacts that must remain outside version control:

- Local SQLite databases (e.g. `job_hunt.db`)
- Raw and parsed candidate resumes
- Editable local candidate profile data
- Generated tailored application packages

Everything inside `data/` (except this `README.md`) is excluded via `.gitignore` so personal candidate information and local databases are never committed to Git.
