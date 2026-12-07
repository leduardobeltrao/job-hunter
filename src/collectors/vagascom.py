from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests
from bs4 import BeautifulSoup

from ..models import Job
from .base import BaseCollector, infer_work_mode


VAGAS_BASE = "https://www.vagas.com.br"
VAGAS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "pt-BR,pt;q=0.9",
}


class VagasComCollector(BaseCollector):
    name = "vagas.com"

    def _fetch_slug(self, slug: str) -> list[Job]:
        url = f"{VAGAS_BASE}/vagas-de-{slug}"
        resp = requests.get(url, headers=VAGAS_HEADERS, timeout=15)
        if resp.status_code != 200:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        cards = soup.select("li.vaga")
        jobs: list[Job] = []

        for card in cards:
            link = card.select_one("a.link-detalhes-vaga")
            if not link:
                continue
            job_id = str(link.get("data-id-vaga") or link.get("id") or "").strip()
            title = (link.get("title") or link.get_text(" ", strip=True) or "").strip()
            href = (link.get("href") or "").strip()
            full_url = f"{VAGAS_BASE}{href}" if href.startswith("/") else href

            company_el = card.select_one("span.emprVaga")
            company = company_el.get_text(" ", strip=True) if company_el else "Confidencial"

            level_el = card.select_one("span.nivelVaga")
            level_txt = level_el.get_text(" ", strip=True) if level_el else ""

            desc_el = card.select_one("div.detalhes p")
            description = desc_el.get_text(" ", strip=True) if desc_el else ""
            if level_txt:
                description = f"Nível: {level_txt}. {description}"

            loc_el = card.select_one("div.vaga-local")
            location = ""
            if loc_el:
                # Pega apenas o texto principal antes do tooltip
                for tip in loc_el.select(".tooltip-place"):
                    tip.decompose()
                location = loc_el.get_text(" ", strip=True)
            location = location or "Brasil"

            date_el = card.select_one("span.data-publicacao")
            published_at = date_el.get_text(" ", strip=True) if date_el else ""

            work_mode = infer_work_mode(f"{title} {location} {description[:300]}")
            if not title or not full_url:
                continue

            jobs.append(
                Job(
                    external_id=job_id or full_url,
                    source=self.name,
                    title=title,
                    company=company,
                    location=location,
                    work_mode=work_mode,
                    url=full_url,
                    description=description,
                    published_at=published_at,
                    country="Brasil",
                    raw_tags=[level_txt] if level_txt else [],
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        slugs = config.get("slugs", [])
        seen_ids: set[str] = set()
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=6) as executor:
            futures = {executor.submit(self._fetch_slug, s): s for s in slugs}
            for future in as_completed(futures):
                try:
                    for job in future.result():
                        if job.external_id not in seen_ids:
                            seen_ids.add(job.external_id)
                            results.append(job)
                except Exception:
                    continue
        return results
