from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

from ..models import Job
from .base import BaseCollector, infer_work_mode, strip_html


GUPY_PORTAL_BASE = "https://portal.gupy.io/job-search"
GUPY_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9",
}


class GupyCollector(BaseCollector):
    name = "gupy"

    def _fetch_term(self, term: str, remote_only: bool = False) -> list[Job]:
        path = f"term={quote(term)}"
        if remote_only:
            path += "&workplaceTypes=remote"
        url = f"{GUPY_PORTAL_BASE}/{path}"

        resp = requests.get(url, headers=GUPY_HEADERS, timeout=20)
        if resp.status_code != 200:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        script = soup.select_one("script#__NEXT_DATA__")
        if not script or not script.text:
            return []

        try:
            payload = json.loads(script.text)
            items = (
                payload.get("props", {})
                .get("pageProps", {})
                .get("initialJobList", {})
                .get("data", [])
            )
        except Exception:
            return []

        jobs: list[Job] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            job_id = str(item.get("id") or "")
            title = (item.get("name") or "").strip()
            company = (item.get("careerPageName") or "Via Gupy").strip()
            city = (item.get("city") or "").strip()
            state = (item.get("state") or "").strip()
            workplace = (item.get("workplaceType") or "").lower().strip()
            is_remote = bool(item.get("isRemoteWork")) or workplace == "remote"
            job_url = (item.get("jobUrl") or "").strip()
            description = strip_html(item.get("description") or "")
            published_at = str(item.get("publishedDate") or "").strip()

            if not title or not job_url:
                continue

            loc_parts = [p for p in (city, state) if p]
            location = ", ".join(loc_parts) if loc_parts else "Brasil"
            if is_remote:
                work_mode = "remote"
                location = f"Remoto ({location})" if loc_parts else "Remoto (Brasil)"
            elif workplace == "hybrid":
                work_mode = "hybrid"
            elif workplace in ("on-site", "onsite"):
                work_mode = "onsite"
            else:
                work_mode = infer_work_mode(f"{title} {location} {description[:400]}")

            jobs.append(
                Job(
                    external_id=job_id or job_url,
                    source=self.name,
                    title=title,
                    company=company,
                    location=location,
                    work_mode=work_mode,
                    url=job_url,
                    description=description,
                    published_at=published_at,
                    country="Brasil",
                    raw_tags=["Gupy", workplace] if workplace else ["Gupy"],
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
            futures = {}
            for q in queries:
                if isinstance(q, str):
                    term, remote_only = q, False
                else:
                    term = (q.get("term") or "").strip()
                    remote_only = bool(q.get("remote_only", False))
                if term:
                    futures[executor.submit(self._fetch_term, term, remote_only)] = term

            for future in as_completed(futures):
                try:
                    for job in future.result():
                        if job.external_id not in seen_ids:
                            seen_ids.add(job.external_id)
                            results.append(job)
                except Exception:
                    continue
        return results
