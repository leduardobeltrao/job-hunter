from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .collectors.linkedin_posts import extract_post_apply_urls
from .db import JobDatabase
from .resume_tailor import detect_language, detect_track, generate_tailored_kit


BASE_DIR = Path(__file__).resolve().parent.parent


def _smart_title_pt(name: str) -> str:
    lower_words = {"da", "de", "do", "das", "dos", "e"}
    parts = (name or "").strip().split()
    return " ".join(w.lower() if (i > 0 and w.lower() in lower_words) else w.capitalize() for i, w in enumerate(parts))


def _load_candidate_info() -> dict[str, str]:
    defaults = {
        "full_name": "",
        "first_name": "",
        "last_name": "",
        "email": "",
        "phone": "",
        "phone_br": "",
        "linkedin": "",
        "github": "",
        "city_pt": "Rio de Janeiro, RJ",
        "city_en": "Rio de Janeiro, Brazil",
    }
    master_path = BASE_DIR / "config" / "resume_master.json"
    if master_path.exists():
        try:
            contact = json.loads(master_path.read_text(encoding="utf-8")).get("contact", {})
            full = _smart_title_pt(contact.get("name") or "")
            parts = full.split()
            defaults["full_name"] = full
            defaults["first_name"] = " ".join(parts[:2]) if len(parts) >= 3 else (parts[0] if parts else "")
            defaults["last_name"] = " ".join(parts[2:]) if len(parts) >= 3 else (parts[-1] if len(parts) > 1 else "")
            defaults["email"] = contact.get("email") or ""
            phone_raw = contact.get("phone") or ""
            defaults["phone_br"] = phone_raw
            digits = "".join(ch for ch in phone_raw if ch.isdigit())
            defaults["phone"] = f"+55 {digits}" if digits and not digits.startswith("55") else phone_raw
            links = [p.strip() for p in (contact.get("linkedin") or "").split("|") if p.strip()]
            for lnk in links:
                full_lnk = lnk if lnk.startswith("http") else f"https://www.{lnk}"
                if "linkedin.com" in lnk.lower():
                    defaults["linkedin"] = full_lnk
                elif "github.com" in lnk.lower():
                    defaults["github"] = lnk if lnk.startswith("http") else f"https://{lnk}"
            defaults["city_pt"] = (contact.get("location_pt") or defaults["city_pt"]).split("(")[0].strip()
            defaults["city_en"] = (contact.get("location_en") or defaults["city_en"]).split("(")[0].strip()
        except Exception:
            pass
    return defaults


def build_form_answers(job: dict[str, Any], track: str | None = None, lang: str | None = None) -> list[dict[str, str]]:
    title = job.get("title") or "vaga"
    company = job.get("company") or "empresa"
    desc = job.get("description") or ""
    country = job.get("country") or ""

    resolved_lang = lang or detect_language(title, desc, country)
    resolved_track = track or detect_track(title, desc, company)

    if resolved_lang == "en":
        if resolved_track == "ai_agents":
            project_ans = (
                "At Seazone, I built and currently coordinate a production ecosystem of 13 AI agents across 8 workstreams (1,571 commits in 6 months). "
                "It includes an autonomous multimodal WhatsApp agent (text, audio, images, documents), a 6-agent AWS EKS suite (triage, follow-up, monitor, auditor, upload, KPIs), "
                "and a geospatial listing ranker. We used offline discovery on 4,200+ real conversations, a blind-test simulator, weekly EVALs, and hybrid SQL/PostGIS + LLM guardrails — "
                "more than doubling weekly follow-ups (~200 to 417–493/week) and increasing monthly deal inflow by +20%."
            )
            why_ans = (
                f"I'm excited about the {title} role at {company} because it sits right at the intersection of production AI systems and real operational impact. "
                "My background combines Chemical Engineering rigor with hands-on ownership of 13 production AI agents, EVALs, and human-in-the-loop automation — "
                "so I focus on shipping reliable systems that move business metrics, not just demos."
            )
        elif resolved_track == "chemical_process_env":
            project_ans = (
                "At Procter & Gamble, I managed purified water and wastewater treatment systems and led a Lean Six Sigma Green Belt project that increased reverse osmosis efficiency by 15%, "
                "while digitizing manual process controls into Power BI dashboards. Later at INEA, I conducted industrial environmental licensing and impact assessments for plants and effluent systems."
            )
            why_ans = (
                f"I'm applying for {title} at {company} because I bring both hands-on industrial process & environmental experience (P&G and INEA, Lean Six Sigma Green Belt, ISO 9001/14001/45001) "
                "and modern data/automation capabilities (Python, SQL, Power BI, AI) to drive operational efficiency and compliance."
            )
        elif resolved_track == "oil_and_gas":
            project_ans = (
                "I bring a hybrid Chemical Engineering + Data/AI background: at P&G I managed purified water and wastewater systems and led a Lean Six Sigma project (+15% RO efficiency), "
                "at INEA I handled industrial environmental licensing, and at Seazone I led financial/CapEx modeling across 27 projects (IRR/ROI) plus a production fleet of 13 AI agents and OCR pipelines using Python, SQL, Power BI, and PostGIS."
            )
            why_ans = (
                f"I'm very excited about {title} at {company} because Oil & Gas operations need professionals who speak both industrial engineering/HSE (Chemical Engineering, P&G, INEA, ISO 9001/14001/45001) "
                "and modern Data/AI execution (Python, SQL, Power BI, automation) to drive measurable operational and financial performance."
            )
        else:
            project_ans = (
                "At Seazone, I acted as Project Manager for Analytics, AI & Automation, leading executive dashboards for 979 commercial opportunities, "
                "auditing 94-month financial models across 27 real-estate projects (IRR/ROI for 4 institutional investors), and automating technical document reviews with OCR + GenAI at US$ 0.016/document."
            )
            why_ans = (
                f"The {title} position at {company} aligns directly with my hybrid profile connecting engineering, business KPIs, and scalable data/AI delivery using Python, SQL, Power BI, and AWS."
            )

        return [
            {"question": f"Why do you want to join {company} / this role?", "answer": why_ans},
            {"question": "Tell us about a complex project you built or led", "answer": project_ans},
            {
                "question": "Location, availability & work authorization",
                "answer": "Based in Rio de Janeiro, Brazil (BRT / UTC-3, strong overlap with US East & Europe). Available for immediate start, fluent in English and native in Portuguese.",
            },
            {
                "question": "Follow-up message (after 5 days without reply)",
                "answer": f"Hi! Following up on my application for {title} at {company}. Still very excited about the role and happy to share a quick walkthrough of the production AI/data systems I've built. Thanks!",
            },
        ]

    # Português
    if resolved_track == "ai_agents":
        project_ans = (
            "Na Seazone, construí e hoje coordeno um ecossistema de 13 agentes de IA em produção (8 frentes, 1.571 commits em 6 meses) "
            "integrando atendimento multimodal no WhatsApp (texto, áudio, foto e documentos), suíte de 6 agentes no AWS EKS (triagem, follow-up, monitor, auditor, upload e KPIs) "
            "e caçador de anúncios com filtro geoespacial. Usamos discovery em +4.200 conversas reais, simulador com teste cego, EVALs semanais e arquitetura híbrida (SQL/PostGIS determinístico + LLM), "
            "dobrando a cadência semanal de follow-up (~200 para 417–493/semana) e elevando em +20% a entrada mensal de terrenos."
        )
        why_ans = (
            f"A vaga de {title} na {company} conecta exatamente o que faço no dia a dia: levar IA Generativa e agentes para produção real com métricas, governança e impacto operacional. "
            "Trago a combinação de base de Engenharia Química com entrega técnica prática em Python, SQL, FastAPI, AWS e sistemas multiagente com human-in-the-loop."
        )
    elif resolved_track == "chemical_process_env":
        project_ans = (
            "Na Procter & Gamble, atuei como Engenheiro de Processos gerenciando sistemas de água purificada e tratamento de efluentes industriais, "
            "onde conduzi um projeto Lean Six Sigma Green Belt que aumentou em 15% a eficiência da osmose reversa, além de digitalizar controles manuais em Power BI. "
            "No INEA, atuei com licenciamento ambiental industrial, avaliação de impactos e vistorias técnicas de conformidade."
        )
        why_ans = (
            f"Tenho muito interesse na vaga de {title} na {company} por reunir formação em Engenharia Química (UFRRJ), certificação Lean Six Sigma Green Belt, "
            "formação de Auditor SGI (ISO 9001, 14001 e 45001) e vivência prática em processos industriais (P&G) e licenciamento ambiental (INEA), somados ao domínio de Power BI, Python e automação."
        )
    elif resolved_track == "oil_and_gas":
        project_ans = (
            "Reúno base industrial e entrega em dados/IA: na P&G gerenciei utilidades, água purificada e efluentes (+15% em osmose reversa com Lean Six Sigma), "
            "no INEA atuei com licenciamento ambiental industrial, e na Seazone liderei modelagem financeira de 27 projetos (TIR/ROI) e 13 agentes de IA + pipelines de OCR em produção com Python, SQL, Power BI e PostGIS."
        )
        why_ans = (
            f"A vaga de {title} na {company} combina exatamente os dois mundos da minha trajetória: Engenharia Química, processos industriais e conformidade (P&G, INEA, Green Belt, Auditor SGI) "
            "com capacidade prática de construir soluções de Dados, Analytics e IA para gerar eficiência operacional e resultado financeiro em Óleo & Gás."
        )
    else:
        project_ans = (
            "Na Seazone, atuei como Project Manager em Analytics, IA & Automação, estruturando dashboards executivos para 979 oportunidades comerciais, "
            "auditando o fluxo financeiro de 27 empreendimentos (94 meses, TIR/ROI para 4 investidores institucionais) e automatizando análises documentais com OCR e IA Generativa "
            "(US$ 0,016/processo, eliminando até 8h/mês por ativo)."
        )
        why_ans = (
            f"A vaga de {title} na {company} casa diretamente com meu perfil híbrido entre engenharia, visão de negócio e entrega técnica em dados, analytics e automação "
            "com Python, SQL, Power BI, AWS e gestão multidisciplinar."
        )

    return [
        {"question": f"Por que você quer trabalhar na {company} / nesta vaga?", "answer": why_ans},
        {"question": "Conte um projeto de destaque que você construiu ou liderou", "answer": project_ans},
        {
            "question": "Localização, disponibilidade e idiomas",
            "answer": "Resido no Rio de Janeiro (RJ), com disponibilidade imediata para início (remoto, híbrido/presencial no RJ ou realocação para oportunidades de alto fit). Inglês Avançado e Espanhol Intermediário.",
        },
        {
            "question": "Mensagem de follow-up (após 5 dias sem retorno)",
            "answer": f"Olá! Passando para acompanhar minha candidatura para a vaga de {title} na {company}. Sigo muito interessado na oportunidade e fico à disposição para uma conversa rápida. Obrigado!",
        },
    ]


def _iter_targets(page: Any) -> list[Any]:
    """Retorna a página principal e todos os iframes (ex: Greenhouse embed)."""
    targets: list[Any] = [page]
    try:
        for fr in page.frames:
            if fr != page.main_frame:
                targets.append(fr)
    except Exception:
        pass
    return targets


def _try_fill(page: Any, selectors: list[str], value: str) -> bool:
    if not value:
        return False
    for target in _iter_targets(page):
        for sel in selectors:
            try:
                loc = target.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    current = ""
                    try:
                        current = loc.input_value(timeout=1000) or ""
                    except Exception:
                        pass
                    if not current.strip():
                        loc.fill(value, timeout=2000)
                    return True
            except Exception:
                continue
    return False


def _try_upload_resume(page: Any, pdf_path: Path) -> bool:
    if not pdf_path.exists():
        return False
    selectors = [
        'input[type="file"][name*="resume" i]',
        'input[type="file"][id*="resume" i]',
        'input[type="file"][name*="cv" i]',
        'input[type="file"][accept*="pdf" i]',
        'input[type="file"]',
    ]
    for target in _iter_targets(page):
        for sel in selectors:
            try:
                loc = target.locator(sel).first
                if loc.count() > 0:
                    loc.set_input_files(str(pdf_path.resolve()), timeout=3000)
                    return True
            except Exception:
                continue
    return False


def _maybe_open_apply_tab(page: Any) -> None:
    """Abre o formulário em ATS diversos (Ashby, Lever, Greenhouse, InHire, Gupy, LinkedIn Easy Apply, BridgLabs)."""
    apply_selectors = [
        # LinkedIn Easy Apply
        'button.jobs-apply-button',
        'button:has-text("Candidatura simplificada")',
        'button:has-text("Easy Apply")',
        # InHire / Gupy / PT-BR
        'button[data-testid="apply-button"]',
        'button:has-text("Candidatar-se para a vaga")',
        'button:has-text("Candidatar-se à vaga")',
        'button:has-text("Aplicar para a vaga")',
        'a:has-text("Candidatar-se")',
        'button:has-text("Candidatar-se")',
        # Greenhouse / Lever / Ashby / EN
        'a:has-text("Apply for this job")',
        'button:has-text("Apply for this job")',
        'a:has-text("Apply now")',
        'button:has-text("Apply now")',
        'button:has-text("Apply")',
        # BridgLabs
        'a:has-text("Ver vaga")',
        'a:has-text("Ir para a vaga")',
    ]
    # Se já existe input de email ou file visível, já estamos no formulário
    try:
        if page.locator('input[type="email"], input[name*="email" i], input[type="file"]').count() > 0:
            return
    except Exception:
        pass

    for sel in apply_selectors:
        try:
            btn = page.locator(sel).first
            if btn.count() > 0 and btn.is_visible():
                btn.click(timeout=2500)
                page.wait_for_timeout(1800)
                return
        except Exception:
            continue


def fill_standard_fields_on_page(page: Any, pdf_path: Path, lang: str = "pt") -> list[str]:
    """Preenche campos padrão + anexa PDF na página atual (reutilizável no modo individual e na fila em lote)."""
    cand = _load_candidate_info()
    filled: list[str] = []

    first_ok = _try_fill(
        page,
        [
            'input[name*="first_name" i]',
            'input[id*="first_name" i]',
            'input[name*="firstName" i]',
            'input[autocomplete="given-name"]',
            'input[placeholder*="First name" i]',
            'input[placeholder*="Primeiro nome" i]',
            'input[placeholder*="Nome" i]:not([placeholder*="Sobrenome" i]):not([placeholder*="completo" i])',
        ],
        cand["first_name"],
    )
    last_ok = _try_fill(
        page,
        [
            'input[name*="last_name" i]',
            'input[id*="last_name" i]',
            'input[name*="lastName" i]',
            'input[autocomplete="family-name"]',
            'input[placeholder*="Last name" i]',
            'input[placeholder*="Sobrenome" i]',
        ],
        cand["last_name"],
    )
    if first_ok and last_ok:
        filled.append("Nome + Sobrenome")
    else:
        if _try_fill(
            page,
            [
                'input[name="name" i]',
                'input[name*="full_name" i]',
                'input[name*="fullName" i]',
                'input[autocomplete="name"]',
                'input[placeholder*="Full name" i]',
                'input[placeholder*="Nome completo" i]',
            ],
            cand["full_name"],
        ):
            filled.append("Nome completo")

    if _try_fill(
        page,
        [
            'input[type="email"]',
            'input[name*="email" i]',
            'input[id*="email" i]',
            'input[autocomplete="email"]',
            'input[placeholder*="e-mail" i]',
        ],
        cand["email"],
    ):
        filled.append("E-mail")

    if _try_fill(
        page,
        [
            'input[type="tel"]',
            'input[name*="phone" i]',
            'input[id*="phone" i]',
            'input[name*="telefone" i]',
            'input[name*="celular" i]',
            'input[placeholder*="Telefone" i]',
            'input[placeholder*="Celular" i]',
            'input[autocomplete="tel"]',
        ],
        cand["phone"] if lang == "en" else cand["phone_br"],
    ):
        filled.append("Telefone")

    if _try_fill(
        page,
        [
            'input[name*="linkedin" i]',
            'input[id*="linkedin" i]',
            'input[placeholder*="linkedin" i]',
            'input[aria-label*="linkedin" i]',
        ],
        cand["linkedin"],
    ):
        filled.append("LinkedIn")

    if cand["github"] and _try_fill(
        page,
        [
            'input[name*="github" i]',
            'input[id*="github" i]',
            'input[placeholder*="github" i]',
            'input[aria-label*="github" i]',
        ],
        cand["github"],
    ):
        filled.append("GitHub")

    if _try_fill(
        page,
        [
            'input[name*="location" i]',
            'input[id*="location" i]',
            'input[name*="city" i]',
            'input[name*="cidade" i]',
            'input[placeholder*="Location" i]',
            'input[placeholder*="Cidade" i]',
        ],
        cand["city_en"] if lang == "en" else cand["city_pt"],
    ):
        filled.append("Localização")

    if _try_fill(
        page,
        [
            'input[name*="salary" i]',
            'input[id*="salary" i]',
            'input[name*="pretens" i]',
            'input[placeholder*="pretens" i]',
            'input[placeholder*="salary" i]',
        ],
        "US$ 55,000/year" if lang == "en" else "R$ 7.000",
    ):
        filled.append("Pretensão salarial")

    if _try_upload_resume(page, pdf_path):
        filled.append(f"PDF anexado ({pdf_path.name})")

    return filled


def run_assisted_apply(job_id: int) -> None:
    from playwright.sync_api import sync_playwright

    load_dotenv(BASE_DIR / ".env")
    db = JobDatabase(BASE_DIR / "data" / "jobs.db")
    job = db.get_job_by_id(job_id)
    if not job:
        print(f"[ERRO] Vaga id={job_id} não encontrada no banco.")
        return

    # Garante que o currículo sob medida já exista antes de abrir o formulário
    pdf_path_str = job.get("tailored_resume_path") or ""
    if not pdf_path_str or not Path(pdf_path_str).exists():
        print("[...] Gerando currículo sob medida antes de abrir a vaga...")
        kit = generate_tailored_kit(job)
        pdf_path_str = kit["pdf_path"]
        db.set_tailored_resume(job_id, pdf_path_str, kit["linkedin_dm"])

    pdf_path = Path(pdf_path_str)
    lang = detect_language(job.get("title") or "", job.get("description") or "", job.get("country") or "")
    url = job.get("url") or ""
    if job.get("source") == "linkedin_posts" or "linkedin.com/posts/" in url.lower():
        post_apply_urls = extract_post_apply_urls(job.get("description") or "")
        if post_apply_urls:
            url = post_apply_urls[0]
            print(f"[OK] Link real de candidatura extraído do post: {url}")

    print(f"[OK] Abrindo Chrome assistido para: {job['title']} ({job['company']})")
    print(f"[OK] Currículo pronto para anexo: {pdf_path}")

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False, args=["--start-maximized"])
        context = browser.new_context(no_viewport=True)
        page = context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2200)
        except Exception as exc:
            print(f"[AVISO] Carregamento lento da página: {exc}")

        _maybe_open_apply_tab(page)

        cand = _load_candidate_info()
        filled: list[str] = []

        # Tenta preencher First/Last Name (Greenhouse, Ashby) ou Full Name (Lever, genéricos)
        first_ok = _try_fill(
            page,
            [
                'input[name*="first_name" i]',
                'input[id*="first_name" i]',
                'input[name*="firstName" i]',
                'input[autocomplete="given-name"]',
                'input[placeholder*="First name" i]',
                'input[placeholder*="Primeiro nome" i]',
            ],
            cand["first_name"],
        )
        last_ok = _try_fill(
            page,
            [
                'input[name*="last_name" i]',
                'input[id*="last_name" i]',
                'input[name*="lastName" i]',
                'input[autocomplete="family-name"]',
                'input[placeholder*="Last name" i]',
                'input[placeholder*="Sobrenome" i]',
            ],
            cand["last_name"],
        )
        if first_ok and last_ok:
            filled.append("Nome + Sobrenome")
        else:
            if _try_fill(
                page,
                [
                    'input[name="name" i]',
                    'input[name*="full_name" i]',
                    'input[name*="fullName" i]',
                    'input[autocomplete="name"]',
                    'input[placeholder*="Full name" i]',
                    'input[placeholder*="Nome completo" i]',
                ],
                cand["full_name"],
            ):
                filled.append("Nome completo")

        if _try_fill(
            page,
            [
                'input[type="email"]',
                'input[name*="email" i]',
                'input[id*="email" i]',
                'input[autocomplete="email"]',
            ],
            cand["email"],
        ):
            filled.append("E-mail")

        if _try_fill(
            page,
            [
                'input[type="tel"]',
                'input[name*="phone" i]',
                'input[id*="phone" i]',
                'input[name*="telefone" i]',
                'input[autocomplete="tel"]',
            ],
            cand["phone"] if lang == "en" else cand["phone_br"],
        ):
            filled.append("Telefone")

        if _try_fill(
            page,
            [
                'input[name*="linkedin" i]',
                'input[id*="linkedin" i]',
                'input[placeholder*="linkedin" i]',
                'input[aria-label*="linkedin" i]',
            ],
            cand["linkedin"],
        ):
            filled.append("LinkedIn")

        if cand["github"] and _try_fill(
            page,
            [
                'input[name*="github" i]',
                'input[id*="github" i]',
                'input[placeholder*="github" i]',
                'input[aria-label*="github" i]',
            ],
            cand["github"],
        ):
            filled.append("GitHub")

        if _try_fill(
            page,
            [
                'input[name*="location" i]',
                'input[id*="location" i]',
                'input[name*="city" i]',
                'input[placeholder*="Location" i]',
                'input[placeholder*="Cidade" i]',
            ],
            cand["city_en"] if lang == "en" else cand["city_pt"],
        ):
            filled.append("Localização")

        if _try_upload_resume(page, pdf_path):
            filled.append(f"PDF anexado ({pdf_path.name})")

        print(f"[OK] Campos pré-preenchidos: {', '.join(filled) if filled else 'Nenhum campo detectado automaticamente (faça login ou preencha manualmente)'}")
        print("[HUMAN-IN-THE-LOOP] Janela do Chrome mantida aberta para você revisar e clicar em ENVIAR. Feche o Chrome quando terminar.")

        # Mantém a sessão viva até o usuário fechar todas as abas/janela do Chrome
        try:
            while len(context.pages) > 0:
                page.wait_for_timeout(1000)
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Agente 3 - Pré-preenchedor Assistido de Candidaturas")
    parser.add_argument("--job-id", type=int, required=True, help="ID da vaga em data/jobs.db")
    args = parser.parse_args()
    run_assisted_apply(args.job_id)


if __name__ == "__main__":
    main()
