from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode


SERPAPI_URL = "https://serpapi.com/search.json"


class GoogleJobsCollector(BaseCollector):
    name = "google_jobs"

    def _select_queries_for_today(self, queries: list[dict[str, str]], budget: int) -> list[dict[str, str]]:
        if not queries or budget <= 0 or budget >= len(queries):
            return queries
        # Rotaciona as buscas por dia do ano para caber com folga no plano grátis (100/mês)
        day_index = date.today().toordinal()
        start = (day_index * budget) % len(queries)
        selected: list[dict[str, str]] = []
        for i in range(budget):
            selected.append(queries[(start + i) % len(queries)])
        return selected

    def _fetch_query(self, api_key: str, q: str, location: str) -> list[Job]:
        params = {
            "engine": "google_jobs",
            "q": q,
            "location": location,
            "hl": "pt",
            "gl": "br",
            "api_key": api_key,
        }
        resp = requests.get(SERPAPI_URL, params=params, headers=DEFAULT_HEADERS, timeout=45)
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("jobs_results") or []

        jobs: list[Job] = []
        for item in items:
            title = (item.get("title") or "").strip()
            company = (item.get("company_name") or "").strip()
            loc = (item.get("location") or location).strip()
            via = (item.get("via") or "").replace("via ", "").strip()
            description = (item.get("description") or "").strip()
            job_id = str(item.get("job_id") or "")

            # Escolhe o melhor link de candidatura (prioriza LinkedIn, Gupy ou link direto)
            apply_options = item.get("apply_options") or []
            url = ""
            for opt in apply_options:
                link = opt.get("link") or ""
                if any(dom in link.lower() for dom in ("linkedin.com", "gupy.io", "greenhouse.io", "lever.co")):
                    url = link
                    break
            if not url and apply_options:
                url = apply_options[0].get("link") or ""
            if not url:
                url = item.get("share_link") or item.get("related_links", [{}])[0].get("link", "")

            detected = item.get("detected_extensions") or {}
            work_from_home = bool(detected.get("work_from_home"))
            salary = str(detected.get("salary") or "").strip()
            published_at = str(detected.get("posted_at") or "").strip()

            if work_from_home:
                work_mode = "remote"
                if "remoto" not in loc.lower() and "remote" not in loc.lower():
                    loc = f"Remoto ({loc})"
            else:
                work_mode = infer_work_mode(f"{title} {loc} {description[:400]}")

            if not title or not url:
                continue

            source_label = f"google_jobs ({via})" if via else self.name
            jobs.append(
                Job(
                    external_id=job_id or f"{company}:{title}:{loc}",
                    source=source_label,
                    title=title,
                    company=company or "Via Google Jobs",
                    location=loc,
                    work_mode=work_mode,
                    url=url,
                    description=description,
                    salary=salary,
                    published_at=published_at,
                    country="Brasil",
                    raw_tags=[via] if via else [],
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        api_key = os.getenv("SERPAPI_API_KEY", "").strip()
        if not api_key:
            print("[INFO] google_jobs ignorado (defina SERPAPI_API_KEY no .env para ativar LinkedIn/Gupy via Google Jobs).")
            return []

        raw_queries = config.get("queries", [])
        budget = int(config.get("daily_query_budget", 3))
        selected = self._select_queries_for_today(raw_queries, budget)

        seen_ids: set[str] = set()
        results: list[Job] = []
        valid_entries = [e for e in selected if e.get("q")]
        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = {
                executor.submit(
                    self._fetch_query,
                    api_key,
                    e.get("q", ""),
                    e.get("location", "Brazil"),
                ): e.get("q", "")
                for e in valid_entries
            }
            for future in as_completed(futures):
                q = futures[future]
                try:
                    for job in future.result():
                        if job.external_id not in seen_ids:
                            seen_ids.add(job.external_id)
                            results.append(job)
                except Exception as exc:
                    print(f"[AVISO] google_jobs falhou em '{q}': {exc}")
        return results
