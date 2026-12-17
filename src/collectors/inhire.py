from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import re
from typing import Any
import unicodedata
from urllib.parse import urlsplit, urlunsplit

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, infer_work_mode, strip_html


INHIRE_PUBLIC_PAGES_URL = "https://api.inhire.app/job-posts/public/pages"

QUICK_SKIP_TITLE_TERMS = (
    "banco de talentos",
    "talent pool",
    "estágio",
    "estagio",
    "estagiário",
    "estagiario",
    "estagiária",
    "estagiaria",
    "jovem aprendiz",
    "aprendiz",
    "trainee",
    "auxiliar",
    "recepcionista",
    "vendedor",
    "motorista",
    "enfermeiro",
    "médico",
    "advogado",
    "contador",
    "social media",
    "designer gráfico",
    "recruiter",
    "recrutador",
    "sdr",
    "bdr",
    "closer",
    "ios developer",
    "android developer",
    "desenvolvedor mobile",
    "frontend",
    "front-end",
)

NON_RJ_STATE_MARKERS = (
    ", sp", "- sp", "/sp", "(sp)", "são paulo", "sao paulo", "campinas", "barueri", "osasco",
    ", mg", "- mg", "/mg", "(mg)", "belo horizonte", "minas gerais", "uberlândia",
    ", pr", "- pr", "/pr", "(pr)", "curitiba", "londrina", "maringá",
    ", sc", "- sc", "/sc", "(sc)", "florianópolis", "florianopolis", "joinville", "blumenau",
    ", rs", "- rs", "/rs", "(rs)", "porto alegre", "caxias do sul",
    ", ba", "- ba", "/ba", "(ba)", "salvador",
    ", pe", "- pe", "/pe", "(pe)", "recife",
    ", ce", "- ce", "/ce", "(ce)", "fortaleza",
    ", df", "- df", "/df", "(df)", "brasília", "brasilia",
    ", go", "- go", "/go", "(go)", "goiânia", "goiania",
)


def _slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")
    return slug or "vaga"


def _build_inhire_url(tenant: str, job_id: str, title: str, detail: dict[str, Any]) -> str:
    boards = detail.get("jobBoardsData")
    if isinstance(boards, dict):
        for cfg in boards.values():
            if isinstance(cfg, dict) and cfg.get("jobUrl"):
                raw = str(cfg["jobUrl"]).strip()
                parts = urlsplit(raw)
                if parts.netloc and "/vagas/" in parts.path:
                    return urlunsplit((parts.scheme or "https", parts.netloc, parts.path, "", ""))
    return f"https://{tenant}.inhire.app/vagas/{job_id}/{_slugify(title)}"


def _normalize_workplace(raw: str) -> str:
    w = (raw or "").strip().lower()
    if w in ("remote", "remoto"):
        return "remote"
    if w in ("hybrid", "hibrido", "híbrido"):
        return "hybrid"
    if w in ("onsite", "on-site", "on_site", "presencial", "local"):
        return "onsite"
    return "unknown"


def _is_non_rj_onsite_location(work_mode: str, loc: str) -> bool:
    if work_mode == "remote":
        return False
    loc_low = (loc or "").lower()
    if any(rj in loc_low for rj in ("rio de janeiro", "/rj", "- rj", ", rj", "(rj)", "niterói", "niteroi", "macaé", "macae", "duque de caxias")):
        return False
    return any(m in loc_low for m in NON_RJ_STATE_MARKERS)


class InHireCollector(BaseCollector):
    name = "inhire"

    def _fetch_detail(self, tenant: str, job_id: str) -> dict[str, Any]:
        headers = {**DEFAULT_HEADERS, "X-Tenant": tenant}
        resp = requests.get(f"{INHIRE_PUBLIC_PAGES_URL}/{job_id}", headers=headers, timeout=12)
        if resp.status_code != 200:
            return {}
        data = resp.json()
        return data if isinstance(data, dict) else {}

    def _fetch_tenant(self, tenant: str, max_details_per_tenant: int = 35) -> list[Job]:
        headers = {**DEFAULT_HEADERS, "X-Tenant": tenant}
        resp = requests.get(INHIRE_PUBLIC_PAGES_URL, headers=headers, timeout=12)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        if not isinstance(payload, dict):
            return []

        company_name = (payload.get("tenantName") or tenant).strip()
        items = payload.get("jobsPage") or []
        if not isinstance(items, list):
            return []

        candidates: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            status = str(item.get("status") or "").lower()
            if status and status != "published":
                continue
            title = (item.get("displayName") or "").strip()
            job_id = str(item.get("jobId") or "").strip()
            if not title or not job_id:
                continue
            title_low = title.lower()
            if any(bad in title_low for bad in QUICK_SKIP_TITLE_TERMS):
                continue
            work_mode = _normalize_workplace(str(item.get("workplaceType") or ""))
            loc_raw = str(item.get("location") or "").strip()
            if _is_non_rj_onsite_location(work_mode, loc_raw):
                continue
            candidates.append(item)

        candidates = candidates[:max_details_per_tenant]
        details_by_id: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {
                ex.submit(self._fetch_detail, tenant, str(it["jobId"]).strip()): str(it["jobId"]).strip()
                for it in candidates
            }
            for fut in as_completed(futs):
                jid = futs[fut]
                try:
                    details_by_id[jid] = fut.result()
                except Exception:
                    details_by_id[jid] = {}

        jobs: list[Job] = []
        for item in candidates:
            job_id = str(item.get("jobId") or "").strip()
            detail = details_by_id.get(job_id) or {}
            title = (detail.get("displayName") or item.get("displayName") or "").strip()
            work_mode = _normalize_workplace(str(detail.get("workplaceType") or item.get("workplaceType") or ""))
            loc_raw = str(detail.get("location") or item.get("location") or "").strip()
            description = strip_html(str(detail.get("description") or detail.get("jobDescription") or ""))
            published_at = str(
                detail.get("lastPublishedAt")
                or detail.get("publishedAt")
                or detail.get("updatedAt")
                or detail.get("createdAt")
                or ""
            ).strip()

            if work_mode == "unknown":
                work_mode = infer_work_mode(f"{title} {loc_raw} {description[:500]}")

            if work_mode == "remote":
                if not loc_raw or loc_raw.upper() in ("BR", "BRAZIL", "BRASIL"):
                    location = "Remoto (Brasil)"
                else:
                    location = f"Remoto ({loc_raw})"
            else:
                location = loc_raw or "Brasil"

            job_url = _build_inhire_url(tenant, job_id, title, detail)
            jobs.append(
                Job(
                    external_id=f"{tenant}:{job_id}",
                    source=self.name,
                    title=title,
                    company=company_name,
                    location=location,
                    work_mode=work_mode,
                    url=job_url,
                    description=description,
                    published_at=published_at,
                    country="Brasil",
                    raw_tags=["InHire", work_mode] if work_mode != "unknown" else ["InHire"],
                )
            )
        return jobs

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []
        tenants = config.get("tenants", [])
        if not tenants:
            return []
        max_details = int(config.get("max_details_per_tenant", 35))
        results: list[Job] = []

        with ThreadPoolExecutor(max_workers=6) as executor:
            futures = {executor.submit(self._fetch_tenant, str(t).strip(), max_details): t for t in tenants if str(t).strip()}
            for future in as_completed(futures):
                try:
                    results.extend(future.result())
                except Exception:
                    continue
        return results
