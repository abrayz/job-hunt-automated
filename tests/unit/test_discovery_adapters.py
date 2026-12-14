"""Unit tests for public ATS and job board discovery adapters."""

from __future__ import annotations

import httpx
import pytest

from discovery import (
    AshbyAdapter,
    DiscoverySourceError,
    GreenhouseAdapter,
    HimalayasAdapter,
    LeverAdapter,
    RemotiveAdapter,
    SmartRecruitersAdapter,
    WorkableAdapter,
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
