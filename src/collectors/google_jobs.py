from __future__ import annotations

import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from typing import Any

import requests

from ..models import Job
from .base import (
    BLOCKED_AGGREGATOR_NAME_HINTS,
    BaseCollector,
    DEFAULT_HEADERS,
    PREFERRED_JOB_DOMAINS,
    clean_job_url,
    infer_work_mode,
    is_blocked_aggregator_url,
    is_spam_job_payload,
)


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

    def _fetch_query(self, api_key: str, q: str, location: str, max_age_days: int = 10) -> list[Job]:
        if max_age_days <= 1:
            date_chip = "date_posted:today"
        elif max_age_days <= 3:
            date_chip = "date_posted:3days"
        elif max_age_days <= 10:
            date_chip = "date_posted:week"
        else:
            date_chip = "date_posted:month"

        params = {
            "engine": "google_jobs",
            "q": q,
            "location": location,
            "chips": date_chip,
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

            # Escolhe o melhor link de candidatura:
            # 1) Prioriza LinkedIn, Gupy e ATS oficiais (PREFERRED_JOB_DOMAINS)
            # 2) Senão, aceita site oficial da própria empresa (fora de BLOCKED_AGGREGATOR_DOMAINS e nomes agregadores)
            # 3) Se TODOS os links forem agregadores/paywall/cadastro obrigatório, descarta a vaga!
            apply_options = item.get("apply_options") or []
            url = ""
            chosen_title = ""
            for dom in PREFERRED_JOB_DOMAINS:
                for opt in apply_options:
                    link = (opt.get("link") or "").strip()
                    opt_title = (opt.get("title") or "").strip()
                    if link and not is_blocked_aggregator_url(link) and dom in link.lower():
                        url = link
                        chosen_title = opt_title
                        break
                if url:
                    break
            if not url:
                for opt in apply_options:
                    link = (opt.get("link") or "").strip()
                    opt_title = (opt.get("title") or "").strip()
                    if (
                        link
                        and not is_blocked_aggregator_url(link)
                        and not any(h in opt_title.lower() for h in BLOCKED_AGGREGATOR_NAME_HINTS)
                    ):
                        url = link
                        chosen_title = opt_title
                        break

            url = clean_job_url(url)
            if not url or is_spam_job_payload(url=url, description=description, via=via, chosen_title=chosen_title):
                continue

            detected = item.get("detected_extensions") or {}
            work_from_home = bool(detected.get("work_from_home"))
            salary = str(detected.get("salary") or "").strip()
            published_at = str(detected.get("posted_at") or "").strip()

            loc_low = loc.lower()
            if work_from_home or any(k in loc_low for k in ("qualquer lugar", "anywhere")):
                work_mode = "remote"
                if "remoto" not in loc_low and "remote" not in loc_low:
                    loc = f"Remoto ({loc})"
            else:
                work_mode = infer_work_mode(f"{title} {loc} {description[:400]}")

            if not title or not url:
                continue

            if "linkedin.com" in url.lower():
                source_label = "linkedin (via Google Jobs)"
            elif "gupy.io" in url.lower() or "gupy.com.br" in url.lower():
                source_label = "gupy (via Google Jobs)"
            elif chosen_title:
                source_label = f"google_jobs ({chosen_title})"
            else:
                source_label = f"google_jobs ({via})" if via else self.name

            # ID estável por empresa+título+local (evita duplicatas pois job_id da SerpApi muda entre runs)
            def _norm(s: str) -> str:
                n = "".join(c for c in unicodedata.normalize("NFKD", (s or "").lower()) if not unicodedata.combining(c))
                return re.sub(r"[^a-z0-9]+", " ", n).strip()

            stable_id = f"{_norm(company)}::{_norm(title)[:60]}::{_norm(loc)[:30]}"
            jobs.append(
                Job(
                    external_id=stable_id or job_id,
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
        max_age_days = int(config.get("max_age_days", 10))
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
                    max_age_days,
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
