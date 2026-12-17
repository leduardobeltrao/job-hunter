from __future__ import annotations

import json
import os
import re
from typing import Any

import requests

from .collectors.base import normalize_company_name
from .collectors.linkedin_posts import _extract_emails, is_real_hiring_post, is_repost_aggregator_post
from .models import Job, MatchResult


def _has_term(text: str, term: str) -> bool:
    t = term.lower().strip()
    if not t:
        return False
    # Usa fronteira de palavra para termos simples (evita "rust" em "trust", "scala" em "scalable", "sap" em "whatsapp")
    if " " not in t and all(ch.isalnum() or ch in "+#.-&" for ch in t):
        return re.search(rf"(?<![a-zà-ÿ0-9]){re.escape(t)}(?![a-zà-ÿ0-9])", text) is not None
    return t in text


def _norm_title_for_match(title: str) -> str:
    """Normaliza flexões de gênero como Engenheiro(a) / Pessoa Engenheira -> Engenheiro para matching de cargo."""
    t = (title or "").lower()
    t = re.sub(r"\(a\)|\(o\)|\(as\)|\(os\)|/a\b|/o\b", "", t)
    t = re.sub(r"\bpessoa\s+(engenheir[ao]|analista|desenvolvedor[a]?|cientista|coordenador[a]?)\b", r"\1", t)
    t = re.sub(r"\bengenheira\b", "engenheiro", t)
    t = re.sub(r"\bcoordenadora\b", "coordenador", t)
    t = re.sub(r"\bdesenvolvedora\b", "desenvolvedor", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _strip_seniority_for_title_match(title_norm: str) -> str:
    """Remove modificadores de senioridade/local para evitar perda de match (ex: 'Engenheiro Especialista de IA')."""
    t = re.sub(
        r"\b(j[úu]nior|jr\.?|pleno|pl\.?|jr/pl|pl/sr|s[êe]nior|senior|sr\.?|especialista|specialist|"
        r"mid-level|mid level|mid|lead|associate|i|ii|iii|1|2|3|remoto|remote|remote work|home office)\b",
        " ",
        title_norm,
    )
    t = re.sub(r"\s+", " ", t).strip()
    return t


US_EU_ONLY_HINTS = (
    "us only", "usa only", "u.s. only", "united states only",
    "north america only", "europe only", "emea only", "uk only", "canada only",
    "us - remote", "remote - us", "us, remote", "us-remote", "remote (us)",
    "uk - remote", "remote - uk", "eu - remote", "remote - eu",
    "canada - remote", "remote - canada", "emea - remote", "remote - emea",
)

US_EU_DESC_RESIDENCY_HINTS = (
    "must be legally authorized to work in the united states",
    "authorized to work in the u.s.",
    "authorized to work in the us",
    "us work authorization required",
    "u.s. work authorization required",
    "must reside in the united states",
    "must reside in the us",
    "must be located in the united states",
    "must be based in the us",
    "candidates must be based in the u.s.",
    "united states residents only",
    "us residents only",
    "eu residents only",
    "must reside in the eu",
    "must be based in the uk",
    "right to work in the uk",
    "eligible to work in canada",
    "must reside in canada",
)

NON_RJ_CITY_TITLE_HINTS = (
    "são paulo", "sao paulo", "/sp", " - sp", "(sp)", "campinas", "barueri", "alphaville",
    "osasco", "belo horizonte", "/mg", " - mg", "curitiba", "/pr", "porto alegre", "/rs",
    "florianópolis", "florianopolis", "/sc", "salvador", "/ba", "recife", "/pe",
    "fortaleza", "/ce", "brasília", "brasilia", "/df", "goiânia", "goiania", "/go",
    "jd paulista", "jardim paulista", "pinheiros", "itaim bibi", "vila olímpia", "vila olimpia",
    "berrini", "faria lima", "moema", "brooklin", "morumbi",
)

NON_RJ_RESIDENCY_CITIES = (
    "são paulo", "sao paulo", "/sp", "- sp", "(sp)", "campinas", "barueri", "alphaville",
    "osasco", "minas gerais", "belo horizonte", "/mg", "- mg", "curitiba", "/pr",
    "porto alegre", "/rs", "florianópolis", "florianopolis", "/sc", "salvador", "/ba",
    "recife", "/pe", "fortaleza", "/ce", "brasília", "brasilia", "/df", "goiânia", "goiania", "/go",
)

PURE_FINANCE_ACCOUNTING_MARKERS = (
    "conciliação bancária",
    "conciliacao bancaria",
    "conciliação financeira",
    "conciliacao financeira",
    "contas a pagar",
    "contas a receber",
    "fechamento contábil",
    "fechamento contabil",
    "rotinas contábeis",
    "rotinas contabeis",
    "escrituração fiscal",
    "escrituracao fiscal",
    "apuração de impostos",
    "apuracao de impostos",
    "ciências contábeis",
    "ciencias contabeis",
    "departamento pessoal",
    "folha de pagamento",
    "crc ativo",
)

BIOTIC_NON_CHEM_MARKERS = (
    "fauna silvestre",
    "meio biótico",
    "meio biotico",
    "ciências biológicas",
    "ciencias biologicas",
    "zoologia",
    "botânica",
    "botanica",
    "ictiofauna",
    "avifauna",
    "mastofauna",
    "herpetofauna",
    "afugentamento de fauna",
    "manejo de fauna",
    "inventário florestal",
    "inventario florestal",
    "supressão vegetal",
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

CALL_CENTER_BPO_MARKERS = (
    "call center",
    "telemarketing",
    "discadores",
    "réguas de cobrança",
    "reguas de cobranca",
    "gestão de bpos",
    "gestao de bpos",
    "bpos",
    "tma",
    "tmo",
    "fcr",
    "rolagem de carteira",
)

# Agrupamento de sinônimos/variações para evitar contagem dupla ou tripla do mesmo conceito técnico
SKILL_CONCEPT_MAP: dict[str, str] = {
    "llm": "llm",
    "llms": "llm",
    "ia generativa": "genai",
    "generative ai": "genai",
    "genai": "genai",
    "gen ai": "genai",
    "agentes": "ai_agents",
    "ai agents": "ai_agents",
    "ai agent": "ai_agents",
    "agents": "ai_agents",
    "agent": "ai_agents",
    "multiagente": "multi_agent",
    "multi-agent": "multi_agent",
    "agentic": "agentic_ai",
    "agentic ai": "agentic_ai",
    "prompt engineering": "prompt_eng",
    "engenharia de prompts": "prompt_eng",
    "prompting": "prompt_eng",
    "evals": "evals",
    "eval": "evals",
    "evaluation": "evals",
    "evaluations": "evals",
    "avaliação de modelos": "evals",
    "avaliação de llms": "evals",
    "embeddings": "vector_rag",
    "busca vetorial": "vector_rag",
    "vector search": "vector_rag",
    "vector database": "vector_rag",
    "vector databases": "vector_rag",
    "bancos vetoriais": "vector_rag",
    "bancos de dados vetoriais": "vector_rag",
    "tool calling": "tool_calling",
    "function calling": "tool_calling",
    "human-in-the-loop": "hitl",
    "human-handoff": "hitl",
    "observabilidade": "observability",
    "observability": "observability",
    "tracing": "observability",
    "monitoramento": "monitoring",
    "monitoring": "monitoring",
    "automação": "automation",
    "automacao": "automation",
    "automation": "automation",
    "automatizar": "automation",
    "orquestração": "orchestration",
    "orchestration": "orchestration",
    "api rest": "apis",
    "rest api": "apis",
    "apis rest": "apis",
    "apis": "apis",
    "api": "apis",
    "microsserviços": "microservices",
    "microservices": "microservices",
    "visão computacional": "computer_vision",
    "computer vision": "computer_vision",
    "engenharia química": "chem_eng",
    "engenharia quimica": "chem_eng",
    "química": "chem_eng",
    "quimica": "chem_eng",
    "água purificada": "purified_water",
    "agua purificada": "purified_water",
    "tratamento de efluentes": "wastewater",
    "efluentes": "wastewater",
    "melhoria contínua": "continuous_improvement",
    "melhoria continua": "continuous_improvement",
    "excelência operacional": "opex",
    "excelencia operacional": "opex",
    "indústria 4.0": "industry_40",
    "industria 4.0": "industry_40",
    "balanço de massa": "mass_balance",
    "balanços de massa": "mass_balance",
    "análise de falhas": "rca",
    "causa raiz": "rca",
    "rca": "rca",
    "controle de qualidade": "quality_industrial",
    "garantia da qualidade": "quality_industrial",
    "gestão da qualidade": "quality_industrial",
    "qualidade industrial": "quality_industrial",
    "controle estatístico": "spc",
    "cep": "spc",
    "spc": "spc",
    "ciência de dados": "data_science",
    "ciencia de dados": "data_science",
    "data science": "data_science",
    "kpi": "kpis",
    "kpis": "kpis",
    "indicadores": "kpis",
    "métricas": "kpis",
    "metricas": "kpis",
    "inteligência artificial": "ai_general",
    "inteligencia artificial": "ai_general",
    "claude": "claude_ai",
    "claude code": "claude_ai",
    "gestão de produto": "product_mgmt",
    "gestao de produto": "product_mgmt",
    "product management": "product_mgmt",
    "automação de processos": "process_automation",
    "automacao de processos": "process_automation",
    "process automation": "process_automation",
    "dashboard": "dashboards",
    "dashboards": "dashboards",
    "modelagem de dados": "data_modeling",
    "data modeling": "data_modeling",
    "etl": "etl_elt",
    "elt": "etl_elt",
    "governança de ia": "ai_gov",
}


def _extract_required_years(text: str) -> list[int]:
    """Extrai anos de experiência exigidos evitando boilerplate institucional ('há 16 anos', 'for over 15 years')."""
    text = (text or "").lower()
    # Ignora frases clássicas de tempo de empresa e benefícios (ex: auxílio-creche até 5 anos)
    cleaned = re.sub(
        r"(?:for\s+over|with\s+over|with|há\s+mais\s+de|ha\s+mais\s+de|há|ha|mais\s+de|com\s+mais\s+de|com)\s+\d{1,2}\s*(?:anos|years)\s+"
        r"(?:no\s+mercado|de\s+história|de\s+historia|de\s+mercado|transformando|conectando|ajudando|atendendo|construindo|in\s+business|"
        r"of\s+experience\s+(?:in\s+(?:technology|digital|technological)|helping|delivering|building|transforming)|"
        r"de\s+experiência\s+(?:em\s+transformação|no\s+mercado|ajudando|conectando))[^.;\n]{0,40}",
        " ",
        text,
    )
    cleaned = re.sub(
        r"(?:filhos(?:\(as\))?|crianças|dependentes|idade)[^.;\n]{0,35}\d{1,2}\s*anos",
        " ",
        cleaned,
    )
    patterns = (
        r"(?<!há\s)(?<!ha\s)(?<!for\s)(?<!over\s)(?<!\d)(\d{1,2})\s*(?:\+|(?:a|to|-|–|—)\s*\d{1,2})?\s*(?:anos|years?['’]?)(?:\s+or\s+more|\s+ou\s+mais)?\s+"
        r"(?:de\s+(?:experiência|experiencia|atuação|atuacao|vivência|vivencia)|atuando|trabalhando|na\s+(?:área|area|função|funcao)|no\s+cargo|of\s+(?:[a-zà-ÿ]+\s+){0,4}experience|experience\b|exp\b)",
        r"(?:experiência|experiencia)\s*(?:mínima|minima|profissional|comprovada|sólida|solida)?\s*[:\s]*(?:a\s+partir\s+de|de|mínima\s+de|minima\s+de|acima\s+de|superior\s+a)?\s*\+?\s*(\d{1,2})\s*\+?\s*anos",
        r"(?:mínimo|minimo|pelo\s+menos|ao\s+menos|entre)\s*[:\s]*(?:de\s+)?(\d{1,2})\s*\+?\s*(?:(?:a|e)\s+\d{1,2}\s*)?anos\s+(?:de\s+)?(?:experiência|experiencia|atuação|atuacao|vivência|vivencia|como|em|com)",
        r"\+\s*(\d{1,2})\s*anos\s+(?:de\s+)?(?:experiência|experiencia|atuação|atuacao|em|com)",
        r"(?<!\d)(\d{1,2})\+\s*anos\b",
        r"(?:minimum|at\s+least|over)\s*[:\s]*(?:of\s+)?(\d{1,2})\s*\+?\s*years?(?:\s+of)?\s+(?:[a-z]+\s+){0,4}experience",
        r"(?<!\d)(\d{1,2})\+\s*years?\b",
        r"(?:cinco|five)\s*\+?\s*(?:anos|years?)\s+(?:de\s+)?(?:experiência|experiencia|atuação|atuacao|of\s+(?:[a-z]+\s+){0,3}experience|experience\b)",
    )
    years: list[int] = []
    for pat in patterns:
        for m in re.findall(pat, cleaned):
            if isinstance(m, str) and not m.isdigit():
                years.append(5)
                continue
            val = int(m)
            if 1 <= val <= 20:
                years.append(val)

    # "acima de 4 anos de experiência" / "more than 4 years of experience" equivale a 5+
    for m in re.findall(
        r"(?:acima\s+de|mais\s+de|superior\s+a|more\s+than|over)\s+(\d{1,2})\s*(?:anos|years?)\s+(?:de\s+)?(?:experiência|experiencia|atuação|atuacao|of\s+experience|experience\b)",
        cleaned,
    ):
        val = int(m)
        if 1 <= val <= 19:
            years.append(val + 1)
    return years


def _split_required_and_optional(desc_low: str) -> tuple[str, str]:
    """Separa requisitos obrigatórios da seção de diferenciais/nice-to-have para calibrar penalidades."""
    if not desc_low or len(desc_low) < 200:
        return desc_low, ""
    markers = (
        "será um diferencial",
        "sera um diferencial",
        "diferenciais",
        "requisitos desejáveis",
        "requisitos desejaveis",
        "competências desejáveis",
        "competencias desejaveis",
        "preferred qualifications",
        "nice to have",
        "bonus points",
        "benefícios",
        "beneficios",
    )
    cut_idx = len(desc_low)
    min_pos = int(len(desc_low) * 0.25)
    for m in markers:
        idx = desc_low.find(m, min_pos)
        if idx != -1 and idx < cut_idx:
            cut_idx = idx
    return desc_low[:cut_idx], desc_low[cut_idx:]


def _detect_explicit_onsite_hybrid(title_low: str, loc_low: str, desc_low: str) -> bool:
    if any(k in title_low for k in ("híbrido", "hibrido", "hybrid", "presencial", "on-site", "onsite")):
        return True
    has_strong_remote = any(
        m in desc_low
        for m in (
            "100% remoto", "100% home office", "fully remote",
            "remote – brazil", "remote - brazil", "modelo remoto", "trabalho 100% remoto",
            "vaga 100% remota", "remote-first",
        )
    )
    if has_strong_remote:
        return False
    strong_hybrid_onsite = (
        "modelo híbrido", "modelo hibrido", "modelos híbridos", "modelos hibridos",
        "formato híbrido", "formato hibrido",
        "regime híbrido", "regime hibrido", "trabalho híbrido", "trabalho hibrido",
        "atuação híbrida", "atuacao hibrida", "vaga híbrida", "vaga hibrida",
        "hybrid work model", "days in the office",
        "dias presenciais", "modelo presencial", "regime presencial", "100% presencial",
        "trabalho presencial", "atuação presencial", "atuacao presencial", "vaga presencial",
        "local de trabalho: local", "vale-transporte", "vale transporte",
        "ônibus fretado", "onibus fretado", "refeitório no local", "refeitorio no local",
        "refeição no local", "refeicao no local", "restaurante na empresa",
    )
    if any(m in desc_low for m in strong_hybrid_onsite):
        return True
    # Mercado Livre / Gupy / LinkedIn costumam terminar a descrição com "Presencial" isolado
    if re.search(r"(?:^|[.!?:]\s+|\n)\s*presencial\s*[.!]?\s*$", desc_low.strip()):
        return True
    # Falso positivo clássico do LinkedIn (f_WT=2): "Remoto (Cidade fora do RJ)" sem nenhum sinal de remoto na descrição
    m_loc = re.match(r"^\s*remoto\s*\(([^)]+)\)", loc_low)
    if m_loc and len(desc_low.strip()) >= 120:
        inner_low = m_loc.group(1).strip().lower()
        is_generic_or_rj = any(
            ok in inner_low
            for ok in (
                "brasil", "brazil", "latam", "worldwide", "anywhere",
                "qualquer lugar", "rio de janeiro", "rj", "remoto", "remote",
            )
        )
        if not is_generic_or_rj:
            combined = f"{title_low} {desc_low}"
            any_remote_signal = any(
                k in combined
                for k in (
                    "remoto", "remote", "home office", "homeoffice", "teletrabalho",
                    "anywhere", "work from home", "wfh", "à distância", "a distancia",
                )
            )
            if not any_remote_signal:
                return True
    return False


def _detect_non_rj_residency_requirement(desc_low: str) -> bool:
    """Detecta exigência de residir em outro estado (ex: 'Residir em São Paulo/SP') mesmo em vagas ditas remotas."""
    if not desc_low:
        return False
    # Ignora cláusulas condicionais ("se você reside em Campinas...", "caso resida...")
    cleaned = re.sub(
        r"(?:se\s+voc[êe]\s+reside|se\s+residir|caso\s+(?:voc[êe]\s+)?resida|if\s+you\s+(?:live|reside))[^.;\n]{0,120}",
        " ",
        desc_low,
    )
    pat = re.compile(
        r"(?<!p)(?:residir|morar|necess[áa]rio\s+residir|exclusiv[oa]\s+para\s+residentes|must\s+reside)\s+(?:em|na|no|in)\s+([^\n.;]{2,45})",
        re.IGNORECASE,
    )
    for m in pat.finditer(cleaned):
        ctx = m.group(1).lower()
        if any(rj in ctx for rj in ("rio de janeiro", "/rj", "- rj", "(rj)")):
            continue
        if any(city in ctx for city in NON_RJ_RESIDENCY_CITIES):
            return True
    return False


class JobMatcher:
    def __init__(self, profile: dict[str, Any], resume_text: str = "") -> None:
        self.profile = profile
        self.resume_text = resume_text

    def score_job(self, job: Job) -> MatchResult:
        title_low = job.title.lower()
        title_norm = _norm_title_for_match(job.title)
        title_core = _strip_seniority_for_title_match(title_norm)
        loc_low = f"{job.location} {job.country}".lower()
        desc_low = (job.description or "").lower()
        full_text = f"{job.title} {job.company} {job.location} {' '.join(job.raw_tags)} {job.description}".lower()

        if job.source == "linkedin_posts" and not is_real_hiring_post(job.description or ""):
            return MatchResult(
                job=job,
                total_score=0.0,
                content_score=0.0,
                title_score=0.0,
                skills_score=0.0,
                seniority_score=0.0,
                location_score=0.0,
                location_bucket="excluded",
                excluded=True,
                exclude_reason="Post sem vaga acionável (artigo/opinião)",
            )

        # 1. Exclusões óbvias por título (antes de remover senioridade para manter Staff/Principal/Director/Intern)
        for bad in self.profile.get("exclude_title_keywords", []):
            if _has_term(title_low, bad) or _has_term(title_norm, bad):
                return MatchResult(
                    job=job,
                    total_score=0.0,
                    content_score=0.0,
                    title_score=0.0,
                    skills_score=0.0,
                    seniority_score=0.0,
                    location_score=0.0,
                    location_bucket="excluded",
                    excluded=True,
                    exclude_reason=f"Título excluído ({bad.strip()})",
                )

        # 1b. Exclusão de vagas remotas restritas a EUA/Europa (não elegíveis do Brasil)
        is_brazil_confirmed = (
            job.source == "bridglabs"
            or "Brazil-Confirmed" in (job.raw_tags or [])
            or any(ok in loc_low for ok in ("latam", "latin america", "brazil", "brasil", "worldwide", "anywhere", "global"))
        )
        if not is_brazil_confirmed and (
            any(h in loc_low or h in title_low for h in US_EU_ONLY_HINTS)
            or any(h in desc_low for h in US_EU_DESC_RESIDENCY_HINTS)
        ):
            return MatchResult(
                job=job,
                total_score=0.0,
                content_score=0.0,
                title_score=0.0,
                skills_score=0.0,
                seniority_score=0.0,
                location_score=0.0,
                location_bucket="excluded",
                excluded=True,
                exclude_reason="Restrita a EUA/Europa (não contrata residente no Brasil)",
            )

        # 1c. Exclusão de agregadores/reposters conhecidos (Jobgether) e posts em espanhol puro
        comp_low = (job.company or "").lower().strip()
        if comp_low in ("jobgether", "mercor") or "jobgether" in comp_low:
            return MatchResult(
                job=job,
                total_score=0.0,
                content_score=0.0,
                title_score=0.0,
                skills_score=0.0,
                seniority_score=0.0,
                location_score=0.0,
                location_bucket="excluded",
                excluded=True,
                exclude_reason=f"Agregador/plataforma excluída ({job.company})",
            )

        if job.source == "linkedin_posts":
            es_markers = ("¡estamos contratando", "desarrollador", "en español", "buscamos desarrollador", "experiencia en ", "postulate", "postúlate")
            pt_markers = ("vaga ", "oportunidade", "desenvolvedor", "analista", "engenheiro", "currículo", "candidatura", "benefícios")
            es_hits = sum(1 for m in es_markers if m in title_low or m in desc_low)
            pt_hits = sum(1 for m in pt_markers if m in title_low or m in desc_low)
            if es_hits >= 2 and pt_hits == 0:
                return MatchResult(
                    job=job,
                    total_score=0.0,
                    content_score=0.0,
                    title_score=0.0,
                    skills_score=0.0,
                    seniority_score=0.0,
                    location_score=0.0,
                    location_bucket="excluded",
                    excluded=True,
                    exclude_reason="Post LinkedIn em espanhol (fora do foco PT/EN)",
                )

        reasons: list[str] = []
        if job.source == "bridglabs" or "Brazil-Confirmed" in (job.raw_tags or []):
            reasons.append("Contratação confirmada p/ Brasil (BridgLabs)")

        # 2. Score de Título (0 - 18) — peso reduzido para priorizar competências/experiência real
        roles = self.profile.get("target_roles", {})
        title_variants = (title_low, title_norm, title_core)
        title_score = 0.0
        matched_tier = None
        for term in roles.get("tier_1_core", []):
            if any(_has_term(tv, term) for tv in title_variants):
                title_score = 18.0
                matched_tier = f"Cargo core ({term})"
                break
        if title_score == 0.0:
            for term in roles.get("tier_2_strong", []):
                if any(_has_term(tv, term) for tv in title_variants):
                    title_score = 15.0
                    matched_tier = f"Cargo forte ({term})"
                    break
        if title_score == 0.0:
            for term in roles.get("tier_3_adjacent", []):
                if any(_has_term(tv, term) for tv in title_variants):
                    title_score = 11.0
                    matched_tier = f"Cargo adjacente ({term})"
                    break
        if title_score == 0.0:
            for kw in (
                "ai", "ia", "inteligência artificial", "inteligencia artificial",
                "dados", "data", "analytics", "bi", "automação", "automacao", "automation",
                "llm", "llms", "agentes", "ml", "processos", "operações", "operacoes",
                "projetos", "pmo", "ambiental", "químic", "quimic",
            ):
                if any(_has_term(tv, kw) for tv in title_variants):
                    title_score = 8.0
                    matched_tier = f"Sinal no título ({kw})"
                    break

        if matched_tier:
            reasons.append(matched_tier)

        # 3. Score de Skills & Experiência (0 - 50) — protagonista do ranking (dedup por conceito + retorno decrescente)
        skills_cfg = self.profile.get("skills", {})
        matched_skills: list[str] = []
        seen_concepts: set[str] = set()
        matched_groups: set[str] = set()
        raw_skill_pts = 0.0

        groups_weights = (
            ("core_ai_automation", 4.5),
            ("data_bi_cloud", 4.2),
            ("chemical_process_env", 4.3),
            ("management_business", 3.6),
        )
        for group_name, pts in groups_weights:
            for skill in skills_cfg.get(group_name, []):
                if _has_term(full_text, skill):
                    matched_skills.append(skill)
                    matched_groups.add(group_name)
                    concept = SKILL_CONCEPT_MAP.get(skill.lower().strip(), skill.lower().strip())
                    if concept not in seen_concepts:
                        seen_concepts.add(concept)
                        raw_skill_pts += pts

        # Bônus de sinergia quando a vaga combina 2+ pilares reais da sua experiência (ex: IA + Dados, Processos + BI)
        if len(matched_groups) >= 2 and len(seen_concepts) >= 4:
            raw_skill_pts += 3.0

        dedup_skills = list(dict.fromkeys(matched_skills))
        if raw_skill_pts <= 30.0:
            skills_score = raw_skill_pts
        else:
            skills_score = 30.0 + (raw_skill_pts - 30.0) * 0.55
        skills_score = min(50.0, skills_score)

        # Compensação conservadora quando a descrição ainda não foi coletada vs snippet curto
        desc_len = len((job.description or "").strip())
        if desc_len < 120:
            if title_score >= 18.0 and skills_score < 8.0:
                skills_score = 8.0
                reasons.append("Descrição ausente (aguardando coleta)")
            elif title_score >= 14.0 and skills_score < 5.0:
                skills_score = 5.0
                reasons.append("Descrição ausente (aguardando coleta)")
        elif desc_len < 350:
            if title_score >= 18.0 and skills_score < 22.0:
                skills_score = 22.0
                reasons.append("Descrição curta (snippet)")
            elif title_score >= 14.0 and skills_score < 16.0:
                skills_score = 16.0
                reasons.append("Descrição curta (snippet)")

        if title_score == 0.0 and skills_score < 16.0:
            return MatchResult(
                job=job,
                total_score=0.0,
                content_score=0.0,
                title_score=0.0,
                skills_score=skills_score,
                seniority_score=0.0,
                location_score=0.0,
                location_bucket="excluded",
                matched_skills=dedup_skills[:10],
                excluded=True,
                exclude_reason="Baixa aderência de título e competências",
            )

        if dedup_skills:
            reasons.append(f"{len(seen_concepts)} competências ({len(dedup_skills)} termos)")

        # 4. Senioridade realista: checa SWE Sênior, Júnior e Sênior ANTES de preferred ("Project/Product Manager" ou "Coordenador" Sênior)
        sen_cfg = self.profile.get("seniority_preferences", {})
        seniority_score = 6.0
        desc_head = desc_low[:300]
        is_desc_senior = bool(re.search(r"\bn[ií]vel\s*:\s*s[êe]nior\b", desc_head))
        if any(_has_term(title_low, p) or _has_term(title_norm, p) for p in sen_cfg.get("hardcore_swe_penalties", [])):
            seniority_score = -14.0
            reasons.append("SWE Sênior puro (acima do foco)")
        elif any(_has_term(title_low, h) or _has_term(title_norm, h) for h in ("pl/sr", "jr/pl")):
            seniority_score = 10.0
            reasons.append("Senioridade ideal")
        elif any(_has_term(title_low, s) or _has_term(title_norm, s) for s in sen_cfg.get("deprioritized", [])):
            seniority_score = -8.0
            reasons.append("Senioridade abaixo do perfil (Estágio/Trainee)")
        elif any(_has_term(title_low, s) or _has_term(title_norm, s) for s in sen_cfg.get("moderate_senior", [])) or is_desc_senior:
            seniority_score = -6.0
            reasons.append("Nível Sênior (stretch)")
        elif any(_has_term(title_low, s) or _has_term(title_norm, s) for s in sen_cfg.get("junior_acceptable", [])):
            seniority_score = 10.0 if ("analista" in title_low or "analyst" in title_low) else 9.0
            reasons.append("Nível Júnior/Analista (aderente)")
        elif any(_has_term(title_low, s) or _has_term(title_norm, s) for s in sen_cfg.get("preferred", [])):
            seniority_score = 10.0
            reasons.append("Senioridade ideal (Analista/Pleno)")
        elif _has_term(title_low, "associate") or _has_term(title_norm, "associate"):
            seniority_score = 8.0
            reasons.append("Senioridade aderente (Associate)")
        elif any(_has_term(title_low, s) or _has_term(title_norm, s) for s in sen_cfg.get("specialist_neutral", ["especialista", "specialist"])):
            seniority_score = 6.0
            reasons.append("Nível Especialista")

        # 5. Penalidades honestas por GAPS, domínio e staffing
        gap_penalty = 0.0
        missing_hints: list[str] = []

        exp_years = _extract_required_years(full_text)
        if exp_years:
            max_req_years = max(exp_years)
            if max_req_years >= 5:
                return MatchResult(
                    job=job,
                    total_score=0.0,
                    content_score=0.0,
                    title_score=title_score,
                    skills_score=round(skills_score, 1),
                    seniority_score=seniority_score,
                    location_score=0.0,
                    location_bucket="excluded",
                    matched_skills=dedup_skills[:10],
                    missing_hints=[f"Exige {max_req_years}+ anos exp."],
                    excluded=True,
                    exclude_reason=f"Exige {max_req_years}+ anos de experiência",
                )
            if max_req_years == 4:
                gap_penalty += 3.5
                missing_hints.append("Exige 4+ anos exp.")
                reasons.append("Stretch (4+ anos exp.)")

        # Separa requisitos principais de diferenciais/nice-to-have
        req_desc, opt_desc = _split_required_and_optional(desc_low)
        req_text = f"{job.title} {job.company} {job.location} {' '.join(job.raw_tags)} {req_desc}".lower()

        # Bloqueio de escopo contábil/financeiro operacional puro (ex: conciliação bancária sem dados/automação/projetos)
        fin_hits = sum(1 for m in PURE_FINANCE_ACCOUNTING_MARKERS if m in full_text)
        has_data_ai_pm_anchor = any(
            _has_term(full_text, k)
            for k in (
                "python", "sql", "llm", "llms", "agentes", "ai agents",
                "automação de processos", "n8n", "make", "zapier", "pmo",
                "gestão de projetos", "project manager", "ciência de dados", "engenharia química",
            )
        )
        if (fin_hits >= 2 or (fin_hits >= 1 and ("financeiro" in title_low or "contábil" in title_low or "contabil" in title_low))) and not has_data_ai_pm_anchor:
            return MatchResult(
                job=job,
                total_score=0.0,
                content_score=0.0,
                title_score=title_score,
                skills_score=round(skills_score, 1),
                seniority_score=seniority_score,
                location_score=0.0,
                location_bucket="excluded",
                matched_skills=dedup_skills[:10],
                excluded=True,
                exclude_reason="Escopo financeiro/contábil operacional sem dados/projetos",
            )

        # Bloqueio de escopo Biologia / Fauna / Meio Biótico sem vínculo com Eng. Química/Ambiental industrial
        biotic_hits = sum(1 for m in BIOTIC_NON_CHEM_MARKERS if m in full_text)
        has_chem_env_anchor = any(
            k in req_text for k in ("engenharia química", "engenharia quimica", "engenharia ambiental", "efluentes", "utilidades")
        )
        if biotic_hits >= 2 and not has_chem_env_anchor:
            return MatchResult(
                job=job,
                total_score=0.0,
                content_score=0.0,
                title_score=title_score,
                skills_score=round(skills_score, 1),
                seniority_score=seniority_score,
                location_score=0.0,
                location_bucket="excluded",
                matched_skills=dedup_skills[:10],
                excluded=True,
                exclude_reason="Escopo de Biologia/Fauna/Meio Biótico",
            )

        non_resume_stack = [
            "java", "c#", ".net", "golang", "rust", "ruby", "php", "scala",
            "spark", "pyspark", "kafka", "airflow", "dbt", "snowflake", "terraform",
            "pytorch", "tensorflow", "fine-tuning", "rlhf",
            "tableau", "lookml", "qlik", "microstrategy", "azure data factory", "azure data platform",
            "aspen", "hysys", "autocad", "revit", "sap", "salesforce",
            "react", "angular", "vue", "typescript", "node.js", "swift", "kotlin",
            "florestal", "agronomia", "biologia", "geologia",
        ]
        req_missing: list[str] = []
        opt_missing: list[str] = []
        for t in non_resume_stack:
            if _has_term(req_text, t):
                req_missing.append(t)
            elif opt_desc and _has_term(opt_desc, t):
                opt_missing.append(t)

        tool_pen = min(15.0, len(req_missing) * 2.5 + min(4.0, len(opt_missing) * 0.8))
        if tool_pen > 0:
            gap_penalty += tool_pen
            all_missing = req_missing + opt_missing
            missing_hints.extend(all_missing[:5])
            if req_missing:
                reasons.append(f"Gaps: {', '.join(req_missing[:3])}")
            elif opt_missing:
                reasons.append(f"Diferenciais fora do CV: {', '.join(opt_missing[:2])}")

        # Penalidade para especialização em ferramenta fora do CV explícita no título ou foco exclusivo
        if _has_term(title_low, "tableau") and not _has_term(req_text, "power bi"):
            gap_penalty += 12.0
            reasons.append("Especialização exclusiva em Tableau")
        if any(_has_term(title_low, k) for k in ("salesforce", "sap")):
            gap_penalty += 12.0
            reasons.append("Especialização em ERP/CRM fora do CV")
        if _has_term(title_low, "mobile") and any(
            k in desc_low for k in ("aplicativo mobile", "app mobile", "apps móveis", "apps moveis", "deep links")
        ):
            gap_penalty += 12.0
            reasons.append("Foco em Produto App Mobile")
        if (
            "previous experience as a software engineer" in req_text
            or "experiência prévia como desenvolvedor" in req_text
            or "bachelor of software engineering or computer science" in req_text
        ) and not any(_has_term(title_low, k) for k in ("ai", "ia", "data", "dados", "analytics", "automation", "automação")):
            gap_penalty += 10.0
            reasons.append("Exige background prévio em Eng. de Software")

        # Penalidade para operações de Call Center / BPO / Cobrança
        bpo_hits = sum(1 for m in CALL_CENTER_BPO_MARKERS if _has_term(full_text, m))
        if bpo_hits >= 2:
            gap_penalty += 10.0
            reasons.append("Foco em Call Center/BPO")

        # Penalidade para Meio Físico/Geotecnia sem vínculo com Química/Processos
        if (
            any(k in full_text for k in ("meio físico", "meio fisico", "geotecnia", "hidrogeologia"))
            and not any(k in full_text for k in ("engenharia química", "engenharia quimica", "efluentes", "água"))
        ):
            gap_penalty += 6.0
            reasons.append("Foco em Meio Físico/Geotecnia")

        # Penalidade leve para bancos de talentos / staffing evergreen (para não dominar o topo)
        comp_norm = normalize_company_name(job.company)
        is_staffing = any(s in comp_norm for s in STAFFING_COMPANIES)
        if is_staffing:
            gap_penalty += 11.0
            reasons.append("Banco de talentos / staffing")

        # Score de conteúdo normalizado (0 - 100) já descontando gaps (máx: 18 título + 50 skills + 10 senioridade = 78)
        content_raw = max(0.0, title_score + skills_score + seniority_score - gap_penalty)
        content_score = round(min(100.0, (content_raw / 78.0) * 100.0), 1)

        # 6. Localização & Modelo (Apenas Remoto real ou Estado do RJ; presencial fora do RJ bloqueado)
        loc_cfg = self.profile.get("location_preferences", {})
        remote_kws = loc_cfg.get("remote_keywords", [])
        rj_kws = loc_cfg.get("rj_keywords", [])
        remote_bonus = float(loc_cfg.get("remote_bonus", 12.0))
        rj_bonus = float(loc_cfg.get("rj_bonus", 11.0))
        allow_out_of_state_onsite = bool(loc_cfg.get("allow_out_of_state_onsite", False))
        out_min = float(loc_cfg.get("out_of_state_min_content_score", 85.0))

        explicit_hybrid_or_onsite = (
            job.work_mode in ("hybrid", "onsite")
            or _detect_explicit_onsite_hybrid(title_low, loc_low, desc_low)
        )
        explicit_non_rj_residency = _detect_non_rj_residency_requirement(desc_low)
        title_mentions_other_city = (
            any(c in title_low for c in NON_RJ_CITY_TITLE_HINTS)
            and not any(r in title_low for r in ("remoto", "remote", "home office"))
        )
        # Se a vaga veio marcada como work_mode='remote' mas tem cidade estrangeira específica (ex: Mexico City) sem sinal de remoto/Brasil/LATAM
        is_foreign_city_without_remote = (
            bool(job.location)
            and not any(_has_term(loc_low, k) for k in remote_kws)
            and not any(_has_term(loc_low, k) for k in ("brasil", "brazil", "latam", "latin america"))
            and not any(k in f"{title_low} {desc_low}" for k in ("remote", "remoto", "home office", "anywhere", "latam", "brazil", "brasil"))
        )
        is_remote = (
            (not explicit_hybrid_or_onsite)
            and (not explicit_non_rj_residency)
            and (not title_mentions_other_city)
            and (not is_foreign_city_without_remote)
            and (job.work_mode == "remote" or any(_has_term(loc_low, k) for k in remote_kws))
        )
        is_rj = any(_has_term(loc_low, k) for k in rj_kws)
        sp_mg_kws = loc_cfg.get("sp_mg_keywords", [
            "são paulo", "sao paulo", "/sp", "- sp", "(sp)", "campinas", "barueri", "alphaville",
            "minas gerais", "belo horizonte", "/mg", "- mg", "(mg)",
        ])
        is_sp_mg = any(
            _has_term(loc_low, k) or _has_term(title_low, k) or (explicit_non_rj_residency and _has_term(desc_low, k))
            for k in sp_mg_kws
        )

        if is_remote:
            location_bucket = "remote"
            location_score = min(15.0, remote_bonus)
            reasons.append("Remoto")
        elif is_rj:
            location_bucket = "rj"
            location_score = min(15.0, rj_bonus)
            reasons.append("Estado do RJ")
        elif allow_out_of_state_onsite and is_sp_mg and content_score >= out_min and not explicit_non_rj_residency:
            location_bucket = "out_of_state_highlight"
            location_score = 3.0
            reasons.append("Destaque SP/MG (fit muito alto)")
        else:
            return MatchResult(
                job=job,
                total_score=0.0,
                content_score=content_score,
                title_score=title_score,
                skills_score=round(skills_score, 1),
                seniority_score=seniority_score,
                location_score=0.0,
                location_bucket="out_of_state_filtered",
                matched_skills=dedup_skills[:10],
                missing_hints=missing_hints[:6],
                excluded=True,
                exclude_reason=(
                    "Exige residir fora do RJ"
                    if explicit_non_rj_residency
                    else "Presencial/híbrido fora do RJ (foco: Remoto ou RJ)"
                ),
            )

        early_bonus = 0.0
        if "early_applicant" in (job.raw_tags or []):
            early_bonus = 3.5
            reasons.append("Poucos candidatos (Early Applicant)")

        # Calibração para posts no feed do LinkedIn (diferencia recrutador direto vs página genérica de repost)
        post_bonus = 0.0
        if job.source == "linkedin_posts" and (title_score >= 8.0 or skills_score >= 22.0):
            has_direct_email = any(str(t).startswith("email:") for t in (job.raw_tags or [])) or bool(
                _extract_emails(job.description or "")
            )
            is_repost = "repost_aggregator" in (job.raw_tags or []) or is_repost_aggregator_post(
                job.company, job.description or ""
            )
            if is_repost:
                post_bonus = 2.0
                reasons.append("Página de divulgação/repost")
            elif has_direct_email:
                post_bonus = 9.0
                reasons.append("Post direto com e-mail")
            else:
                post_bonus = 6.0
                reasons.append("Post direto de recrutador")

        # Total calibrado (máx realista ~94% com zero gaps)
        raw_total = title_score + skills_score + seniority_score + location_score + early_bonus + post_bonus - gap_penalty
        total_score = round(max(0.0, min(94.0, raw_total)), 1)

        return MatchResult(
            job=job,
            total_score=total_score,
            content_score=content_score,
            title_score=title_score,
            skills_score=round(skills_score, 1),
            seniority_score=seniority_score,
            location_score=location_score,
            location_bucket=location_bucket,
            matched_skills=dedup_skills[:12],
            missing_hints=missing_hints[:6],
            reasons=reasons,
        )

    def enrich_with_llm(self, matches: list[MatchResult], top_n: int = 10) -> None:
        """Opcional: se GEMINI_API_KEY ou OPENAI_API_KEY existir no .env, enriquece as top N vagas."""
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not gemini_key and not openai_key:
            return

        targets = matches[:top_n]
        if not targets:
            return

        resume_excerpt = (self.resume_text or self.profile.get("summary", ""))[:3500]
        jobs_payload = [
            {
                "idx": i,
                "title": m.job.title,
                "company": m.job.company,
                "location": m.job.location,
                "description": m.job.description[:1200],
            }
            for i, m in enumerate(targets)
        ]

        prompt = (
            "Você é um recrutador técnico analisando vagas para o candidato abaixo.\n"
            f"CURRÍCULO:\n{resume_excerpt}\n\n"
            f"VAGAS (JSON):\n{json.dumps(jobs_payload, ensure_ascii=False)}\n\n"
            "Responda APENAS um JSON válido no formato de lista: "
            '[{"idx": 0, "summary": "1 frase direta explicando o fit", "resume_tip": "1 frase com o que destacar no currículo para essa vaga"}]'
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
                    json={
                        "model": model,
                        "temperature": 0.2,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                    timeout=30,
                )
                resp.raise_for_status()
                text = resp.json()["choices"][0]["message"]["content"]

            cleaned = re.sub(r"^```json\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
            items = json.loads(cleaned)
            if isinstance(items, list):
                for item in items:
                    idx = item.get("idx")
                    if isinstance(idx, int) and 0 <= idx < len(targets):
                        targets[idx].llm_summary = item.get("summary")
                        targets[idx].llm_resume_tips = item.get("resume_tip")
        except Exception:
            return
