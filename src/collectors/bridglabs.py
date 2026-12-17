from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, strip_html


BRIDGLABS_BASE = "https://jobs.bridglabs.com"
BRIDGLABS_SEARCH_URL = f"{BRIDGLABS_BASE}/.well-known/search"

_VAGA_LINK_RE = re.compile(r"https://jobs\.bridglabs\.com/vagas/[a-z0-9\-]+", re.IGNORECASE)
_JSONLD_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)


def _extract_jsonld_objects(html_text: str) -> list[dict[str, Any]]:
    objs: list[dict[str, Any]] = []
    for match in _JSONLD_RE.findall(html_text or ""):
        raw = match.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    objs.append(item)
        elif isinstance(data, dict):
            objs.append(data)
    return objs


def _format_salary(base_salary: Any) -> str:
    if not isinstance(base_salary, dict):
        return ""
    currency = str(base_salary.get("currency") or "").strip()
    val = base_salary.get("value")
    if not isinstance(val, dict):
        return ""
    min_v = val.get("minValue")
    max_v = val.get("maxValue")
    single_v = val.get("value")
    unit = str(val.get("unitText") or "").strip().lower()
    suffix = f"/{unit}" if unit else ""
    if min_v is not None and max_v is not None:
        return f"{currency} {min_v}-{max_v}{suffix}".strip()
    if single_v is not None:
        return f"{currency} {single_v}{suffix}".strip()
    if min_v is not None:
        return f"{currency} {min_v}+{suffix}".strip()
    return ""


def _parse_location_and_mode(posting: dict[str, Any]) -> tuple[str, str, str]:
    loc_type = str(posting.get("jobLocationType") or "").upper()
    job_loc = posting.get("jobLocation")
    places: list[str] = []
    if isinstance(job_loc, dict):
        job_loc = [job_loc]
    if isinstance(job_loc, list):
        for loc in job_loc:
            if not isinstance(loc, dict):
                continue
            addr = loc.get("address")
            if isinstance(addr, dict):
                parts = [
                    str(addr.get("addressLocality") or "").strip(),
                    str(addr.get("addressRegion") or "").strip(),
                    str(addr.get("addressCountry") or "").strip(),
                ]
                joined = ", ".join(p for p in parts if p)
                if joined:
                    places.append(joined)
            elif isinstance(addr, str) and addr.strip():
                places.append(addr.strip())

    location_str = " · ".join(dict.fromkeys(places)) or "Brasil"
    if loc_type == "TELECOMMUTE":
        work_mode = "remote"
        if "remot" not in location_str.lower():
            location_str = f"Remoto para o Brasil · {location_str}"
    else:
        desc_low = str(posting.get("description") or "").lower()
        if "híbrid" in desc_low or "hybrid" in desc_low:
            work_mode = "hybrid"
        elif "remot" in desc_low or "#li-remote" in desc_low:
            work_mode = "remote"
        else:
            work_mode = "onsite"

    country = "Brasil"
    return location_str, work_mode, country


class BridgLabsCollector(BaseCollector):
    """Coleta vagas confirmadas para residentes no Brasil via Jobs Search (jobs.bridglabs.com).

    Combina:
      1. API oficial para agentes: GET /.well-known/search?q={query} (retorna Markdown)
      2. Páginas de categoria (ex: /vagas/ia-e-machine-learning) via ItemList JSON-LD
      3. Enriquecimento via JobPosting JSON-LD da página de cada vaga
    """

    name = "bridglabs"

    def _discover_from_search(self, query: str) -> list[str]:
        resp = requests.get(
            BRIDGLABS_SEARCH_URL,
            params={"q": query},
            headers={**DEFAULT_HEADERS, "Accept": "text/markdown, text/plain, */*"},
            timeout=15,
        )
        resp.raise_for_status()
        urls = _VAGA_LINK_RE.findall(resp.text or "")
        # Ignora URLs de categoria (têm apenas 1 segmento sem hífen longo de ID ou são conhecidas)
        return [u for u in dict.fromkeys(urls) if self._is_job_detail_url(u)]

    def _discover_from_category(self, slug: str) -> list[str]:
        url = f"{BRIDGLABS_BASE}/vagas/{slug.strip('/')}"
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=15)
        resp.raise_for_status()
        found: list[str] = []
        for obj in _extract_jsonld_objects(resp.text):
            if obj.get("@type") == "ItemList":
                for el in obj.get("itemListElement") or []:
                    u = str(el.get("url") or "").strip() if isinstance(el, dict) else ""
                    if u and self._is_job_detail_url(u):
                        found.append(u)
        return list(dict.fromkeys(found))

    @staticmethod
    def _is_job_detail_url(url: str) -> bool:
        path = url.rstrip("/").split("/vagas/", 1)[-1]
        if not path or "/" in path:
            return False
        # Categorias não têm sufixo alfanumérico de ID (ex: ia-e-machine-learning vs gitlab-...-11pm9mj1yjwr2)
        last_part = path.rsplit("-", 1)[-1]
        return len(last_part) >= 8 and any(ch.isdigit() for ch in last_part)

    def _fetch_job_detail(self, url: str) -> Job | None:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=15)
        resp.raise_for_status()
        posting: dict[str, Any] | None = None
        for obj in _extract_jsonld_objects(resp.text):
            if obj.get("@type") == "JobPosting":
                posting = obj
                break
        if not posting:
            return None

        title = str(posting.get("title") or "").strip()
        if not title:
            return None

        org = posting.get("hiringOrganization")
        company = ""
        if isinstance(org, dict):
            company = str(org.get("name") or "").strip()
        elif isinstance(org, str):
            company = org.strip()

        description = strip_html(str(posting.get("description") or ""))
        published_at = str(posting.get("datePosted") or "").strip()
        salary = _format_salary(posting.get("baseSalary"))
        location_str, work_mode, country = _parse_location_and_mode(posting)

        slug = url.rstrip("/").split("/vagas/", 1)[-1]
        return Job(
            external_id=f"bridglabs:{slug}",
            source=self.name,
            title=title,
            company=company or "BridgLabs",
            location=location_str,
            work_mode=work_mode,
            url=url,
            description=description,
            salary=salary,
            published_at=published_at,
            country=country,
            raw_tags=["Brazil-Confirmed", "BridgLabs"],
        )

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []

        queries: list[str] = list(config.get("queries") or [])
        categories: list[str] = list(config.get("categories") or [])
        max_details = int(config.get("max_details", 35))

        discovered_urls: list[str] = []
        seen_urls: set[str] = set()

        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(self._discover_from_search, q) for q in queries]
            futures += [executor.submit(self._discover_from_category, c) for c in categories]
            for fut in as_completed(futures):
                try:
                    for u in fut.result():
                        if u not in seen_urls:
                            seen_urls.add(u)
                            discovered_urls.append(u)
                except Exception:
                    continue

        target_urls = discovered_urls[:max_details]
        jobs: list[Job] = []
        with ThreadPoolExecutor(max_workers=4) as executor:
            detail_futs = [executor.submit(self._fetch_job_detail, u) for u in target_urls]
            for fut in as_completed(detail_futs):
                try:
                    job = fut.result()
                    if job is not None:
                        jobs.append(job)
                except Exception:
                    continue

        return jobs
