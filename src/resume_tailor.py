from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from jinja2 import Template


BASE_DIR = Path(__file__).resolve().parent.parent


RESUME_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="{{ 'en' if lang == 'en' else 'pt-BR' }}">
<head>
  <meta charset="UTF-8" />
  <title>{{ contact.name }}</title>
  <style>
    @page {
      size: A4;
      margin: 9mm 11mm 9mm 11mm;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: 'Segoe UI', Calibri, Arial, sans-serif;
      color: #1f2937;
      font-size: 8.5pt;
      line-height: 1.24;
    }
    .header {
      text-align: center;
      margin-bottom: 5px;
    }
    .header h1 {
      margin: 0 0 1px 0;
      font-size: 14.2pt;
      font-weight: 700;
      color: #1b365d;
      letter-spacing: 0.03em;
    }
    .target-role {
      font-size: 9.2pt;
      font-weight: 600;
      color: #334155;
      margin: 0 0 2px 0;
    }
    .contact-line {
      font-size: 8.1pt;
      color: #4b5563;
    }
    .section {
      margin-top: 6px;
    }
    .section-title {
      font-size: 8.8pt;
      font-weight: 700;
      color: #1b365d;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      border-bottom: 1px solid #cbd5e1;
      padding-bottom: 1.5px;
      margin: 0 0 3.5px 0;
    }
    .summary {
      margin: 0;
      text-align: justify;
    }
    .skill-row {
      margin: 1.5px 0;
    }
    .skill-label {
      font-weight: 700;
      color: #111827;
    }
    .exp-item {
      margin-bottom: 4.5px;
      page-break-inside: avoid;
    }
    .exp-header {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 10px;
    }
    .exp-role {
      font-weight: 700;
      color: #1b365d;
      font-size: 8.7pt;
    }
    .exp-company {
      font-weight: 700;
      color: #111827;
    }
    .exp-period {
      font-style: italic;
      color: #4b5563;
      font-size: 8.1pt;
      white-space: nowrap;
    }
    ul {
      margin: 2px 0 0 0;
      padding-left: 14px;
    }
    li {
      margin-bottom: 1.5px;
      text-align: justify;
    }
    .proj-item {
      margin-bottom: 3px;
      page-break-inside: avoid;
    }
    .proj-title {
      font-weight: 700;
      color: #1b365d;
    }
    .edu-row {
      display: flex;
      justify-content: space-between;
      margin-bottom: 2px;
    }
    .edu-degree {
      font-weight: 700;
      color: #111827;
    }
    .edu-meta {
      color: #4b5563;
      font-size: 8.2pt;
    }
    .certs-inline {
      margin: 0;
      color: #1f2937;
    }
  </style>
</head>
<body>
  <div class="header">
    <h1>{{ contact.name }}</h1>
    {% if target_role %}
    <div class="target-role">{{ target_role }}</div>
    {% endif %}
    <div class="contact-line">
      {{ contact.location }} &nbsp;|&nbsp; {{ contact.phone }} &nbsp;|&nbsp; {{ contact.email }} &nbsp;|&nbsp; {{ contact.linkedin }}
    </div>
  </div>

  <div class="section">
    <h2 class="section-title">{{ labels.summary }}</h2>
    <p class="summary">{{ summary }}</p>
  </div>

  <div class="section">
    <h2 class="section-title">{{ labels.skills }}</h2>
    {% for sg in skill_groups %}
    <div class="skill-row">
      <span class="skill-label">{{ sg.label }}:</span> {{ sg['items'] | join(', ') }}
    </div>
    {% endfor %}
  </div>

  <div class="section">
    <h2 class="section-title">{{ labels.experience }}</h2>
    {% for exp in experiences %}
    <div class="exp-item">
      <div class="exp-header">
        <div>
          <span class="exp-company">{{ exp.company }}</span> · <span class="exp-role">{{ exp.role }}</span>
        </div>
        <div class="exp-period">{{ exp.period }}</div>
      </div>
      <ul>
        {% for b in exp.bullets %}
        <li>{{ b }}</li>
        {% endfor %}
      </ul>
    </div>
    {% endfor %}
  </div>

  <div class="section">
    <h2 class="section-title">{{ labels.projects }}</h2>
    {% for p in projects %}
    <div class="proj-item">
      <span class="proj-title">{{ p.title }}</span> — {{ p.desc }}
    </div>
    {% endfor %}
  </div>

  <div class="section">
    <h2 class="section-title">{{ labels.education }}</h2>
    {% for ed in education %}
    <div class="edu-row">
      <span class="edu-degree">{{ ed.degree }}</span>
      <span class="edu-meta">{{ ed.school }} · {{ ed.year }}</span>
    </div>
    {% endfor %}
  </div>

  <div class="section">
    <h2 class="section-title">{{ labels.certifications }}</h2>
    <p class="certs-inline">{{ certifications | join(' &nbsp;·&nbsp; ') }}</p>
  </div>
</body>
</html>
"""


def _slugify(text: str, max_len: int = 36) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "_", (text or "").strip())
    return clean.strip("_")[:max_len] or "vaga"


def _find_chrome() -> Path | None:
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def _has_kw(text: str, term: str) -> bool:
    t = (term or "").lower().strip()
    if not t:
        return False
    if " " not in t and all(ch.isalnum() or ch in "+#.-" for ch in t):
        return re.search(rf"(?<![a-zà-ÿ0-9]){re.escape(t)}(?![a-zà-ÿ0-9])", text) is not None
    return re.search(rf"(?<![a-zà-ÿ0-9]){re.escape(t)}(?![a-zà-ÿ0-9])", text) is not None


def detect_language(title: str, description: str, country: str = "") -> str:
    text = f"{title} {description[:1500]}".lower()
    pt_words = ("vaga", "experiência", "experiencia", "requisitos", "engenharia", "dados", "remoto", "atuação", "empresa", "conhecimento", "formação", "benefícios")
    en_words = ("experience", "requirements", "engineering", "responsibilities", "skills", "build", "remote", "team", "working", "strong", "qualifications", "benefits")
    pt_hits = sum(1 for w in pt_words if _has_kw(text, w))
    en_hits = sum(1 for w in en_words if _has_kw(text, w))
    if en_hits >= pt_hits + 1 and en_hits >= 2:
        return "en"
    if pt_hits >= en_hits + 1:
        return "pt"
    return "en" if (country or "").lower() == "internacional" else "pt"


def detect_track(title: str, description: str, company: str = "") -> str:
    title_low = (title or "").lower()
    company_low = (company or "").lower()
    text = f"{title_low} {title_low} {company_low} {(description or '')[:2000].lower()}"
    scores = {
        "ai_agents": 0,
        "data_analytics_pm": 0,
        "chemical_process_env": 0,
        "oil_and_gas": 0,
    }
    ai_kws = (
        "ai agent", "agentes de ia", "llm", "llms", "genai", "gen ai", "generative ai",
        "ia generativa", "ai engineer", "engenheiro de ia", "inteligência artificial",
        "inteligencia artificial", "langchain", "langgraph", "rag", "prompt engineering",
        "multiagente", "multi-agent", "ai automation", "automação e ia", "openai",
        "anthropic", "agentic",
    )
    data_kws = (
        "analytics engineer", "data scientist", "cientista de dados", "data engineer",
        "engenheiro de dados", "power bi", "business intelligence", "project manager",
        "product manager", "gerente de projetos", "pmo", "dashboard", "sql", "finops", "revops",
    )
    chem_kws = (
        "engenheiro químico", "engenheiro quimico", "engenharia química", "chemical engineer",
        "engenheiro de processos", "process engineer", "ambiental", "licenciamento",
        "efluentes", "água purificada", "osmose reversa", "utilidades", "lean six sigma",
        "green belt", "iso 14001", "iso 9001", "planta industrial", "manufatura",
        "meio ambiente", "sgi", "melhoria contínua", "melhoria continua",
    )
    og_companies = (
        "prio", "petrorio", "equinor", "shell", "totalenergies", "petrobras", "modec",
        "sbm offshore", "slb", "schlumberger", "baker hughes", "halliburton", "technipfmc",
        "subsea7", "subsea 7", "brava energia", "petroreconcavo", "vibra", "raízen", "raizen",
        "chevron", "exxonmobil", "exxon", "karoon", "galp", "bw energy", "bw offshore",
        "yinson", "saipem", "aker solutions", "weatherford", "championx", "trident energy",
        "ipiranga", "ultrapar",
    )
    og_kws = (
        "oil & gas", "oil and gas", "óleo e gás", "oleo e gas", "petróleo", "petroleo",
        "offshore", "upstream", "downstream", "midstream", "fpso", "subsea", "refinaria",
        "sgso", "anp", "nr-37", "água produzida", "agua produzida", "bacia de campos",
        "bacia de santos", "pi system", "osisoft", "aveva", "spotfire", "hysys",
        "asset economics", "portfolio economics", "descarbonização", "descarbonizacao",
    )

    for c in og_companies:
        if _has_kw(company_low, c):
            scores["oil_and_gas"] += 8
    for k in og_kws:
        if _has_kw(text, k):
            scores["oil_and_gas"] += 4 if _has_kw(title_low, k) else 2
    for k in ai_kws:
        if _has_kw(text, k):
            scores["ai_agents"] += 3 if _has_kw(title_low, k) else 1
    for k in data_kws:
        if _has_kw(text, k):
            scores["data_analytics_pm"] += 3 if _has_kw(title_low, k) else 1
    for k in chem_kws:
        if _has_kw(text, k):
            scores["chemical_process_env"] += 4 if _has_kw(title_low, k) else 2

    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] > 0 else "ai_agents"


def _maybe_polish_with_llm(
    job: dict[str, Any],
    base_summary: str,
    base_dm: str,
    lang: str,
    portfolio_text: str,
) -> tuple[str, str]:
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not gemini_key and not openai_key:
        return base_summary, base_dm

    lang_name = "English" if lang == "en" else "Português do Brasil"
    prompt = (
        f"Você é um especialista em recrutamento e ATS escrevendo em {lang_name}.\n"
        "REGRAS ESTRITAS: NUNCA invente experiências, empresas, cargos ou números. Use APENAS fatos reais do resumo e portfólio abaixo.\n\n"
        f"VAGA: {job.get('title')} na {job.get('company')} ({job.get('location')})\n"
        f"DESCRIÇÃO DA VAGA:\n{(job.get('description') or '')[:2200]}\n\n"
        f"RESUMO BASE DO CANDIDATO:\n{base_summary}\n\n"
        f"PORTFÓLIO REAL:\n{portfolio_text[:2500]}\n\n"
        "Retorne APENAS um JSON válido:\n"
        '{"summary": "Resumo profissional de 3-4 linhas sob medida para a vaga com palavras-chave do ATS", '
        '"linkedin_dm": "Mensagem curta (3-4 linhas) natural e direta para enviar ao recrutador/gestor no LinkedIn"}'
    )
    try:
        if gemini_key:
            model = os.getenv("LLM_MODEL", "").strip() or "gemini-2.5-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
            resp = requests.post(
                url,
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.25},
                },
                timeout=30,
            )
            resp.raise_for_status()
            text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        else:
            model = os.getenv("LLM_MODEL", "").strip() or "gpt-4o-mini"
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
                json={"model": model, "temperature": 0.25, "messages": [{"role": "user", "content": prompt}]},
                timeout=30,
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"]

        cleaned = re.sub(r"^```json\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
        data = json.loads(cleaned)
        return (data.get("summary") or base_summary).strip(), (data.get("linkedin_dm") or base_dm).strip()
    except Exception:
        return base_summary, base_dm


def _maybe_optimize_with_llm_from_ats(
    job: dict[str, Any],
    summary: str,
    experiences: list[dict[str, Any]],
    ats_report: dict[str, Any],
    master: dict[str, Any],
    lang: str,
    portfolio_text: str,
) -> tuple[str, list[dict[str, Any]]] | None:
    """Loop ATS + LLM grounded em evidências: refina summary e bullets da exp. principal sem inventar fatos."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not gemini_key and not openai_key:
        return None

    missing = ats_report.get("missing_keywords") or []
    metrics_low = (ats_report.get("metrics_pct") or 100.0) < 60.0
    if not missing and not metrics_low:
        return None

    # Filtra apenas missing_keywords que tenham alguma evidência real no master/portfólio
    evidence_corpus = (json.dumps(master, ensure_ascii=False) + "\n" + portfolio_text).lower()
    grounded_missing = [kw for kw in missing if kw.lower() in evidence_corpus]
    if not grounded_missing and not metrics_low:
        return None

    top_exp = experiences[0] if experiences else None
    top_bullets = list(top_exp.get("bullets") or []) if top_exp else []
    lang_label = "English" if lang == "en" else "Portuguese (Brazil)"

    prompt = (
        f"You are an ATS resume optimization specialist writing strictly in {lang_label}.\n"
        "Your job is to improve the candidate's ATS score for this specific job WITHOUT inventing any fake experience, tool, or metric.\n"
        f"Job: {job.get('title')} at {job.get('company')}\n"
        f"Current ATS Score: {ats_report.get('ats_score')}/100 | Coverage: {ats_report.get('jd_coverage_pct')}%\n"
        f"Missing JD keywords that ARE supported by candidate's real background: {', '.join(grounded_missing[:8]) or 'none'}\n"
        f"Current metrics density: {ats_report.get('metrics_pct')}% (target >= 60%)\n\n"
        f"Current summary:\n{summary}\n\n"
        f"Current top experience bullets ({top_exp.get('role') if top_exp else ''} at {top_exp.get('company') if top_exp else ''}):\n"
        f"{json.dumps(top_bullets, ensure_ascii=False)}\n\n"
        "RULES:\n"
        "1. Only weave in keywords from the grounded missing list above where truthfully applicable.\n"
        "2. Keep summary concise (max 3 lines) and keep exact same number of bullets, concise enough to stay within 1 A4 page.\n"
        "3. Preserve all real numbers/metrics (13 AI agents, 1,571 commits, +15% reverse osmosis, 27 projects, etc.).\n"
        "4. Return STRICT JSON: {\"summary\": \"...\", \"top_bullets\": [\"...\", ...]}"
    )

    try:
        if gemini_key:
            model = os.getenv("LLM_MODEL", "").strip() or "gemini-2.5-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
            resp = requests.post(
                url,
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                },
                timeout=30,
            )
            resp.raise_for_status()
            text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        else:
            model = os.getenv("LLM_MODEL", "").strip() or "gpt-4o-mini"
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
                json={"model": model, "temperature": 0.2, "messages": [{"role": "user", "content": prompt}]},
                timeout=30,
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"]

        cleaned = re.sub(r"^```json\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
        data = json.loads(cleaned)
        new_summary = (data.get("summary") or summary).strip()
        new_exps = [dict(e, bullets=list(e["bullets"])) for e in experiences]
        cand_bullets = data.get("top_bullets")
        if new_exps and isinstance(cand_bullets, list) and len(cand_bullets) == len(top_bullets):
            cleaned_bullets = [str(b).strip() for b in cand_bullets if str(b).strip()]
            if len(cleaned_bullets) == len(top_bullets):
                new_exps[0]["bullets"] = cleaned_bullets
        return new_summary, new_exps
    except Exception:
        return None


def _clean_title_for_dm(title: str) -> str:
    t = (title or "vaga").strip()
    t = re.sub(r"\s*\([^)]*(?:vaga|pcd|defici[eê]ncia|afirmativa|ref#)[^)]*\)", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*\|\s*REF#\S+", "", t, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", t).strip() or "vaga"


def _build_default_dm(job: dict[str, Any], track: str, lang: str) -> str:
    company = job.get("company") or "empresa"
    title = _clean_title_for_dm(job.get("title") or "vaga")
    if lang == "en":
        if track == "ai_agents":
            return (
                f"Hi! I just applied for the {title} role at {company}. "
                "I'm currently leading a production fleet of 13 AI agents (1,571 commits in 6 months) "
                "combining multimodal WhatsApp automation, weekly EVALs, and deterministic SQL/PostGIS + LLM pipelines. "
                "Would love to connect and share how that maps to what your team is building!"
            )
        if track == "chemical_process_env":
            return (
                f"Hi! I just applied for the {title} position at {company}. "
                "I'm a Chemical Engineer (UFRRJ) with Lean Six Sigma Green Belt, process/utilities experience at P&G (+15% reverse osmosis efficiency), "
                "environmental licensing at INEA, and strong Python/Power BI skills. Would love to connect!"
            )
        if track == "oil_and_gas":
            return (
                f"Hi! I just applied for the {title} role at {company}. "
                "I'm a Chemical Engineer (UFRRJ) with a Post-Grad in Data Science (PUC Minas), industrial process & utilities experience at P&G (+15% RO efficiency), "
                "environmental licensing at INEA, and hands-on production delivery in Python, SQL, Power BI, financial modeling, and AI automation. Would love to connect!"
            )
        return (
            f"Hi! I just applied for the {title} role at {company}. "
            "I combine a Chemical Engineering + Data Science background with hands-on experience leading analytics, financial modeling (27 projects), "
            "and production AI automation using Python, SQL, Power BI, and AWS. Would love to connect!"
        )
    else:
        if track == "ai_agents":
            return (
                f"Olá! Acabei de me candidatar para a vaga de {title} na {company}. "
                "Hoje lidero um ecossistema de 13 agentes de IA em produção (1.571 commits em 6 meses) com WhatsApp multimodal, "
                "EVALs semanais e arquitetura híbrida (SQL/PostGIS + LLM). "
                "Adoraria me conectar e trocar uma ideia rápida sobre como posso contribuir com o time!"
            )
        if track == "chemical_process_env":
            return (
                f"Olá! Acabei de me candidatar para a vaga de {title} na {company}. "
                "Sou Engenheiro Químico (UFRRJ), Green Belt Lean Six Sigma e Auditor SGI, com experiência em processos/utilidades na P&G "
                "(+15% de eficiência em osmose reversa) e licenciamento industrial no INEA, além de forte base em Power BI e Python. "
                "Fico à disposição para conversarmos!"
            )
        if track == "oil_and_gas":
            return (
                f"Olá! Acabei de me candidatar para a vaga de {title} na {company}. "
                "Sou Engenheiro Químico (UFRRJ) com pós em Ciência de Dados (PUC Minas), experiência industrial na P&G (+15% em osmose reversa) e licenciamento no INEA, "
                "aliada à entrega em produção de Dados, Power BI, Python, SQL, modelagem financeira e automação com IA. Adoraria me conectar e trocar uma ideia!"
            )
        return (
            f"Olá! Acabei de me candidatar para a vaga de {title} na {company}. "
            "Atuei como Project Manager em Analytics/IA e hoje coordeno automações e agentes em produção usando Python, SQL, Power BI e AWS, "
            "com formação em Engenharia Química e pós em Ciência de Dados (PUC Minas). Adoraria me conectar!"
        )


def render_html_to_pdf(html_path: Path, pdf_path: Path) -> bool:
    chrome = _find_chrome()
    if not chrome:
        return False
    file_url = html_path.resolve().as_uri()
    cmd = [
        str(chrome),
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path.resolve()}",
        file_url,
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
    return res.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 1000


def generate_tailored_kit(
    job: dict[str, Any],
    force_lang: str | None = None,
    force_track: str | None = None,
    run_ats_loop: bool = True,
) -> dict[str, Any]:
    master = json.loads((BASE_DIR / "config" / "resume_master.json").read_text(encoding="utf-8"))
    portfolio_file = BASE_DIR / "config" / "portfolio_agentes.txt"
    portfolio_text = portfolio_file.read_text(encoding="utf-8", errors="ignore") if portfolio_file.exists() else ""

    title = job.get("title") or ""
    description = job.get("description") or ""
    country = job.get("country") or ""
    job_text_low = f"{title} {description}".lower()

    lang = force_lang if force_lang in ("pt", "en") else detect_language(title, description, country)
    track = force_track if force_track in ("ai_agents", "data_analytics_pm", "chemical_process_env", "oil_and_gas") else detect_track(title, description, job.get("company") or "")

    # 1. Resumo base + DM base (+ polimento LLM se houver chave no .env)
    base_summary = master["summaries"][track][lang]
    base_dm = _build_default_dm(job, track, lang)
    summary, linkedin_dm = _maybe_polish_with_llm(job, base_summary, base_dm, lang, portfolio_text)

    # 2. Competências ordenadas por relevância para a trilha + skills citadas na vaga primeiro (com idioma separado)
    def _item_matches_job(item: str) -> bool:
        if _has_kw(job_text_low, item):
            return True
        # Quebra skills compostas (ex: "AWS EKS (Kubernetes)", "REST / GraphQL APIs")
        for sub in re.split(r"[/&(),]", item):
            tok = sub.strip()
            if len(tok) >= 3 and tok.lower() not in ("apis", "systems", "integration", "management"):
                if _has_kw(job_text_low, tok):
                    return True
        return False

    def _get_group_items(sg: dict[str, Any]) -> list[str]:
        return sg.get(f"items_{lang}") or sg.get("items") or []

    def group_priority(sg: dict[str, Any]) -> tuple[int, int]:
        tracks = sg.get("tracks", [])
        idx = tracks.index(track) if track in tracks else 99
        hits = sum(1 for it in _get_group_items(sg) if _item_matches_job(it))
        return (idx, -hits)

    # Feedback loop: prioriza skills que já geraram avanço real (teste/entrevista/proposta) no jobs.db
    try:
        from .email_tracker import load_winning_keywords
        winning_kws = set(load_winning_keywords())
    except Exception:
        winning_kws = set()

    def _item_won_before(item: str) -> bool:
        if not winning_kws:
            return False
        it_low = item.lower()
        return any(w in it_low for w in winning_kws)

    # Filtra grupos irrelevantes (ex: oculta Engenharia Química em vagas puras de AI Agents)
    eligible_groups = [
        sg for sg in master["skill_groups"]
        if track in sg.get("tracks", []) or any(_item_matches_job(it) for it in _get_group_items(sg))
    ]
    ordered_groups = sorted(eligible_groups, key=group_priority)
    rendered_skill_groups = []
    matched_ats_keywords: list[str] = []
    winning_boosted_keywords: list[str] = []
    seen_skill_items: set[str] = set()
    for sg in ordered_groups:
        items_lang = _get_group_items(sg)
        items_sorted = sorted(
            items_lang,
            key=lambda it: (0 if _item_matches_job(it) else 1, 0 if _item_won_before(it) else 1),
        )
        deduped_items: list[str] = []
        for it in items_sorted:
            norm_it = it.strip().lower()
            if not norm_it or norm_it in seen_skill_items:
                continue
            seen_skill_items.add(norm_it)
            deduped_items.append(it)
            if _item_matches_job(it) and it not in matched_ats_keywords:
                matched_ats_keywords.append(it)
            if _item_won_before(it) and it not in winning_boosted_keywords:
                winning_boosted_keywords.append(it)
        if deduped_items:
            rendered_skill_groups.append(
                {
                    "label": sg[f"label_{lang}"],
                    "items": deduped_items,
                }
            )

    # 3. Experiências em ordem cronológica reversa (padrão ATS), filtrando/destacando bullets da trilha
    rendered_experiences = []
    for exp in master["experiences"]:
        bullets_raw = exp[f"bullets_{lang}"]
        # Mantém todos os bullets relevantes à trilha; sempre inclui pelo menos 1 bullet por cargo
        prioritized = sorted(
            bullets_raw,
            key=lambda b: (0 if track in b.get("tags", []) else 1),
        )
        # Compactação inteligente por trilha para garantir 1 página A4 cravada
        max_bullets = 3
        if track in ("chemical_process_env", "oil_and_gas") and exp["id"].startswith("seazone"):
            max_bullets = 2
        elif track in ("ai_agents", "data_analytics_pm") and exp["id"] in ("pg_intern", "inea"):
            max_bullets = 1
        elif track == "ai_agents" and exp["id"] == "pg_eng":
            max_bullets = 2
        elif track == "data_analytics_pm" and exp["id"] == "pg_eng":
            max_bullets = 2

        rendered_experiences.append(
            {
                "company": exp["company"],
                "role": exp[f"role_{lang}"],
                "period": exp[f"period_{lang}"],
                "bullets": [b["text"] for b in prioritized[:max_bullets]],
            }
        )

    # 4. Projetos de destaque: seleciona os 4 mais aderentes à trilha/vaga
    def proj_priority(p: dict[str, Any]) -> tuple[int, int]:
        in_track = 0 if track in p.get("tracks", []) else 1
        hits = sum(1 for tok in re.findall(r"[a-zà-ÿ]{4,}", p[f"title_{lang}"].lower()) if tok in job_text_low)
        return (in_track, -hits)

    selected_projects = sorted(master["projects"], key=proj_priority)[:3]
    rendered_projects = [
        {"title": p[f"title_{lang}"], "desc": p[f"desc_{lang}"]}
        for p in selected_projects
    ]

    labels = (
        {
            "summary": "Professional Summary",
            "skills": "Skills",
            "experience": "Work Experience",
            "projects": "Selected Projects",
            "education": "Education",
            "certifications": "Certifications & Languages",
        }
        if lang == "en"
        else {
            "summary": "Resumo Profissional",
            "skills": "Competências",
            "experience": "Experiência Profissional",
            "projects": "Projetos de Destaque",
            "education": "Formação Acadêmica",
            "certifications": "Certificações & Idiomas",
        }
    )

    contact = {
        "name": master["contact"]["name"],
        "location": master["contact"][f"location_{lang}"],
        "phone": master["contact"]["phone"],
        "email": master["contact"]["email"],
        "linkedin": master["contact"]["linkedin"],
    }

    education = [
        {"degree": ed[f"degree_{lang}"], "school": ed["school"], "year": ed["year"]}
        for ed in master["education"]
    ]
    certifications = master[f"certifications_{lang}"]

    def _clean_target_role(raw_t: str) -> str:
        t = re.sub(r"^\[[^\]]+\]\s*", "", (raw_t or "").strip())
        t = re.sub(r"\s*[|–—-]\s*(?:remoto|remote|home\s*office|brasil|brazil|curitiba.*|preferência.*)$", "", t, flags=re.IGNORECASE)
        t = re.sub(r"\s*\([^)]*(?:remoto|remote|híbrido|presencial|brasil|rj|sp)[^)]*\)", "", t, flags=re.IGNORECASE)
        t = re.sub(r"\s+", " ", t).strip(" -:|,")
        return t[:72] if len(t) >= 4 else ""

    target_role = _clean_target_role(title)

    # Evita parecer "overqualified" quando a vaga é de Analista/Júnior/Pleno hands-on (não gestão)
    t_low_role = (title or "").lower()
    is_analyst_ic = (
        any(k in t_low_role for k in ("analista", "analyst", "júnior", "junior", "jr", "pleno", "mid-level"))
        and not any(k in t_low_role for k in ("gerente", "manager", "coordenador", "coordinator", "head", "lead", "director"))
    )
    if is_analyst_ic:
        if lang == "pt":
            summary = re.sub(
                r"construí e hoje coordeno um ecossistema de",
                "desenvolvo e mantenho em produção um ecossistema de",
                summary,
                flags=re.IGNORECASE,
            )
            summary = re.sub(
                r"Experiência como Project Manager em Analytics, IA & Automação e Coordenador na Seazone, liderando projetos multidisciplinares",
                "Experiência prática em Analytics, IA & Automação na Seazone, atuando de ponta a ponta na entrega",
                summary,
                flags=re.IGNORECASE,
            )
        else:
            summary = re.sub(
                r"Built and currently lead a production fleet of",
                "Hands-on experience building and maintaining a production fleet of",
                summary,
                flags=re.IGNORECASE,
            )
            summary = re.sub(
                r"Data, Analytics & AI Project Manager with",
                "Hands-on Data, Analytics & AI Analyst with",
                summary,
                flags=re.IGNORECASE,
            )

    def _render_html(cur_summary: str, cur_exps: list[dict[str, Any]], cur_projs: list[dict[str, Any]]) -> str:
        return Template(RESUME_HTML_TEMPLATE).render(
            lang=lang,
            contact=contact,
            target_role=target_role,
            labels=labels,
            summary=cur_summary,
            skill_groups=rendered_skill_groups,
            experiences=cur_exps,
            projects=cur_projs,
            education=education,
            certifications=certifications,
        )

    html = _render_html(summary, rendered_experiences, rendered_projects)

    date_prefix = datetime.now().strftime("%Y-%m-%d")
    company_slug = _slugify(job.get("company") or "Empresa", 24)
    title_slug = _slugify(title or "Vaga", 30)
    out_dir = BASE_DIR / "output" / "curriculos" / f"{date_prefix}_{company_slug}_{title_slug}"
    out_dir.mkdir(parents=True, exist_ok=True)

    html_path = out_dir / "curriculo.html"
    pdf_name = (
        f"Resume_Luiz_Eduardo_Beltrao_{company_slug}.pdf"
        if lang == "en"
        else f"Curriculo_Luiz_Eduardo_Beltrao_{company_slug}.pdf"
    )
    pdf_path = out_dir / pdf_name
    kit_path = out_dir / "kit_candidatura.txt"
    ats_path = out_dir / "ats_report.json"

    html_path.write_text(html, encoding="utf-8")
    pdf_ok = render_html_to_pdf(html_path, pdf_path)

    # 5. Avaliação ATS determinística (sempre executa) + Loop LLM opcional (com gate anti-regressão)
    ats_report: dict[str, Any] | None = None
    ats_initial_score: float | None = None
    ats_optimized = False
    try:
        from .ats_optimizer import score_resume_for_job

        ats_report = score_resume_for_job(html, pdf_path if pdf_ok else None, job, track, lang)
        ats_initial_score = ats_report["ats_score"]

        if run_ats_loop and not ats_report["passed"]:
            cand_summary = summary
            cand_exps = [dict(e, bullets=list(e["bullets"])) for e in rendered_experiences]
            cand_projs = list(rendered_projects)
            changed = False

            # 5a. Compactação determinística se estourou 1 página A4
            if ats_report["pages"] > 1 and len(cand_projs) > 2:
                cand_projs = cand_projs[:2]
                changed = True

            # 5b. Refinamento LLM grounded em evidências reais para cobrir keywords faltantes da JD
            llm_opt = _maybe_optimize_with_llm_from_ats(
                job, cand_summary, cand_exps, ats_report, master, lang, portfolio_text
            )
            if llm_opt:
                cand_summary, cand_exps = llm_opt
                changed = True

            if changed:
                cand_html = _render_html(cand_summary, cand_exps, cand_projs)
                cand_html_path = out_dir / "_curriculo_opt.html"
                cand_pdf_path = out_dir / "_curriculo_opt.pdf"
                cand_html_path.write_text(cand_html, encoding="utf-8")
                cand_pdf_ok = render_html_to_pdf(cand_html_path, cand_pdf_path)
                cand_ats = score_resume_for_job(
                    cand_html, cand_pdf_path if cand_pdf_ok else None, job, track, lang
                )

                # Gate anti-regressão: só aceita se não aumentou páginas e melhorou (ou empatou reduzindo páginas)
                pages_ok = (cand_ats["pages"] <= 1) or (cand_ats["pages"] < ats_report["pages"])
                score_improved = cand_ats["ats_score"] > ats_report["ats_score"]
                pages_fixed = cand_ats["pages"] < ats_report["pages"] and cand_ats["ats_score"] >= ats_report["ats_score"] - 2.0
                if pages_ok and (score_improved or pages_fixed):
                    html = cand_html
                    html_path.write_text(html, encoding="utf-8")
                    if cand_pdf_ok and cand_pdf_path.exists():
                        cand_pdf_path.replace(pdf_path)
                        pdf_ok = True
                    ats_report = cand_ats
                    ats_optimized = True

                for tmp_f in (cand_html_path, cand_pdf_path):
                    if tmp_f.exists():
                        try:
                            tmp_f.unlink()
                        except Exception:
                            pass

        ats_report["initial_ats_score"] = ats_initial_score
        ats_report["optimized"] = ats_optimized
        ats_path.write_text(json.dumps(ats_report, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        ats_report = None

    ats_block = ""
    if ats_report:
        ats_block = (
            f"SCORE ATS (VAGA): {ats_report['ats_score']}/100"
            + (f" (inicial: {ats_initial_score} -> otimizado)" if ats_optimized else "")
            + f" | PÁGINAS: {ats_report['pages']} | COBERTURA JD: {ats_report['jd_coverage_pct']}%\n"
            + f"KEYWORDS FALTANTES NA JD: {', '.join(ats_report['missing_keywords'][:8]) or 'Nenhuma'}\n"
        )

    kit_content = (
        f"VAGA: {title} — {job.get('company')}\n"
        f"LOCAL: {job.get('location')}\n"
        f"LINK: {job.get('url')}\n"
        f"TRILHA DETECTADA: {track} | IDIOMA: {lang.upper()}\n"
        f"CURRÍCULO PDF: {pdf_path if pdf_ok else html_path}\n"
        f"{ats_block}"
        f"PALAVRAS-CHAVE ATS EM COMUM: {', '.join(matched_ats_keywords) or 'Ver descrição'}\n"
        "\n========================================\n"
        "MENSAGEM DE ABORDAGEM (LINKEDIN / RECRUTADOR)\n"
        "========================================\n"
        f"{linkedin_dm}\n"
    )
    kit_path.write_text(kit_content, encoding="utf-8")

    return {
        "track": track,
        "lang": lang,
        "pdf_path": str(pdf_path if pdf_ok else html_path),
        "pdf_generated": pdf_ok,
        "html_path": str(html_path),
        "kit_path": str(kit_path),
        "ats_path": str(ats_path) if ats_report else None,
        "ats_score": ats_report["ats_score"] if ats_report else None,
        "ats_initial_score": ats_initial_score,
        "ats_optimized": ats_optimized,
        "ats_report": ats_report,
        "linkedin_dm": linkedin_dm,
        "matched_keywords": matched_ats_keywords,
    }
