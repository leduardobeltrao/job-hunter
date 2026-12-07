from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode, strip_html


BOARD_COMPANY_NAMES: dict[str, str] = {
    "gympass": "Wellhub",
    "wildlifestudios": "Wildlife Studios",
    "scaleai": "Scale AI",
    "quintoandar": "QuintoAndar",
    "ebanx": "EBANX",
    "vtex": "VTEX",
    "inter": "Banco Inter",
}


class GreenhouseCollector(BaseCollector):
    name = "greenhouse"

    def _fetch_board(self, board: str) -> list[Job]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
        resp = requests.get(url, params={"content": "true"}, headers=DEFAULT_HEADERS, timeout=15)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        items = payload.get("jobs", []) if isinstance(payload, dict) else []

        company_name = BOARD_COMPANY_NAMES.get(board.lower(), board.capitalize())
        jobs: list[Job] = []
        for item in items:
            job_id = str(item.get("id", ""))
            title = (item.get("title") or "").strip()
            loc_obj = item.get("location") or {}
            location = (loc_obj.get("name") or "").strip()
            job_url = item.get("absolute_url") or ""
            description = strip_html(item.get("content") or "")
            published_at = item.get("updated_at") or ""

            if not title or not job_url:
                continue

            # Em boards internacionais, manter apenas vagas no Brasil, LATAM ou Remoto Global
            loc_low = location.lower()
            is_br_or_global_remote = any(
                k in loc_low
                for k in (
                    "brazil", "brasil", "rio de janeiro", "são paulo", "sao paulo",
                    "florianópolis", "florianopolis", "belo horizonte", "curitiba",
                    "latam", "latin america", "worldwide", "anywhere", "remote - global",
                    "remoto", "south america", "rj", "sp"
                )
            )
            if not is_br_or_global_remote:
                continue

            work_mode = infer_work_mode(f"{title} {location} {description[:500]}")

            jobs.append(
                Job(
                    external_id=f"{board}:{job_id}",
                    source=self.name,
                    title=title,
                    company=company_name,
                    location=location or "Não informado",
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
