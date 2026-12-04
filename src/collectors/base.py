from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import Any

from bs4 import BeautifulSoup

from ..models import Job


DEFAULT_HEADERS = {
    "User-Agent": "JobHunterAgent/1.0 (Personal Job Search Assistant)",
    "Accept": "application/json",
}


def strip_html(html_text: str | None) -> str:
    if not html_text:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    text = soup.get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def infer_work_mode(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("remote", "remoto", "home office", "anywhere", "worldwide")):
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
