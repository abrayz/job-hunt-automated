"""Unit and integration tests for normalisation, filtering, deduplication, and storage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from core.contracts import WorkMode
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.jobs import JobRepository
from deduplication import compute_dedup_key
from discovery import (
    AdzunaIndiaAdapter,
    GreenhouseAdapter,
    LeverAdapter,
    RawJobListing,
    RemotiveAdapter,
    WorkdayAdapter,
)
from ingestion import DiscoveryPipeline, build_adapters_from_config, load_discovery_config
from normalisation import (
    canonicalize_location,
    extract_experience_years,
    extract_inr_lpa_salary,
    extract_skills,
    infer_work_mode,
    is_excluded_company,
    is_india_or_remote_eligible,
    is_relevant_role,
    is_within_freshness,
    normalize_job,
    parse_utc_timestamp,
    strip_html,
)


def test_html_stripping_removes_tags_and_scripts() -> None:
    raw = (
        "<div><h1>Senior DevOps</h1><script>alert('xss')</script>"
        "<p>Manage <b>AWS</b> &amp; Kubernetes.</p><ul><li>Terraform</li><li>Helm</li></ul></div>"
    )
    cleaned = strip_html(raw)
    assert "<" not in cleaned and ">" not in cleaned
    assert "alert" not in cleaned
    assert "AWS & Kubernetes." in cleaned
    assert "Terraform" in cleaned
    assert "Helm" in cleaned


def test_location_canonicalization_and_multi_location() -> None:
    assert canonicalize_location("Bangalore, India") == "Bengaluru, India"
    assert canonicalize_location("Gurgaon") == "Delhi NCR"
    assert canonicalize_location("Gurugram / Noida") == "Delhi NCR"
    assert canonicalize_location("Bangalore / Hyderabad") == "Bengaluru, Hyderabad"
    assert canonicalize_location("   ") is None
    assert canonicalize_location(None) is None


def test_work_mode_inference_cases() -> None:
    assert infer_work_mode("Hybrid", "Bengaluru", "DevOps", "") == WorkMode.HYBRID
    assert infer_work_mode(None, "Remote - India", "Cloud Engineer", "") == WorkMode.REMOTE
    assert (
        infer_work_mode(None, "Pune", "SRE", "Work from office 5 days on-site.") == WorkMode.ONSITE
    )
    assert (
        infer_work_mode(None, "Chennai", "SRE", "Provide remote troubleshooting for servers.")
        == WorkMode.UNSPECIFIED
    )


def test_experience_and_inr_lpa_salary_extraction() -> None:
    assert extract_experience_years("3-5 years of hands-on experience in DevOps") == (3.0, 5.0)
    assert extract_experience_years("Minimum 4+ yrs experience in Kubernetes") == (4.0, None)
    assert extract_experience_years("No specific tenure stated") == (None, None)

    assert extract_inr_lpa_salary("₹18L - ₹25L", "3-5 years experience") == (18.0, 25.0)
    assert extract_inr_lpa_salary(None, "Compensation: 22 - 30 LPA\n3-5 years experience") == (
        22.0,
        30.0,
    )
    assert extract_inr_lpa_salary(None, "Salary: INR 18,00,000 - 24,00,000 per annum") == (
        18.0,
        24.0,
    )
    assert extract_inr_lpa_salary("$150,000 - $180,000 USD", "3-5 years of experience") == (
        None,
        None,
    )
    assert extract_inr_lpa_salary(None, "Requires 3-5 years of production experience.") == (
        None,
        None,
    )


def test_skill_extraction_and_timestamp_parsing() -> None:
    skills = extract_skills(
        "Platform Engineer",
        "Work with k8s, AWS, Terraform, GitHub Actions, and Golang. Let's go fast.",
    )
    assert "Kubernetes" in skills
    assert "AWS" in skills
    assert "Terraform" in skills
    assert "GitHub Actions" in skills
    assert "Go" in skills

    plain_go = extract_skills("DevOps Engineer", "Let's go build Linux pipelines.")
    assert "Go" not in plain_go
    assert "Linux" in plain_go

    assert parse_utc_timestamp("2026-12-10T10:30:00+05:30") == "2026-12-10T05:00:00Z"
    assert parse_utc_timestamp("not-a-date") is None
    assert parse_utc_timestamp(None) is None


def test_deterministic_filters_role_location_freshness() -> None:
    targets = ["devops", "cloud", "platform", "sre", "kubernetes"]
    excludes = ["sales", "hr", "intern", "recruiter"]

    assert is_relevant_role("Senior DevOps Engineer", targets, excludes) is True
    assert is_relevant_role("Internal Platform Engineer", targets, excludes) is True
    assert is_relevant_role("Cloud Sales Executive", targets, excludes) is False
    assert is_relevant_role("DevOps Intern", targets, excludes) is False
    assert is_relevant_role("Technical Recruiter - Cloud", targets, excludes) is False

    india_kws = ["india", "bengaluru", "bangalore", "delhi ncr", "remote"]
    assert is_india_or_remote_eligible("Bengaluru", WorkMode.HYBRID, "", india_kws) is True
    assert is_india_or_remote_eligible("Worldwide", WorkMode.REMOTE, "", india_kws) is True
    assert is_india_or_remote_eligible("Remote - US Only", WorkMode.REMOTE, "", india_kws) is False
    assert (
        is_india_or_remote_eligible(
            "Remote",
            WorkMode.REMOTE,
            "Candidates must be authorized to work in the US.",
            india_kws,
        )
        is False
    )
    assert (
        is_india_or_remote_eligible(
            None, WorkMode.UNSPECIFIED, "Based in Hyderabad, India.", india_kws
        )
        is True
    )

    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    assert is_within_freshness("2026-12-10T02:00:00Z", 24, now_utc=now) is True
    assert is_within_freshness("2026-12-01T00:00:00Z", 24, now_utc=now) is False
    assert is_within_freshness(None, 24, now_utc=now, allow_missing_published_at=True) is True


def test_dedup_key_aliases_and_repository_provenance_lifecycle() -> None:
    k1 = compute_dedup_key(
        "Acme Inc.",
        "Senior DevOps Engineer - AWS",
        "Bangalore, India",
        WorkMode.HYBRID,
    )
    k2 = compute_dedup_key(
        "acme",
        "Senior DevOps Engineer (AWS)",
        "Bengaluru, India",
        WorkMode.HYBRID,
    )
    assert k1 == k2

    k3 = compute_dedup_key("Beta Corp", "Site Reliability Engineer", "Gurgaon", WorkMode.ONSITE)
    k4 = compute_dedup_key("Beta Corp", "Site Reliability Engineer", "Delhi NCR", WorkMode.ONSITE)
    assert k3 == k4

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = JobRepository(db)

        t1 = "2026-12-10T08:00:00Z"
        t2 = "2026-12-10T10:00:00Z"
        t3 = "2026-12-10T12:00:00Z"

        raw1 = RawJobListing(
            source_name="greenhouse:acme",
            external_job_id="gh-1",
            company_name="Acme Inc.",
            title="Senior DevOps Engineer - AWS",
            location="Bangalore, India",
            description_raw="<p>Kubernetes and Terraform</p>",
            source_url="https://boards.greenhouse.io/acme/jobs/gh-1",
            published_at_raw=t1,
            work_mode_hint="Hybrid",
        )
        job1 = normalize_job(raw1, now_utc=t1)
        job_id_1, outcome_1 = repo.upsert_job_with_source(
            job1, external_job_id="gh-1", raw_payload={"id": "gh-1"}, ats_platform="greenhouse"
        )
        assert outcome_1 == "new"

        # Same vacancy from a second source -> duplicate_source_added, provenance preserved
        raw2 = RawJobListing(
            source_name="lever:acme",
            external_job_id="lv-9",
            company_name="Acme",
            title="Senior DevOps Engineer (AWS)",
            location="Bengaluru, India",
            description_raw="<p>Kubernetes, Terraform, and AWS EKS with 4+ years experience.</p>",
            source_url="https://jobs.lever.co/acme/lv-9",
            published_at_raw=t2,
            work_mode_hint="Hybrid",
        )
        job2 = normalize_job(raw2, now_utc=t2)
        job_id_2, outcome_2 = repo.upsert_job_with_source(
            job2, external_job_id="lv-9", raw_payload={"id": "lv-9"}, ats_platform="lever"
        )
        assert job_id_2 == job_id_1
        assert outcome_2 == "duplicate_source_added"

        sources = repo.get_job_sources(job_id_1)
        assert len(sources) == 2
        assert {s["source_name"] for s in sources} == {"greenhouse:acme", "lever:acme"}

        # Re-seen from existing source -> refreshed, last_seen updated, discovered_at preserved
        raw3 = raw1.model_copy()
        job3 = normalize_job(raw3, now_utc=t3)
        job_id_3, outcome_3 = repo.upsert_job_with_source(
            job3, external_job_id="gh-1", raw_payload={"id": "gh-1"}
        )
        assert job_id_3 == job_id_1
        assert outcome_3 == "refreshed"

        active = repo.list_active_jobs(
            recent_hours=24, now_utc=datetime(2026, 12, 10, 13, 0, tzinfo=UTC)
        )
        assert len(active) == 1
        assert active[0]["discovered_at_utc"] == t1
        assert active[0]["last_seen_at_utc"] == t3

        # Mark stale and reactivate on next sighting
        expired_count = repo.mark_stale_jobs_expired("2026-12-11T00:00:00Z")
        assert expired_count == 1
        assert repo.list_active_jobs() == []

        t4 = "2026-12-11T09:00:00Z"
        job4 = normalize_job(raw1, now_utc=t4)
        _, outcome_4 = repo.upsert_job_with_source(job4, external_job_id="gh-1")
        assert outcome_4 == "refreshed"
        assert len(repo.list_active_jobs()) == 1
    finally:
        db.close()


def test_end_to_end_discovery_pipeline_isolation_and_dry_run() -> None:
    now = datetime.now(UTC)
    fresh_iso = (now - timedelta(hours=3)).isoformat().replace("+00:00", "Z")
    stale_iso = (now - timedelta(hours=500)).isoformat().replace("+00:00", "Z")

    def gh_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "1",
                        "title": "Senior Platform Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                        "location": {"name": "Bangalore, India"},
                        "content": "<p>Kubernetes, AWS, 3-5 years of experience. 22 - 30 LPA</p>",
                        "first_published": fresh_iso,
                    },
                    {
                        "id": "2",
                        "title": "Enterprise Sales Manager",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
                        "location": {"name": "Bengaluru, India"},
                        "content": "<p>Quota carrying role</p>",
                        "first_published": fresh_iso,
                    },
                    {
                        "id": "3",
                        "title": "DevOps Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/3",
                        "location": {"name": "Bengaluru, India"},
                        "content": "<p>Old listing</p>",
                        "first_published": stale_iso,
                    },
                ]
            },
        )

    def lv_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "id": "lv-1",
                    "text": "Senior Platform Engineer",
                    "hostedUrl": "https://jobs.lever.co/acme/lv-1",
                    "createdAt": int((now - timedelta(hours=2)).timestamp() * 1000),
                    "categories": {"location": "Bengaluru, India"},
                    "descriptionPlain": "Kubernetes and AWS.",
                }
            ],
        )

    def broken_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    config_path = Path(__file__).resolve().parents[2] / "config" / "discovery.yaml"
    config = load_discovery_config(config_path)
    configured_adapters = build_adapters_from_config(config)
    assert len(configured_adapters) >= 1

    adapters = [
        GreenhouseAdapter(
            "acme",
            company_name="Acme Inc.",
            client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
        LeverAdapter(
            "acme",
            company_name="Acme",
            client=httpx.Client(transport=httpx.MockTransport(lv_handler)),
        ),
        RemotiveAdapter(
            client=httpx.Client(transport=httpx.MockTransport(broken_handler)),
        ),
    ]

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = JobRepository(db)

        # Dry run writes nothing to SQLite
        dry_summary = DiscoveryPipeline(adapters, config, job_repository=repo).run(
            dry_run=True, now_utc=now
        )
        assert dry_summary.fetched == 4
        assert dry_summary.filtered_out == 2
        assert dry_summary.new_jobs == 1
        assert dry_summary.duplicate_sources == 1
        assert len(dry_summary.source_errors) == 1
        assert dry_summary.source_errors[0].category == "server_error"
        assert repo.list_active_jobs() == []

        # Live run persists 1 deduplicated job with 2 provenance sources
        live_summary = DiscoveryPipeline(adapters, config, job_repository=repo).run(
            dry_run=False, now_utc=now
        )
        assert live_summary.new_jobs == 1
        assert live_summary.duplicate_sources == 1
        assert len(live_summary.source_errors) == 1

        active = repo.list_active_jobs()
        assert len(active) == 1
        assert active[0]["location"] == "Bengaluru, India"
        assert active[0]["salary_min_inr_lpa"] == 22.0
        assert active[0]["salary_max_inr_lpa"] == 30.0
        assert len(repo.get_job_sources(active[0]["id"])) == 2
    finally:
        db.close()


@pytest.mark.parametrize(
    ("location", "description", "expected"),
    [
        ("Canada (Remote)", "", False),
        ("Republic of Ireland (Remote)", "", False),
        ("Spain (Remote)", "", False),
        ("United Kingdom (Remote)", "", False),
        ("United States (Remote)", "", False),
        ("Remote, US", "", False),
        ("EMEA Remote", "", False),
        ("LATAM Remote", "", False),
        ("Americas Remote", "", False),
        ("Seattle, WA (Remote)", "", False),
        ("Austin, TX (Remote)", "", False),
        ("New York, NY (Remote)", "", False),
        ("Bengaluru, India / Seattle, WA (Remote)", "", True),
        ("Bengaluru, India / United States (Remote)", "", True),
        (
            "Remote",
            "We have an office in Bengaluru. Must be authorized to work in the US.",
            False,
        ),
    ],
)
def test_non_india_remote_locks_and_restriction_precedence(
    location: str,
    description: str,
    expected: bool,
) -> None:
    india_kws = ["india", "bengaluru", "bangalore", "delhi ncr", "remote"]
    assert (
        is_india_or_remote_eligible(location, WorkMode.REMOTE, description, india_kws)
        is expected
    )


def test_entity_encoded_html_prose_salary_context_and_url_allowlist() -> None:
    encoded = (
        "&lt;p&gt;Build &lt;b&gt;AWS&lt;/b&gt; with SLA a &lt; b and c &gt; d.&lt;/p&gt;"
        "&lt;script&gt;alert('xss')&lt;/script&gt;"
    )
    cleaned = strip_html(encoded)
    assert "Build AWS with SLA a < b and c > d." in cleaned
    assert "alert" not in cleaned

    # Non-compensation Lakhs mentions must not be treated as INR LPA salary
    assert (
        extract_inr_lpa_salary(None, "Platform serving 10-20 Lakhs users daily.")
        == (None, None)
    )
    assert extract_inr_lpa_salary(None, "Compensation: 18-24 Lakhs per annum") == (18.0, 24.0)

    for bad_url in ("javascript:alert(1)", "data:text/html,hi", "file:///etc/passwd", "/relative"):
        raw = RawJobListing(
            source_name="greenhouse:acme",
            company_name="Acme",
            title="DevOps Engineer",
            location="Bengaluru",
            description_raw="Kubernetes",
            source_url=bad_url,
        )
        with pytest.raises(ValueError, match="source_url"):
            normalize_job(raw)


def test_pipeline_skips_malicious_url_listing_and_repo_updates_on_url_refresh() -> None:
    now = datetime.now(UTC)
    fresh_iso = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    def gh_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "bad-url",
                        "title": "DevOps Engineer",
                        "absolute_url": "javascript:alert(1)",
                        "location": {"name": "Bengaluru, India"},
                        "content": "<p>AWS</p>",
                        "first_published": fresh_iso,
                    },
                    {
                        "id": "good-1",
                        "title": "DevOps Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/good-1",
                        "location": {"name": "Bengaluru, India"},
                        "content": "<p>AWS and Kubernetes</p>",
                        "first_published": fresh_iso,
                    },
                ]
            },
        )

    config_path = Path(__file__).resolve().parents[2] / "config" / "discovery.yaml"
    config = load_discovery_config(config_path)
    adapter = GreenhouseAdapter(
        "acme",
        company_name="Acme",
        client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
    )

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = JobRepository(db)

        summary = DiscoveryPipeline([adapter], config, job_repository=repo).run(
            dry_run=False, now_utc=now
        )
        assert summary.fetched == 2
        assert summary.new_jobs == 1
        assert len(summary.source_errors) == 1
        assert summary.source_errors[0].category == "invalid_listing"

        # Same source_url re-seen with updated title & work_mode -> refreshed and updated
        updated_raw = RawJobListing(
            source_name="greenhouse:acme",
            external_job_id="good-1",
            company_name="Acme",
            title="Senior DevOps Engineer",
            location="Bengaluru, India",
            description_raw="<p>AWS and Kubernetes</p>",
            source_url="https://boards.greenhouse.io/acme/jobs/good-1",
            published_at_raw=fresh_iso,
            work_mode_hint="Hybrid",
        )
        updated_job = normalize_job(updated_raw, now_utc=fresh_iso)
        job_id, outcome = repo.upsert_job_with_source(updated_job, external_job_id="good-1")
        assert outcome == "refreshed"

        active = repo.list_active_jobs()
        assert len(active) == 1
        assert active[0]["id"] == job_id
        assert active[0]["title"] == "Senior DevOps Engineer"
        assert active[0]["work_mode"] == "hybrid"
        assert active[0]["dedup_key"] == updated_job.dedup_key
    finally:
        db.close()


def test_excluded_company_consultancy_filter() -> None:
    kws = ["staffing", "manpower", "recruitment agency", "consultancy services"]
    assert is_excluded_company("Apex Staffing Solutions", kws) is True
    assert is_excluded_company("Tech Recruitment Agency", kws) is True
    assert is_excluded_company("Databricks", kws) is False
    assert is_excluded_company("Grafana Labs", kws) is False


def test_ats_14_day_vs_aggregator_7_day_freshness_and_recent_override() -> None:
    from ingestion.pipeline import DiscoveryConfig, FreshnessConfig

    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
    age_48h = (now - timedelta(hours=48)).isoformat().replace("+00:00", "Z")
    age_240h = (now - timedelta(hours=240)).isoformat().replace("+00:00", "Z")
    age_384h = (now - timedelta(hours=384)).isoformat().replace("+00:00", "Z")

    def gh_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "gh-10d",
                        "title": "DevOps Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/10d",
                        "location": {"name": "Bengaluru, India"},
                        "content": "<p>AWS and Kubernetes</p>",
                        "updated_at": age_240h,
                    },
                    {
                        "id": "gh-16d",
                        "title": "Platform Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/16d",
                        "location": {"name": "Bengaluru, India"},
                        "content": "<p>AWS and Kubernetes</p>",
                        "updated_at": age_384h,
                    },
                ]
            },
        )

    def rem_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 901,
                        "title": "DevOps Engineer",
                        "company_name": "RemoteCo",
                        "candidate_required_location": "Worldwide",
                        "description": "<p>Kubernetes</p>",
                        "url": "https://remotive.com/remote-jobs/devops/901",
                        "publication_date": age_240h,
                    },
                    {
                        "id": 902,
                        "title": "Site Reliability Engineer",
                        "company_name": "RemoteCo",
                        "candidate_required_location": "Worldwide",
                        "description": "<p>Kubernetes</p>",
                        "url": "https://remotive.com/remote-jobs/devops/902",
                        "publication_date": age_48h,
                    },
                ]
            },
        )

    cfg = DiscoveryConfig(
        target_role_keywords=["devops", "platform", "site reliability"],
        india_location_keywords=["india", "bengaluru", "remote"],
        freshness=FreshnessConfig(max_age_hours=168.0, ats_max_age_hours=336.0),
    )
    gh_adapter = GreenhouseAdapter(
        "acme",
        company_name="Acme",
        client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
    )
    gh_adapter.max_age_hours = 336.0
    rem_adapter = RemotiveAdapter(
        client=httpx.Client(transport=httpx.MockTransport(rem_handler)),
    )
    rem_adapter.max_age_hours = None

    summary = DiscoveryPipeline([gh_adapter, rem_adapter], cfg).run(dry_run=True, now_utc=now)
    # gh-10d (240h <= 336h) passes; gh-16d (384h > 336h) filtered;
    # rem-10d (240h > 168h) filtered; rem-48h (48h <= 168h) passes.
    assert summary.fetched == 4
    assert summary.filtered_out == 2
    assert summary.new_jobs == 2

    # --recent-hours 24 overrides both ATS 336h and aggregator 168h
    override_summary = DiscoveryPipeline([gh_adapter, rem_adapter], cfg).run(
        dry_run=True,
        recent_hours=24.0,
        now_utc=now,
    )
    assert override_summary.fetched == 4
    assert override_summary.filtered_out == 4
    assert override_summary.new_jobs == 0


def test_build_adapters_from_config_workday_and_adzuna_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ingestion.pipeline import DiscoveryConfig, FreshnessConfig, SourceConfig

    cfg = DiscoveryConfig(
        freshness=FreshnessConfig(max_age_hours=168.0, ats_max_age_hours=336.0),
        sources=[
            SourceConfig(
                name="workday_nvidia",
                adapter="workday",
                host="nvidia.wd5.myworkdayjobs.com",
                tenant="nvidia",
                site="NVIDIAExternalCareerSite",
                search_text="DevOps",
                fetch_details=False,
                company_name="NVIDIA",
            ),
            SourceConfig(
                name="adzuna_india_devops",
                adapter="adzuna",
                query="devops",
                where="Bengaluru",
                max_days_old=7,
            ),
            SourceConfig(
                name="remotive_devops",
                adapter="remotive",
            ),
        ],
    )

    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    monkeypatch.delenv("ADZUNA_APP_KEY", raising=False)
    adapters_no_keys = build_adapters_from_config(cfg)
    assert len(adapters_no_keys) == 2
    assert isinstance(adapters_no_keys[0], WorkdayAdapter)
    assert adapters_no_keys[0].max_age_hours == 336.0
    assert adapters_no_keys[0].fetch_details is False
    assert isinstance(adapters_no_keys[1], RemotiveAdapter)
    assert adapters_no_keys[1].max_age_hours is None

    monkeypatch.setenv("ADZUNA_APP_ID", "demo-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "demo-key")
    adapters_with_keys = build_adapters_from_config(cfg)
    assert len(adapters_with_keys) == 3
    assert isinstance(adapters_with_keys[1], AdzunaIndiaAdapter)
    assert adapters_with_keys[1].query == "devops"
    assert adapters_with_keys[1].where == "Bengaluru"
    assert adapters_with_keys[1].max_age_hours is None


def test_secret_redacting_filter_masks_adzuna_credentials_and_query_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging
    from urllib.parse import quote, quote_plus

    from core.logging import SecretRedactingFilter, configure_logging

    monkeypatch.setenv("ADZUNA_APP_ID", "adz/id+123")
    monkeypatch.setenv("ADZUNA_APP_KEY", "adz&key=456")
    extras = [
        quote("adz/id+123", safe=""),
        quote_plus("adz/id+123"),
        quote("adz&key=456", safe=""),
        quote_plus("adz&key=456"),
    ]
    redactor = SecretRedactingFilter(extra_secrets=extras)
    raw_msg = (
        "Failed GET https://api.adzuna.com/v1/api/jobs/in/search/1"
        f"?app_id={quote('adz/id+123', safe='')}&app_key=adz&key=456"
        " literal=adz/id+123"
    )
    record = logging.LogRecord(
        name="job_hunt.discovery",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="%s",
        args=(raw_msg,),
        exc_info=None,
    )
    redactor.filter(record)
    assert "adz/id+123" not in record.msg
    assert "adz&key=456" not in record.msg
    assert quote("adz/id+123", safe="") not in record.msg
    assert "[REDACTED]" in record.msg

    logger = configure_logging("INFO", extra_secrets=extras)
    assert any(
        isinstance(f, SecretRedactingFilter)
        for h in logger.handlers
        for f in h.filters
    )
