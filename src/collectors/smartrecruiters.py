from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode


class SmartRecruitersCollector(BaseCollector):
    name = "smartrecruiters"

    def _fetch_company(self, company: str, limit: int) -> list[Job]:
        url = f"https://api.smartrecruiters.com/v1/companies/{company}/postings"
        resp = requests.get(
            url,
            params={"country": "br", "limit": limit},
            headers=DEFAULT_HEADERS,
            timeout=15,
        )
        if resp.status_code != 200:
            return []
        payload = resp.json()
        items = payload.get("content", []) if isinstance(payload, dict) else []

        jobs: list[Job] = []
        for item in items:
            job_id = str(item.get("id") or "")
            title = (item.get("name") or "").strip()
            comp_name = (item.get("company") or {}).get("name") or company
            loc_obj = item.get("location") or {}
            city = (loc_obj.get("city") or "").strip()
            region = (loc_obj.get("region") or "").strip()
            is_remote = bool(loc_obj.get("remote"))
            loc_parts = [p for p in (city, region) if p]
            location = ", ".join(loc_parts) if loc_parts else "Brasil"
            if is_remote:
                location = f"Remoto ({location})" if loc_parts else "Remoto - Brasil"

            dept = (item.get("department") or {}).get("label") or ""
            exp = (item.get("experienceLevel") or {}).get("label") or ""
            published_at = item.get("releasedDate") or ""
            job_url = f"https://jobs.smartrecruiters.com/{company}/{job_id}" if job_id else ""

            if not title or not job_url:
                continue

            work_mode = "remote" if is_remote else infer_work_mode(f"{title} {location}")
            desc = f"Departamento: {dept}. Experiência: {exp}. Empresa: {comp_name}."

            jobs.append(
                Job(
                    external_id=f"{company}:{job_id}",
                    source=self.name,
                    title=title,
                    company=comp_name,
                    location=location,
                    work_mode=work_mode,
                    url=job_url,
                    description=desc,
                    published_at=published_at,
                    country="Brasil",
                    raw_tags=[t for t in (dept, exp) if t],
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        companies = config.get("companies", [])
        limit = int(config.get("limit_per_company", 60))
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = {executor.submit(self._fetch_company, c, limit): c for c in companies}
            for future in as_completed(futures):
                try:
                    results.extend(future.result())
                except Exception:
                    continue
        return results
