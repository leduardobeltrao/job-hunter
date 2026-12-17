from __future__ import annotations

import os
import re
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import requests

from ..models import Job
from .base import BaseCollector, DEFAULT_HEADERS, clean_job_url, infer_work_mode


APIFY_POST_SEARCH_URL = (
    "https://api.apify.com/v2/acts/harvestapi~linkedin-post-search/run-sync-get-dataset-items"
)
EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)
EMOJI_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+")

HIRING_SIGNALS = (
    "contratando",
    "vaga",
    "vagas",
    "oportunidade",
    "oportunidades",
    "hiring",
    "buscando",
    "procurando",
    "currículo",
    "curriculo",
    "cv",
    "candidatar",
    "candidate-se",
    "inscreva-se",
    "processo seletivo",
    "envie seu",
    "mande seu",
)

# Sinais concretos de post de vaga acionável (evita artigos/opiniões que apenas citam "vagas cresceram...")
CONCRETE_HIRING_CTA_MARKERS = (
    "estamos contratando",
    "estou contratando",
    "we are hiring",
    "we're hiring",
    "hiring for",
    "vaga aberta",
    "vagas abertas",
    "nova vaga",
    "vaga:",
    "vaga |",
    "vaga -",
    "vaga remota",
    "vaga para ",
    "vaga de ",
    "candidate-se",
    "inscreva-se",
    "candidatura:",
    "envie seu",
    "mande seu",
    "encaminhe seu",
    "mandar dm",
    "mande dm",
    "chama na dm",
    "comente ",
    "requisitos:",
    "atividades:",
    "principais atividades",
    "responsabilidades:",
    "benefícios:",
    "beneficios:",
    "modalidade:",
    "contratação:",
    "contratacao:",
    "inscreva-se:",
    "acesse o link",
    "garanta sua vaga",
)

REPOST_AUTHOR_HINTS = (
    "vagas home office",
    "vagas remotas",
    "sóremoto",
    "soremoto",
    "empregoshub",
    "recruta |",
    "divulga vagas",
    "comunidade de vagas",
    "portal de vagas",
    "mural de vagas",
    "radar de vagas",
    "assessoria",
)

REPOST_BODY_MARKERS = (
    "apenas divulgamos as vagas",
    "comunidade de vagas",
    "siga a página para mais vagas",
    "siga a pagina para mais vagas",
    "mais vagas 100% remotas em",
    "precisa de ajuda com currículo",
    "precisa de ajuda com curriculo",
    "ajuda com currículo, linkedin",
    "ajuda com curriculo, linkedin",
)

POST_FOOTER_CUT_PATTERNS = (
    r"📲\s*PRECISA DE AJUDA COM CURR[ÍI]CULO.*",
    r"PRECISA DE AJUDA COM CURR[ÍI]CULO.*",
    r"⚠️?\s*Importante:\s*apenas divulgamos.*",
    r"Siga a p[áa]gina para mais vagas.*",
    r"Quer mais vagas\?.*",
    r"🔗?\s*Mais vagas(?:\s+100%\s+remotas)?\s+em:.*",
    r"Compartilhe com sua rede!.*",
    r"🔔\s*Ative o sino para acompanhar.*",
)

ROLE_EXTRACT_PATTERNS = (
    r"(?:estamos\s+contratando|estou\s+contratando|contratando|vaga(?:s)?\s+aberta(?:s)?|nova\s+vaga|vaga\s+remota|vaga|oportunidade)[:\s|–—-]+([^\n.!?;]{5,95})",
    r"(?:vaga(?:s)?\s+(?:de|para))[:\s-]+([^\n.!?;]{5,95})",
    r"(?:buscando|procurando)(?:\s+um(?:a)?)?\s+([^\n.!?;]{5,95})",
)


def _extract_emails(text: str) -> list[str]:
    found: list[str] = []
    for m in EMAIL_RE.findall(text or ""):
        low = m.lower()
        if any(bad in low for bad in ("example.com", "sentry.io", "linkedin.com", "w3.org")):
            continue
        if low not in [x.lower() for x in found]:
            found.append(m)
    return found


def strip_post_header_and_footers(text: str) -> str:
    """Remove cabeçalho gerado pelo coletor e rodapés promocionais de páginas de repost."""
    cleaned = text or ""
    cleaned = re.sub(
        r"^Autor(?:\s+do\s+post)?\s*:[^\n]*\n+(?:(?:Contato direto|E-mail direto[^\n]*):[^\n]*\n+)?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    for pat in POST_FOOTER_CUT_PATTERNS:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE | re.DOTALL)
    return cleaned.strip()


def extract_post_apply_urls(text: str) -> list[str]:
    """Extrai links reais de candidatura no corpo do post, ignorando rodapés de canais de vagas."""
    body = strip_post_header_and_footers(text)
    found: list[str] = []
    for raw in URL_RE.findall(body):
        u = raw.rstrip(".,;:!?)")
        low = u.lower()
        if any(skip in low for skip in ("linkedin.com/in/", "linkedin.com/posts/", "linkedin.com/feed/")):
            continue
        if u not in found:
            found.append(u)
    return found


JOB_SEEKER_MARKERS = (
    "#opentowork",
    "open to work",
    "open to new opportunities",
    "looking for my next",
    "looking for a new role",
    "looking for new opportunities",
    "seeking a new role",
    "seeking new opportunities",
    "currently looking for",
    "actively looking for",
    "i'm looking for a",
    "i am looking for a",
    "em busca de recolocação",
    "em busca de recolocacao",
    "buscando recolocação",
    "buscando recolocacao",
    "em busca de novas oportunidades",
    "em busca de uma nova oportunidade",
    "buscando uma nova oportunidade",
    "buscando novas oportunidades",
    "disponível para novas oportunidades",
    "disponivel para novas oportunidades",
    "estou disponível para",
    "estou disponivel para",
    "procurando minha próxima",
    "procurando minha proxima",
    "se souber de alguma vaga",
    "quem puder indicar",
    "aceito indicações",
    "aceito indicacoes",
    "meu currículo",
    "meu curriculo",
    "my resume",
    "here is my cv",
)


OPINION_OR_BULLETIN_MARKERS = (
    "radar de oportunidades",
    "boletim de vagas",
    "resumo de vagas",
    "baixo match com um perfil",
    "dicas de currículo",
    "dicas de curriculo",
    "por que seu currículo",
    "por que seu curriculo",
    "como passar na entrevista",
    "o algoritmo do ats",
)


def is_real_hiring_post(content: str) -> bool:
    """Valida se o post é uma vaga real acionável e não um artigo de opinião ou candidato pedindo vaga."""
    body = strip_post_header_and_footers(content)
    low = body.lower()
    if len(body) < 40:
        return False
    if any(m in low for m in JOB_SEEKER_MARKERS):
        return False
    if any(m in low for m in OPINION_OR_BULLETIN_MARKERS):
        return False
    if not any(sig in low for sig in HIRING_SIGNALS):
        return False

    has_email = bool(_extract_emails(body))
    has_apply_url = bool(extract_post_apply_urls(body))
    has_concrete_cta = any(marker in low for marker in CONCRETE_HIRING_CTA_MARKERS)
    if has_email or has_apply_url or has_concrete_cta:
        return True
    return False


def is_repost_aggregator_post(author_or_company: str, content: str) -> bool:
    """Detecta páginas genéricas de repost/divulgação ou upsell de currículo vs recrutadores/gestores diretos."""
    author_low = (author_or_company or "").lower()
    content_low = (content or "").lower()
    if any(h in author_low for h in REPOST_AUTHOR_HINTS):
        return True
    if any(m in content_low for m in REPOST_BODY_MARKERS):
        return True
    return False


def clean_post_title(raw_title: str) -> str:
    """Limpa emojis, tags promocionais e prefixos/sufixos ruidosos mantendo o título e a empresa reais."""
    title = raw_title or ""
    has_prefix = title.startswith("[Post LinkedIn]")
    if has_prefix:
        title = title[len("[Post LinkedIn]"):].strip()

    title = EMOJI_RE.sub(" ", title).strip()
    # Remove colchetes de ruído como [100% HOME OFFICE], [URGÊNCIA TECH], [CLT], [REMOTO]
    title = re.sub(
        r"\[(?:\s*(?:100%\s*)?(?:home\s*office|remoto|remota|urg[êe]ncia(?:\s+tech)?|urgente|vaga(?:\s+remota)?|clt|pj|pcd)\s*)\]",
        " ",
        title,
        flags=re.IGNORECASE,
    )
    # Remove prefixos repetitivos como "VAGA:", "VAGA |", "VAGA REMOTA |", "remota para"
    title = re.sub(
        r"^(?:vaga(?:\s+remota|\s+aberta)?|nova\s+vaga|oportunidade|estamos\s+contratando|contratando)\s*[:|–—-]+\s*",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(r"^(?:vaga\s+)?remota\s+(?:de|para)\s+", "", title, flags=re.IGNORECASE)
    # Remove sufixos ruidosos preservando o nome da empresa (ex: "| BHS", "(Ânima Educação)")
    title = re.sub(
        r"\s*[|–—-]+\s*(?:home\s*office|100%\s*remoto|100%\s*home\s*office|remoto|clt|pj|efetivo|encerra\s+hoje[!.]*)\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(
        r"\s*[|–—-]+\s*(?:home\s*office|100%\s*remoto|100%\s*home\s*office|clt|pj|efetivo)\b",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(r"\s+", " ", title).strip(" -:|,.!?*")
    return f"[Post LinkedIn] {title}" if (has_prefix and title) else title


_BAD_TITLE_EXACT = {
    "pré-requisitos", "pre-requisitos", "requisitos", "requirements",
    "what you bring", "what you'll do", "responsabilidades", "atividades",
    "principais atividades", "benefícios", "beneficios", "diferenciais",
    "sobre a vaga", "sobre a empresa", "como se candidatar", "nice to have",
    "qualificações", "qualificacoes", "o que buscamos", "o que oferecemos",
}


def _is_valid_title_candidate(cand: str) -> bool:
    if not cand or not (5 <= len(cand) <= 95):
        return False
    low = cand.lower().strip(" :|-–—")
    if low in _BAD_TITLE_EXACT:
        return False
    if low.startswith(("http", "bem ", "para ", "se você", "se voce", "quer ", "confira ", "acesse ")):
        return False
    # Evita fragmentos de frase que começam com letra minúscula sem sigla/cargo
    if cand[0].islower() and not any(k in low for k in ("ai ", "ia ", "data ", "dados", "python", "power bi", "engenheir", "analista", "desenvolvedor", "coordenador", "gerente")):
        return False
    return True


def _infer_post_title(content: str, fallback_label: str) -> str:
    first_lines = [ln.strip() for ln in (content or "").splitlines()[:10] if ln.strip()]
    for line in first_lines[:3]:
        # Linhas como "📢 VAGA REMOTA | GERENTE DE PROJETOS ESPECIALISTA | CLT"
        if "|" in line and re.search(r"\b(vaga|oportunidade|contratando|hiring)\b", line, re.IGNORECASE):
            parts = [clean_post_title(p) for p in line.split("|")]
            meaningful = [
                p for p in parts
                if len(p) >= 4
                and p.lower() not in ("vaga", "vagas", "vaga remota", "home office", "remoto", "remota", "clt", "pj", "efetivo")
                and _is_valid_title_candidate(p)
            ]
            if meaningful:
                joined = " | ".join(meaningful[:2])
                if 5 <= len(joined) <= 95:
                    return f"[Post LinkedIn] {joined}"

    joined_first = "\n".join(first_lines[:6])
    for pat in ROLE_EXTRACT_PATTERNS:
        m = re.search(pat, joined_first, flags=re.IGNORECASE)
        if m:
            cand = clean_post_title(m.group(1))
            if _is_valid_title_candidate(cand):
                return f"[Post LinkedIn] {cand}"

    for line in first_lines:
        cand = clean_post_title(line)
        if len(cand) >= 8 and _is_valid_title_candidate(cand):
            return f"[Post LinkedIn] {cand}"
    return f"[Post LinkedIn] Vaga via Post ({fallback_label})"


_COMPANY_NOISE = {
    "remoto", "remota", "híbrido", "hibrido", "presencial", "brasil", "brazil",
    "clt", "pj", "efetivo", "home office", "100% remoto", "vaga", "vagas",
    "power bi", "powerbi", "dados", "revops", "logística", "logistica",
    "curitiba", "são paulo", "sao paulo", "rio de janeiro", "urgente",
    "pleno", "sênior", "senior", "júnior", "junior", "especialista",
    "paid in usd", "product & quality", "cloud & ai agents", "ai agents",
    "microsoft fabric", "databricks", "python", "sql", "aws", "azure",
    "dados e ia", "operações", "operacoes", "latam", "usd", "remote",
}


def _clean_company_candidate(raw: str) -> str:
    c = EMOJI_RE.sub(" ", raw or "").strip(" -:|,.!?*()[]\"'“”")
    c = re.sub(r"\s+", " ", c).strip()
    if not c or len(c) < 2 or len(c) > 55:
        return ""
    low = c.lower()
    if low in _COMPANY_NOISE:
        return ""
    if re.match(r"^\d{1,2}/\d{1,2}(/\d{2,4})?$", c):
        return ""
    if "+" in c or any(tok in low for tok in ("paid in ", "usd", "r$", "dólar", "dolar", "microsoft fabric", "power bi", "ai agents", "databricks")):
        return ""
    if any(low.startswith(p) for p in ("remoto", "preferência", "preferencia", "http", "vaga", "100%", "home office")):
        return ""
    if len(c.split()) > 5:
        return ""
    return c


def extract_post_company(content: str, title: str = "", fallback_author: str = "") -> str:
    """Infere o nome real da empresa contratante a partir do título ou corpo do post."""
    clean_t = clean_post_title(title or "")
    # 1) Padrão no título: "... | NomeEmpresa" ou "... (NomeEmpresa)"
    if "|" in clean_t:
        tail = clean_t.split("|")[-1].strip()
        cand = _clean_company_candidate(tail)
        if cand:
            return cand
    m_par = re.search(r"\(([^()]{2,45})\)\s*$", clean_t)
    if m_par:
        cand = _clean_company_candidate(m_par.group(1))
        if cand:
            return cand

    body = strip_post_header_and_footers(content or "")
    # 2) Padrões explícitos no corpo do post
    body_patterns = (
        r"(?:^|\n)\s*(?:Empresa|Cliente|Companhia|Sobre a empresa)\s*[:–—-]\s*([A-ZÀ-Ú0-9][^\n,|.;]{1,50})",
        r"(?:^|\n)\s*(?:A|O)\s+([A-ZÀ-Ú][A-Za-zÀ-ú0-9&.\- ]{1,38}?)\s+(?:é\s+uma|é\s+um|está\s+contratando|está\s+buscando|busca\s+um)",
        r"\b(?:trabalhar\s+na|venha\s+para\s+a|time\s+da|equipe\s+da)\s+([A-ZÀ-Ú][A-Za-zÀ-ú0-9&.\- ]{1,35}?)(?:[!.,\n]|\s+(?:e|com|para|como)\b)",
    )
    for pat in body_patterns:
        m = re.search(pat, body)
        if m:
            cand = _clean_company_candidate(m.group(1))
            if cand:
                return cand

    if fallback_author:
        cleaned_author = re.sub(r"\s*\(Post LinkedIn\)\s*$", "", fallback_author, flags=re.IGNORECASE).strip()
        return f"{cleaned_author} (Post LinkedIn)"
    return "Empresa (Post LinkedIn)"


def _parse_posted_at(posted_at: Any) -> str:
    if isinstance(posted_at, dict):
        d = posted_at.get("date") or posted_at.get("timestamp")
        if isinstance(d, str) and d.strip():
            return d.strip()[:10]
        if isinstance(d, (int, float)) and d > 0:
            ts = d / 1000.0 if d > 1e12 else d
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    if isinstance(posted_at, str) and posted_at.strip():
        return posted_at.strip()[:10]
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class LinkedInPostsCollector(BaseCollector):
    """Caça posts reais de contratação no feed do LinkedIn via Apify (sem cookies)."""

    name = "linkedin_posts"

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        if not config.get("enabled", True):
            return []

        token = os.getenv("APIFY_API_TOKEN", "").strip()
        if not token:
            print("[INFO] linkedin_posts ignorado (defina APIFY_API_TOKEN no .env para ativar).")
            return []

        raw_queries = config.get("apify_queries") or []
        if not raw_queries:
            return []

        max_posts_total = int(config.get("max_posts_total", 28))
        posted_limit = str(config.get("posted_limit", "week"))
        per_query_max = max(5, max_posts_total // max(1, len(raw_queries)))

        hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        seen_urls: set[str] = set()
        seen_apply_urls: dict[str, int] = {}
        results: list[Job] = []

        for q_cfg in raw_queries:
            query_str = (q_cfg.get("q") or "").strip()
            label = (q_cfg.get("label") or "Geral").strip()
            default_loc = (q_cfg.get("default_location") or "Remoto (Brasil)").strip()
            if not query_str:
                continue

            payload = {
                "searchQueries": [query_str],
                "maxPosts": per_query_max,
                "postedLimit": posted_limit,
                "sortBy": "date",
                "profileScraperMode": "short",
            }
            try:
                resp = requests.post(
                    APIFY_POST_SEARCH_URL,
                    headers=hdr,
                    params={"timeout": 75},
                    json=payload,
                    timeout=90,
                )
                if resp.status_code not in (200, 201):
                    print(f"[AVISO] linkedin_posts Apify ({label}) retornou HTTP {resp.status_code}")
                    continue
                items = resp.json()
                if not isinstance(items, list):
                    continue
            except Exception as exc:
                print(f"[AVISO] linkedin_posts Apify falhou em '{label}': {exc}")
                continue

            for item in items:
                link = clean_job_url((item.get("linkedinUrl") or item.get("shareLinkedinUrl") or "").strip())
                if not link or link in seen_urls:
                    continue
                content = (item.get("content") or "").strip()
                if not is_real_hiring_post(content):
                    continue

                seen_urls.add(link)
                author_obj = item.get("author") if isinstance(item.get("author"), dict) else {}
                author_name = (author_obj.get("name") or "Recrutador").strip()
                author_info = (author_obj.get("info") or "").strip()

                emails = _extract_emails(content)
                apply_urls = extract_post_apply_urls(content)
                primary_apply = apply_urls[0].lower() if apply_urls else ""
                is_repost = is_repost_aggregator_post(f"{author_name} {author_info}", content)

                # Evita duplicar a mesma vaga repostada por múltiplas páginas com mesmo link de candidatura
                if primary_apply and primary_apply in seen_apply_urls:
                    prev_idx = seen_apply_urls[primary_apply]
                    prev_is_repost = "repost_aggregator" in results[prev_idx].raw_tags
                    if not (prev_is_repost and not is_repost):
                        continue
                    # Substitui o repost genérico pelo post de recrutador direto
                    results[prev_idx] = None  # type: ignore[assignment]

                title = _infer_post_title(content, label)
                published_at = _parse_posted_at(item.get("postedAt"))

                header_lines = [
                    f"Autor: {author_name}" + (f" ({author_info})" if author_info else "") + f" | Frente: {label}"
                ]
                if emails:
                    header_lines.append(f"E-mail direto no post: {', '.join(emails)}")
                else:
                    header_lines.append("Contato direto: comentar ou mandar DM para o autor no post do LinkedIn.")
                if primary_apply:
                    header_lines.append(f"Link direto de candidatura no post: {apply_urls[0]}")

                description = "\n".join(header_lines) + "\n\n" + content
                work_mode = infer_work_mode(f"{default_loc} {title} {content}")
                loc = default_loc
                if work_mode == "unknown" and "remoto" in default_loc.lower():
                    work_mode = "remote"
                elif work_mode in ("onsite", "hybrid") and "remoto" in default_loc.lower():
                    loc = "Brasil (verificar cidade no post)"

                post_id = str(item.get("id") or "").strip()
                if not post_id:
                    post_id = re.sub(r"[^a-zA-Z0-9_-]", "", urlsplit(link).path.split("/")[-1])[:50]

                tags = ["linkedin_post", label]
                if emails:
                    tags.append(f"email:{emails[0]}")
                if is_repost:
                    tags.append("repost_aggregator")
                if primary_apply:
                    tags.append(f"apply_url:{primary_apply}")

                job_obj = Job(
                    external_id=f"lipost_{post_id}",
                    source="linkedin_posts",
                    title=title,
                    company=extract_post_company(content, title, author_name),
                    location=loc,
                    work_mode=work_mode,
                    country="Brasil",
                    url=link,
                    description=description,
                    published_at=published_at,
                    raw_tags=tags,
                )
                if primary_apply:
                    seen_apply_urls[primary_apply] = len(results)
                results.append(job_obj)

        return [r for r in results if r is not None]
