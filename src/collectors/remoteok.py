from __future__ import annotations

from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, strip_html


REMOTEOK_API_URL = "https://remoteok.com/api"


class RemoteOKCollector(BaseCollector):
    name = "remoteok"

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        resp = requests.get(REMOTEOK_API_URL, headers=DEFAULT_HEADERS, timeout=15)
        resp.raise_for_status()
        items = resp.json()
        if not isinstance(items, list):
            return []

        jobs: list[Job] = []
        for item in items:
            if not isinstance(item, dict) or not item.get("position"):
                continue
            job_id = str(item.get("id", ""))
            title = (item.get("position") or "").strip()
            company = (item.get("company") or "").strip()
            location = (item.get("location") or "Worldwide").strip()
            url = item.get("apply_url") or item.get("url") or ""
            description = strip_html(item.get("description") or "")
            published_at = item.get("date") or ""
            tags = [str(t) for t in (item.get("tags") or [])]

            loc_low = location.lower()
            us_eu_only = any(
                k in loc_low
                for k in ("usa", "united states", "us only", "uk only", "europe", "canada", "germany", "france")
            )
            allows_br = not location or any(
                k in loc_low
                for k in ("worldwide", "anywhere", "global", "latam", "latin america", "brazil", "brasil", "south america", "remote")
            )
            if us_eu_only and not any(k in loc_low for k in ("worldwide", "latam", "brazil", "brasil", "global")):
                continue
            if not allows_br:
                continue

            min_sal = item.get("salary_min")
            max_sal = item.get("salary_max")
            salary = ""
            if min_sal and max_sal:
                salary = f"USD {min_sal:,} - {max_sal:,}"

            if not title or not url:
                continue

            jobs.append(
                Job(
                    external_id=job_id or url,
                    source=self.name,
                    title=title,
                    company=company or "RemoteOK",
                    location=f"Remoto ({location})" if location else "Remoto (Worldwide)",
                    work_mode="remote",
                    url=url,
                    description=description,
                    salary=salary,
                    published_at=published_at,
                    country="Internacional",
                    raw_tags=tags,
                )
            )
        return jobs
