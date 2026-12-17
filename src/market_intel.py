from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .ats_optimizer import build_market_skills_radar
from .auto_applier import get_campaign_metrics
from .db import JobDatabase


# Referências de mercado Brasil (CLT mediana/teto + equivalente PJ + remoto internacional USD)
# Fontes de referência: Novo CAGED 2025/2026 (Jobs Search) + Guia Salarial Robert Half 2027
SALARY_BENCHMARKS: dict[str, dict[str, Any]] = {
    "ai_engineer": {
        "label": "Engenheiro de IA / AI Agents",
        "clt_pleno_brl": (11000, 18000),
        "clt_senior_brl": (18000, 28200),
        "clt_junior_brl": (6500, 10500),
        "remote_usd_month": (3500, 7000),
    },
    "prompt_engineer": {
        "label": "Prompt / LLM Engineer",
        "clt_pleno_brl": (10000, 17000),
        "clt_senior_brl": (17000, 27150),
        "clt_junior_brl": (6000, 9500),
        "remote_usd_month": (3000, 6000),
    },
    "data_scientist": {
        "label": "Cientista de Dados / ML",
        "clt_pleno_brl": (10500, 16500),
        "clt_senior_brl": (16500, 25600),
        "clt_junior_brl": (6000, 9500),
        "remote_usd_month": (3500, 6500),
    },
    "analytics_engineer": {
        "label": "Analytics / Data Engineer",
        "clt_pleno_brl": (9500, 15000),
        "clt_senior_brl": (15000, 23000),
        "clt_junior_brl": (5500, 8800),
        "remote_usd_month": (3200, 6000),
    },
    "data_analyst": {
        "label": "Analista de Dados / BI",
        "clt_pleno_brl": (6500, 11000),
        "clt_senior_brl": (10500, 16000),
        "clt_junior_brl": (4200, 6500),
        "remote_usd_month": (2500, 4500),
    },
    "automation_ops": {
        "label": "Automação / RevOps / GTM / Ops",
        "clt_pleno_brl": (7000, 12500),
        "clt_senior_brl": (12000, 19000),
        "clt_junior_brl": (4500, 7000),
        "remote_usd_month": (2800, 5200),
    },
    "pm_pmo": {
        "label": "Produto / Projetos / PMO",
        "clt_pleno_brl": (9000, 14500),
        "clt_senior_brl": (14500, 22000),
        "clt_junior_brl": (5500, 8500),
        "remote_usd_month": (3000, 5500),
    },
    "process_chem_eng": {
        "label": "Eng. Química / Processos / O&G",
        "clt_pleno_brl": (9000, 15000),
        "clt_senior_brl": (15000, 24000),
        "clt_junior_brl": (6500, 9500),
        "remote_usd_month": (3000, 5500),
    },
}

USD_TO_BRL_REF = 5.5


def _detect_salary_role(title: str) -> str:
    t = (title or "").lower()
    if any(k in t for k in ("prompt engineer", "engenheiro de prompt", "prompt")):
        return "prompt_engineer"
    if any(k in t for k in ("ai engineer", "engenheiro de ia", "agentic", "agentes de ia", "llm", "generative ai", "ia generativa", "arquiteto de ia", "arquiteto(a) de ia")):
        return "ai_engineer"
    if any(k in t for k in ("cientista de dados", "data scientist", "machine learning", "ml engineer")):
        return "data_scientist"
    if any(k in t for k in ("analytics engineer", "data engineer", "engenheiro de dados", "databricks")):
        return "analytics_engineer"
    if any(k in t for k in ("analista de dados", "data analyst", "bi ", "power bi", "business intelligence", "inteligência de mercado")):
        return "data_analyst"
    if any(k in t for k in ("revops", "gtm", "business operations", "product operations", "automação", "automation", "operações", "operations")):
        return "automation_ops"
    if any(k in t for k in ("product manager", "project manager", "gerente de projetos", "pmo", "scrum", "produto")):
        return "pm_pmo"
    if any(k in t for k in ("químic", "quimic", "processo", "ambiental", "offshore", "óleo e gás", "oil")):
        return "process_chem_eng"
    return "ai_engineer"


def _detect_seniority_band(title: str) -> str:
    t = (title or "").lower()
    if re.search(r"\b(j[úu]nior|jr\.?|entry|est[áa]gio|intern|trainee)\b", t):
        return "junior"
    if re.search(r"\b(s[êe]nior|senior|sr\.?|lead|staff|principal|especialista|arquiteto|head|gerente|coordenador)\b", t):
        return "senior"
    return "pleno"


def estimate_salary_benchmark(
    title: str,
    work_mode: str = "",
    country: str = "",
    salary_raw: str = "",
    current_pj_brl: float = 4500.0,
) -> dict[str, Any]:
    """Estima faixa salarial de referência (CLT, equivalente PJ e USD remoto) e ganho vs. patamar atual."""
    role_key = _detect_salary_role(title)
    band = _detect_seniority_band(title)
    ref = SALARY_BENCHMARKS[role_key]

    clt_min, clt_max = ref[f"clt_{band}_brl"]
    # Equivalente PJ típico ~1.30x do bruto CLT
    pj_min = int(round(clt_min * 1.30, -2))
    pj_max = int(round(clt_max * 1.30, -2))

    is_intl = (country or "").lower() in ("internacional", "usa", "us", "worldwide", "latam", "global") or (
        "usd" in (salary_raw or "").lower() or "$" in (salary_raw or "")
    )
    usd_min, usd_max = ref["remote_usd_month"]

    if is_intl:
        mid_brl = ((usd_min + usd_max) / 2.0) * USD_TO_BRL_REF
        display = f"US$ {usd_min:,}–{usd_max:,}/mês (~R$ {int(usd_min * USD_TO_BRL_REF):,}–{int(usd_max * USD_TO_BRL_REF):,})".replace(",", ".")
    else:
        mid_brl = (pj_min + pj_max) / 2.0
        display = f"CLT R$ {clt_min:,}–{clt_max:,} | PJ ~R$ {pj_min:,}–{pj_max:,}".replace(",", ".")

    upside_pct = round(((mid_brl - current_pj_brl) / current_pj_brl) * 100.0, 0) if current_pj_brl > 0 else 0.0

    return {
        "role_key": role_key,
        "role_label": ref["label"],
        "seniority": band,
        "is_international": is_intl,
        "clt_range_brl": [clt_min, clt_max],
        "pj_equiv_brl": [pj_min, pj_max],
        "remote_usd_month": [usd_min, usd_max],
        "display": display,
        "salary_informed": (salary_raw or "").strip(),
        "upside_vs_current_pct": int(upside_pct),
    }


def get_market_intelligence(
    db_path: Path,
    master_path: Path,
    track: str = "ai_agents",
    current_pj_brl: float = 4500.0,
) -> dict[str, Any]:
    """Retorna inteligência consolidada: radar de skills, benchmarks salariais e funil de campanha."""
    db = JobDatabase(db_path)
    jobs = db.get_recent_jobs(limit=350, min_score=45.0)
    master = {}
    if master_path.exists():
        try:
            master = json.loads(master_path.read_text(encoding="utf-8"))
        except Exception:
            master = {}

    skills_radar = build_market_skills_radar(jobs=jobs, master=master, track=track)
    campaign = get_campaign_metrics(track=track, db_path=db_path)

    benchmarks_summary = [
        {
            "role_key": k,
            "label": v["label"],
            "clt_pleno_brl": v["clt_pleno_brl"],
            "clt_senior_brl": v["clt_senior_brl"],
            "remote_usd_month": v["remote_usd_month"],
        }
        for k, v in SALARY_BENCHMARKS.items()
    ]

    return {
        "track": track,
        "current_pj_brl": current_pj_brl,
        "skills_radar": skills_radar,
        "campaign_metrics": campaign,
        "salary_benchmarks": benchmarks_summary,
    }
