from __future__ import annotations

import re
from pathlib import Path
from pypdf import PdfReader


def extract_resume_text(pdf_path: str | Path) -> str:
    """Extrai o texto completo do currículo em PDF para uso no matcher e nos futuros agentes."""
    path = Path(pdf_path)
    if not path.exists():
        return ""
    reader = PdfReader(str(path))
    pages: list[str] = []
    for page in reader.pages:
        text = page.extract_text() or ""
        pages.append(text)
    full_text = "\n".join(pages)
    # Normaliza espaços excessivos mantendo quebras de linha
    full_text = re.sub(r"[ \t]+", " ", full_text)
    full_text = re.sub(r"\n{3,}", "\n\n", full_text)
    return full_text.strip()
