"""Gerador rápido de Dossiê de Entrevista (1 página) em output/entrevistas/."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from .email_tracker import DB_PATH

BASE_DIR = Path(__file__).resolve().parent.parent
MASTER_PATH = BASE_DIR / "config" / "resume_master.json"
OUT_DIR = BASE_DIR / "output" / "entrevistas"


def _slugify(text: str, max_len: int = 32) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "_", text or "vaga").strip("_")
    return clean[:max_len] or "vaga"


def _detect_track(title: str, description: str) -> str:
    text = f"{title} {description}".lower()
    ai_hits = sum(
        1
        for k in ("ia", "ai ", "agent", "agente", "llm", "python", "dados", "data", "automação", "automacao", "ml", "rag")
        if k in text
    )
    chem_hits = sum(
        1
        for k in ("químic", "quimic", "processo", "melhoria contínua", "melhoria continua", "lean", "six sigma", "ambiental", "utilidades", "industrial", "excelência operacional", "excelencia operacional", "sgi", "iso")
        if k in text
    )
    return "ai_agents" if ai_hits > chem_hits else "chemical_process_env"


def _load_master() -> dict[str, Any]:
    if MASTER_PATH.exists():
        return json.loads(MASTER_PATH.read_text(encoding="utf-8"))
    return {}


def generate_interview_dossier(
    company: str,
    title: str,
    description: str = "",
    platform: str = "",
    stage: str = "entrevista",
    matched_skills: list[str] | None = None,
) -> dict[str, Any]:
    track = _detect_track(title, description)
    master = _load_master()
    skills_list = matched_skills or []

    # Extrai cases reais do resume_master.json
    star_cases: list[str] = []
    if track == "ai_agents":
        star_cases = [
            "**Frota de 13 Agentes de IA em Produção (Seazone):** Liderou arquitetura e evolução de 13 agentes multimodais (1.571 commits em 6 meses) integrando automação WhatsApp, EVALs semanais e pipelines determinísticos SQL/PostGIS + LLMs.",
            "**Automação & Dados com Impacto Operacional:** Construção de pipelines em Python + SQL + Power BI eliminando tarefas manuais repetitivas e elevando a confiabilidade das entregas com métricas claras.",
            "**Base Analítica Industrial (P&G + INEA):** Experiência prévia otimizando processos críticos (+15% eficiência em osmose reversa na P&G), traduzindo problemas complexos de negócio em soluções técnicas mensuráveis.",
        ]
        likely_questions = [
            ("Como você avalia a qualidade e reduz alucinações em agentes de IA em produção?", "Cite seu ciclo de EVALs semanais, separação entre lógica determinística (SQL/PostGIS/regras) e raciocínio de LLM, e monitoramento contínuo de falhas reais."),
            ("Qual foi o desafio técnico mais complexo na sua frota de agentes?", "Explique um caso real de orquestração multimodal/WhatsApp, latência, controle de estado ou fallback quando a API/ferramenta falha."),
            ("Como você decide quando usar LLM vs código determinístico?", "Mostre maturidade de engenharia: cálculo, filtro estruturado e validação ficam em SQL/Python determinístico; LLM entra em interpretação, roteamento e síntese."),
            ("Como você prioriza entregas quando há múltiplos stakeholders?", "Conecte com sua rotina de ciclos curtos, métricas de impacto no negócio e comunicação objetiva com áreas não técnicas."),
            ("Por que você quer trabalhar nesta empresa e nesta vaga específica?", f"Conecte sua experiência prática em produção com o escopo de {title} na {company}."),
            ("Como você lida com erros em produção?", "Descreva observabilidade, logs estruturados, rollback rápido e criação de caso de teste/eval para o bug nunca voltar."),
        ]
        smart_questions = [
            f"Qual é o maior gargalo técnico ou de negócio que a pessoa em {title} precisará destravar nos primeiros 90 dias?",
            "Como o time mede sucesso hoje em produção (latência, precisão, custo por execução, impacto em KPI de negócio)?",
            "Qual é o nível de autonomia do time para propor arquitetura, ferramentas e experimentos?",
        ]
    else:
        star_cases = [
            "**Otimização de Osmose Reversa (+15% de eficiência) — P&G:** Identificou perdas no sistema de água purificada/utilidades, aplicou análise estruturada de causa raiz (Lean Six Sigma Green Belt) e entregou ganho mensurável de +15% de eficiência.",
            "**Licenciamento Industrial e Conformidade — INEA:** Atuação direta em análise técnica ambiental e regulatória industrial, aliando visão de Auditor SGI (ISO 9001, 14001, 45001) com agilidade operacional.",
            "**Diferencial Digital (Python, SQL, Power BI & IA):** Além da formação em Engenharia Química (UFRRJ) e Lean Six Sigma, domina automação e dados para transformar indicadores de planta/processo em dashboards e decisões rápidas.",
        ]
        likely_questions = [
            ("Conte um projeto de Melhoria Contínua ou Lean Six Sigma com resultado mensurável.", "Use o case da P&G (+15% de eficiência em osmose reversa/utilidades) em formato STAR: Situação, Tarefa, Ação (DMAIC/Kaizen) e Resultado numérico."),
            ("Como você conduz a análise de causa raiz quando um indicador operacional sai da meta?", "Explique seu fluxo: estratificação de dados (Power BI/Python/Excel), Ishikawa/5 Porquês no gemba com operação, plano de ação 5W2H e padronização para sustentar o ganho."),
            ("Qual sua experiência com normas SGI (ISO 9001/14001/45001) e requisitos ambientais?", "Destaque sua atuação no INEA com licenciamento industrial e sua formação como Auditor SGI, conectando compliance com eficiência operacional."),
            ("Como você engaja equipes operacionais resistentes a mudanças de processo?", "Mostre escuta ativa no chão de fábrica, vitórias rápidas (quick wins) que facilitam a rotina do operador e acompanhamento visual de KPIs."),
            ("Como você usa dados e tecnologia na rotina de engenharia/processos?", "Traga seu diferencial: automação de relatórios em Python/SQL e dashboards em Power BI para eliminar retrabalho e antecipar desvios."),
            ("Por que esta vaga na empresa faz sentido para o seu momento de carreira?", f"Conecte seu perfil híbrido (Engenharia Química + Melhoria Contínua + Dados/Automação) aos desafios de {title} na {company}."),
        ]
        smart_questions = [
            f"Quais são os 2 principais indicadores (KPIs) que a área de {title} mais busca melhorar nos próximos 6 meses?",
            "Como é a interação dessa posição com a operação/planta e com a liderança?",
            "O que diferencia alguém que entrega o esperado de alguém que se destaca muito nessa cadeira no primeiro ano?",
        ]

    # Fallback para contatos/resumo do master se disponivel
    candidate_name = (master.get("contact") or {}).get("name", "Luiz Eduardo Beltrão")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    date_prefix = datetime.now().strftime("%Y-%m-%d")

    lines = [
        f"# Dossiê de Entrevista — {company}",
        f"**Vaga:** {title}  |  **Trilha:** `{track}`  |  **Estágio:** `{stage}`  |  **Gerado em:** `{now_str}`",
        f"**Candidato:** {candidate_name}" + (f"  |  **Plataforma:** {platform}" if platform else ""),
        "",
        "---",
        "",
        "## 1. Pitch de 60 segundos (Apresentação Pessoal)",
    ]
    if track == "ai_agents":
        lines.append(
            f"> Sou {candidate_name}, Engenheiro com forte foco em **Agentes de IA, Automação e Dados em produção**. "
            "Atualmente lidero uma frota de 13 agentes de IA em produção (1.571 commits em 6 meses) combinando WhatsApp multimodal, EVALs semanais e pipelines determinísticos SQL/PostGIS + LLMs. "
            f"Antes disso, atuei com processos e dados na P&G e no INEA. Meu interesse em **{title}** na **{company}** é aplicar essa experiência prática de colocar IA confiável para gerar resultado real."
        )
    else:
        lines.append(
            f"> Sou {candidate_name}, **Engenheiro Químico (UFRRJ)**, **Green Belt Lean Six Sigma** e **Auditor SGI (ISO 9001/14001/45001)**, com forte diferencial em **Python, SQL, Power BI e automação**. "
            "Tenho experiência prática em processos e utilidades na **P&G** (onde entreguei +15% de eficiência em osmose reversa) e em licenciamento industrial no **INEA**, além de experiência recente liderando automações e projetos orientados a dados. "
            f"Quero trazer essa combinação de engenharia de processos + dados para acelerar os resultados de **{title}** na **{company}**."
        )

    if skills_list:
        lines += ["", f"**Skills-chave da vaga:** {', '.join(skills_list[:12])}"]

    lines += ["", "## 2. Seus 3 Cases STAR mais fortes para esta vaga", ""]
    for i, c in enumerate(star_cases, 1):
        lines.append(f"{i}. {c}")

    lines += ["", "## 3. Perguntas Prováveis & Roteiro de Resposta", ""]
    for i, (q, a) in enumerate(likely_questions, 1):
        lines.append(f"**{i}. {q}**")
        lines.append(f"- *Roteiro:* {a}")
        lines.append("")

    lines += ["## 4. Perguntas Inteligentes para fazer ao Entrevistador", ""]
    for q in smart_questions:
        lines.append(f"- {q}")

    lines += [
        "",
        "## 5. Checklist Pré-Entrevista",
        "- [ ] Revisar últimos resultados/notícias da empresa (LinkedIn + site institucional)",
        "- [ ] Ter na ponta da língua os números dos cases (+15% osmose reversa, 13 agentes, 1.571 commits)",
        "- [ ] Testar microfone, câmera e link da reunião 10 min antes",
        "- [ ] Anotar nome/cargo do entrevistador para enviar agradecimento curto depois",
        "",
    ]

    content = "\n".join(lines)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{date_prefix}_{_slugify(company, 24)}_{_slugify(title, 30)}.md"
    out_path = OUT_DIR / filename
    out_path.write_text(content, encoding="utf-8")

    return {
        "path": str(out_path),
        "filename": filename,
        "track": track,
        "markdown": content,
    }


def generate_for_application_id(app_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """
            SELECT a.*, j.description AS job_desc, j.matched_skills AS job_skills
            FROM applications a
            LEFT JOIN jobs j ON a.job_id = j.id
            WHERE a.id = ?
            """,
            (app_id,),
        ).fetchone()
    if not row:
        return None
    skills: list[str] = []
    if row["job_skills"]:
        try:
            skills = json.loads(row["job_skills"])
        except Exception:
            skills = []
    return generate_interview_dossier(
        company=row["company"] or "Empresa",
        title=row["title"] or "Vaga",
        description=row["job_desc"] or row["last_email_snippet"] or "",
        platform=row["platform"] or "",
        stage=row["stage"] or "entrevista",
        matched_skills=skills,
    )
