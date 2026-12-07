from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode, strip_html


BOARD_COMPANY_NAMES: dict[str, str] = {
    "openai": "OpenAI",
    "langchain": "LangChain",
    "elevenlabs": "ElevenLabs",
    "posthog": "PostHog",
    "nubank": "Nubank",
}

ASHBY_US_EU_ONLY_HINTS = (
    "united states", "us only", "usa", "us - remote", "remote - us", "us, remote", "us-remote",
    "remote (us)", "uk only", "uk - remote", "remote - uk", "europe only", "eu - remote",
    "remote - eu", "emea", "canada only", "canada - remote", "remote - canada",
    "san francisco", "new york", "london, uk", "tokyo", "singapore", "sydney", "berlin", "paris", "madrid", "munich",
)

ASHBY_BR_GLOBAL_HINTS = (
    "brazil", "brasil", "rio de janeiro", "são paulo", "sao paulo",
    "latam", "latin america", "worldwide", "anywhere", "global",
    "south america", "americas", "remote",
)


class AshbyCollector(BaseCollector):
    name = "ashby"

    def _fetch_board(self, board: str) -> list[Job]:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=15)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        items = payload.get("jobs", []) if isinstance(payload, dict) else []

        company_name = BOARD_COMPANY_NAMES.get(board.lower(), board.capitalize())
        jobs: list[Job] = []
        for item in items:
            title = (item.get("title") or "").strip()
            location = (item.get("location") or "").strip()
            is_remote = bool(item.get("isRemote"))
            workplace = (item.get("workplaceType") or "").lower()
            job_url = item.get("jobUrl") or item.get("applyUrl") or ""
            job_id = str(item.get("id") or job_url)
            description = strip_html(item.get("descriptionHtml") or item.get("descriptionPlain") or "")
            published_at = item.get("publishedAt") or ""

            if not title or not job_url:
                continue

            loc_low = location.lower()
            is_br_or_global = any(k in loc_low for k in ASHBY_BR_GLOBAL_HINTS)
            us_only = any(k in loc_low for k in ASHBY_US_EU_ONLY_HINTS)
            allows_br = any(k in loc_low for k in ("brazil", "brasil", "são paulo", "sao paulo", "rio de janeiro", "latam", "latin america", "worldwide", "global", "anywhere"))
            if not is_br_or_global or (us_only and not allows_br):
                continue

            # Verificar workplaceType Hybrid/OnSite ANTES de isRemote (OpenAI/Nubank marcam isRemote=True em vagas Hybrid!)
            if workplace == "hybrid":
                work_mode = "hybrid"
            elif workplace in ("onsite", "on-site"):
                work_mode = "onsite"
            elif workplace == "remote" or (is_remote and "hybrid" not in loc_low):
                work_mode = "remote"
            else:
                work_mode = infer_work_mode(f"{title} {location} {description[:500]}")

            jobs.append(
                Job(
                    external_id=f"{board}:{job_id}",
                    source=self.name,
                    title=title,
                    company=company_name,
                    location=location or ("Remoto" if work_mode == "remote" else "Não informado"),
                    work_mode=work_mode,
                    url=job_url,
                    description=description,
                    published_at=published_at,
                    country="Brasil" if any(k in loc_low for k in ("brazil", "brasil", "rio", "são paulo", "sao paulo")) else "Internacional",
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        boards = config.get("boards", [])
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = {executor.submit(self._fetch_board, b): b for b in boards}
            for future in as_completed(futures):
                try:
                    results.extend(future.result())
                except Exception:
                    continue
        return results
