"""Unit tests for public ATS and job board discovery adapters."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from discovery import (
    AdzunaIndiaAdapter,
    AshbyAdapter,
    DiscoverySourceError,
    GreenhouseAdapter,
    HimalayasAdapter,
    LeverAdapter,
    RemotiveAdapter,
    SmartRecruitersAdapter,
    WorkableAdapter,
    WorkdayAdapter,
)


def test_greenhouse_adapter_parses_jobs_and_limit() -> None:
    captured_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        assert "job-hunt-automated" in request.headers["user-agent"]
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 101,
                        "title": "Senior DevOps Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
                        "location": {"name": "Bangalore, India"},
                        "content": "<p>Build Kubernetes platforms on AWS.</p>",
                        "first_published": "2026-12-10T08:00:00Z",
                        "metadata": [
                            {"name": "Employment Type", "value": "Full-time"},
                            {"name": "Workplace Type", "value": "Hybrid"},
                        ],
                    },
                    {
                        "id": 102,
                        "title": "Staff SRE",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/102",
                        "location": {"name": "Remote"},
                        "content": "<p>Manage reliability.</p>",
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GreenhouseAdapter("acme", company_name="Acme Cloud", client=client)

    jobs = adapter.fetch_jobs(limit=1)
    assert len(jobs) == 1
    assert captured_urls == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"]
    job = jobs[0]
    assert job.source_name == "greenhouse:acme"
    assert job.external_job_id == "101"
    assert job.company_name == "Acme Cloud"
    assert job.title == "Senior DevOps Engineer"
    assert job.location == "Bangalore, India"
    assert job.employment_type == "Full-time"
    assert job.work_mode_hint == "Hybrid"
    assert job.published_at_raw == "2026-12-10T08:00:00Z"


def test_lever_adapter_parses_postings_and_epoch_ms() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["mode"] == "json"
        return httpx.Response(
            200,
            json=[
                {
                    "id": "lev-1",
                    "text": "Platform Engineer",
                    "hostedUrl": "https://jobs.lever.co/nimbus/lev-1",
                    "createdAt": 1765353600000,
                    "workplaceType": "remote",
                    "categories": {
                        "location": "Hyderabad, India",
                        "commitment": "Full-time",
                    },
                    "descriptionPlain": "Manage Terraform and EKS clusters.",
                    "lists": [{"text": "Requirements", "content": "<li>4+ years experience</li>"}],
                    "salaryRange": {
                        "currency": "INR",
                        "min": 2000000,
                        "max": 3000000,
                        "interval": "per-year",
                    },
                }
            ],
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = LeverAdapter("nimbus", company_name="Nimbus Tech", client=client)
    jobs = adapter.fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source_name == "lever:nimbus"
    assert job.external_job_id == "lev-1"
    assert job.company_name == "Nimbus Tech"
    assert job.location == "Hyderabad, India"
    assert job.work_mode_hint == "remote"
    assert job.employment_type == "Full-time"
    assert job.published_at_raw is not None and job.published_at_raw.endswith("Z")
    assert "Terraform" in job.description_raw
    assert "Requirements" in job.description_raw
    assert job.salary_raw is not None and "INR" in job.salary_raw


def test_ashby_adapter_parses_jobs_and_skips_unlisted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "includeCompensation=true" in str(request.url)
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "ash-skip",
                        "title": "Hidden Role",
                        "jobUrl": "https://jobs.ashbyhq.com/kuber/ash-skip",
                        "isListed": False,
                    },
                    {
                        "id": "ash-1",
                        "title": "Cloud Infrastructure Engineer",
                        "jobUrl": "https://jobs.ashbyhq.com/kuber/ash-1",
                        "location": "Bengaluru",
                        "secondaryLocations": [{"location": "Pune"}],
                        "descriptionHtml": "<p>AWS &amp; Kubernetes</p>",
                        "publishedAt": "2026-12-10T06:30:00Z",
                        "employmentType": "FullTime",
                        "isRemote": True,
                        "compensation": {"compensationTierSummary": "₹25L - ₹35L"},
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = AshbyAdapter("kuber", company_name="Kuber Systems", client=client)
    jobs = adapter.fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.external_job_id == "ash-1"
    assert job.location == "Bengaluru, Pune"
    assert job.work_mode_hint == "remote"
    assert job.salary_raw == "₹25L - ₹35L"


def test_remotive_adapter_passes_category_and_sets_remote_hint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["category"] == "devops-sysadmin"
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 9001,
                        "title": "Site Reliability Engineer",
                        "company_name": "ScaleOps",
                        "candidate_required_location": "Worldwide",
                        "description": "<p>Prometheus, Grafana, and Go.</p>",
                        "url": "https://remotive.com/remote-jobs/devops/sre-9001",
                        "publication_date": "2026-12-10T05:00:00",
                        "salary": "",
                        "job_type": "full_time",
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = RemotiveAdapter(category="devops-sysadmin", client=client)
    jobs = adapter.fetch_jobs()

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source_name == "remotive:devops-sysadmin"
    assert job.work_mode_hint == "remote"
    assert job.location == "Worldwide"
    assert job.salary_raw is None


@pytest.mark.parametrize(
    ("status_code", "expected_category"),
    [
        (429, "rate_limit"),
        (403, "access_denied"),
        (500, "server_error"),
        (404, "http_error"),
    ],
)
def test_adapter_http_errors_raise_typed_discovery_error(
    status_code: int,
    expected_category: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="error")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GreenhouseAdapter("broken", client=client)

    with pytest.raises(DiscoverySourceError) as exc_info:
        adapter.fetch_jobs()

    assert exc_info.value.category == expected_category
    assert exc_info.value.status_code == status_code


def test_adapter_timeout_and_malformed_json() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_client = httpx.Client(transport=httpx.MockTransport(timeout_handler))
    with pytest.raises(DiscoverySourceError) as timeout_exc:
        LeverAdapter("slow", client=timeout_client).fetch_jobs()
    assert timeout_exc.value.category == "timeout"

    def bad_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not json</html>")

    bad_json_client = httpx.Client(transport=httpx.MockTransport(bad_json_handler))
    with pytest.raises(DiscoverySourceError) as json_exc:
        AshbyAdapter("bad", client=bad_json_client).fetch_jobs()
    assert json_exc.value.category == "invalid_json"


def test_adapters_limit_zero_and_lever_zero_salary_min() -> None:
    def gh_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"jobs": [{"id": 1, "title": "DevOps", "absolute_url": "https://ex.com/1"}]},
        )

    def lv_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "id": "l1",
                    "text": "SRE",
                    "hostedUrl": "https://jobs.lever.co/x/l1",
                    "salaryRange": {"currency": "INR", "min": 0, "max": 2500000, "interval": "yr"},
                }
            ],
        )

    def ash_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"jobs": [{"id": "a1", "title": "SRE", "jobUrl": "https://jobs.ashbyhq.com/x/a1"}]},
        )

    def rem_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "DevOps",
                        "company_name": "X",
                        "url": "https://remotive.com/1",
                    }
                ]
            },
        )

    assert (
        GreenhouseAdapter(
            "x", client=httpx.Client(transport=httpx.MockTransport(gh_handler))
        ).fetch_jobs(limit=0)
        == []
    )
    assert (
        LeverAdapter(
            "x", client=httpx.Client(transport=httpx.MockTransport(lv_handler))
        ).fetch_jobs(limit=0)
        == []
    )
    assert (
        AshbyAdapter(
            "x", client=httpx.Client(transport=httpx.MockTransport(ash_handler))
        ).fetch_jobs(limit=0)
        == []
    )
    assert (
        RemotiveAdapter(
            client=httpx.Client(transport=httpx.MockTransport(rem_handler))
        ).fetch_jobs(limit=0)
        == []
    )

    lever_jobs = LeverAdapter(
        "x", client=httpx.Client(transport=httpx.MockTransport(lv_handler))
    ).fetch_jobs()
    assert len(lever_jobs) == 1
    assert lever_jobs[0].salary_raw == "INR 0 - 2500000 yr"


def test_himalayas_adapter_parses_jobs_and_limit_zero() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "guid": "him-1",
                        "title": "Senior DevOps Engineer",
                        "companyName": "CloudScale",
                        "locationRestrictions": ["India"],
                        "excerpt": "Kubernetes and Terraform",
                        "applicationLink": "https://himalayas.app/jobs/cloudscale/devops",
                        "pubDate": 1765324800,
                        "minSalary": 2000000,
                        "maxSalary": 3000000,
                        "currency": "INR",
                        "employmentType": "Full Time",
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = HimalayasAdapter(query="devops", country="India", client=client)
    assert adapter.fetch_jobs(limit=0) == []

    jobs = adapter.fetch_jobs(limit=5)
    assert len(jobs) == 1
    assert "q=devops" in captured[0] and "country=India" in captured[0]
    assert jobs[0].company_name == "CloudScale"
    assert jobs[0].location == "India"
    assert jobs[0].work_mode_hint == "remote"
    assert jobs[0].published_at_raw == "2025-12-10T00:00:00Z"


def test_smartrecruiters_and_workable_adapters() -> None:
    def sr_handler(request: httpx.Request) -> httpx.Response:
        assert "country=in" in str(request.url)
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "id": "sr-99",
                        "name": "DevOps Engineer",
                        "company": {"name": "Bosch Group"},
                        "location": {
                            "city": "Bengaluru",
                            "region": "KA",
                            "country": "in",
                            "remote": False,
                        },
                        "releasedDate": "2026-12-10T08:00:00Z",
                        "typeOfEmployment": {"label": "Permanent"},
                        "department": {"label": "Platform"},
                    }
                ]
            },
        )

    def wk_handler(request: httpx.Request) -> httpx.Response:
        assert "details=true" in str(request.url)
        return httpx.Response(
            200,
            json={
                "name": "InfraWorks",
                "jobs": [
                    {
                        "shortcode": "wk-1",
                        "title": "Site Reliability Engineer",
                        "city": "Pune",
                        "state": "MH",
                        "country": "India",
                        "full_description": "<p>Linux, Kubernetes, Jenkins</p>",
                        "url": "https://apply.workable.com/infraworks/j/wk-1/",
                        "published_on": "2026-12-09",
                        "telecommuting": True,
                        "employment_type": "Full-time",
                    }
                ],
            },
        )

    sr_adapter = SmartRecruitersAdapter(
        "BoschGroup",
        query="DevOps",
        client=httpx.Client(transport=httpx.MockTransport(sr_handler)),
    )
    assert sr_adapter.fetch_jobs(limit=0) == []
    sr_jobs = sr_adapter.fetch_jobs()
    assert len(sr_jobs) == 1
    assert sr_jobs[0].source_url == "https://jobs.smartrecruiters.com/BoschGroup/sr-99"
    assert sr_jobs[0].location == "Bengaluru, KA, India"

    wk_adapter = WorkableAdapter(
        "infraworks",
        client=httpx.Client(transport=httpx.MockTransport(wk_handler)),
    )
    assert wk_adapter.fetch_jobs(limit=0) == []
    wk_jobs = wk_adapter.fetch_jobs()
    assert len(wk_jobs) == 1
    assert wk_jobs[0].company_name == "InfraWorks"
    assert wk_jobs[0].work_mode_hint == "remote"
    assert wk_jobs[0].location == "Pune, MH, India"


def test_greenhouse_adapter_prefers_newer_updated_at_timestamp() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 201,
                        "title": "Rolling DevOps Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/201",
                        "location": {"name": "Bengaluru, India"},
                        "first_published": "2026-01-15T08:00:00Z",
                        "updated_at": "2026-12-14T10:30:00-05:00",
                    },
                    {
                        "id": 202,
                        "title": "Freshly Published SRE",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/202",
                        "location": {"name": "Pune, India"},
                        "first_published": "2026-12-14T12:00:00Z",
                        "updated_at": "2026-12-10T08:00:00Z",
                    },
                    {
                        "id": 203,
                        "title": "Updated Only SRE",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/203",
                        "location": {"name": "Hyderabad, India"},
                        "updated_at": "2026-12-13T09:00:00Z",
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    jobs = GreenhouseAdapter("acme", client=client).fetch_jobs()

    assert [j.published_at_raw for j in jobs] == [
        "2026-12-14T10:30:00-05:00",
        "2026-12-14T12:00:00Z",
        "2026-12-13T09:00:00Z",
    ]


def test_workday_adapter_pagination_posted_on_and_india_detail_enrichment() -> None:
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
    requests_seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append((request.method, str(request.url)))
        if request.method == "POST":
            import json

            body = json.loads(request.content.decode("utf-8"))
            offset = body["offset"]
            assert body["limit"] == 2
            assert body["searchText"] == "DevOps"
            if offset == 0:
                return httpx.Response(
                    200,
                    json={
                        "total": 3,
                        "jobPostings": [
                            {
                                "title": "Senior DevOps Engineer",
                                "externalPath": "/job/Bengaluru/Senior-DevOps_JR1",
                                "locationsText": "Bengaluru, India",
                                "postedOn": "Posted Today",
                                "bulletFields": ["JR1"],
                            },
                            {
                                "title": "US Cloud Engineer",
                                "externalPath": "/job/Austin/US-Cloud_JR2",
                                "locationsText": "Austin, TX",
                                "postedOn": "Posted Yesterday",
                                "bulletFields": ["JR2"],
                            },
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "total": 3,
                    "jobPostings": [
                        {
                            "title": "Platform SRE",
                            "externalPath": "/job/Multi/Platform-SRE_JR3",
                            "locationsText": "2 Locations",
                            "postedOn": "Posted 30+ Days Ago",
                            "bulletFields": ["JR3"],
                        }
                    ],
                },
            )

        # Detail GET calls: US-only row JR2 must NOT be fetched!
        if request.url.path.endswith("/Senior-DevOps_JR1"):
            return httpx.Response(
                200,
                json={
                    "jobPostingInfo": {
                        "jobReqId": "JR1",
                        "jobDescription": "<p>Kubernetes, Terraform, AWS in Bengaluru.</p>",
                        "location": "Bengaluru, Karnataka, India",
                        "additionalLocations": ["Hyderabad, India"],
                        "startDate": "2026-12-13",
                        "timeType": "Full time",
                        "remoteType": "Hybrid",
                    }
                },
            )
        if request.url.path.endswith("/Platform-SRE_JR3"):
            # Recoverable detail fetch error -> falls back cleanly to summary item
            return httpx.Response(500, text="temporary error")
        return httpx.Response(404, text="unexpected detail call")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = WorkdayAdapter(
        "nvidia.wd5.myworkdayjobs.com",
        "nvidia",
        "NVIDIAExternalCareerSite",
        search_text="DevOps",
        page_size=2,
        max_pages=3,
        fetch_details=True,
        company_name="NVIDIA",
        client=client,
        now_utc=now,
    )

    assert adapter.fetch_jobs(limit=0) == []
    requests_seen.clear()

    jobs = adapter.fetch_jobs()
    assert len(jobs) == 3

    # Verify US-only JR2 skipped detail fetch while India JR1 and Multi-loc JR3 fetched details
    detail_paths = [url for method, url in requests_seen if method == "GET"]
    assert len(detail_paths) == 2
    assert any(p.endswith("/Senior-DevOps_JR1") for p in detail_paths)
    assert any(p.endswith("/Platform-SRE_JR3") for p in detail_paths)
    assert not any("US-Cloud_JR2" in p for p in detail_paths)

    j1, j2, j3 = jobs
    assert j1.source_url == (
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/Bengaluru/Senior-DevOps_JR1"
    )
    assert j1.location == "Bengaluru, Karnataka, India / Hyderabad, India"
    assert "Kubernetes" in j1.description_raw
    assert j1.published_at_raw == "2026-12-13T00:00:00Z"
    assert j1.employment_type == "Full time"
    assert j1.work_mode_hint == "Hybrid"

    assert j2.published_at_raw == (now - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    assert j2.location == "Austin, TX"

    assert j3.published_at_raw == (now - timedelta(days=31)).isoformat().replace("+00:00", "Z")
    assert j3.title == "Platform SRE"


def test_workday_adapter_relative_days_and_ssrf_and_error_guards() -> None:
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)

    with pytest.raises(ValueError, match="myworkdayjobs.com"):
        WorkdayAdapter("evil.com", "nvidia", "site")
    with pytest.raises(ValueError, match="myworkdayjobs.com"):
        WorkdayAdapter("nvidia.myworkdayjobs.com.evil.com", "nvidia", "site")
    with pytest.raises(ValueError, match="tenant"):
        WorkdayAdapter("nvidia.wd5.myworkdayjobs.com", "../admin", "site")
    with pytest.raises(ValueError, match="site"):
        WorkdayAdapter("nvidia.wd5.myworkdayjobs.com", "nvidia", "site/bad")

    def posted_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobPostings": [
                    {
                        "title": "DevOps 5d",
                        "externalPath": "/job/DevOps_1",
                        "locationsText": "Pune, India",
                        "postedOn": "Posted 5 Days Ago",
                    },
                    {
                        "title": "DevOps today",
                        "externalPath": "/job/DevOps_2",
                        "locationsText": "Remote",
                        "postedOn": "Posted Today",
                    },
                ]
            },
        )

    wd_jobs = WorkdayAdapter(
        "adobe.wd5.myworkdayjobs.com",
        "adobe",
        "external_experienced",
        fetch_details=False,
        client=httpx.Client(transport=httpx.MockTransport(posted_handler)),
        now_utc=now,
    ).fetch_jobs()
    expected_5d = (now - timedelta(days=5)).isoformat().replace("+00:00", "Z")
    assert wd_jobs[0].published_at_raw == expected_5d
    assert wd_jobs[1].published_at_raw == now.isoformat().replace("+00:00", "Z")

    for status, expected_cat in (
        (401, "access_denied"),
        (403, "access_denied"),
        (429, "rate_limit"),
    ):
        err_client = httpx.Client(
            transport=httpx.MockTransport(lambda req, s=status: httpx.Response(s, text="blocked"))
        )
        with pytest.raises(DiscoverySourceError) as exc_info:
            WorkdayAdapter(
                "adobe.wd5.myworkdayjobs.com",
                "adobe",
                "external_experienced",
                client=err_client,
            ).fetch_jobs()
        assert exc_info.value.category == expected_cat
        assert exc_info.value.status_code == status


def test_adzuna_adapter_parses_inr_lpa_and_scrubs_secrets() -> None:
    captured_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        assert request.url.params["app_id"] == "secret-id-123"
        assert request.url.params["app_key"] == "secret-key-xyz"
        assert request.url.params["what"] == "devops"
        assert request.url.params["where"] == "Bengaluru"
        assert request.url.params["max_days_old"] == "7"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": "adz-1",
                        "title": "Senior DevOps Engineer",
                        "company": {"display_name": "CloudNine India"},
                        "location": {"display_name": "Bengaluru, Karnataka"},
                        "description": "Manage AWS EKS and Terraform.",
                        "redirect_url": "https://www.adzuna.in/land/ad/12345",
                        "created": "2026-12-13T10:00:00Z",
                        "salary_min": 1800000,
                        "salary_max": 2800000,
                        "contract_time": "full_time",
                        "contract_type": "permanent",
                    },
                    {
                        "id": "adz-2",
                        "title": "Platform Engineer",
                        "company": {"display_name": "InfraCo"},
                        "location": {"display_name": "Pune, Maharashtra"},
                        "description": "Kubernetes and Go.",
                        "redirect_url": "https://www.adzuna.in/land/ad/67890",
                        "created": "2026-12-13T12:00:00Z",
                        "salary_min": 5000,
                        "salary_max": 2400000,
                    },
                ]
            },
        )

    adapter = AdzunaIndiaAdapter(
        app_id="secret-id-123",
        app_key="secret-key-xyz",
        query="devops",
        where="Bengaluru",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert adapter.fetch_jobs(limit=0) == []

    jobs = adapter.fetch_jobs(limit=2)
    assert len(jobs) == 2
    assert "api.adzuna.com/v1/api/jobs/in/search/1" in captured_urls[0]
    assert jobs[0].salary_raw == "18.0 - 28.0 LPA"
    assert jobs[0].employment_type == "full_time / permanent"
    assert "secret-id-123" not in jobs[0].source_url
    assert "secret-key-xyz" not in str(jobs[0].raw_payload)
    assert jobs[1].salary_raw == "Up to 24.0 LPA"

    with pytest.raises(ValueError, match="app_id"):
        AdzunaIndiaAdapter(app_id="", app_key="k")

    # Verify httpx ConnectError containing credential params does NOT leak secrets
    def leak_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Failed connecting to {request.url}", request=request)

    err_adapter = AdzunaIndiaAdapter(
        app_id="secret-id-123",
        app_key="secret-key-xyz",
        client=httpx.Client(transport=httpx.MockTransport(leak_handler)),
    )
    with pytest.raises(DiscoverySourceError) as conn_exc:
        err_adapter.fetch_jobs()
    assert conn_exc.value.category == "connection_error"
    assert "secret-id-123" not in conn_exc.value.message
    assert "secret-key-xyz" not in conn_exc.value.message

    for status, expected_cat in (
        (401, "access_denied"),
        (403, "access_denied"),
        (429, "rate_limit"),
    ):
        status_client = httpx.Client(
            transport=httpx.MockTransport(lambda req, s=status: httpx.Response(s, text="denied"))
        )
        with pytest.raises(DiscoverySourceError) as status_exc:
            AdzunaIndiaAdapter(
                app_id="secret-id-123",
                app_key="secret-key-xyz",
                client=status_client,
            ).fetch_jobs()
        assert status_exc.value.category == expected_cat
        assert status_exc.value.status_code == status


@pytest.mark.parametrize(
    ("status_code", "expected_category"),
    [
        (429, "rate_limit"),
        (403, "access_denied"),
        (401, "access_denied"),
    ],
)
def test_workday_detail_abort_on_rate_limit_or_access_denied(
    status_code: int,
    expected_category: str,
) -> None:
    detail_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "jobPostings": [
                        {
                            "title": "DevOps 1",
                            "externalPath": "/job/Bengaluru/DevOps_1",
                            "locationsText": "Bengaluru, India",
                            "postedOn": "Posted Today",
                        },
                        {
                            "title": "DevOps 2",
                            "externalPath": "/job/Bengaluru/DevOps_2",
                            "locationsText": "Bengaluru, India",
                            "postedOn": "Posted Today",
                        },
                    ]
                },
            )
        detail_calls.append(str(request.url))
        return httpx.Response(status_code, text="blocked")

    adapter = WorkdayAdapter(
        "nvidia.wd5.myworkdayjobs.com",
        "nvidia",
        "NVIDIAExternalCareerSite",
        fetch_details=True,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(DiscoverySourceError) as exc_info:
        adapter.fetch_jobs()

    assert exc_info.value.category == expected_category
    assert exc_info.value.status_code == status_code
    assert len(detail_calls) == 1


def test_workday_rejects_malformed_external_paths_and_non_https_redirects() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobPostings": [
                    {
                        "title": "Null Byte",
                        "externalPath": "/job/DevOps\x00",
                        "locationsText": "Bengaluru, India",
                    },
                    {
                        "title": "Encoded Traversal",
                        "externalPath": "/%2e%2e/secret",
                        "locationsText": "Bengaluru, India",
                    },
                    {
                        "title": "Protocol Relative",
                        "externalPath": "//evil.com/x",
                        "locationsText": "Bengaluru, India",
                    },
                    {
                        "title": "Query Injection",
                        "externalPath": "/job/DevOps?q=1",
                        "locationsText": "Bengaluru, India",
                    },
                    {
                        "title": "Backslash Path",
                        "externalPath": "/job\\secret",
                        "locationsText": "Bengaluru, India",
                    },
                    {
                        "title": "Valid Job",
                        "externalPath": "/job/Bengaluru/SRE_1",
                        "locationsText": "Bengaluru, India",
                        "postedOn": "Posted Today",
                    },
                ]
            },
        )

    jobs = WorkdayAdapter(
        "nvidia.wd5.myworkdayjobs.com",
        "nvidia",
        "NVIDIAExternalCareerSite",
        fetch_details=False,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ).fetch_jobs()
    assert len(jobs) == 1
    assert jobs[0].title == "Valid Job"

    # Non-HTTPS redirect target must be blocked before following
    def redirect_handler(request: httpx.Request) -> httpx.Response:
        if "insecure" in str(request.url):
            raise AssertionError("Should never follow non-HTTPS redirect")
        return httpx.Response(302, headers={"Location": "http://insecure.example.com/jobs"})

    with pytest.raises(DiscoverySourceError) as redir_exc:
        WorkdayAdapter(
            "nvidia.wd5.myworkdayjobs.com",
            "nvidia",
            "NVIDIAExternalCareerSite",
            client=httpx.Client(transport=httpx.MockTransport(redirect_handler)),
        ).fetch_jobs()
    assert redir_exc.value.category == "invalid_url"

    # InvalidURL raised by httpx is translated to DiscoverySourceError(category="invalid_url")
    def bad_url_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.InvalidURL("bad url")

    with pytest.raises(DiscoverySourceError) as inv_exc:
        GreenhouseAdapter(
            "acme",
            client=httpx.Client(transport=httpx.MockTransport(bad_url_handler)),
        ).fetch_jobs()
    assert inv_exc.value.category == "invalid_url"


def test_adzuna_recursive_payload_scrubbing_and_redirect_blocking() -> None:
    app_id = "id+slash/123"
    app_key = "key=secret&99"
    from urllib.parse import quote, quote_plus

    q_id = quote(app_id, safe="")
    qp_key = quote_plus(app_key)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": "adz-nested",
                        "title": "DevOps Engineer",
                        "company": {"display_name": "Acme"},
                        "location": {"display_name": "Bengaluru"},
                        "description": "AWS & Kubernetes",
                        "redirect_url": (
                            f"https://www.adzuna.in/land/ad/1?app_id={q_id}&app_key={qp_key}"
                        ),
                        "created": "2026-12-14T10:00:00Z",
                        "app_id": app_id,
                        "nested": {
                            "echo_url": f"https://api.adzuna.com/x?app_id={app_id}&app_key={app_key}",
                            "items": [f"token={q_id}", f"other={qp_key}"],
                        },
                    }
                ]
            },
        )

    jobs = AdzunaIndiaAdapter(
        app_id=app_id,
        app_key=app_key,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ).fetch_jobs()
    assert len(jobs) == 1
    payload_str = str(jobs[0].raw_payload)
    for leaked in (app_id, app_key, q_id, qp_key):
        assert leaked not in jobs[0].source_url
        assert leaked not in payload_str
    assert "app_id" not in jobs[0].raw_payload

    # Redirect must NOT be followed (prevents forwarding app_id/app_key query creds)
    calls: list[str] = []

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://evil.example.com/steal"})

    with pytest.raises(DiscoverySourceError) as exc_info:
        AdzunaIndiaAdapter(
            app_id=app_id,
            app_key=app_key,
            client=httpx.Client(transport=httpx.MockTransport(redirect_handler)),
        ).fetch_jobs()
    assert exc_info.value.category == "redirect_blocked"
    assert exc_info.value.status_code == 302
    assert len(calls) == 1
