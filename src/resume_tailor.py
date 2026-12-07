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


def detect_track(title: str, description: str) -> str:
    title_low = (title or "").lower()
    text = f"{title_low} {title_low} {(description or '')[:2000].lower()}"
    scores = {
        "ai_agents": 0,
        "data_analytics_pm": 0,
        "chemical_process_env": 0,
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
) -> dict[str, Any]:
    master = json.loads((BASE_DIR / "config" / "resume_master.json").read_text(encoding="utf-8"))
    portfolio_file = BASE_DIR / "config" / "portfolio_agentes.txt"
    portfolio_text = portfolio_file.read_text(encoding="utf-8", errors="ignore") if portfolio_file.exists() else ""

    title = job.get("title") or ""
    description = job.get("description") or ""
    country = job.get("country") or ""
    job_text_low = f"{title} {description}".lower()

    lang = force_lang if force_lang in ("pt", "en") else detect_language(title, description, country)
    track = force_track if force_track in ("ai_agents", "data_analytics_pm", "chemical_process_env") else detect_track(title, description)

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
    for sg in ordered_groups:
        items_lang = _get_group_items(sg)
        items_sorted = sorted(
            items_lang,
            key=lambda it: (0 if _item_matches_job(it) else 1, 0 if _item_won_before(it) else 1),
        )
        for it in items_sorted:
            if _item_matches_job(it) and it not in matched_ats_keywords:
                matched_ats_keywords.append(it)
            if _item_won_before(it) and it not in winning_boosted_keywords:
                winning_boosted_keywords.append(it)
        rendered_skill_groups.append(
            {
                "label": sg[f"label_{lang}"],
                "items": items_sorted,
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
        if track == "chemical_process_env" and exp["id"].startswith("seazone"):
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
            "skills": "Core Competencies",
            "experience": "Professional Experience",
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

    html = Template(RESUME_HTML_TEMPLATE).render(
        lang=lang,
        contact=contact,
        target_role=target_role,
        labels=labels,
        summary=summary,
        skill_groups=rendered_skill_groups,
        experiences=rendered_experiences,
        projects=rendered_projects,
        education=education,
        certifications=certifications,
    )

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

    html_path.write_text(html, encoding="utf-8")
    pdf_ok = render_html_to_pdf(html_path, pdf_path)

    kit_content = (
        f"VAGA: {title} — {job.get('company')}\n"
        f"LOCAL: {job.get('location')}\n"
        f"LINK: {job.get('url')}\n"
        f"TRILHA DETECTADA: {track} | IDIOMA: {lang.upper()}\n"
        f"CURRÍCULO PDF: {pdf_path if pdf_ok else html_path}\n"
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
        "linkedin_dm": linkedin_dm,
        "matched_keywords": matched_ats_keywords,
    }
