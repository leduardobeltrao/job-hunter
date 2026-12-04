from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, strip_html


REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs"


class RemotiveCollector(BaseCollector):
    name = "remotive"

    def _fetch_query(self, query: str) -> list[Job]:
        resp = requests.get(
            REMOTIVE_API_URL,
            params={"search": query, "limit": 25},
            headers=DEFAULT_HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("jobs", []) if isinstance(payload, dict) else []

        jobs: list[Job] = []
        for item in items:
            job_id = str(item.get("id", ""))
            title = (item.get("title") or "").strip()
            company = (item.get("company_name") or "").strip()
            candidate_loc = (item.get("candidate_required_location") or "Worldwide").strip()
            url = item.get("url") or ""
            description = strip_html(item.get("description") or "")
            salary = (item.get("salary") or "").strip()
            published_at = item.get("publication_date") or ""
            tags = item.get("tags") or []

            # Filtra vagas explicitamente restritas apenas a US/EU/UK/Canada (sem LATAM/Brazil/Worldwide)
            loc_low = candidate_loc.lower()
            allowed_global = any(
                k in loc_low
                for k in ("worldwide", "anywhere", "global", "latam", "latin america", "brazil", "brasil", "americas", "south america")
            )
            if candidate_loc and not allowed_global:
                continue

            if not title or not url:
                continue

            jobs.append(
                Job(
                    external_id=job_id or url,
                    source=self.name,
                    title=title,
                    company=company or "Remotive",
                    location=f"Remoto ({candidate_loc})",
                    work_mode="remote",
                    url=url,
                    description=description,
                    salary=salary,
                    published_at=published_at,
                    country="Internacional",
                    raw_tags=[str(t) for t in tags],
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        queries = config.get("queries", [])
        seen_ids: set[str] = set()
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = {executor.submit(self._fetch_query, q): q for q in queries}
            for future in as_completed(futures):
                try:
                    for job in future.result():
                        if job.external_id not in seen_ids:
                            seen_ids.add(job.external_id)
                            results.append(job)
                except Exception:
                    continue
        return results
