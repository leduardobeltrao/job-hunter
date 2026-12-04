from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode, strip_html


class LeverCollector(BaseCollector):
    name = "lever"

    def _fetch_board(self, board: str) -> list[Job]:
        url = f"https://api.lever.co/v0/postings/{board}"
        resp = requests.get(url, params={"mode": "json"}, headers=DEFAULT_HEADERS, timeout=15)
        if resp.status_code != 200:
            return []
        items = resp.json()
        if not isinstance(items, list):
            return []

        jobs: list[Job] = []
        for item in items:
            job_id = str(item.get("id", ""))
            title = (item.get("text") or "").strip()
            categories = item.get("categories") or {}
            location = (categories.get("location") or "").strip()
            workplace = (item.get("workplaceType") or "").strip()
            job_url = item.get("hostedUrl") or item.get("applyUrl") or ""

            desc_parts = [strip_html(item.get("description") or "")]
            for lst in item.get("lists") or []:
                desc_parts.append(strip_html(lst.get("text") or ""))
                desc_parts.append(strip_html(lst.get("content") or ""))
            description = " ".join(p for p in desc_parts if p)

            created_ms = item.get("createdAt")
            published_at = ""
            if isinstance(created_ms, (int, float)) and created_ms > 0:
                published_at = datetime.fromtimestamp(created_ms / 1000.0, tz=timezone.utc).isoformat()

            if not title or not job_url:
                continue

            work_mode = infer_work_mode(f"{workplace} {location} {title}")

            jobs.append(
                Job(
                    external_id=f"{board}:{job_id}",
                    source=self.name,
                    title=title,
                    company=board.capitalize(),
                    location=location or (workplace or "Brasil"),
                    work_mode=work_mode,
                    url=job_url,
                    description=description,
                    published_at=published_at,
                    country="Brasil",
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        boards = config.get("boards", [])
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=6) as executor:
            futures = {executor.submit(self._fetch_board, b): b for b in boards}
            for future in as_completed(futures):
                try:
                    results.extend(future.result())
                except Exception:
                    continue
        return results
