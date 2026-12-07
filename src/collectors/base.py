from __future__ import annotations

import re
import unicodedata
from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from ..models import Job


DEFAULT_HEADERS = {
    "User-Agent": "JobHunterAgent/1.0 (Personal Job Search Assistant)",
    "Accept": "application/json",
}

# Sites agregadores com paywall, spam, cadastro obrigatório ou redirecionamento que NÃO são a página real da vaga
BLOCKED_AGGREGATOR_DOMAINS = (
    "jobleads.com",
    "jobilize.com",
    "tribogestao.com",
    "jobgether.com",
    "jora.com",
    "trabajo.org",
    "jobsora.com",
    "flexjobs.com",
    "bebee.com",
    "jooble.org",
    "talent.com",
    "recruit.net",
    "remoterocketship.com",
    "vagando.com.br",
    "trabalhabrasil.com.br",
    "employed.com.br",
    "catho.com.br",
    "lensa.com",
    "jobrapido.com",
    "trovit.",
    "mitula.",
    "neuvoo.",
    "whatjobs.",
    "tiptopjob.",
    "opcaoempregos.",
    "learn4good.",
    "empregos.com.br",
    "bne.com.br",
    "adzuna.",
    "simplyhired.",
    "ziprecruiter.",
    "glassdoor.",
    "infojobs.com.br",
    "vagasdeemprego.",
    "netvagas.",
    "empregacampinas.",
    "riovagas.",
    "careerjet.",
    "jobisjob.",
    "jobtome.",
    "grabjobs.co",
    "myjobhelper.",
    "talentify.",
    "snagajob.",
    "appcast.",
    "sine.com.br",
    "vagasabertas.",
    "empregosrj.",
    "vagasrj.",
    "rjempregos.",
    "divulgavagas.",
    "portalempregos.",
    "vagascertas.",
    "vagasonline.",
    "dailyremote.com",
    "123vagas.",
    "careerstack.",
)

BLOCKED_AGGREGATOR_NAME_HINTS = (
    "jobilize",
    "tribo gestao",
    "tribo gestão",
    "jobleads",
    "bebee",
    "jooble",
    "jobgether",
    "trabajo",
    "jobsora",
    "jora",
    "lensa",
    "jobrapido",
    "talent.com",
    "remoterocketship",
    "trabalhabrasil",
    "catho",
    "bne",
    "dailyremote",
    "123vagas",
    "careerstack",
)

# Plataformas diretas e ATS oficiais (prioridade máxima ao escolher link de candidatura)
PREFERRED_JOB_DOMAINS = (
    "linkedin.com",
    "gupy.io",
    "gupy.com.br",
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "myworkdayjobs.com",
    "workday.com",
    "oraclecloud.com",
    "eightfold.ai",
    "dayforcehcm.com",
    "pinpointhq.com",
    "rippling.com",
    "solides.com.br",
    "vagas.com.br",
    "inhire.app",
    "breezy.hr",
    "workable.com",
    "recruitee.com",
    "kenoby.com",
    "abler.com.br",
    "icims.com",
    "successfactors.",
    "taleo.net",
    "bamboohr.com",
    "jobvite.com",
    "indeed.com",
)

COMPANY_ALIASES: dict[str, str] = {
    "gympass": "wellhub",
    "wellhub": "wellhub",
    "meli": "mercado livre",
    "mercadolibre": "mercado livre",
    "mercado livre": "mercado livre",
    "wildlifestudios": "wildlife studios",
    "scaleai": "scale ai",
    "quintoandar": "quintoandar",
    "rdstation": "rd station",
    "olxbrasil": "olx brasil",
    "vagas valgroup": "valgroup",
    "globalhitss": "hitss",
    "hitss brasil": "hitss",
    "accenture brasil": "accenture",
    "wsp in brazil": "wsp brasil",
    "wsp": "wsp brasil",
    "vinci energies e suas marcas de atuacao actemium axians e omexom": "vinci energies",
    "faca parte do time mercantil": "mercantil",
    "sandech consultoria em engenharia e gestao ltda": "sandech",
    "td synnex brasil": "td synnex",
    "bairesdev": "bairesdev",
}


def _strip_accents_norm(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", (text or "").lower().strip())
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", ascii_str).strip()


def normalize_company_name(company: str) -> str:
    norm = _strip_accents_norm(company)
    if norm in COMPANY_ALIASES:
        return COMPANY_ALIASES[norm]
    # Remove sufixos societários comuns apenas se sobrar algo significativo
    cleaned = re.sub(r"\b(ltda|s a|sa|inc|llc|corp|corporation|brasil|brazil|holding)\b", " ", norm)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if cleaned in COMPANY_ALIASES:
        return COMPANY_ALIASES[cleaned]
    return cleaned or norm


def normalize_job_title_key(title: str) -> str:
    t = _strip_accents_norm(title)
    t = re.sub(r"\b(remote work|remoto|home office|rio de janeiro rj|rio de janeiro|sao paulo|brasil|brazil)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:55]


def extract_linkedin_job_id(url: str) -> str:
    if not url or "linkedin.com" not in url.lower():
        return ""
    m = re.search(r"-(\d{6,})(?:/|\?|$)", url)
    if m:
        return m.group(1)
    m2 = re.search(r"/jobs/view/(\d{6,})(?:/|\?|$)", url)
    return m2.group(1) if m2 else ""


def clean_job_url(url: str) -> str:
    if not url:
        return ""
    raw = url.strip()
    parts = urlsplit(raw)
    if not parts.query:
        return raw
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
    new_query = urlencode(kept)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, ""))


def is_blocked_aggregator_url(url: str) -> bool:
    if not url:
        return True
    host = (urlsplit(url.strip()).netloc or url).lower()
    return any(dom in host for dom in BLOCKED_AGGREGATOR_DOMAINS)


def is_spam_job_payload(
    url: str,
    description: str = "",
    via: str = "",
    chosen_title: str = "",
) -> bool:
    if is_blocked_aggregator_url(url):
        return True
    if description and re.search(r"#J-\d{4,}-[A-Za-z0-9]+", description):
        return True
    host = (urlsplit((url or "").strip()).netloc or "").lower()
    is_preferred = any(dom in host for dom in PREFERRED_JOB_DOMAINS)
    if not is_preferred:
        meta_low = f"{via} {chosen_title}".lower()
        if any(h in meta_low for h in BLOCKED_AGGREGATOR_NAME_HINTS):
            return True
    return False


def strip_html(html_text: str | None) -> str:
    if not html_text:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    text = soup.get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def infer_work_mode(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("remote", "remoto", "home office", "anywhere", "worldwide", "qualquer lugar")):
        if any(k in low for k in ("híbrido", "hibrido", "hybrid")):
            return "hybrid"
        return "remote"
    if any(k in low for k in ("híbrido", "hibrido", "hybrid")):
        return "hybrid"
    if any(k in low for k in ("presencial", "on-site", "onsite", "in-person")):
        return "onsite"
    return "unknown"


class BaseCollector(ABC):
    name: str = "base"

    @abstractmethod
    def fetch(self, config: dict[str, Any]) -> list[Job]:
        raise NotImplementedError
