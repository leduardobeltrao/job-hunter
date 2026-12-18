from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .resume_tailor import detect_language, detect_track

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "jobs.db"
FIRECRAWL_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"
FIRECRAWL_SEARCH_URL = "https://api.firecrawl.dev/v2/search"
MONID_DISCOVER_URL = "https://api.monid.ai/v1/discover"
MONID_RUN_URL = "https://api.monid.ai/v1/run"

ATS_OR_BOARD_DOMAINS = (
    "linkedin.com",
    "gupy.io",
    "gupy.com.br",
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "myworkdayjobs.com",
    "workday.com",
    "inhire.app",
    "vagas.com.br",
    "adzuna.com",
    "adzuna.com.br",
    "remotive.com",
    "himalayas.app",
    "remoteok.com",
    "wellfound.com",
    "workable.com",
    "breezy.hr",
    "rippling.com",
    "solides.com.br",
    "glassdoor.com",
    "indeed.com",
    "google.com",
)

CACHE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS hiring_managers_cache (
    cache_key TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    track TEXT NOT NULL,
    provider TEXT NOT NULL,
    contacts_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
"""


def _ensure_cache_table(db_path: Path = DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.executescript(CACHE_SCHEMA_SQL)
    finally:
        conn.close()


def clean_company_name(company: str) -> str:
    cleaned = re.sub(r"\s*\(Post LinkedIn\)\s*", "", company or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*[-|·].*$", "", cleaned).strip()
    return cleaned or (company or "").strip()


def extract_company_domain(job_url: str) -> str:
    """Extrai o domínio corporativo direto da URL da vaga, ignorando domínios de ATS/boards."""
    if not job_url:
        return ""
    try:
        host = (urlparse(job_url).netloc or "").lower().strip()
    except Exception:
        return ""
    host = re.sub(r"^(www\.|careers\.|jobs\.|carreiras\.|vagas\.|boards\.|apply\.)", "", host)
    if not host or "." not in host:
        return ""
    for blocked in ATS_OR_BOARD_DOMAINS:
        if host == blocked or host.endswith("." + blocked):
            return ""
    return host


def target_titles_for_track(track: str, job_title: str = "") -> list[str]:
    low = (job_title or "").lower()
    if track == "ai_agents" or any(k in low for k in ("ai ", "llm", "machine learning", "inteligência artificial", "automação")):
        return [
            "Head of AI",
            "VP of Engineering",
            "Engineering Manager",
            "Head of Engineering",
            "CTO",
            "Technical Recruiter",
            "Talent Acquisition",
        ]
    if track == "chemical_process_env" or any(k in low for k in ("químic", "processo", "ambiental", "melhoria contínua")):
        return [
            "Process Engineering Manager",
            "Engineering Manager",
            "Gerente de Engenharia",
            "Head of Operations",
            "Continuous Improvement Manager",
            "Talent Acquisition",
            "Recruiter",
        ]
    return [
        "Head of Data",
        "Data Manager",
        "Analytics Manager",
        "Head of Operations",
        "RevOps Manager",
        "Product Operations Manager",
        "Technical Recruiter",
        "Talent Acquisition",
    ]


def _make_cache_key(company: str, track: str) -> str:
    norm_co = re.sub(r"[^a-z0-9]+", "", company.lower())
    return f"{norm_co}::{track}"


def _read_cache(cache_key: str, max_age_days: int = 14, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    _ensure_cache_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT company, track, provider, contacts_json, fetched_at FROM hiring_managers_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    try:
        fetched_dt = datetime.fromisoformat(row["fetched_at"])
        if fetched_dt.tzinfo is None:
            fetched_dt = fetched_dt.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - fetched_dt > timedelta(days=max_age_days):
            return None
        contacts = json.loads(row["contacts_json"] or "[]")
    except Exception:
        return None
    return {
        "company": row["company"],
        "track": row["track"],
        "provider": row["provider"],
        "contacts": contacts,
        "fetched_at": row["fetched_at"],
    }


def _write_cache(
    cache_key: str,
    company: str,
    track: str,
    provider: str,
    contacts: list[dict[str, Any]],
    db_path: Path = DB_PATH,
) -> str:
    _ensure_cache_table(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO hiring_managers_cache (cache_key, company, track, provider, contacts_json, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    company = excluded.company,
                    track = excluded.track,
                    provider = excluded.provider,
                    contacts_json = excluded.contacts_json,
                    fetched_at = excluded.fetched_at
                """,
                (cache_key, company, track, provider, json.dumps(contacts, ensure_ascii=False), now_iso),
            )
    finally:
        conn.close()
    return now_iso


def _extract_people_list(payload: Any) -> list[dict[str, Any]]:
    """Extrai lista de pessoas de diferentes formatos retornados pela API Firecrawl Alexandria."""
    if not payload:
        return []
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    if not isinstance(payload, dict):
        return []

    # Envelope padrão /v2/scrape com alexandria
    alex = payload.get("alexandria")
    if isinstance(alex, list) and alex:
        first = alex[0]
        if isinstance(first, dict):
            return _extract_people_list(first.get("data") or first.get("result") or first)
    if isinstance(payload.get("data"), dict):
        inner = payload["data"]
        if "alexandria" in inner:
            return _extract_people_list(inner)
        for key in ("people", "contacts", "results", "items", "records"):
            val = inner.get(key)
            if isinstance(val, list):
                return [p for p in val if isinstance(p, dict)]
    for key in ("people", "contacts", "results", "items", "records"):
        val = payload.get(key)
        if isinstance(val, list):
            return [p for p in val if isinstance(p, dict)]
    return []


def normalize_contact(raw: dict[str, Any], default_company: str = "", provider: str = "apollo") -> dict[str, Any]:
    name = (
        raw.get("name")
        or raw.get("full_name")
        or raw.get("fullName")
        or " ".join(x for x in [raw.get("first_name"), raw.get("last_name")] if x).strip()
        or "Contato sem nome"
    )
    title = str(raw.get("title") or raw.get("headline") or raw.get("job_title") or raw.get("role") or "").strip()
    org = raw.get("organization") if isinstance(raw.get("organization"), dict) else {}
    company = str(
        raw.get("organization_name")
        or org.get("name")
        or raw.get("company")
        or raw.get("current_company")
        or default_company
    ).strip()
    email = str(raw.get("email") or raw.get("work_email") or "").strip()
    if email.lower() in ("email_not_unlocked@domain.com", "none", "null"):
        email = ""
    linkedin_url = str(
        raw.get("linkedin_url")
        or raw.get("linkedin")
        or raw.get("profile_url")
        or raw.get("profileUrl")
        or (raw.get("url") if "linkedin.com" in str(raw.get("url") or "").lower() else "")
        or ""
    ).strip()
    location_parts = [
        str(raw.get("city") or "").strip(),
        str(raw.get("state") or "").strip(),
        str(raw.get("country") or "").strip(),
    ]
    location = str(raw.get("location") or ", ".join(p for p in location_parts if p)).strip()
    seniority = str(raw.get("seniority") or "").strip()

    return {
        "name": name,
        "first_name": name.split()[0] if name and name != "Contato sem nome" else "",
        "title": title,
        "company": company,
        "email": email,
        "linkedin_url": linkedin_url,
        "location": location,
        "seniority": seniority,
        "provider": provider,
    }


def build_personalized_outreach(
    contact: dict[str, Any],
    job: dict[str, Any],
    candidate_name: str = "Luiz Eduardo Beltrão",
) -> dict[str, str]:
    """Gera DM curta e Cold Email personalizados com o primeiro nome do gestor/recrutador."""
    job_title = (job.get("title") or "a vaga").strip()
    job_desc = str(job.get("description") or "")
    lang = detect_language(job_title, job_desc)
    first_name = (contact.get("first_name") or "").strip()
    company = clean_company_name(job.get("company") or contact.get("company") or "")
    greeting_pt = f"Olá, {first_name}!" if first_name else "Olá!"
    greeting_en = f"Hi {first_name}," if first_name else "Hi there,"

    if lang == "en":
        dm = (
            f"{greeting_en} I just applied for the {job_title} role at {company} and saw you lead/support hiring there. "
            f"I bring hands-on experience in AI automation, Python, SQL, and data/operations workflows, and would love to "
            f"share how I can contribute quickly to the team. Happy to connect!"
        )
        subject = f"Application for {job_title} — {candidate_name}"
        email_body = (
            f"{greeting_en}\n\n"
            f"I recently applied for the {job_title} position at {company} and wanted to reach out directly.\n\n"
            f"My background combines Python, SQL, analytics, and practical AI agent/process automation—helping teams "
            f"reduce manual operational overhead and turn data into measurable results.\n\n"
            f"I'd love to briefly connect if you're involved in this search (or appreciate a pointer to the right person).\n\n"
            f"Best regards,\n{candidate_name}"
        )
    else:
        dm = (
            f"{greeting_pt} Acabei de me candidatar para a vaga de {job_title} na {company} e vi sua atuação por aí. "
            f"Tenho experiência prática com Python, SQL, automação com IA/agentes e melhoria de processos orientados a dados, "
            f"e acredito que posso gerar impacto rápido no time. Seria ótimo conectar!"
        )
        subject = f"Candidatura: {job_title} — {candidate_name}"
        email_body = (
            f"{greeting_pt}\n\n"
            f"Acabei de me candidatar para a vaga de {job_title} na {company} e resolvi entrar em contato diretamente.\n\n"
            f"Atuo combinando Python, SQL, análise de dados e automação de processos com IA — ajudando times a ganhar "
            f"eficiência operacional e transformar dados em decisão prática.\n\n"
            f"Caso você esteja à frente dessa seleção (ou possa indicar quem conduz), fico à disposição para uma conversa rápida.\n\n"
            f"Um abraço,\n{candidate_name}"
        )

    return {"dm": dm, "email_subject": subject, "email_body": email_body, "lang": lang}


def _call_alexandria_apollo(
    api_key: str,
    company: str,
    domain: str,
    titles: list[str],
    limit: int = 8,
    timeout: int = 30,
) -> tuple[list[dict[str, Any]], str | None]:
    options: dict[str, Any] = {
        "person_titles": titles,
        "page": 1,
        "per_page": min(max(limit, 1), 25),
    }
    if domain:
        options["q_organization_domains_list"] = [domain]
    else:
        options["q_organization_name"] = company

    resp = requests.post(
        FIRECRAWL_SCRAPE_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "alexandria": {
                "provider": "apollo",
                "capability": "people/search",
                "options": options,
            }
        },
        timeout=timeout,
    )
    if resp.status_code >= 400:
        try:
            err_body = resp.json()
            err_msg = err_body.get("error") or err_body.get("message") or resp.text[:300]
            err_code = err_body.get("code") or ""
        except Exception:
            err_msg = resp.text[:300]
            err_code = ""
        if "THIRD_PARTY_DATA_TERMS_REQUIRED" in f"{err_code} {err_msg}":
            return [], (
                "A Firecrawl exige aceitar os termos do provedor Apollo no painel "
                "(alexandria.firecrawl.dev) antes da primeira execução."
            )
        return [], f"Firecrawl Alexandria retornou HTTP {resp.status_code}: {err_msg}"

    payload = resp.json()
    people = _extract_people_list(payload)
    contacts = [normalize_contact(p, default_company=company, provider="apollo") for p in people[:limit]]
    return contacts, None


def _call_monid_linkedin(
    api_key: str,
    company: str,
    titles: list[str],
    limit: int = 8,
    timeout: int = 30,
) -> tuple[list[dict[str, Any]], str | None]:
    """Busca Hiring Managers/Recrutadores via Monid Free LinkedIn API (discover -> run)."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    disc_resp = requests.post(
        MONID_DISCOVER_URL,
        headers=headers,
        json={"query": "linkedin people search by company and title"},
        timeout=timeout,
    )
    if disc_resp.status_code >= 400:
        return [], f"Monid discover retornou HTTP {disc_resp.status_code}: {disc_resp.text[:250]}"

    disc_payload = disc_resp.json()
    endpoints = (
        disc_payload.get("endpoints")
        or disc_payload.get("results")
        or disc_payload.get("data")
        or (disc_payload if isinstance(disc_payload, list) else [])
    )
    if isinstance(endpoints, dict):
        endpoints = endpoints.get("endpoints") or endpoints.get("results") or []
    candidates = [e for e in (endpoints or []) if isinstance(e, dict) and e.get("provider") and e.get("endpoint")]
    if not candidates:
        return [], "Monid não retornou nenhum endpoint compatível para busca de pessoas no LinkedIn."

    def _endpoint_rank(ep: dict[str, Any]) -> tuple[int, int]:
        price = ep.get("price")
        is_free = 0 if (price in (0, 0.0, "0", "$0", "$0.00", "free", None)) else 1
        text = f"{ep.get('provider', '')} {ep.get('endpoint', '')} {ep.get('description', '')}".lower()
        is_people = 0 if ("linkedin" in text and any(k in text for k in ("people", "person", "profile", "search"))) else 1
        return (is_free, is_people)

    candidates.sort(key=_endpoint_rank)
    chosen = candidates[0]

    title_query = " OR ".join(titles[:4]) if titles else "Recruiter OR Manager"
    run_resp = requests.post(
        MONID_RUN_URL,
        headers=headers,
        json={
            "provider": chosen["provider"],
            "endpoint": chosen["endpoint"],
            "input": {
                "company": company,
                "title": titles[0] if titles else "Recruiter",
                "keywords": f"{company} ({title_query})",
                "limit": min(max(limit, 1), 15),
            },
        },
        timeout=timeout,
    )
    if run_resp.status_code >= 400:
        return [], f"Monid run retornou HTTP {run_resp.status_code}: {run_resp.text[:250]}"

    run_payload = run_resp.json()
    people = _extract_people_list(run_payload)
    contacts = [normalize_contact(p, default_company=company, provider="monid_linkedin") for p in people[:limit]]
    return contacts, None


def find_hiring_managers(
    job: dict[str, Any],
    *,
    force_refresh: bool = False,
    limit: int = 8,
    db_path: Path = DB_PATH,
    candidate_name: str = "Luiz Eduardo Beltrão",
) -> dict[str, Any]:
    """Busca Hiring Managers / Tech Recruiters da empresa da vaga via Monid ($0) ou Firecrawl Alexandria (com cache SQLite)."""
    company = clean_company_name(str(job.get("company") or ""))
    job_title = str(job.get("title") or "")
    job_desc = str(job.get("description") or "")
    job_url = str(job.get("apply_url") or job.get("url") or "")
    track = detect_track(job_title, job_desc)
    titles = target_titles_for_track(track, job_title)
    domain = extract_company_domain(job_url)
    linkedin_search_url = (
        "https://www.linkedin.com/search/results/people/?keywords="
        + requests.utils.quote(f'(Recruiter OR "Talent Acquisition" OR Head OR Manager) {company}')
    )
    monid_key = os.getenv("MONID_API_KEY", "").strip()
    firecrawl_key = os.getenv("FIRECRAWL_API_KEY", "").strip()
    is_configured = bool(monid_key or firecrawl_key)

    if not company:
        return {
            "ok": False,
            "configured": is_configured,
            "cached": False,
            "company": "",
            "domain": "",
            "provider": "monid_linkedin" if monid_key else "apollo",
            "contacts": [],
            "linkedin_search_url": linkedin_search_url,
            "error": "Nome da empresa não identificado nesta vaga.",
        }

    cache_key = _make_cache_key(company, track)
    if not force_refresh:
        cached = _read_cache(cache_key, db_path=db_path)
        if cached is not None:
            enriched = [
                {**c, "outreach": build_personalized_outreach(c, job, candidate_name=candidate_name)}
                for c in cached["contacts"]
            ]
            return {
                "ok": True,
                "configured": is_configured,
                "cached": True,
                "fetched_at": cached["fetched_at"],
                "company": company,
                "domain": domain,
                "track": track,
                "provider": cached["provider"],
                "target_titles": titles,
                "contacts": enriched,
                "linkedin_search_url": linkedin_search_url,
                "error": None,
            }

    if not is_configured:
        return {
            "ok": False,
            "configured": False,
            "cached": False,
            "company": company,
            "domain": domain,
            "track": track,
            "provider": "apollo",
            "target_titles": titles,
            "contacts": [],
            "linkedin_search_url": linkedin_search_url,
            "error": (
                "Nenhuma chave configurada para busca de Hiring Managers no .env. "
                "Configure MONID_API_KEY (LinkedIn API grátis $0 em app.monid.ai) "
                "ou FIRECRAWL_API_KEY (1.000 créditos/mês em firecrawl.dev)."
            ),
        }

    contacts: list[dict[str, Any]] = []
    provider_used = "apollo"
    last_err: str | None = None

    if monid_key:
        provider_used = "monid_linkedin"
        try:
            contacts, last_err = _call_monid_linkedin(
                api_key=monid_key,
                company=company,
                titles=titles,
                limit=limit,
            )
        except requests.RequestException as exc:
            last_err = f"Falha de rede ao consultar Monid LinkedIn API: {exc}"

    if not contacts and firecrawl_key:
        provider_used = "apollo"
        try:
            contacts, fc_err = _call_alexandria_apollo(
                api_key=firecrawl_key,
                company=company,
                domain=domain,
                titles=titles,
                limit=limit,
            )
            last_err = fc_err
        except requests.RequestException as exc:
            last_err = f"Falha de rede ao consultar Firecrawl Alexandria: {exc}"

    if last_err and not contacts:
        return {
            "ok": False,
            "configured": True,
            "cached": False,
            "company": company,
            "domain": domain,
            "track": track,
            "provider": provider_used,
            "target_titles": titles,
            "contacts": [],
            "linkedin_search_url": linkedin_search_url,
            "error": last_err,
        }

    fetched_at = _write_cache(cache_key, company, track, provider_used, contacts, db_path=db_path)
    enriched = [
        {**c, "outreach": build_personalized_outreach(c, job, candidate_name=candidate_name)}
        for c in contacts
    ]
    return {
        "ok": True,
        "configured": True,
        "cached": False,
        "fetched_at": fetched_at,
        "company": company,
        "domain": domain,
        "track": track,
        "provider": provider_used,
        "target_titles": titles,
        "contacts": enriched,
        "linkedin_search_url": linkedin_search_url,
        "error": None,
    }
