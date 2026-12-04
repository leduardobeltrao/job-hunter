from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, strip_html


HIMALAYAS_API_URL = "https://himalayas.app/jobs/api/search"


class HimalayasCollector(BaseCollector):
    name = "himalayas"

    def _fetch_query(self, query: str, limit: int) -> list[Job]:
        resp = requests.get(
            HIMALAYAS_API_URL,
            params={"q": query, "limit": limit},
            headers=DEFAULT_HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("jobs", []) if isinstance(payload, dict) else []

        jobs: list[Job] = []
        for item in items:
            title = (item.get("title") or "").strip()
            company = (item.get("companyName") or "").strip()
            url = item.get("applicationLink") or item.get("guid") or ""
            guid = str(item.get("guid") or url)
            description = strip_html(item.get("description") or item.get("excerpt") or "")
            restrictions = item.get("locationRestrictions") or []

            # Se houver restrição de país, aceitar apenas se incluir Brazil/LATAM/Worldwide ou lista vazia
            if restrictions:
                joined = " ".join(str(r).lower() for r in restrictions)
                if not any(
                    k in joined
                    for k in ("brazil", "brasil", "latam", "latin america", "worldwide", "anywhere", "south america", "americas")
                ):
                    continue
                if "brazil" in joined or "brasil" in joined:
                    location = "Remoto (Brasil / LATAM)" if len(restrictions) > 2 else "Remoto (Brasil)"
                elif "latam" in joined or "latin america" in joined:
                    location = "Remoto (LATAM)"
                else:
                    location = f"Remoto ({', '.join(str(r) for r in restrictions[:2])})"
            else:
                location = "Remoto (Worldwide)"

            min_sal = item.get("minSalary")
            max_sal = item.get("maxSalary")
            currency = item.get("currency") or "USD"
            salary = ""
            if min_sal and max_sal:
                salary = f"{currency} {min_sal:,} - {max_sal:,}"
            elif min_sal:
                salary = f"{currency} {min_sal:,}+"

            pub_ts = item.get("pubDate")
            published_at = ""
            if isinstance(pub_ts, (int, float)) and pub_ts > 0:
                published_at = datetime.fromtimestamp(pub_ts, tz=timezone.utc).isoformat()
            elif isinstance(pub_ts, str):
                published_at = pub_ts

            if not title or not url:
                continue

            jobs.append(
                Job(
                    external_id=guid,
                    source=self.name,
                    title=title,
                    company=company or "Himalayas",
                    location=location,
                    work_mode="remote",
                    url=url,
                    description=description,
                    salary=salary,
                    published_at=published_at,
                    country="Internacional",
                    raw_tags=[str(c) for c in (item.get("categories") or [])],
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        queries = config.get("queries", [])
        limit = int(config.get("limit_per_query", 20))
        seen_ids: set[str] = set()
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = {executor.submit(self._fetch_query, q, limit): q for q in queries}
            for future in as_completed(futures):
                try:
                    for job in future.result():
                        if job.external_id not in seen_ids:
                            seen_ids.add(job.external_id)
                            results.append(job)
                except Exception:
                    continue
        return results
