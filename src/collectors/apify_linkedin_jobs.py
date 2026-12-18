from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote_plus

import requests

from ..models import Job
from .base import BaseCollector, clean_job_url, infer_work_mode


APIFY_JOBS_URL = (
    "https://api.apify.com/v2/acts/worldunboxer~rapid-linkedin-scraper/run-sync-get-dataset-items"
)


def _build_linkedin_search_url(
    keywords: str,
    location: str,
    remote_only: bool,
    max_age_days: int = 7,
    max_age_hours: float | int | None = None,
) -> str:
    if max_age_hours is not None and float(max_age_hours) > 0:
        tpr = f"r{max(60, int(round(float(max_age_hours) * 3600)))}"
    else:
        tpr = f"r{max(1, max_age_days) * 86400}"
    url = (
        f"https://www.linkedin.com/jobs/search/?keywords={quote_plus(keywords)}"
        f"&location={quote_plus(location)}&f_TPR={tpr}&sortBy=DD"
    )
    if remote_only:
        url += "&f_WT=2"
    return url


class ApifyLinkedInJobsCollector(BaseCollector):
    """Coleta vagas diretas do LinkedIn com descrição completa via Apify (sem cookies e sem 429)."""

    name = "apify_linkedin"

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []

        token = os.getenv("APIFY_API_TOKEN", "").strip()
        if not token:
            print("[INFO] apify_linkedin ignorado (defina APIFY_API_TOKEN no .env para ativar).")
            return []

        queries = config.get("queries") or []
        if not queries:
            return []

        max_age_days = int(config.get("max_age_days", 7))
        default_max_age_hours = config.get("max_age_hours")
        jobs_per_url = int(config.get("jobs_per_url", 10))
        max_total = int(config.get("max_total_jobs", 80))

        search_urls = [
            _build_linkedin_search_url(
                keywords=(q.get("keywords") or "").strip(),
                location=(q.get("location") or "Brazil").strip(),
                remote_only=bool(q.get("remote_only", False)),
                max_age_days=max_age_days,
                max_age_hours=q.get("max_age_hours", default_max_age_hours),
            )
            for q in queries
            if (q.get("keywords") or "").strip()
        ]
        if not search_urls:
            return []

        payload = {
            "search_urls": search_urls,
            "jobs_per_url": jobs_per_url,
            "jobs_entries": max(10, max_total),
            "include_job_details": True,
            "include_full_company_details": False,
        }
        hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        try:
            resp = requests.post(
                APIFY_JOBS_URL,
                headers=hdr,
                params={"timeout": 120},
                json=payload,
                timeout=135,
            )
            if resp.status_code not in (200, 201):
                print(f"[AVISO] apify_linkedin retornou HTTP {resp.status_code}: {resp.text[:200]}")
                return []
            items = resp.json()
            if not isinstance(items, list):
                return []
        except Exception as exc:
            print(f"[AVISO] apify_linkedin falhou: {exc}")
            return []

        seen_ids: set[str] = set()
        results: list[Job] = []

        for item in items:
            job_id = str(item.get("job_id") or "").strip()
            url = clean_job_url((item.get("job_url") or "").strip())
            if not url and job_id:
                url = f"https://www.linkedin.com/jobs/view/{job_id}"
            if not url:
                continue
            if not job_id:
                m = re.search(r"/jobs/view/(?:[^/?]+-)?(\d+)", url)
                job_id = m.group(1) if m else str(abs(hash(url)))
            if job_id in seen_ids:
                continue
            seen_ids.add(job_id)

            title = (item.get("job_title") or "").strip()
            company = (item.get("company_name") or "").strip()
            if not title or not company:
                continue

            location = (item.get("location") or "Brasil").strip()
            description = (item.get("job_description") or "").strip()
            salary = (item.get("salary_range") or "").strip()
            posted_date = (item.get("posted_date") or "").strip()[:10]
            if not posted_date:
                posted_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

            work_mode = infer_work_mode(f"{location} {title} {description[:1200]}")
            tags: list[str] = ["linkedin_apify"]
            if item.get("is_early_applicant"):
                tags.append("early_applicant")
            if item.get("seniority_level"):
                tags.append(str(item["seniority_level"]))

            results.append(
                Job(
                    external_id=job_id,
                    source="linkedin",
                    title=title,
                    company=company,
                    location=location,
                    work_mode=work_mode,
                    country="Brasil",
                    salary=salary,
                    url=url,
                    description=description,
                    published_at=posted_date,
                    raw_tags=tags,
                )
            )

        return results
