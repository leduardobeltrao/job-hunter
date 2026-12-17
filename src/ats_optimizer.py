from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from pypdf import PdfReader

from .db import JobDatabase
from .resume_tailor import detect_track, generate_tailored_kit


BASE_DIR = Path(__file__).resolve().parent.parent

# Banco de keywords ATS reais por trilha (português e inglês) monitoradas nas descrições das vagas
TRACK_ATS_VOCAB: dict[str, list[str]] = {
    "ai_agents": [
        "python", "llm", "llms", "rag", "ai agents", "agentes", "langchain", "langgraph",
        "prompt engineering", "evals", "guardrails", "fastapi", "docker", "kubernetes",
        "aws", "sql", "postgresql", "api rest", "graphql", "openai", "anthropic", "gemini",
        "vector", "embeddings", "fine-tuning", "mlops", "ci/cd", "github actions", "mcp",
        "human-in-the-loop", "ocr", "multimodal", "computer vision", "orchestration", "n8n",
    ],
    "data_analytics_pm": [
        "python", "sql", "power bi", "excel", "vba", "aws", "dbt", "airflow", "spark",
        "snowflake", "bigquery", "postgresql", "etl", "elt", "dashboard", "kpi", "kpis",
        "data modeling", "analytics", "pmo", "scrum", "kanban", "agile", "stakeholders",
        "roadmap", "roi", "lgpd", "governança", "business intelligence", "looker", "tableau",
    ],
    "chemical_process_env": [
        "engenharia química", "processos industriais", "utilidades", "p&id", "pfd",
        "balanço de massa", "osmose reversa", "água purificada", "tratamento de efluentes",
        "eta", "ete", "licenciamento ambiental", "conama", "inea", "pgrs", "sgi",
        "iso 9001", "iso 14001", "iso 45001", "ssma", "segurança de processos", "hazop",
        "moc", "lean six sigma", "green belt", "kaizen", "melhoria contínua", "fmea",
        "pdca", "oee", "power bi", "excel", "python", "sap", "aspen", "autocad", "crea",
    ],
    "oil_and_gas": [
        "engenharia química", "oil & gas", "óleo e gás", "offshore", "upstream", "downstream",
        "python", "sql", "power bi", "azure", "databricks", "pyspark", "postgis", "aws",
        "processos industriais", "utilidades", "água produzida", "efluentes", "osmose reversa",
        "licenciamento ambiental", "inea", "ibama", "sgso", "anp", "nr-37", "hse", "sms",
        "iso 9001", "iso 14001", "iso 45001", "sgi", "lean six sigma", "green belt",
        "hazop", "pi system", "spotfire", "sap", "tir", "roi", "ia generativa", "automação",
    ],
}

# Regras de boas práticas ATS (Gupy, Greenhouse, Ashby, Lever, Workday, LinkedIn)
ATS_BEST_PRACTICES = [
    {
        "id": "single_column",
        "rule": "Layout de coluna única sem tabelas complexas, barras de progresso ou gráficos",
        "weight": 15,
        "why": "Parsers de Workday, Gupy e Taleo embaralham texto em layouts de 2 colunas ou caixas flutuantes.",
    },
    {
        "id": "one_page_fit",
        "rule": "Currículo enxuto em 1 página A4 (para 3–7 anos de experiência)",
        "weight": 20,
        "why": "Evita quebra órfã na página 2 e garante que formação, certificações e idiomas sejam lidos nos primeiros 10 segundos.",
    },
    {
        "id": "quantified_bullets",
        "rule": "Pelo menos 60% dos bullets com métricas quantificáveis (%, R$, tempo, volume)",
        "weight": 20,
        "why": "Recrutadores técnicos e sistemas de ranking semântico priorizam impacto mensurável sobre listas de tarefas.",
    },
    {
        "id": "no_duplicate_skills",
        "rule": "Zero duplicação de competências entre blocos",
        "weight": 10,
        "why": "Skills repetidas sinalizam geração automática sem revisão editorial e desperdiçam espaço nobre.",
    },
    {
        "id": "language_purity",
        "rule": "100% pureza de idioma (zero termos em PT no currículo EN e vice-versa)",
        "weight": 15,
        "why": "Misturar idiomas derruba match de palavras-chave ATS em vagas internacionais e gera rejeição imediata.",
    },
    {
        "id": "keyword_coverage",
        "rule": "Cobertura >= 55% das top keywords reais exigidas pelas vagas ativas da trilha",
        "weight": 20,
        "why": "Sistemas ATS (Gupy, Greenhouse, Ashby) ranqueiam candidatos pela interseção léxica com os requisitos da vaga.",
    },
]

PT_LEAK_MARKERS = (
    "sistemas multiagente",
    "visão computacional",
    "excel avançado",
    "modelagem financeira",
    "planejamento estratégico",
    "melhoria contínua",
    "tratamento de efluentes",
    "água purificada",
    "licenciamento ambiental",
    "gestão de stakeholders",
)

DELIVERY_VERBS_RE = re.compile(
    r"\b(desenvolv\w*|implement\w*|constru\w*|arquitet\w*|automatiz\w*|cri\w*|estrutur\w*|"
    r"projet\w*|otimiz\w*|integr\w*|implant\w*|entreg\w*|reduz\w*|aument\w*|elimin\w*|"
    r"built|designed|implemented|deployed|automated|architected|engineered|developed|delivered|"
    r"launched|created|optimized|reduced|increased|integrated)\b",
    re.IGNORECASE,
)

ACTIVITY_ONLY_RE = re.compile(
    r"\b(respons[áa]vel por|apoio em|aux[íi]lio em|participa[çc][ãa]o em|atua[çc][ãa]o em|"
    r"acompanhamento de|suporte a|responsible for|assisted with|helped with|worked on|participated in)\b",
    re.IGNORECASE,
)


def validate_pdf_readability(pdf_path: Path | None, pdf_text: str = "") -> dict[str, Any]:
    """Valida legibilidade real do texto extraído do PDF (ordem de leitura, contato, datas e ausência de corrupção)."""
    text = (pdf_text or "").strip()
    pages = 0
    if not text and pdf_path and pdf_path.exists():
        try:
            reader = PdfReader(str(pdf_path))
            pages = len(reader.pages)
            text = "\n".join((p.extract_text() or "") for p in reader.pages).strip()
        except Exception as exc:
            return {
                "readable": False,
                "pages": 0,
                "char_count": 0,
                "has_email": False,
                "has_dates": False,
                "has_corrupted_glyphs": True,
                "section_order_ok": False,
                "issues": [f"Falha ao extrair texto do PDF: {exc}"],
            }

    issues: list[str] = []
    char_count = len(text)
    has_email = bool(re.search(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", text, re.IGNORECASE))
    has_dates = bool(re.search(r"\b20\d{2}\b", text))
    has_corrupted = ("\ufffd" in text) or bool(re.search(r"\(cid:\d+\)", text))

    text_low = text.lower()
    exp_idx = min(
        [i for i in (text_low.find("experiência"), text_low.find("experiencia"), text_low.find("experience")) if i >= 0],
        default=-1,
    )
    edu_idx = min(
        [i for i in (text_low.find("formação"), text_low.find("formacao"), text_low.find("education")) if i >= 0],
        default=-1,
    )
    # Ordem esperada: cabeçalho no topo, experiência antes de formação (quando ambos existem)
    section_order_ok = True
    if char_count < 400:
        issues.append(f"Texto extraído muito curto ({char_count} chars); risco de PDF rasterizado ou fonte bloqueada.")
    if not has_email:
        issues.append("E-mail de contato não encontrado no texto extraído do PDF.")
    if not has_dates:
        issues.append("Nenhuma data (ano) encontrada no texto extraído do PDF.")
    if has_corrupted:
        issues.append("Caracteres corrompidos/CID detectados na extração do PDF.")
    if exp_idx >= 0 and edu_idx >= 0 and edu_idx < exp_idx:
        # Só alerta se formação aparecer antes de experiência em perfil experiente
        section_order_ok = False
        issues.append("Ordem de leitura incomum: Formação aparece antes de Experiência no texto extraído.")

    readable = (char_count >= 400) and has_email and has_dates and not has_corrupted
    return {
        "readable": readable,
        "pages": pages,
        "char_count": char_count,
        "has_email": has_email,
        "has_dates": has_dates,
        "has_corrupted_glyphs": has_corrupted,
        "section_order_ok": section_order_ok,
        "issues": issues,
    }


def audit_bullets_activity_vs_effect(html_text: str) -> dict[str, Any]:
    """Classifica bullets pela matriz Atividade -> Entrega -> Efeito."""
    raw_bullets = re.findall(r"<li>(.*?)</li>", html_text or "", flags=re.DOTALL | re.IGNORECASE)
    effect_count = 0
    delivery_count = 0
    activity_only: list[str] = []

    for raw in raw_bullets:
        clean = re.sub(r"<[^>]+>", "", raw).strip()
        if not clean:
            continue
        low = clean.lower()
        has_metric = bool(re.search(r"\d+(?:[.,]\d+)?\s*(?:%|h|x|k|m|mil|anos|meses|\+)|r\$|us\$|\b\d{2,}\b", low))
        if has_metric:
            effect_count += 1
        elif DELIVERY_VERBS_RE.search(clean) and not ACTIVITY_ONLY_RE.search(clean):
            delivery_count += 1
        else:
            activity_only.append(clean[:120])

    total = len(raw_bullets)
    effect_pct = round((effect_count / total) * 100.0, 1) if total else 0.0
    delivery_or_effect_pct = round(((effect_count + delivery_count) / total) * 100.0, 1) if total else 0.0
    return {
        "total_bullets": total,
        "effect_count": effect_count,
        "delivery_count": delivery_count,
        "activity_only_count": len(activity_only),
        "effect_pct": effect_pct,
        "delivery_or_effect_pct": delivery_or_effect_pct,
        "activity_only_samples": activity_only[:3],
    }


def _has_kw(text: str, term: str) -> bool:
    t = (term or "").lower().strip()
    if not t:
        return False
    return re.search(rf"(?<![a-zà-ÿ0-9]){re.escape(t)}(?![a-zà-ÿ0-9])", text) is not None


def extract_job_keywords(title: str, description: str, track: str, max_keywords: int = 16) -> list[str]:
    """Extrai keywords ATS reais presentes no título e na descrição de uma vaga específica."""
    title_low = (title or "").lower()
    desc_low = (description or "").lower()
    full_low = f"{title_low} {desc_low}"

    # Vocabulário priorizado: trilha principal primeiro, depois demais trilhas
    seen: set[str] = set()
    vocab: list[str] = []
    for kw in TRACK_ATS_VOCAB.get(track, []):
        k = kw.lower().strip()
        if k not in seen:
            seen.add(k)
            vocab.append(k)
    for tr, kws in TRACK_ATS_VOCAB.items():
        if tr == track:
            continue
        for kw in kws:
            k = kw.lower().strip()
            if k not in seen:
                seen.add(k)
                vocab.append(k)

    scored: list[tuple[int, int, str]] = []
    for kw in vocab:
        in_title = 1 if _has_kw(title_low, kw) else 0
        hits = len(re.findall(rf"(?<![a-zà-ÿ0-9]){re.escape(kw)}(?![a-zà-ÿ0-9])", full_low))
        if hits > 0:
            scored.append((in_title, hits, kw))

    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    return [kw for _, _, kw in scored[:max_keywords]]


def score_resume_for_job(
    html_text: str,
    pdf_path: Path | None,
    job: dict[str, Any],
    track: str,
    lang: str,
) -> dict[str, Any]:
    """Avalia deterministicamente um CV gerado contra uma vaga específica (0-100)."""
    pages = 0
    pdf_text = ""
    if pdf_path and pdf_path.exists():
        try:
            reader = PdfReader(str(pdf_path))
            pages = len(reader.pages)
            pdf_text = "\n".join((p.extract_text() or "") for p in reader.pages)
        except Exception:
            pass

    # Fallback para texto limpo do HTML caso o PDF não tenha sido renderizado
    plain_text = pdf_text.strip() or re.sub(r"<[^>]+>", " ", html_text)
    text_low = plain_text.lower()

    jd_keywords = extract_job_keywords(
        job.get("title") or "",
        job.get("description") or "",
        track,
        max_keywords=16,
    )
    covered = [kw for kw in jd_keywords if _has_kw(text_low, kw)]
    missing = [kw for kw in jd_keywords if not _has_kw(text_low, kw)]
    coverage_pct = round((len(covered) / len(jd_keywords)) * 100.0, 1) if jd_keywords else 100.0

    bullets = re.findall(r"<li>(.*?)</li>", html_text, flags=re.DOTALL | re.IGNORECASE)
    metric_bullets = sum(
        1
        for b in bullets
        if re.search(r"\d+(?:[.,]\d+)?\s*(?:%|h|x|k|m|mil|anos|meses|\+)|r\$|us\$|\b\d{2,}\b", b.lower())
    )
    metrics_pct = round((metric_bullets / len(bullets)) * 100.0, 1) if bullets else 0.0

    skill_rows = re.findall(r"<span class=\"skill-label\">.*?</span>\s*(.*?)</div>", html_text, flags=re.DOTALL)
    all_skills: list[str] = []
    for row in skill_rows:
        for item in row.split(","):
            clean = item.strip().lower()
            if clean:
                all_skills.append(clean)
    dup_skills = [s for s, c in Counter(all_skills).items() if c > 1]

    pt_leaks = [m for m in PT_LEAK_MARKERS if m in text_low] if lang == "en" else []

    one_page_ok = (pages == 1) if pages > 0 else True
    pdf_readability = (
        validate_pdf_readability(pdf_path, pdf_text=pdf_text)
        if (pdf_path and pdf_path.exists())
        else {
            "readable": True,
            "pages": pages,
            "char_count": len(plain_text),
            "has_email": "@" in plain_text,
            "has_dates": bool(re.search(r"\b20\d{2}\b", plain_text)),
            "has_corrupted_glyphs": False,
            "section_order_ok": True,
            "issues": [],
        }
    )
    bullet_matrix = audit_bullets_activity_vs_effect(html_text)

    checks = {
        "single_column": True,
        "one_page_fit": one_page_ok,
        "pdf_readable": bool(pdf_readability["readable"]),
        "quantified_bullets": metrics_pct >= 60.0,
        "no_duplicate_skills": len(dup_skills) == 0,
        "language_purity": len(pt_leaks) == 0,
        "jd_keyword_coverage": coverage_pct >= 60.0,
    }

    # Nota 1: Qualidade do Documento (0-100) — independente da vaga específica
    doc_quality = 0.0
    doc_quality += 15.0 if checks["single_column"] else 0.0
    doc_quality += 20.0 if one_page_ok else (8.0 if pages == 2 else 0.0)
    doc_quality += 15.0 if checks["pdf_readable"] else 0.0
    doc_quality += min(25.0, (metrics_pct / 60.0) * 20.0 + (bullet_matrix["delivery_or_effect_pct"] / 100.0) * 5.0)
    doc_quality += 10.0 if checks["no_duplicate_skills"] else max(0.0, 10.0 - len(dup_skills) * 4.0)
    doc_quality += 15.0 if checks["language_purity"] else 0.0
    doc_quality_score = round(min(100.0, doc_quality), 1)

    # Nota 2: Compatibilidade com a Vaga (0-100)
    job_fit_score = round(min(100.0, (coverage_pct / 75.0) * 100.0), 1) if jd_keywords else 100.0

    # Score ATS combinado (mantém compatibilidade retroativa)
    score = round(min(100.0, doc_quality_score * 0.72 + job_fit_score * 0.28), 1)

    recommendations: list[str] = []
    if pages > 1:
        recommendations.append(f"PDF gerou {pages} páginas; compactar bullets/projetos para fechar em 1 página A4.")
    for pdf_issue in pdf_readability.get("issues", []):
        recommendations.append(f"[PDF] {pdf_issue}")
    if missing:
        recommendations.append(f"Keywords da vaga ausentes no CV: {', '.join(missing[:8])}.")
    if metrics_pct < 60.0:
        recommendations.append(f"Densidade de métricas em {metrics_pct:.0f}% (meta >= 60%).")
    if bullet_matrix["activity_only_count"] > 0:
        recommendations.append(
            f"{bullet_matrix['activity_only_count']} bullet(s) descrevem apenas atividade/cargo; reformule com entrega concreta ou escopo/efeito verificável."
        )
    if dup_skills:
        recommendations.append(f"Skills duplicadas: {', '.join(dup_skills)}.")
    if pt_leaks:
        recommendations.append(f"Vazamento de português no CV EN: {', '.join(pt_leaks)}.")

    passed = (
        score >= 85.0
        and one_page_ok
        and checks["pdf_readable"]
        and len(pt_leaks) == 0
        and len(dup_skills) == 0
    )

    return {
        "ats_score": score,
        "doc_quality_score": doc_quality_score,
        "job_fit_score": job_fit_score,
        "passed": passed,
        "pages": pages,
        "pdf_readability": pdf_readability,
        "bullet_matrix": bullet_matrix,
        "jd_keywords": jd_keywords,
        "covered_keywords": covered,
        "missing_keywords": missing,
        "jd_coverage_pct": coverage_pct,
        "metrics_pct": metrics_pct,
        "duplicate_skills": dup_skills,
        "pt_leaks": pt_leaks,
        "checks": checks,
        "recommendations": recommendations,
    }


def _extract_market_keywords(jobs: list[dict[str, Any]], track: str) -> list[dict[str, Any]]:
    """Extrai as keywords mais pedidas nas vagas reais do banco para uma trilha."""
    vocab = TRACK_ATS_VOCAB.get(track, [])
    track_jobs = [
        j for j in jobs
        if detect_track(j.get("title") or "", j.get("description") or "") == track
        and len((j.get("description") or "").strip()) >= 200
    ]
    if not track_jobs:
        return []

    counts: Counter[str] = Counter()
    for j in track_jobs:
        txt = f"{j.get('title', '')} {j.get('description', '')}".lower()
        for kw in vocab:
            if _has_kw(txt, kw):
                counts[kw] += 1

    total = len(track_jobs)
    return [
        {
            "keyword": kw,
            "count": cnt,
            "pct": round((cnt / total) * 100.0, 1),
            "sample_jobs": total,
        }
        for kw, cnt in counts.most_common(15)
    ]


def build_market_skills_radar(
    jobs: list[dict[str, Any]],
    master: dict[str, Any] | None = None,
    track: str = "ai_agents",
) -> dict[str, Any]:
    """Gera radar das skills mais pedidas nas vagas reais do banco vs. o que já consta no perfil."""
    market_kws = _extract_market_keywords(jobs, track)
    master_blob = json.dumps(master or {}, ensure_ascii=False).lower()

    present: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for item in market_kws:
        kw = item["keyword"]
        if _has_kw(master_blob, kw):
            present.append({**item, "in_profile": True})
        else:
            missing.append({**item, "in_profile": False})

    return {
        "track": track,
        "sample_jobs": market_kws[0]["sample_jobs"] if market_kws else 0,
        "present_in_profile": present,
        "missing_from_profile": missing,
    }


def _audit_track(
    master: dict[str, Any],
    jobs: list[dict[str, Any]],
    track: str,
    lang: str,
) -> dict[str, Any]:
    """Roda auditoria completa de ATS para uma trilha específica gerando um PDF de teste em scratch."""
    market_kws = _extract_market_keywords(jobs, track)
    top_market_terms = [m["keyword"] for m in market_kws[:12]]

    # Simula vaga representativa da trilha usando as top keywords reais coletadas
    sample_job = {
        "title": {
            "ai_agents": "AI Engineer - Agents & LLMs",
            "data_analytics_pm": "Analytics Engineer & Data Project Manager",
            "chemical_process_env": "Engenheiro Químico - Processos e Meio Ambiente",
            "oil_and_gas": "Especialista em Dados, Processos & Transformação Digital (Óleo & Gás)",
        }[track],
        "company": "_ATS_AUDIT_",
        "location": "Remoto" if track not in ("chemical_process_env", "oil_and_gas") else "Rio de Janeiro, RJ",
        "country": "Internacional" if lang == "en" else "Brasil",
        "description": " ".join(top_market_terms),
    }

    kit = generate_tailored_kit(sample_job, force_lang=lang, force_track=track, run_ats_loop=False)
    html_path = Path(kit["html_path"])
    pdf_path = Path(kit["pdf_path"])
    html_text = html_path.read_text(encoding="utf-8", errors="ignore")

    # Extrai texto e contagem de páginas reais do PDF gerado
    pages = 0
    pdf_text = ""
    if pdf_path.exists():
        try:
            reader = PdfReader(str(pdf_path))
            pages = len(reader.pages)
            pdf_text = "\n".join((p.extract_text() or "") for p in reader.pages)
        except Exception:
            pass

    # Limpa pasta temporária de auditoria para não poluir output/curriculos
    try:
        import shutil
        if html_path.parent.name.find("_ATS_AUDIT_") != -1:
            shutil.rmtree(html_path.parent, ignore_errors=True)
    except Exception:
        pass

    pdf_low = pdf_text.lower()

    # 1. Cobertura das keywords reais de mercado
    covered = [kw for kw in top_market_terms if _has_kw(pdf_low, kw)]
    missing = [m for m in market_kws[:12] if not _has_kw(pdf_low, m["keyword"])]
    coverage_pct = round((len(covered) / len(top_market_terms)) * 100.0, 1) if top_market_terms else 100.0

    # 2. Densidade de métricas nos bullets
    bullets = re.findall(r"<li>(.*?)</li>", html_text, flags=re.DOTALL | re.IGNORECASE)
    metric_bullets = sum(1 for b in bullets if re.search(r"\d+(?:[.,]\d+)?\s*(?:%|h|x|k|m|mil|anos|meses|\+)|r\$|us\$|\b\d{2,}\b", b.lower()))
    metrics_pct = round((metric_bullets / len(bullets)) * 100.0, 1) if bullets else 0.0

    # 3. Duplicação de skills nos grupos renderizados
    skill_rows = re.findall(r"<span class=\"skill-label\">.*?</span>\s*(.*?)</div>", html_text, flags=re.DOTALL)
    all_skills: list[str] = []
    for row in skill_rows:
        for item in row.split(","):
            clean = item.strip().lower()
            if clean:
                all_skills.append(clean)
    dup_skills = [s for s, c in Counter(all_skills).items() if c > 1]

    # 4. Pureza de idioma
    pt_leaks = [m for m in PT_LEAK_MARKERS if m in pdf_low] if lang == "en" else []

    # 5. Cálculo de Score ATS (0 - 100)
    checks = {
        "single_column": True,  # template HTML é coluna única limpa
        "one_page_fit": pages == 1,
        "quantified_bullets": metrics_pct >= 60.0,
        "no_duplicate_skills": len(dup_skills) == 0,
        "language_purity": len(pt_leaks) == 0,
        "keyword_coverage": coverage_pct >= 55.0,
    }

    score = 0.0
    score += 15.0 if checks["single_column"] else 0.0
    score += 20.0 if pages == 1 else (10.0 if pages == 2 else 0.0)
    score += min(20.0, (metrics_pct / 60.0) * 20.0)
    score += 10.0 if checks["no_duplicate_skills"] else max(0.0, 10.0 - len(dup_skills) * 4.0)
    score += 15.0 if checks["language_purity"] else 0.0
    score += min(20.0, (coverage_pct / 70.0) * 20.0)
    score = round(min(100.0, score), 1)

    recommendations: list[str] = []
    if pages > 1:
        recommendations.append(
            f"O PDF gerou {pages} páginas. Compacte margens/bullets ou reduza para 2–3 projetos na trilha '{track}' para fechar em 1 página A4."
        )
    if dup_skills:
        recommendations.append(
            f"Skills duplicadas entre grupos ({', '.join(dup_skills)}). Remova repetições em config/resume_master.json."
        )
    if pt_leaks:
        recommendations.append(
            f"Vazamento de português no currículo EN ({', '.join(pt_leaks)}). Traduza os itens em config/resume_master.json."
        )
    if metrics_pct < 60.0:
        recommendations.append(
            f"Apenas {metrics_pct:.0f}% dos bullets têm números/métricas. Reforce resultados quantificáveis (%, tempo, volume)."
        )
    if missing:
        top_miss = ", ".join(f"{m['keyword']} ({m['pct']:.0f}%)" for m in missing[:5])
        recommendations.append(
            f"Keywords frequentes nas vagas reais ausentes no currículo: {top_miss}. Se você domina alguma delas, adicione em resume_master.json."
        )

    return {
        "track": track,
        "lang": lang,
        "ats_score": score,
        "pages": pages,
        "metrics_pct": metrics_pct,
        "coverage_pct": coverage_pct,
        "covered_keywords": covered,
        "missing_keywords": missing[:8],
        "duplicate_skills": dup_skills,
        "pt_leaks": pt_leaks,
        "checks": checks,
        "recommendations": recommendations,
    }


def _maybe_fetch_llm_insights(track_audits: list[dict[str, Any]]) -> str | None:
    """Se GEMINI_API_KEY ou OPENAI_API_KEY estiver no .env, gera recomendações estratégicas extras."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not gemini_key and not openai_key:
        return None

    compact = [
        {
            "track": t["track"],
            "ats_score": t["ats_score"],
            "pages": t["pages"],
            "coverage_pct": t["coverage_pct"],
            "missing": [m["keyword"] for m in t["missing_keywords"][:6]],
            "dups": t["duplicate_skills"],
        }
        for t in track_audits
    ]
    prompt = (
        "Você é um especialista em sistemas ATS (Gupy, Greenhouse, Ashby, Workday, LinkedIn). "
        "Analise o resultado da auditoria abaixo do gerador de currículos do candidato e dê 3 ações práticas e diretas "
        "para aumentar a taxa de aprovação em triagens ATS (em português, máx. 6 linhas):\n"
        + json.dumps(compact, ensure_ascii=False)
    )
    try:
        if gemini_key:
            model = os.getenv("LLM_MODEL", "").strip() or "gemini-2.5-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
            resp = requests.post(
                url,
                json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.3}},
                timeout=25,
            )
            resp.raise_for_status()
            return resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        else:
            model = os.getenv("LLM_MODEL", "").strip() or "gpt-4o-mini"
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
                json={"model": model, "temperature": 0.3, "messages": [{"role": "user", "content": prompt}]},
                timeout=25,
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"].strip()
    except Exception:
        return None


def run_ats_audit() -> dict[str, Any]:
    """Executa o Agente 4 (Auditor & Pesquisador ATS) contra as vagas reais do banco e salva relatório."""
    db = JobDatabase(BASE_DIR / "data" / "jobs.db")
    jobs = db.get_recent_jobs(limit=300, min_score=45.0)
    master = json.loads((BASE_DIR / "config" / "resume_master.json").read_text(encoding="utf-8"))

    targets = [
        ("ai_agents", "en"),
        ("ai_agents", "pt"),
        ("data_analytics_pm", "pt"),
        ("chemical_process_env", "pt"),
    ]
    audits = [_audit_track(master, jobs, track, lang) for track, lang in targets]
    avg_score = round(sum(a["ats_score"] for a in audits) / len(audits), 1) if audits else 0.0
    llm_advice = _maybe_fetch_llm_insights(audits)

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "jobs_analyzed": len(jobs),
        "overall_ats_score": avg_score,
        "best_practices": ATS_BEST_PRACTICES,
        "tracks": audits,
        "llm_advice": llm_advice,
    }

    out_json = BASE_DIR / "data" / "ats_audit_latest.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def load_latest_audit() -> dict[str, Any] | None:
    p = BASE_DIR / "data" / "ats_audit_latest.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Agente 4 - Pesquisador & Auditor ATS de Currículos")
    parser.parse_args()

    print("[...] Agente 4 analisando vagas reais do banco + testando PDFs ATS de cada trilha...")
    rep = run_ats_audit()
    print(f"\n=== AUDITORIA ATS (Agente 4) · Score Geral: {rep['overall_ats_score']}/100 ===")
    print(f"Vagas analisadas: {rep['jobs_analyzed']}")
    for t in rep["tracks"]:
        print(
            f"\n[{t['track']} · {t['lang'].upper()}] Score ATS: {t['ats_score']}/100 | "
            f"Páginas: {t['pages']} | Cobertura keywords: {t['coverage_pct']}% | Métricas: {t['metrics_pct']}%"
        )
        for rec in t["recommendations"]:
            print(f"  - {rec}")
    print(f"\n[OK] Relatório salvo em: {BASE_DIR / 'data' / 'ats_audit_latest.json'}")


if __name__ == "__main__":
    main()
