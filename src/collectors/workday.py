from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode, strip_html


QUICK_SKIP_TITLE_TERMS = (
    "banco de talentos",
    "talent pool",
    "estágio",
    "estagio",
    "estagiário",
    "estagiario",
    "intern",
    "internship",
    "jovem aprendiz",
    "aprendiz",
    "trainee",
    "técnico",
    "tecnico",
    "auxiliar",
    "operador",
    "motorista",
    "vendedor",
    "recepcionista",
    "advogado",
    "contador",
    "enfermeiro",
    "médico",
)


class WorkdayCollector(BaseCollector):
    name = "workday"

    def _fetch_detail(self, base_cxs: str, external_path: str) -> dict[str, Any]:
        url = f"{base_cxs}{external_path}"
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=12)
        if resp.status_code != 200:
            return {}
        data = resp.json()
        return data.get("jobPostingInfo", {}) if isinstance(data, dict) else {}

    def _fetch_board(self, board: dict[str, Any], max_details: int = 25) -> list[Job]:
        company = str(board.get("company") or board.get("tenant") or "").strip()
        tenant = str(board.get("tenant") or "").strip()
        wd = str(board.get("wd") or "wd3").strip()
        site = str(board.get("site") or "External").strip()
        search_terms = board.get("search_terms") or ["Rio de Janeiro", "Brazil"]
        if not tenant or not site:
            return []

        base_host = f"https://{tenant}.{wd}.myworkdayjobs.com"
        base_cxs = f"{base_host}/wday/cxs/{tenant}/{site}"
        headers = {**DEFAULT_HEADERS, "Content-Type": "application/json"}

        seen_paths: set[str] = set()
        postings: list[dict[str, Any]] = []
        for term in search_terms:
            try:
                resp = requests.post(
                    f"{base_cxs}/jobs",
                    json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": str(term)},
                    headers=headers,
                    timeout=12,
                )
                if resp.status_code != 200:
                    continue
                data = resp.json()
                for p in (data.get("jobPostings") or []):
                    if not isinstance(p, dict):
                        continue
                    ext_path = str(p.get("externalPath") or "").strip()
                    title = str(p.get("title") or "").strip()
                    if not ext_path or not title or ext_path in seen_paths:
                        continue
                    t_low = title.lower()
                    if any(bad in t_low for bad in QUICK_SKIP_TITLE_TERMS):
                        continue
                    seen_paths.add(ext_path)
                    postings.append(p)
            except Exception:
                continue

        postings = postings[:max_details]
        details_by_path: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = {
                ex.submit(self._fetch_detail, base_cxs, str(p["externalPath"]).strip()): str(p["externalPath"]).strip()
                for p in postings
            }
            for fut in as_completed(futs):
                ep = futs[fut]
                try:
                    details_by_path[ep] = fut.result()
                except Exception:
                    details_by_path[ep] = {}

        jobs: list[Job] = []
        for p in postings:
            ext_path = str(p.get("externalPath") or "").strip()
            detail = details_by_path.get(ext_path) or {}
            title = str(detail.get("title") or p.get("title") or "").strip()
            loc = str(detail.get("location") or p.get("locationsText") or "Brasil").strip()
            desc = strip_html(str(detail.get("jobDescription") or ""))
            published_at = str(detail.get("startDate") or p.get("postedOn") or "").strip()
            remote_type = str(detail.get("remoteType") or "").lower()

            if "remote" in remote_type or "remoto" in remote_type:
                work_mode = "remote"
                if "remoto" not in loc.lower() and "remote" not in loc.lower():
                    loc = f"Remoto ({loc})" if loc else "Remoto (Brasil)"
            elif "hybrid" in remote_type or "híbrido" in remote_type or "hibrido" in remote_type:
                work_mode = "hybrid"
            elif "on-site" in remote_type or "onsite" in remote_type or "presencial" in remote_type:
                work_mode = "onsite"
            else:
                work_mode = infer_work_mode(f"{title} {loc} {desc[:500]}")

            job_url = f"{base_host}/{site}{ext_path}"
            jobs.append(
                Job(
                    external_id=f"{tenant}:{ext_path}",
                    source=self.name,
                    title=title,
                    company=company,
                    location=loc,
                    work_mode=work_mode,
                    url=job_url,
                    description=desc,
                    published_at=published_at,
                    country="Brasil",
                    raw_tags=["Workday", work_mode] if work_mode != "unknown" else ["Workday"],
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        boards = config.get("boards", [])
        if not boards:
            return []
        max_details = int(config.get("max_details_per_board", 25))
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = {executor.submit(self._fetch_board, b, max_details): b for b in boards if isinstance(b, dict)}
            for future in as_completed(futures):
                try:
                    results.extend(future.result())
                except Exception:
                    continue
        return results
