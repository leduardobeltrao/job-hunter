from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode, strip_html


class AshbyCollector(BaseCollector):
    name = "ashby"

    def _fetch_board(self, board: str) -> list[Job]:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=15)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        items = payload.get("jobs", []) if isinstance(payload, dict) else []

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
            is_br_or_global = any(
                k in loc_low
                for k in (
                    "brazil", "brasil", "rio de janeiro", "são paulo", "sao paulo",
                    "latam", "latin america", "worldwide", "anywhere", "global",
                    "south america", "americas", "remote"
                )
            )
            # Evita vagas "Remote - US" / "Remote - UK" / "Remote - EU" sem LATAM/Brazil
            us_only = any(
                k in loc_low
                for k in ("united states", "us only", "usa", "remote - us", "remote (us)", "uk only", "europe only", "canada only")
            )
            if not is_br_or_global or (us_only and not any(k in loc_low for k in ("brazil", "brasil", "latam", "worldwide", "global"))):
                continue

            if is_remote or workplace == "remote":
                work_mode = "remote"
            elif workplace == "hybrid":
                work_mode = "hybrid"
            else:
                work_mode = infer_work_mode(f"{title} {location}")

            jobs.append(
                Job(
                    external_id=f"{board}:{job_id}",
                    source=self.name,
                    title=title,
                    company=board.capitalize(),
                    location=location or ("Remoto" if work_mode == "remote" else "Não informado"),
                    work_mode=work_mode,
                    url=job_url,
                    description=description,
                    published_at=published_at,
                    country="Brasil" if any(k in loc_low for k in ("brazil", "brasil", "rio", "são paulo")) else "Internacional",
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
