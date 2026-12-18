from __future__ import annotations

from datetime import date
import random
import re
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from ..models import Job
from .base import BaseCollector, infer_work_mode, normalize_company_name


LINKEDIN_PUBLIC_SEARCH_URL = "https://www.linkedin.com/jobs/search"
LINKEDIN_SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"

LINKEDIN_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

NON_RJ_CITY_HINTS = (
    "são paulo", "sao paulo", "/sp", " - sp", "(sp)", "campinas", "barueri", "alphaville",
    "osasco", "sorocaba", "santos", "belo horizonte", "/mg", " - mg", "curitiba", "/pr",
    "porto alegre", "/rs", "florianópolis", "florianopolis", "/sc", "joinville",
    "salvador", "/ba", "recife", "/pe", "fortaleza", "/ce", "brasília", "brasilia", "/df",
    "goiânia", "goiania", "/go", "manaus", "/am", "vitória", "vitoria", "/es",
    "jd paulista", "jardim paulista", "pinheiros", "itaim bibi", "vila olímpia", "vila olimpia",
    "berrini", "faria lima", "moema", "brooklin", "morumbi",
)

# Títulos claramente fora do perfil para economizar chamadas de detalhe
QUICK_SKIP_TITLE_TERMS = (
    "estágio",
    "estagiário",
    "estagiaria",
    "intern",
    "internship",
    "jovem aprendiz",
    "aprendiz",
    "trainee",
    "técnico",
    "tecnico",
    "técnica",
    "tecnica",
    "florestal",
    "director",
    "diretor",
    "diretora",
    "vice president",
    "vp",
    "head of",
    "head de",
    "staff",
    "principal",
    "gerente geral",
    "senior manager",
    "engineering manager",
    "arquiteto",
    "architect",
    "banco de talentos",
    "talent pool",
)

STAFFING_COMPANIES = (
    "bairesdev",
    "indi staffing",
    "turing",
    "crossover",
    "toptal",
    "proxify",
    "lemon.io",
    "braintrust",
)

STRONG_HYBRID_DESC_MARKERS = (
    "modelo híbrido",
    "modelo hibrido",
    "modelos híbridos",
    "modelos hibridos",
    "formato híbrido",
    "formato hibrido",
    "regime híbrido",
    "regime hibrido",
    "trabalho híbrido",
    "trabalho hibrido",
    "atuação híbrida",
    "atuacao hibrida",
    "vaga híbrida",
    "vaga hibrida",
    "hybrid work model",
    "days in the office",
    "dias presenciais",
)

STRONG_ONSITE_DESC_MARKERS = (
    "modelo presencial",
    "regime presencial",
    "100% presencial",
    "trabalho presencial",
    "atuação presencial",
    "atuacao presencial",
    "vaga presencial",
    "local de trabalho: local",
    "vale-transporte",
    "vale transporte",
    "ônibus fretado",
    "onibus fretado",
    "refeitório no local",
    "refeitorio no local",
    "refeição no local",
    "refeicao no local",
    "restaurante na empresa",
)

STRONG_REMOTE_DESC_MARKERS = (
    "100% remoto",
    "100% home office",
    "fully remote",
    "remote – brazil",
    "remote - brazil",
    "remote-first",
    "modelo remoto",
    "trabalho 100% remoto",
    "vaga 100% remota",
)


def _has_kw(text: str, term: str) -> bool:
    t = (term or "").lower().strip()
    if not t:
        return False
    if " " not in t and all(ch.isalnum() or ch in "+#.-" for ch in t):
        return re.search(rf"(?<![a-zà-ÿ0-9]){re.escape(t)}(?![a-zà-ÿ0-9])", text) is not None
    return t in text


def _clean_linkedin_url(raw_url: str) -> str:
    if not raw_url:
        return ""
    parts = urlsplit(raw_url.strip())
    return urlunsplit((parts.scheme or "https", parts.netloc, parts.path, "", ""))


def _extract_job_id(card: Any, href: str) -> str:
    urn_el = card.select_one("[data-entity-urn]")
    if urn_el:
        urn = str(urn_el.get("data-entity-urn") or "")
        if ":" in urn:
            return urn.split(":")[-1].strip()
    m = re.search(r"-(\d{6,})(?:/|\?|$)", href)
    if m:
        return m.group(1)
    return ""


def _refine_work_mode_from_description(job: Job, desc_text: str) -> None:
    """Corrige falsos positivos de 'Remoto' quando a descrição explícita indica modelo híbrido ou presencial."""
    desc_low = (desc_text or "").lower()
    has_strong_remote = any(m in desc_low for m in STRONG_REMOTE_DESC_MARKERS)
    if has_strong_remote:
        return

    is_hybrid = any(m in desc_low for m in STRONG_HYBRID_DESC_MARKERS)
    is_onsite = any(m in desc_low for m in STRONG_ONSITE_DESC_MARKERS) or bool(
        re.search(r"(?:^|[.!?:]\s+|\n)\s*presencial\s*[.!]?\s*$", desc_low.strip())
    )

    # Se a vaga veio marcada artificialmente como "Remoto (Cidade fora do RJ)" pelo filtro f_WT=2
    # mas a descrição completa não menciona NENHUM sinal de remoto/home office, é falso positivo de remoto.
    if not (is_hybrid or is_onsite) and len(desc_low.strip()) >= 150:
        m_loc = re.match(r"^Remoto\s*\((.+)\)$", job.location or "", flags=re.IGNORECASE)
        if m_loc:
            inner_low = m_loc.group(1).strip().lower()
            is_generic_or_rj = any(
                ok in inner_low
                for ok in ("brasil", "brazil", "latam", "worldwide", "anywhere", "qualquer lugar", "rio de janeiro")
            )
            if not is_generic_or_rj:
                combined = f"{(job.title or '').lower()} {desc_low}"
                any_remote_signal = any(
                    k in combined
                    for k in ("remoto", "remote", "home office", "homeoffice", "teletrabalho", "anywhere", "work from home", "wfh", "à distância", "a distancia")
                )
                if not any_remote_signal:
                    is_onsite = True

    if not (is_hybrid or is_onsite):
        if job.work_mode == "unknown":
            job.work_mode = infer_work_mode(f"{job.title} {job.location} {desc_text[:500]}")
        return

    job.work_mode = "hybrid" if is_hybrid else "onsite"
    # Remove prefixo artificial "Remoto (...)" se o local original era uma cidade específica (ex: Barueri, SP)
    m = re.match(r"^Remoto\s*\((.+)\)$", job.location or "", flags=re.IGNORECASE)
    if m:
        inner = m.group(1).strip()
        if inner and "brasil" not in inner.lower() and "brazil" not in inner.lower():
            job.location = inner
        else:
            job.location = f"{inner} ({'Híbrido' if is_hybrid else 'Presencial'})".strip()


def _compute_tpr_param(max_age_days: int = 0, max_age_hours: float | int | None = None) -> str | None:
    """Calcula o parâmetro f_TPR do LinkedIn em segundos (prioriza max_age_hours quando informado)."""
    if max_age_hours is not None:
        try:
            hours = float(max_age_hours)
        except (TypeError, ValueError):
            hours = 0.0
        if hours > 0:
            return f"r{max(60, int(round(hours * 3600)))}"
    if max_age_days > 0:
        return f"r{int(max_age_days) * 86400}"
    return None


class LinkedInCollector(BaseCollector):
    name = "linkedin"

    def _fetch_search_page(
        self,
        session: requests.Session,
        keywords: str,
        location: str,
        max_age_days: int,
        remote_only: bool,
        start: int = 0,
        max_age_hours: float | int | None = None,
    ) -> tuple[list[Job], bool]:
        """Busca uma página da busca pública de vagas do LinkedIn. Retorna (vagas, rate_limited)."""
        params: dict[str, Any] = {
            "keywords": keywords,
            "location": location,
            "sortBy": "DD",  # Mais recentes primeiro
            "start": start,
        }
        tpr = _compute_tpr_param(max_age_days=max_age_days, max_age_hours=max_age_hours)
        if tpr:
            params["f_TPR"] = tpr
        if remote_only:
            params["f_WT"] = "2"

        # Página 0 usa a página pública /jobs/search (retorna até ~60 cards por consulta e sofre muito menos 429).
        # Páginas extras (start > 0) usam o endpoint guest.
        target_url = LINKEDIN_PUBLIC_SEARCH_URL if start == 0 else LINKEDIN_SEARCH_URL
        if start == 0:
            params.pop("start", None)

        resp = session.get(target_url, params=params, headers=LINKEDIN_HEADERS, timeout=20)
        if resp.status_code == 429:
            time.sleep(5.0)
            resp = session.get(target_url, params=params, headers=LINKEDIN_HEADERS, timeout=20)
            if resp.status_code == 429:
                return [], True
        if resp.status_code != 200:
            return [], False

        soup = BeautifulSoup(resp.text, "html.parser")
        cards = soup.select("ul.jobs-search__results-list li") or soup.select("li")
        jobs: list[Job] = []

        for card in cards:
            link_el = card.select_one("a.base-card__full-link")
            title_el = card.select_one("h3.base-search-card__title") or card.select_one("h3")
            company_el = card.select_one("h4.base-search-card__subtitle") or card.select_one("h4")
            loc_el = card.select_one("span.job-search-card__location")
            time_el = card.select_one("time")

            if not link_el or not title_el:
                continue

            raw_href = str(link_el.get("href") or "")
            url = _clean_linkedin_url(raw_href)
            if "linkedin.com/jobs/view/" not in url.lower():
                continue
            job_id = _extract_job_id(card, url)
            title = title_el.get_text(" ", strip=True)
            company = company_el.get_text(" ", strip=True) if company_el else "LinkedIn"
            loc_text = loc_el.get_text(" ", strip=True) if loc_el else location
            published_at = ""
            if time_el:
                published_at = str(time_el.get("datetime") or time_el.get_text(" ", strip=True) or "").strip()

            if not title or not url:
                continue

            title_low = title.lower()
            explicit_hybrid_or_onsite = any(
                k in title_low for k in ("híbrido", "hibrido", "hybrid", "presencial", "on-site", "onsite")
            )
            title_mentions_other_city = (
                any(c in title_low for c in NON_RJ_CITY_HINTS)
                and not any(r in title_low for r in ("remoto", "remote", "home office"))
            )
            if remote_only and not explicit_hybrid_or_onsite and not title_mentions_other_city:
                work_mode = "remote"
                if "remoto" not in loc_text.lower() and "remote" not in loc_text.lower():
                    loc_text = f"Remoto ({loc_text})" if loc_text else "Remoto (Brasil)"
            else:
                work_mode = infer_work_mode(f"{title} {loc_text}")

            jobs.append(
                Job(
                    external_id=job_id or url,
                    source=self.name,
                    title=title,
                    company=company,
                    location=loc_text or location,
                    work_mode=work_mode,
                    url=url,
                    description="",
                    published_at=published_at,
                    country="Brasil" if any(k in (loc_text + " " + location).lower() for k in ("brazil", "brasil", "rio de janeiro", "são paulo", "rj", "sp")) else "Internacional",
                    raw_tags=["LinkedIn", "Remoto"] if work_mode == "remote" else ["LinkedIn"],
                )
            )
        return jobs, False

    def _enrich_description(self, session: requests.Session, job: Job) -> tuple[bool, bool]:
        """Busca a descrição pública completa da vaga no LinkedIn. Retorna (ok, saw_429)."""
        if not job.external_id.isdigit():
            return True, False
        url = LINKEDIN_DETAIL_URL.format(job_id=job.external_id)
        resp = session.get(url, headers=LINKEDIN_HEADERS, timeout=15)
        saw_429 = False
        if resp.status_code == 429:
            saw_429 = True
            time.sleep(8.0)
            resp = session.get(url, headers=LINKEDIN_HEADERS, timeout=15)
            if resp.status_code == 429:
                return False, True
        if resp.status_code != 200:
            return True, saw_429

        soup = BeautifulSoup(resp.text, "html.parser")
        desc_el = soup.select_one(".show-more-less-html__markup") or soup.select_one(".description__text")
        if desc_el:
            desc_text = re.sub(r"\s+", " ", desc_el.get_text(" ", strip=True)).strip()
            if desc_text:
                job.description = desc_text
                _refine_work_mode_from_description(job, desc_text)

        criteria = [
            c.get_text(" ", strip=True)
            for c in soup.select(".description__job-criteria-text")
            if c.get_text(strip=True)
        ]
        if criteria:
            job.raw_tags = list(dict.fromkeys(job.raw_tags + criteria[:3]))
        return True, saw_429

    def enrich_jobs(
        self,
        jobs: list[Job],
        max_detail_fetches: int = 30,
        delay_seconds: float = 2.0,
        exclude_keywords: list[str] | None = None,
        cached_descriptions: dict[str, str] | None = None,
    ) -> dict[str, int]:
        """Enriquece descrições apenas das vagas LinkedIn realmente promissoras e ainda sem descrição."""
        if cached_descriptions:
            for job in jobs:
                if job.external_id in cached_descriptions and not job.description:
                    job.description = cached_descriptions[job.external_id]
                    _refine_work_mode_from_description(job, job.description)

        skip_terms = list(QUICK_SKIP_TITLE_TERMS) + list(exclude_keywords or [])
        priority_terms = (
            "ai", "ia", "inteligência artificial", "inteligencia artificial",
            "llm", "llms", "agent", "agentes", "rag", "genai", "gen ai", "ai builder",
            "forward deployed", "analytics", "químic", "quimic", "processos",
            "ambiental", "melhoria contínua", "melhoria continua",
        )

        candidates = [
            j for j in jobs
            if len(j.description or "") < 200
            and not any(_has_kw(j.title.lower(), bad) for bad in skip_terms)
        ]

        def _priority_key(j: Job) -> tuple[int, int, int, int]:
            t_low = j.title.lower()
            comp_norm = normalize_company_name(j.company)
            is_staffing = 1 if any(s in comp_norm for s in STAFFING_COMPANIES) else 0
            is_senior = 1 if any(_has_kw(t_low, s) for s in ("sênior", "senior", "sr.", "sr", "lead")) else 0
            is_core = 0 if any(_has_kw(t_low, p) for p in priority_terms) else 1
            is_remote_or_rj = 0 if (j.work_mode == "remote" or "rio de janeiro" in j.location.lower() or "rj" in j.location.lower()) else 1
            return (is_staffing, is_core, is_senior, is_remote_or_rj)

        candidates.sort(key=_priority_key)

        session = requests.Session()
        fetched = 0
        enriched = 0
        hit_429 = 0
        current_delay = delay_seconds
        for job in candidates:
            if fetched >= max_detail_fetches:
                break
            try:
                ok, saw_429 = self._enrich_description(session, job)
                fetched += 1
                if saw_429:
                    current_delay = min(5.0, current_delay + 1.5)
                if not ok:
                    hit_429 = 1
                    print("[AVISO] linkedin atingiu limite temporário (429) nos detalhes; mantendo cards já enriquecidos.")
                    break
                if len(job.description or "") >= 200:
                    enriched += 1
                time.sleep(current_delay + random.uniform(0.3, 0.9))
            except Exception:
                continue

        return {"attempted": fetched, "enriched": enriched, "rate_limited": hit_429}

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []

        queries = list(config.get("queries", []))
        if not queries:
            return []

        # Rotaciona a ordem das buscas por dia para equilibrar cobertura entre trilhas
        shift = date.today().toordinal() % len(queries)
        queries = queries[shift:] + queries[:shift]

        max_age_days = int(config.get("max_age_days", 7))
        default_max_age_hours = config.get("max_age_hours")
        pages_per_query = int(config.get("pages_per_query", 1))
        fetch_descriptions = bool(config.get("fetch_descriptions", True))
        defer_enrich = bool(config.get("_defer_enrich", False))
        max_detail_fetches = int(config.get("max_detail_fetches", 30))
        delay_seconds = float(config.get("request_delay_seconds", 2.0))
        exclude_keywords = config.get("_exclude_keywords") or []

        session = requests.Session()
        seen_ids: set[str] = set()
        results: list[Job] = []
        rate_limited = False

        for q_cfg in queries:
            if rate_limited:
                break
            keywords = (q_cfg.get("keywords") or "").strip()
            location = (q_cfg.get("location") or "Brazil").strip()
            remote_only = bool(q_cfg.get("remote_only", False))
            query_max_age_hours = q_cfg.get("max_age_hours", default_max_age_hours)
            if not keywords:
                continue

            for page in range(pages_per_query):
                try:
                    batch, was_429 = self._fetch_search_page(
                        session=session,
                        keywords=keywords,
                        location=location,
                        max_age_days=max_age_days,
                        remote_only=remote_only,
                        start=page * 10,
                        max_age_hours=query_max_age_hours,
                    )
                except Exception:
                    break

                if was_429:
                    # Tenta 1 cooldown curto antes de encerrar a busca por rate limit
                    time.sleep(6.5)
                    try:
                        batch, was_429_retry = self._fetch_search_page(
                            session=session,
                            keywords=keywords,
                            location=location,
                            max_age_days=max_age_days,
                            remote_only=remote_only,
                            start=page * 10,
                            max_age_hours=query_max_age_hours,
                        )
                    except Exception:
                        was_429_retry = True
                        batch = []
                    if was_429_retry:
                        print("[AVISO] linkedin atingiu limite temporário (429) durante a busca; usando vagas já coletadas.")
                        rate_limited = True
                        break

                if not batch:
                    break

                for job in batch:
                    if job.external_id not in seen_ids:
                        seen_ids.add(job.external_id)
                        results.append(job)

                time.sleep(max(1.2, delay_seconds * 0.7) + random.uniform(0.2, 0.7))

        cached_descs: dict[str, str] = config.get("_cached_descriptions") or {}
        if cached_descs:
            for job in results:
                if job.external_id in cached_descs and not job.description:
                    job.description = cached_descs[job.external_id]
                    _refine_work_mode_from_description(job, job.description)

        if fetch_descriptions and results and not defer_enrich:
            if rate_limited:
                time.sleep(6.0)
            self.enrich_jobs(
                results,
                max_detail_fetches=max_detail_fetches,
                delay_seconds=delay_seconds,
                exclude_keywords=exclude_keywords,
                cached_descriptions=cached_descs,
            )

        return results
