from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode


ADZUNA_BR_URL = "https://api.adzuna.com/v1/api/jobs/br/search/1"


class AdzunaCollector(BaseCollector):
    name = "adzuna"

    def _fetch_query(self, app_id: str, app_key: str, what: str, where: str, limit: int, max_age_days: int = 10) -> list[Job]:
        params: dict[str, Any] = {
            "app_id": app_id,
            "app_key": app_key,
            "what": what,
            "results_per_page": limit,
            "max_days_old": max_age_days,
            "sort_by": "date",
            "content-type": "application/json",
        }
        if where:
            params["where"] = where

        resp = requests.get(ADZUNA_BR_URL, params=params, headers=DEFAULT_HEADERS, timeout=15)
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("results") or []

        jobs: list[Job] = []
        for item in items:
            job_id = str(item.get("id") or "")
            title = (item.get("title") or "").strip()
            company = ((item.get("company") or {}).get("display_name") or "").strip()
            location = ((item.get("location") or {}).get("display_name") or where or "Brasil").strip()
            url = item.get("redirect_url") or ""
            description = (item.get("description") or "").strip()
            published_at = item.get("created") or ""

            sal_min = item.get("salary_min")
            sal_max = item.get("salary_max")
            salary = ""
            if sal_min and sal_max:
                salary = f"R$ {int(sal_min):,} - R$ {int(sal_max):,}"
            elif sal_min:
                salary = f"R$ {int(sal_min):,}+"

            if not title or not url:
                continue

            work_mode = infer_work_mode(f"{title} {location} {description[:400]}")
            jobs.append(
                Job(
                    external_id=job_id or url,
                    source=self.name,
                    title=title,
                    company=company or "Via Adzuna",
                    location=location,
                    work_mode=work_mode,
                    url=url,
                    description=description,
                    salary=salary,
                    published_at=published_at,
                    country="Brasil",
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        app_id = os.getenv("ADZUNA_APP_ID", "").strip()
        app_key = os.getenv("ADZUNA_APP_KEY", "").strip()
        if not app_id or not app_key:
            print("[INFO] adzuna ignorado (defina ADZUNA_APP_ID e ADZUNA_APP_KEY no .env para ativar Adzuna Brasil).")
            return []

        queries = config.get("queries", [])
        limit = int(config.get("limit_per_query", 20))
        max_age_days = int(config.get("max_age_days", 10))
        seen_ids: set[str] = set()
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = {
                executor.submit(
                    self._fetch_query,
                    app_id,
                    app_key,
                    q.get("what", ""),
                    q.get("where", ""),
                    limit,
                    max_age_days,
                ): q
                for q in queries
                if q.get("what")
            }
            for future in as_completed(futures):
                try:
                    for job in future.result():
                        if job.external_id not in seen_ids:
                            seen_ids.add(job.external_id)
                            results.append(job)
                except Exception:
                    continue
        return results
