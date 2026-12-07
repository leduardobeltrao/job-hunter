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


def _has_kw(text: str, term: str) -> bool:
    t = (term or "").lower().strip()
    if not t:
        return False
    return re.search(rf"(?<![a-zà-ÿ0-9]){re.escape(t)}(?![a-zà-ÿ0-9])", text) is not None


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
        }[track],
        "company": "_ATS_AUDIT_",
        "location": "Remoto" if track != "chemical_process_env" else "Rio de Janeiro, RJ",
        "country": "Internacional" if lang == "en" else "Brasil",
        "description": " ".join(top_market_terms),
    }

    kit = generate_tailored_kit(sample_job, force_lang=lang, force_track=track)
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
