from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from .applier import _iter_targets, _maybe_open_apply_tab, _try_upload_resume, build_form_answers, fill_standard_fields_on_page
from .collectors.linkedin_posts import extract_post_apply_urls
from .db import JobDatabase
from .resume_tailor import detect_language, detect_track, generate_tailored_kit

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "jobs.db"
PROFILE_PATH = BASE_DIR / "config" / "candidate_profile.json"
APPLIES_DIR = BASE_DIR / "data" / "applies"

APPLY_ATTEMPTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS apply_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    url TEXT NOT NULL,
    ats_type TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    filled_count INTEGER DEFAULT 0,
    unfilled_required_json TEXT DEFAULT '[]',
    answers_json TEXT DEFAULT '[]',
    screenshot_before TEXT DEFAULT '',
    screenshot_after TEXT DEFAULT '',
    detail TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_apply_attempts_job ON apply_attempts(job_id);
CREATE INDEX IF NOT EXISTS idx_apply_attempts_created ON apply_attempts(created_at DESC);
"""


def init_apply_db(db_path: Path = DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(APPLY_ATTEMPTS_SCHEMA)


def load_candidate_profile(profile_path: Path = PROFILE_PATH) -> dict[str, Any]:
    if not profile_path.exists():
        raise FileNotFoundError(f"Perfil do candidato não encontrado em {profile_path}")
    return json.loads(profile_path.read_text(encoding="utf-8"))


def detect_ats(url: str, source: str = "") -> str:
    u = (url or "").lower()
    s = (source or "").lower()
    if "greenhouse.io" in u or "gh_jid=" in u or s == "greenhouse":
        return "greenhouse"
    if "jobs.lever.co" in u or s == "lever":
        return "lever"
    if "jobs.ashbyhq.com" in u or "ashbyhq.com" in u or s == "ashby":
        return "ashby"
    if "smartrecruiters.com" in u or s == "smartrecruiters":
        return "smartrecruiters"
    if "gupy.io" in u or s == "gupy":
        return "gupy"
    if "inhire.app" in u or "inhire.com" in u or s == "inhire":
        return "inhire"
    if "myworkdayjobs.com" in u or s == "workday":
        return "workday"
    if "jobs.bridglabs.com" in u or s == "bridglabs":
        return "bridglabs"
    if "linkedin.com" in u or s.startswith("linkedin"):
        return "linkedin"
    if "forms.cloud.microsoft" in u or "forms.office.com" in u:
        return "msforms"
    if "docs.google.com/forms" in u:
        return "gforms"
    return "other"


def count_submitted_today(db_path: Path = DB_PATH) -> int:
    init_apply_db(db_path)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM apply_attempts WHERE status = 'submitted' AND created_at LIKE ?",
            (f"{today}%",),
        ).fetchone()
        return int(row[0]) if row else 0


def list_apply_attempts(db_path: Path = DB_PATH, limit: int = 30) -> list[dict[str, Any]]:
    init_apply_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT a.*, j.title AS job_title, j.company AS job_company, j.total_score AS job_score
            FROM apply_attempts a
            LEFT JOIN jobs j ON j.id = a.job_id
            ORDER BY a.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            for k in ("unfilled_required_json", "answers_json"):
                try:
                    item[k.replace("_json", "")] = json.loads(item.get(k) or "[]")
                except Exception:
                    item[k.replace("_json", "")] = []
            out.append(item)
        return out


def _record_attempt(
    db_path: Path,
    job_id: int,
    url: str,
    ats_type: str,
    mode: str,
    status: str,
    filled_count: int,
    unfilled_required: list[str],
    answers: list[dict[str, Any]],
    screenshot_before: str = "",
    screenshot_after: str = "",
    detail: str = "",
) -> int:
    init_apply_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(str(db_path), timeout=15.0) as conn:
        cur = conn.execute(
            """
            INSERT INTO apply_attempts
            (job_id, url, ats_type, mode, status, filled_count, unfilled_required_json, answers_json, screenshot_before, screenshot_after, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                url,
                ats_type,
                mode,
                status,
                filled_count,
                json.dumps(unfilled_required, ensure_ascii=False),
                json.dumps(answers, ensure_ascii=False),
                screenshot_before,
                screenshot_after,
                detail,
                now,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def _notify_telegram(message_html: str) -> bool:
    """Envia alertas do Auto-Apply apenas se houver um bot dedicado do usuário (nunca usa o bot/chat do Lusga)."""
    load_dotenv(BASE_DIR / ".env", override=True)
    token = os.getenv("USER_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("USER_TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message_html, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=12,
        )
        return resp.status_code == 200
    except Exception:
        return False


def _detect_visible_captcha(page: Any) -> str | None:
    """Detecta CAPTCHA/verificação humana visível. Nunca tenta burlar — apenas pausa e sinaliza."""
    checks = [
        ("Cloudflare Turnstile", 'iframe[src*="challenges.cloudflare.com"], .cf-turnstile'),
        ("hCaptcha", 'iframe[src*="hcaptcha.com/captcha"], .h-captcha'),
        ("reCAPTCHA", 'iframe[src*="recaptcha/api2/anchor"], iframe[src*="recaptcha/api2/bframe"], iframe[src*="recaptcha/enterprise/anchor"]'),
        ("Arkose / FunCaptcha", 'iframe[src*="arkoselabs"], iframe[src*="funcaptcha"]'),
    ]
    for target in _iter_targets(page):
        for name, sel in checks:
            try:
                loc = target.locator(sel)
                count = loc.count()
                for i in range(min(count, 4)):
                    el = loc.nth(i)
                    if el.is_visible():
                        box = el.bounding_box()
                        # Ignora badges invisíveis/minúsculos; pega desafios visíveis reais
                        if box and box.get("width", 0) >= 80 and box.get("height", 0) >= 40:
                            return name
            except Exception:
                continue
    try:
        body_text = (page.locator("body").inner_text(timeout=2000) or "").lower()
        for phrase in ("verify you are human", "verifique se você é humano", "checking your browser"):
            if phrase in body_text:
                return f"Verificação humana ({phrase})"
    except Exception:
        pass
    return None


EXTRACT_FIELDS_JS = """
() => {
  const fields = [];
  let seq = 0;

  function isVisible(el) {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function getLabel(el) {
    const parts = [];
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.innerText.trim()) parts.push(lbl.innerText.trim());
      } catch (e) {}
    }
    if (parts.length === 0) {
      const parentLabel = el.closest('label');
      if (parentLabel && parentLabel.innerText.trim()) parts.push(parentLabel.innerText.trim());
    }
    if (el.getAttribute('aria-label')) parts.push(el.getAttribute('aria-label').trim());
    if (parts.length === 0) {
      const ariaLblBy = el.getAttribute('aria-labelledby');
      if (ariaLblBy) {
        const ref = document.getElementById(ariaLblBy);
        if (ref && ref.innerText.trim()) parts.push(ref.innerText.trim());
      }
    }
    if (parts.length === 0) {
      const container = el.closest('li.application-question, .application-question, .field, .form-field, li, .ashby-application-form-field-entry');
      if (container) {
        const q = container.querySelector('.text, .application-label, legend, label, h4, h5');
        if (q && q.innerText.trim() && q.innerText.trim().length < 650) {
          parts.push(q.innerText.trim());
        }
      }
    }
    if (parts.length === 0 && el.placeholder) parts.push(el.placeholder.trim());
    const uniq = [];
    for (const p of parts) {
      const clean = p.replace(/\\s+/g, ' ').trim();
      if (clean && !uniq.includes(clean)) uniq.push(clean);
    }
    return uniq.join(' | ').slice(0, 650);
  }

  function getGroupQuestionLabel(el) {
    const container = el.closest('li.application-question, .application-question, fieldset, .field, .form-field, .ashby-application-form-field-entry');
    if (container) {
      const candidates = container.querySelectorAll('.text, .application-label, legend, h4, h5, .label');
      for (const q of candidates) {
        if (q.querySelector('input[type="radio"]')) continue;
        const txt = (q.innerText || '').replace(/\\s+/g, ' ').trim();
        if (txt && txt.length < 650) return txt;
      }
    }
    const pDiv = el.closest('div') && el.closest('div').parentElement;
    if (pDiv && pDiv.innerText) {
      const firstLine = pDiv.innerText.split('\\n').map(s => s.trim()).filter(Boolean)[0] || '';
      if (firstLine && firstLine.length > 8 && firstLine.length < 260) return firstLine;
    }
    return getLabel(el);
  }

  const radioGroups = new Map();
  const els = document.querySelectorAll('input, textarea, select');
  for (const el of els) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || (tag === 'select' ? 'select' : tag)).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'file'].includes(type)) continue;
    if (el.disabled || el.readOnly) continue;
    if (!isVisible(el)) continue;

    const uid = `jh_${++seq}`;
    el.setAttribute('data-jh-uid', uid);

    if (type === 'radio') {
      const gname = el.getAttribute('name') || uid;
      const optLabel = getLabel(el) || el.value || '';
      const qLabel = getGroupQuestionLabel(el);
      const isReq = !!(
        el.required ||
        el.getAttribute('aria-required') === 'true' ||
        /[*\\u2731]/.test(qLabel) ||
        /\\bobrigat[oó]ri/i.test(qLabel)
      );
      if (!radioGroups.has(gname)) {
        radioGroups.set(gname, {
          uid,
          tag: 'input',
          type: 'radiogroup',
          role: 'radiogroup',
          name: gname,
          id: el.id || '',
          placeholder: '',
          label: qLabel,
          required: isReq,
          value: el.checked ? optLabel : '',
          options: [],
        });
      }
      const grp = radioGroups.get(gname);
      if (isReq) grp.required = true;
      if (el.checked) grp.value = optLabel;
      grp.options.push({ value: el.value || optLabel, text: optLabel, uid });
      continue;
    }

    const label = getLabel(el);
    const req = !!(
      el.required ||
      el.getAttribute('aria-required') === 'true' ||
      /[*\\u2731]/.test(label) ||
      /\\bobrigat[oó]ri/i.test(label)
    );
    const options = [];
    if (tag === 'select') {
      for (const opt of el.options) {
        if (opt.value || opt.text) {
          options.push({ value: opt.value, text: (opt.text || '').trim() });
        }
      }
    }
    const role = (el.getAttribute('role') || '').toLowerCase();
    const cls = (el.className && typeof el.className === 'string') ? el.className : '';
    fields.push({
      uid,
      tag,
      type,
      role,
      name: el.getAttribute('name') || '',
      id: el.id || '',
      class_name: cls,
      placeholder: el.getAttribute('placeholder') || '',
      label,
      required: req,
      value: (type === 'checkbox') ? (el.checked ? 'checked' : '') : (el.value || ''),
      options: options.slice(0, 40),
    });
  }
  for (const grp of radioGroups.values()) {
    fields.push(grp);
  }
  return fields;
}
"""


def _extract_form_fields(page: Any) -> list[tuple[Any, dict[str, Any]]]:
    """Retorna lista de (frame_ou_page, field_dict) para todos os campos visíveis."""
    results: list[tuple[Any, dict[str, Any]]] = []
    for target in _iter_targets(page):
        try:
            items = target.evaluate(EXTRACT_FIELDS_JS)
            if isinstance(items, list):
                for item in items:
                    results.append((target, item))
        except Exception:
            continue
    return results


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _pick_select_option(options: list[dict[str, str]], desired_keywords: list[str]) -> str | None:
    valid = [o for o in options if o.get("text") and not re.match(r"^(select|selecione|--|\s*$)", o["text"].strip(), re.I)]
    for kw in desired_keywords:
        kw_l = kw.lower()
        for o in valid:
            if kw_l in o["text"].lower() or kw_l in (o.get("value") or "").lower():
                return o["text"]
    return None


def _match_deterministic_value(
    field: dict[str, Any],
    profile: dict[str, Any],
    job: dict[str, Any],
    lang: str,
    qa_map: dict[str, str],
) -> tuple[str | bool | None, float, str]:
    """Retorna (valor, confiança, motivo) usando regras determinísticas sobre candidate_profile.json."""
    ident = profile.get("identity", {})
    auth = profile.get("work_authorization", {})
    comp = profile.get("compensation", {})
    edu = profile.get("education", {})
    exp = profile.get("experience_years", {})
    defs = profile.get("defaults", {})

    hay = _normalize(f"{field.get('label', '')} {field.get('name', '')} {field.get('id', '')} {field.get('placeholder', '')}")
    ftype = field.get("type", "")
    options = field.get("options") or []

    # Checkboxes e selects de privacidade / LGPD / termos de consentimento
    if ftype == "checkbox":
        if any(k in hay for k in ("privacy", "privacidade", "lgpd", "gdpr", "consent", "termos", "terms", "política", "policy", "acknowledge", "agree", "concordo")):
            return True, 0.95, "Consentimento de privacidade/LGPD"
        return None, 0.0, ""

    if options and any(k in hay for k in ("consent to the processing", "agree to the terms", "privacy policy", "personal data", "lgpd", "gdpr", "termos deste documento", "consent term")):
        picked = _pick_select_option(options, ["i agree", "yes", "sim", "concordo", "accept", "aceito", "agree"])
        if picked:
            return picked, 0.94, "Consentimento de privacidade/LGPD"

    # Ignora radio solto não agrupado
    if ftype == "radio":
        return None, 0.0, ""

    # Ignora campos condicionais ("If Yes...", "If so...", "Caso sim...") quando a pergunta COMEÇA com condição
    label_norm = _normalize(field.get("label", ""))
    if (
        re.match(r"^(if the previous|if yes|if so\b|caso sim|se sim|if you answered yes|what type of disability|qual tipo de defici)", label_norm)
        or any(k in hay for k in ("if the previous", "if you answered yes", "what type of disability", "qual tipo de deficiência"))
    ):
        return None, 0.0, ""

    # Identidade básica
    if any(k in hay for k in ("first name", "first_name", "firstname", "primeiro nome", "given name")):
        return ident.get("first_name"), 0.98, "identity.first_name"
    if any(k in hay for k in ("last name", "last_name", "lastname", "sobrenome", "family name")):
        return ident.get("last_name"), 0.98, "identity.last_name"
    if any(k in hay for k in ("full name", "full_name", "fullname", "nome completo")) or (
        re.search(r"\b(name|nome)\b", hay)
        and not any(x in hay for x in ("company", "empresa", "school", "escola", "university", "universidade", "faculdade", "instituicao", "instituição", "curso", "preferred", "social", "pronoun", "relative", "individual", "friend", "referral", "acquaintance", "parente", "indicou", "quem", "sobrenome", "primeiro"))
    ):
        return ident.get("full_name"), 0.95, "identity.full_name"
    if ftype == "email" or "e-mail" in hay or "email" in hay:
        return ident.get("email"), 0.99, "identity.email"
    if ftype == "tel" or any(k in hay for k in ("phone", "telefone", "celular", "whatsapp", "mobile")):
        return ident.get("phone_intl") if lang == "en" else ident.get("phone_br"), 0.97, "identity.phone"
    if "linkedin" in hay:
        return ident.get("linkedin"), 0.99, "identity.linkedin"
    if "github" in hay:
        return ident.get("github"), 0.99, "identity.github"
    if any(k in hay for k in ("portfolio", "portfólio", "website", "personal site", "other website")):
        return ident.get("portfolio") or ident.get("github"), 0.90, "identity.portfolio"

    # Localização / País / Cidade
    if re.search(r"\b(country|país|pais)\b", hay) and "code" not in hay:
        if options:
            picked = _pick_select_option(options, ["brazil", "brasil"])
            if picked:
                return picked, 0.95, "identity.country"
        return ident.get("country_en") if lang == "en" else ident.get("country_pt"), 0.92, "identity.country"
    if re.search(r"\b(location|localização|localizacao|city|cidade)\b", hay) or any(k in hay for k in ("where are you based", "onde você mora")):
        return ident.get("city_en") if lang == "en" else ident.get("city_pt"), 0.93, "identity.city"

    # Data de nascimento e Idade (calculada dinamicamente a partir de identity.birth_date)
    birth_str = (ident.get("birth_date") or "").strip()
    if birth_str:
        if any(k in hay for k in ("data de nascimento", "birth date", "date of birth", "dob", "nascimento")):
            if ftype == "date":
                m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", birth_str)
                if m:
                    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}", 0.96, "identity.birth_date"
            return birth_str, 0.95, "identity.birth_date"
        if re.search(r"\b(idade|age)\b", hay):
            m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", birth_str)
            if m:
                d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                today = datetime.now()
                age = today.year - y - ((today.month, today.day) < (mo, d))
                return str(age), 0.95, "identity.age"

    # Empresa atual / cargo atual
    if any(k in hay for k in (
        "current company",
        "empresa atual",
        "current employer",
        "company where you work",
        "empresa em que você trabalha",
        "empresa em que voce trabalha",
        "empresa onde trabalha",
    )) or re.search(r"\borg\b", hay):
        return ident.get("current_company"), 0.92, "identity.current_company"
    if any(k in hay for k in ("current title", "current role", "cargo atual")):
        return ident.get("current_title_en") if lang == "en" else ident.get("current_title_pt"), 0.90, "identity.current_title"

    # Disponibilidade presencial diária fora do RJ (ex.: Campinas, São Paulo, etc.)
    if any(k in hay for k in ("on-site", "onsite", "presencial")) and any(
        c in hay for c in ("campinas", "são paulo", "sao paulo", "curitiba", "belo horizonte", "florianópolis", "porto alegre")
    ) and "rio de janeiro" not in hay:
        if options:
            picked = _pick_select_option(options, ["no", "não", "nao"])
            if picked:
                return picked, 0.90, "work_authorization.onsite_outside_rj"
        return ("No" if lang == "en" else "Não"), 0.88, "work_authorization.onsite_outside_rj"

    # Como soube da vaga
    if any(k in hay for k in ("how did you hear", "como ficou sabendo", "como soube", "source", "referral")):
        if options:
            picked = _pick_select_option(options, ["linkedin", "job board", "career", "website", "other", "outro"])
            if picked:
                return picked, 0.90, "defaults.hear_about"
        return defs.get("hear_about", "LinkedIn"), 0.88, "defaults.hear_about"

    # Salário atual / último salário
    if any(k in hay for k in ("current or last salary", "current salary", "last salary", "salário atual", "salario atual", "último salário", "ultimo salario")):
        return comp.get("current_salary_brl", "6500"), 0.88, "compensation.current_salary"

    # Pretensão salarial inteligente por modalidade:
    # - Realocação fora do RJ: R$ 10.500 (R$ 10k-12k)
    # - Presencial / Híbrido no Estado do RJ: R$ 7.800 (R$ 7,5k-8k)
    # - Remoto Brasil: R$ 6.800 (R$ 6,5k-7k; ou R$ 6.500 se Jr/Associate)
    if any(k in hay for k in ("salary", "compensation", "pretensão", "pretensao", "pretenção", "pretencao", "remuneração", "remuneracao", "expected pay")):
        is_brl = any(k in hay for k in ("r$", "brl", "clt", "pretens", "pretenç", "reais")) or lang != "en"
        is_inhire_mask = "inhire" in _normalize(job.get("url", "")) or "pretensão salarial como clt" in hay
        numeric_only = (
            ftype == "number"
            or is_inhire_mask
            or any(k in hay for k in ("only the numeric", "numeric value", "apenas o valor numérico", "apenas o valor numerico", "mínima", "minima"))
        )
        job_ctx_txt = _normalize(f"{job.get('location', '')} {job.get('title', '')} {job.get('work_mode', '')} {(job.get('description') or '')[:800]}")
        is_remote = any(r in job_ctx_txt for r in ("remoto", "remote", "homeoffice", "home office"))
        is_reloc = (
            any(c in job_ctx_txt for c in ("campinas", "são paulo", "sao paulo", "curitiba", "belo horizonte", "florianópolis", "porto alegre"))
            and "rio de janeiro" not in job_ctx_txt
            and not is_remote
        )
        is_rj_onsite = (
            not is_remote
            and not is_reloc
            and any(rj in job_ctx_txt for rj in ("rio de janeiro", "duque de caxias", "macaé", "macae", "niterói", "niteroi", "rj", "presencial", "híbrido", "hibrido"))
        )
        is_junior = any(jr in _normalize(job.get("title", "")) for jr in ("junior", "júnior", "jr", "associate", "assistente"))
        if is_brl:
            if is_reloc:
                val = comp.get("salary_brl_relocation_monthly", "10500") if numeric_only else comp.get("salary_brl_relocation_range")
            elif is_rj_onsite:
                val = comp.get("salary_brl_rj_onsite_monthly", "7800") if numeric_only else comp.get("salary_brl_rj_onsite_range")
            else:
                base_num = "6500" if is_junior else comp.get("salary_brl_remote_monthly", "6800")
                val = base_num if numeric_only else comp.get("salary_brl_remote_range")
        else:
            val = comp.get("salary_usd_annual", "55000") if numeric_only else comp.get("salary_usd_range")
        return val, 0.86, "compensation"

    # Disponibilidade para viagens
    if any(k in hay for k in ("viagem", "viagens", "travel", "disponibilidade para viajar")):
        ok_trv = bool(auth.get("travel_ok", True))
        ans_kws = ["sim", "yes"] if ok_trv else ["não", "nao", "no"]
        if options:
            picked = _pick_select_option(options, ans_kws)
            if picked:
                return picked, 0.92, "work_authorization.travel_ok"
        return ("Yes" if ok_trv else "No") if lang == "en" else ("Sim" if ok_trv else "Não"), 0.90, "work_authorization.travel_ok"

    # CNH / Carteira de habilitação
    if any(k in hay for k in ("cnh", "habilitação", "habilitacao", "driver's license", "driving license")):
        cnh = auth.get("driver_license", "B")
        if options:
            picked = _pick_select_option(options, [f"categoria {cnh.lower()}", cnh.lower(), "sim", "yes"])
            if picked:
                return picked, 0.90, "work_authorization.driver_license"
        return f"Categoria {cnh}" if lang != "en" else f"Category {cnh}", 0.88, "work_authorization.driver_license"

    # Regime de contratação (CLT / PJ / Ambos)
    if any(k in hay for k in ("regime", "modelo de contratação", "modelo de contratacao", "clt ou pj", "tipo de contrato")):
        if options:
            picked = _pick_select_option(options, ["ambos", "indiferente", "clt e pj", "clt", "pj", "both"])
            if picked:
                return picked, 0.90, "work_authorization.contract_types"
        return auth.get("contract_types", "CLT ou PJ (ambos)"), 0.88, "work_authorization.contract_types"

    # Disponibilidade para trabalho remoto ou híbrido no RJ
    if any(k in hay for k in ("modelo remoto", "trabalho remoto", "trabalhar remotamente", "work remotely", "remote work")):
        ok_rem = bool(auth.get("remote_ok", True))
        ans_kws = ["sim", "yes"] if ok_rem else ["não", "nao", "no"]
        if options:
            picked = _pick_select_option(options, ans_kws)
            if picked:
                return picked, 0.94, "work_authorization.remote_ok"
        return ("Yes" if ok_rem else "No") if lang == "en" else ("Sim" if ok_rem else "Não"), 0.92, "work_authorization.remote_ok"

    if any(k in hay for k in ("modelo híbrido", "modelo hibrido", "trabalho híbrido", "trabalho hibrido", "hybrid")) and any(
        rj in hay for rj in ("rio de janeiro", "rj")
    ):
        ok_hyb = bool(auth.get("hybrid_rj_ok", True))
        ans_kws = ["sim", "yes"] if ok_hyb else ["não", "nao", "no"]
        if options:
            picked = _pick_select_option(options, ans_kws)
            if picked:
                return picked, 0.94, "work_authorization.hybrid_rj_ok"
        return ("Yes" if ok_hyb else "No") if lang == "en" else ("Sim" if ok_hyb else "Não"), 0.92, "work_authorization.hybrid_rj_ok"

    # Disponibilidade / Notice period
    if any(k in hay for k in ("notice period", "start date", "when can you start", "disponibilidade", "início", "inicio")):
        return auth.get("notice_period_en") if lang == "en" else auth.get("notice_period_pt"), 0.88, "work_authorization.notice_period"

    # Autorização de trabalho / Sponsorship
    if any(k in hay for k in ("sponsorship", "visa", "visto")):
        needs_spon = bool(auth.get("require_sponsorship_us", True)) if ("us" in hay or "united states" in hay or "u.s." in hay) else bool(auth.get("require_sponsorship_brazil", False))
        ans_kws = ["yes", "sim"] if needs_spon else ["no", "não", "nao"]
        if options:
            picked = _pick_select_option(options, ans_kws)
            if picked:
                return picked, 0.85, "work_authorization.sponsorship"
        return ("Yes" if needs_spon else "No") if lang == "en" else ("Sim" if needs_spon else "Não"), 0.82, "work_authorization.sponsorship"

    if any(k in hay for k in ("authorized to work", "legally authorized", "autorizado a trabalhar", "direito de trabalhar")):
        ok_br = bool(auth.get("authorized_brazil", True))
        ok_us = bool(auth.get("authorized_us", False))
        authorized = ok_us if ("united states" in hay or "u.s." in hay or " us " in f" {hay} ") else ok_br
        ans_kws = ["yes", "sim"] if authorized else ["no", "não", "nao"]
        if options:
            picked = _pick_select_option(options, ans_kws)
            if picked:
                return picked, 0.85, "work_authorization"
        return ("Yes" if authorized else "No") if lang == "en" else ("Sim" if authorized else "Não"), 0.82, "work_authorization"

    # Idiomas (Inglês / Espanhol) e Níveis de Conhecimento (SQL, Power BI, Python, Excel, geral)
    if any(k in hay for k in ("spanish", "espanhol", "[es]")):
        if options:
            picked = _pick_select_option(options, ["intermediate ii", "intermediate", "intermediário", "intermediario", "b1", "b2"])
            if picked:
                return picked, 0.90, "languages.spanish"
        return profile.get("languages", {}).get("spanish", "Intermediate"), 0.88, "languages.spanish"

    if any(k in hay for k in ("english", "inglês", "ingles", "[en]")):
        if options:
            picked = _pick_select_option(options, ["fluent", "advanced", "avançado", "avancado", "c1", "professional"])
            if picked:
                return picked, 0.90, "languages.english"
        return profile.get("languages", {}).get("english", "Advanced / Fluent"), 0.88, "languages.english"

    if options and any(k in hay for k in ("nível de conhecimento", "nivel de conhecimento", "proficiência", "proficiencia", "senioridade", "knowledge level", "como você avalia seu conhecimento", "como voce avalia seu conhecimento", "já teve contato com", "ja teve contato com", "sua experiência com", "sua experiencia com")):
        if "aws" in hay:
            picked = _pick_select_option(options, ["contato configurando", "configurando", "avançado", "avancado", "advanced", "intermediário", "intermediario", "usuário", "usuario"])
            if picked:
                return picked, 0.90, "skills.aws"
        elif any(sk in hay for sk in ("gcp", "google cloud", "azure")):
            picked = _pick_select_option(options, ["não tive contato", "nao tive contato", "acadêmico", "academico", "básico", "basico", "none", "no experience"])
            if picked:
                return picked, 0.88, "skills.cloud_other"
        elif any(sk in hay for sk in ("sql", "power bi", "powerbi", "python", "excel", "bi", "dados", "data", "ia", "ai")):
            picked = _pick_select_option(options, ["avançado", "avancado", "advanced", "intermediário", "intermediario", "pleno"])
            if picked:
                return picked, 0.88, "skills.level"
        else:
            picked = _pick_select_option(options, ["pleno", "avançado", "avancado", "intermediário", "intermediario", "mid"])
            if picked:
                return picked, 0.82, "skills.level_general"

    # Formação / Universidade
    if any(k in hay for k in ("university", "universidade", "school", "instituição", "instituicao", "college")):
        return edu.get("university"), 0.88, "education.university"
    if any(k in hay for k in ("degree", "formação", "formacao", "graduação", "graduacao")):
        return edu.get("degree_en") if lang == "en" else edu.get("degree_pt"), 0.85, "education.degree"

    # Anos de experiência
    if any(k in hay for k in ("years of experience", "anos de experiência", "anos de experiencia", "how many years")):
        yrs = exp.get("total", 4)
        if "python" in hay:
            yrs = exp.get("python", 4)
        elif "sql" in hay:
            yrs = exp.get("sql", 4)
        elif "ai" in hay or "llm" in hay or "agent" in hay:
            yrs = exp.get("ai_agents", 2)
        elif "power bi" in hay or "bi" in hay:
            yrs = exp.get("power_bi", 4)
        return str(yrs), 0.84, "experience_years"

    # Parentes / amigos na empresa e Acessibilidade
    if any(k in hay for k in ("relatives", "parentes", "close friends", "acquaintances")):
        if options:
            picked = _pick_select_option(options, ["no", "não", "nao"])
            if picked:
                return picked, 0.92, "defaults.relatives_at_company"
        return "No" if lang == "en" else "Não", 0.90, "defaults.relatives_at_company"

    if any(k in hay for k in ("accessibility", "acessibilidade")):
        if options:
            picked = _pick_select_option(options, ["do not require", "não preciso", "nao preciso", "no", "não"])
            if picked:
                return picked, 0.92, "defaults.accessibility"
        return defs.get("accessibility", "I do not require any accessibility"), 0.88, "defaults.accessibility"

    # EEO / Diversidade (select nativo, radiogroup ou combobox React Select)
    if (options or field.get("role") == "combobox") and any(k in hay for k in ("gender", "gênero", "genero")):
        if options:
            picked = _pick_select_option(options, ["cisgender man", "homem cis", "male", "masculino", "man", "prefer not"])
            if picked:
                return picked, 0.90, "defaults.gender"
        return defs.get("gender", "Cisgender Man"), 0.85, "defaults.gender"

    if (options or field.get("role") == "combobox") and any(k in hay for k in ("lgbt", "disability", "disabilities", "pcd", "deficiência", "deficiencia")):
        if options:
            picked = _pick_select_option(options, ["no", "não", "nao", "do not wish", "prefer not"])
            if picked:
                return picked, 0.90, "defaults.eeo_no"
        return "No", 0.85, "defaults.eeo_no"

    if (options or field.get("role") == "combobox") and any(k in hay for k in ("sexual orientation", "orientação sexual", "orientacao sexual")):
        if options:
            picked = _pick_select_option(options, ["heterossexual", "heterosexual", "hétero", "hetero", "straight"])
            if picked:
                return picked, 0.92, "defaults.sexual_orientation"
        return (defs.get("sexual_orientation", "Heterosexual") if lang == "en" else defs.get("sexual_orientation_pt", "Heterossexual")), 0.90, "defaults.sexual_orientation"

    if (options or field.get("role") == "combobox") and any(k in hay for k in ("marital", "estado civil")):
        if options:
            picked = _pick_select_option(options, ["solteiro", "single"])
            if picked:
                return picked, 0.92, "defaults.marital_status"
        return (defs.get("marital_status", "Single") if lang == "en" else defs.get("marital_status_pt", "Solteiro")), 0.90, "defaults.marital_status"

    if (options or field.get("role") == "combobox") and any(k in hay for k in ("race", "ethnicity", "hispanic", "latino", "raça", "raca", "color/race", "cor ou raça", "cor ou raca")):
        if options:
            picked = _pick_select_option(options, ["branco", "branca", "white", "prefer not", "prefiro não"])
            if picked:
                return picked, 0.92, "defaults.race_ethnicity"
        return (defs.get("race_ethnicity", "White") if lang == "en" else defs.get("race_ethnicity_pt", "Branco")), 0.90, "defaults.race_ethnicity"

    if (options or field.get("role") == "combobox") and any(k in hay for k in ("veteran", "pronoun")):
        if options:
            picked = _pick_select_option(options, ["he/him", "ele/dele", "not a protected veteran", "prefer not", "decline"])
            if picked:
                return picked, 0.90, "defaults.eeo"
        else:
            return "He/him" if "pronoun" in hay else "I am not a protected veteran", 0.85, "defaults.eeo"

    # Perguntas abertas (textarea): "Why this company" / "Additional info" / "Cover letter" / experiência técnica
    if field.get("tag") == "textarea":
        q_is_pt = any(k in hay for k in ("comente", "experiência", "experiencia", "por que", "qual", "você", "voce"))
        if any(k in hay for k in ("azure", "gcp", "google cloud")):
            if lang == "en" and not q_is_pt:
                return (
                    "My production cloud experience is primarily on AWS (Athena, EKS/Kubernetes) alongside PostgreSQL/PostGIS, Python, and SQL data/AI pipelines. "
                    "With Azure/GCP I have conceptual familiarity with equivalent data and cloud services and ramp up quickly given my hands-on cloud architecture background."
                ), 0.85, "qa.cloud_transferable"
            return (
                "Atuo em produção principalmente com AWS (Athena, EKS/Kubernetes), PostgreSQL/PostGIS, Python e pipelines de dados e IA. "
                "Em Azure/GCP tenho familiaridade conceitual com serviços equivalentes de dados e cloud, com rápida adaptação prática pela experiência diária em arquitetura em nuvem."
            ), 0.85, "qa.cloud_transferable"
        if any(k in hay for k in ("how long have you worked", "experiência com", "experiencia com", "experience with")):
            if lang == "en":
                return (
                    "~4 years working with Python, SQL, and data/analytics pipelines (including PostgreSQL/PostGIS, AWS Athena/EKS, Power BI, and production AI/automation systems at Seazone)."
                ), 0.84, "qa.tech_experience"
            return (
                "Cerca de 4 anos atuando com Python, SQL e pipelines de dados/analytics (PostgreSQL/PostGIS, AWS Athena/EKS, Power BI e sistemas de IA/automação em produção na Seazone)."
            ), 0.84, "qa.tech_experience"
        if any(k in hay for k in ("why", "por que", "cover letter", "carta", "motivation", "interesse", "additional information", "informações adicionais", "tell us about")):
            return qa_map.get("why", ""), 0.82, "qa.why"
        if any(k in hay for k in ("project", "projeto", "achievement", "conquista")):
            return qa_map.get("project", ""), 0.82, "qa.project"

    return None, 0.0, ""


def _resolve_fields_with_llm(
    unfilled_fields: list[dict[str, Any]],
    profile: dict[str, Any],
    job: dict[str, Any],
    lang: str,
) -> dict[str, dict[str, Any]]:
    """Usa Gemini ou OpenAI (se configurados no .env) para responder campos customizados restantes."""
    if not unfilled_fields:
        return {}
    load_dotenv(BASE_DIR / ".env", override=True)
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not gemini_key and not openai_key:
        return {}

    compact_fields = [
        {
            "uid": f["uid"],
            "label": f["label"],
            "type": f["type"],
            "required": f["required"],
            "options": [o["text"] for o in (f.get("options") or [])[:25]],
        }
        for f in unfilled_fields
    ]
    prompt = (
        "Você é um assistente de candidatura a vagas. Preencha os campos do formulário abaixo usando APENAS fatos reais do perfil do candidato.\n"
        "REGRAS:\n"
        "1. Nunca invente experiências, certificações ou vistos que não existam no perfil.\n"
        "2. Se for um campo com `options`, escolha EXATAMENTE um dos textos listados em `options`.\n"
        "3. Para cada campo, retorne confidence entre 0.0 e 1.0 (use < 0.7 se tiver dúvida).\n"
        f"4. Responda no idioma: {'Inglês' if lang == 'en' else 'Português'}.\n"
        "5. Retorne APENAS JSON válido no formato: {\"answers\": [{\"uid\": \"...\", \"value\": \"...\", \"confidence\": 0.9, \"reason\": \"...\"}]}\n\n"
        f"VAGA: {job.get('title')} @ {job.get('company')}\n"
        f"PERFIL: {json.dumps(profile, ensure_ascii=False)}\n"
        f"CAMPOS: {json.dumps(compact_fields, ensure_ascii=False)}"
    )

    raw_text = ""
    try:
        if openai_key:
            model = os.getenv("LLM_MODEL", "").strip() or "gpt-4o-mini"
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=25,
            )
            if resp.status_code == 200:
                raw_text = resp.json()["choices"][0]["message"]["content"]
        elif gemini_key:
            model = os.getenv("LLM_MODEL", "").strip() or "gemini-2.0-flash"
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}",
                headers={"Content-Type": "application/json"},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
                },
                timeout=25,
            )
            if resp.status_code == 200:
                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception:
        return {}

    if not raw_text:
        return {}
    try:
        parsed = json.loads(raw_text)
        out: dict[str, dict[str, Any]] = {}
        for item in parsed.get("answers", []):
            uid = item.get("uid")
            if uid and item.get("value") not in (None, ""):
                out[uid] = item
        return out
    except Exception:
        return {}


def _apply_value_to_element(target: Any, field: dict[str, Any], value: Any) -> bool:
    uid = field["uid"]
    sel = f'[data-jh-uid="{uid}"]'
    loc = target.locator(sel).first
    try:
        ftype = field.get("type", "")
        tag = field.get("tag", "")
        role = field.get("role", "")

        if ftype == "radiogroup":
            val_l = _normalize(str(value))
            options = field.get("options") or []
            chosen_uid = None
            for o in options:
                if _normalize(o.get("text", "")) == val_l or _normalize(o.get("value", "")) == val_l:
                    chosen_uid = o.get("uid")
                    break
            if not chosen_uid:
                for o in options:
                    if val_l in _normalize(o.get("text", "")) or _normalize(o.get("text", "")) in val_l:
                        chosen_uid = o.get("uid")
                        break
            if not chosen_uid:
                return False
            rloc = target.locator(f'[data-jh-uid="{chosen_uid}"]').first
            if rloc.count() == 0:
                return False
            try:
                rloc.scroll_into_view_if_needed(timeout=2500)
                rloc.check(force=True, timeout=2500)
                if rloc.is_checked():
                    return True
            except Exception:
                pass
            try:
                rloc.evaluate(
                    "el => { el.scrollIntoView({block: 'center'}); el.click(); el.checked = true; "
                    "el.dispatchEvent(new Event('input', {bubbles: true})); "
                    "el.dispatchEvent(new Event('change', {bubbles: true})); }"
                )
                return bool(rloc.is_checked())
            except Exception:
                return False

        if loc.count() == 0 or not loc.is_visible():
            return False

        if ftype == "checkbox":
            if bool(value) and not loc.is_checked():
                loc.check(timeout=2500)
            return True
        if tag == "select":
            try:
                loc.select_option(label=str(value), timeout=2500)
            except Exception:
                loc.select_option(value=str(value), timeout=2500)
            return True

        # Autocomplete de localização (Lever / Greenhouse)
        fname_l = (field.get("name") or "").lower()
        fcls_l = (field.get("class_name") or "").lower()
        if fname_l == "location" or "location-input" in fcls_l or "location" in fname_l:
            loc.scroll_into_view_if_needed(timeout=2500)
            loc.click(timeout=2500)
            loc.fill("", timeout=2500)
            query = str(value).split(",")[0].strip() or str(value)
            loc.type(query, delay=45, timeout=5000)
            for opt_sel in (
                '#location-0',
                '.dropdown-location:has-text("Rio de Janeiro")',
                '.dropdown-location',
                '.dropdown-results div:has-text("Rio de Janeiro")',
                '.dropdown-container li:has-text("Rio de Janeiro")',
                '[role="option"]:has-text("Rio de Janeiro")',
                '[role="option"]',
            ):
                try:
                    opt = target.locator(opt_sel).first
                    opt.wait_for(state="visible", timeout=3500)
                    opt.click(timeout=2500)
                    target.wait_for_timeout(300)
                    return True
                except Exception:
                    continue
            loc.press("ArrowDown")
            target.wait_for_timeout(200)
            loc.press("Enter")
            return True

        if role == "combobox":
            loc.click(timeout=2500)
            loc.fill(str(value), timeout=2500)
            target.wait_for_timeout(400)
            loc.press("Enter")
            return True

        # Campo de telefone com DDI pré-preenchido (ex.: InHire vem com "+55")
        if ftype == "tel" or any(k in _normalize(field.get("label", "")) for k in ("celular", "telefone", "whatsapp", "phone")):
            cur_val = ""
            try:
                cur_val = (loc.input_value(timeout=1500) or "").strip()
            except Exception:
                cur_val = (field.get("value") or "").strip()
            if re.fullmatch(r"\+?\d{1,3}", cur_val):
                digits = re.sub(r"\D", "", str(value))
                if digits.startswith("55") and len(digits) > 11:
                    digits = digits[2:]
                loc.click(timeout=2500)
                loc.press("End")
                loc.type(digits, delay=30, timeout=4000)
                return True

        loc.fill(str(value), timeout=2500)
        return True
    except Exception:
        return False


def _click_submit_button(page: Any) -> bool:
    selectors = [
        'button:has-text("Continuar inscrição")',
        'button:has-text("Enviar candidatura")',
        'button:has-text("Enviar inscrição")',
        'button:has-text("Finalizar candidatura")',
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("Submit application")',
        'button:has-text("Submit Application")',
        'button:has-text("Submit")',
    ]
    for target in _iter_targets(page):
        for sel in selectors:
            try:
                btn = target.locator(sel).first
                if btn.count() > 0 and btn.is_visible() and btn.is_enabled():
                    btn.click(timeout=4000)
                    return True
            except Exception:
                continue
    return False


def _detect_running_cdp(default_url: str = "http://127.0.0.1:9222") -> str | None:
    """Detecta automaticamente se o Chrome CDP está escutando na porta 9222."""
    try:
        resp = requests.get(f"{default_url.rstrip('/')}/json/version", timeout=0.6)
        if resp.status_code == 200:
            return default_url
    except Exception:
        pass
    return None


def run_auto_apply(
    job_id: int,
    dry_run: bool = True,
    force: bool = False,
    headless: bool = True,
    db_path: Path = DB_PATH,
    cdp_url: str | None = None,
) -> dict[str, Any]:
    """
    Executa candidatura automatizada com guardrails para ATS suportados (Greenhouse, Lever, Ashby, SmartRecruiters).
    Por padrão roda em `dry_run=True` (preenche tudo, tira screenshot e NÃO clica em Submit).
    Se o Chrome CDP estiver aberto em 127.0.0.1:9222, conecta nele automaticamente.
    """
    from playwright.sync_api import sync_playwright

    if not cdp_url:
        cdp_url = _detect_running_cdp()

    load_dotenv(BASE_DIR / ".env", override=True)
    init_apply_db(db_path)
    profile = load_candidate_profile()
    guardrails = profile.get("guardrails", {})
    supported_ats = set(guardrails.get("supported_ats", ["greenhouse", "lever", "ashby", "smartrecruiters"]))
    min_score = float(guardrails.get("min_score_auto_submit", 75.0))
    max_daily = int(guardrails.get("max_daily_submits", 8))
    min_conf = float(guardrails.get("min_field_confidence", 0.75))

    db = JobDatabase(db_path)
    job = db.get_job_by_id(job_id)
    if not job:
        return {"ok": False, "status": "error", "detail": f"Vaga id={job_id} não encontrada."}

    url = job.get("url") or ""
    if job.get("source") == "linkedin_posts" or "linkedin.com/posts/" in url.lower():
        post_apply_urls = extract_post_apply_urls(job.get("description") or "")
        if post_apply_urls:
            url = post_apply_urls[0]

    ats_type = detect_ats(url, job.get("source") or "")
    mode = "dry_run" if dry_run else "auto_submit"

    if ats_type not in supported_ats and not force:
        detail = f"ATS '{ats_type}' não está na lista de auto-apply ({', '.join(sorted(supported_ats))}). Use o modo Pré-preencher assistido."
        _record_attempt(db_path, job_id, url, ats_type, mode, "unsupported_ats", 0, [], [], detail=detail)
        return {"ok": False, "status": "unsupported_ats", "ats_type": ats_type, "detail": detail}

    # Guardrail: bloqueia duplicata ou empresa onde já existe entrevista/teste ativo (salvo --force)
    if not force:
        comp_norm = _normalize(job.get("company") or "")
        title_clean = re.sub(r"\[job[^\]]*\]", "", _normalize(job.get("title") or "")).strip()
        if comp_norm:
            with sqlite3.connect(str(db_path), timeout=15.0) as conn:
                conn.row_factory = sqlite3.Row
                active_same_co = conn.execute(
                    """
                    SELECT id, title, feedback_stage, applied_at FROM jobs
                    WHERE id != ? AND status = 'applied' AND LOWER(company) = ?
                    """,
                    (job_id, comp_norm),
                ).fetchall()
            for row in active_same_co:
                st = (row["feedback_stage"] or "").lower()
                if any(k in st for k in ("entrevista", "interview", "teste", "proposta", "offer")):
                    detail = f"Bloqueado: você já está em '{st}' na {job.get('company')} (vaga #{row['id']} — {row['title']}). Use --force se quiser aplicar mesmo assim."
                    _record_attempt(db_path, job_id, url, ats_type, mode, "blocked_active_process", 0, [], [], detail=detail)
                    return {"ok": False, "status": "blocked_active_process", "detail": detail}
                prev_title = re.sub(r"\[job[^\]]*\]", "", _normalize(row["title"] or "")).strip()
                if title_clean and prev_title and (title_clean in prev_title or prev_title in title_clean):
                    detail = f"Bloqueado: vaga muito parecida já aplicada na {job.get('company')} (#{row['id']} — {row['title']}). Use --force se quiser aplicar mesmo assim."
                    _record_attempt(db_path, job_id, url, ats_type, mode, "blocked_duplicate", 0, [], [], detail=detail)
                    return {"ok": False, "status": "blocked_duplicate", "detail": detail}

    if not dry_run:
        score = float(job.get("total_score") or 0)
        if score < min_score and not force:
            detail = f"Score ({score:.1f}%) abaixo do mínimo para auto-submit ({min_score:.1f}%)."
            return {"ok": False, "status": "blocked_low_score", "detail": detail}
        submitted_today = count_submitted_today(db_path)
        if submitted_today >= max_daily and not force:
            detail = f"Limite diário de auto-submit atingido ({submitted_today}/{max_daily})."
            return {"ok": False, "status": "blocked_daily_limit", "detail": detail}

    # Garante currículo sob medida gerado
    pdf_path_str = job.get("tailored_resume_path") or ""
    if not pdf_path_str or not Path(pdf_path_str).exists():
        kit = generate_tailored_kit(job)
        pdf_path_str = kit["pdf_path"]
        db.set_tailored_resume(job_id, pdf_path_str, kit["linkedin_dm"])
    pdf_path = Path(pdf_path_str)

    lang = detect_language(job.get("title") or "", job.get("description") or "", job.get("country") or "")
    track = detect_track(job.get("title") or "", job.get("description") or "")
    qa_list = build_form_answers(job, track=track, lang=lang)
    qa_map = {
        "why": qa_list[0]["answer"] if len(qa_list) > 0 else "",
        "project": qa_list[1]["answer"] if len(qa_list) > 1 else "",
    }

    # Lever: ir direto para /apply facilita
    target_url = url
    if ats_type == "lever" and "jobs.lever.co" in url and not url.rstrip("/").endswith("/apply"):
        target_url = url.rstrip("/") + "/apply"

    APPLIES_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    shot_before_name = f"job_{job_id}_{ts}_{mode}_before.png"
    shot_after_name = f"job_{job_id}_{ts}_{mode}_after.png"
    shot_before_path = APPLIES_DIR / shot_before_name
    shot_after_path = APPLIES_DIR / shot_after_name

    answers_log: list[dict[str, Any]] = []
    unfilled_required: list[str] = []
    resume_uploaded = False

    with sync_playwright() as p:
        is_cdp = bool(cdp_url)
        if is_cdp:
            try:
                browser = p.chromium.connect_over_cdp(cdp_url)
            except Exception as exc:
                detail = (
                    f"Não foi possível conectar ao Chrome via CDP em {cdp_url}: {exc}. "
                    "Execute scripts\\abrir_chrome_cdp.bat primeiro."
                )
                _record_attempt(db_path, job_id, target_url, ats_type, mode, "error", 0, [], [], detail=detail)
                return {"ok": False, "status": "error", "detail": detail}
            context = browser.contexts[0] if browser.contexts else browser.new_context(viewport={"width": 1366, "height": 900})
            page = context.new_page()
        else:
            browser = p.chromium.launch(channel="chrome", headless=headless)
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            page = context.new_page()

        def _cleanup(close_tab_in_cdp: bool = False) -> None:
            if is_cdp:
                if close_tab_in_cdp:
                    try:
                        page.close()
                    except Exception:
                        pass
            else:
                try:
                    browser.close()
                except Exception:
                    pass

        try:
            page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(2500)
        except Exception as exc:
            _cleanup(close_tab_in_cdp=True)
            detail = f"Erro ao carregar página: {exc}"
            _record_attempt(db_path, job_id, target_url, ats_type, mode, "error", 0, [], [], detail=detail)
            return {"ok": False, "status": "error", "detail": detail}

        _maybe_open_apply_tab(page)
        page.wait_for_timeout(1200)

        # 1. Anexa o PDF sob medida
        resume_uploaded = _try_upload_resume(page, pdf_path)
        if resume_uploaded:
            answers_log.append({"label": "Resume / CV (PDF)", "value": pdf_path.name, "source": "tailored_pdf", "confidence": 1.0})
            page.wait_for_timeout(1200)

        # 2. Extrai todos os campos visíveis
        extracted = _extract_form_fields(page)

        # 3. Camada 1: regras determinísticas
        remaining_for_llm: list[tuple[Any, dict[str, Any]]] = []
        for target, f in extracted:
            existing_val = (f.get("value") or "").strip()
            # Não pula campos de telefone que vêm pré-preenchidos apenas com DDI (ex.: "+55" no InHire)
            if existing_val and not re.fullmatch(r"\+?\d{1,3}", existing_val):
                continue
            val, conf, src = _match_deterministic_value(f, profile, job, lang, qa_map)
            if val is not None and conf >= min_conf:
                if _apply_value_to_element(target, f, val):
                    answers_log.append({"label": f["label"] or f["name"], "value": str(val)[:140], "source": src, "confidence": conf})
                    continue
            if f.get("required") or f.get("tag") in ("textarea", "select"):
                remaining_for_llm.append((target, f))

        # 4. Camada 2: LLM para perguntas customizadas (se chave configurada no .env)
        if remaining_for_llm:
            llm_answers = _resolve_fields_with_llm([f for _, f in remaining_for_llm], profile, job, lang)
            for target, f in remaining_for_llm:
                ans = llm_answers.get(f["uid"])
                if ans and float(ans.get("confidence", 0)) >= min_conf:
                    if _apply_value_to_element(target, f, ans["value"]):
                        answers_log.append(
                            {
                                "label": f["label"] or f["name"],
                                "value": str(ans["value"])[:140],
                                "source": f"llm ({ans.get('reason', '')})",
                                "confidence": float(ans.get("confidence", 0.8)),
                            }
                        )

        page.wait_for_timeout(800)

        # 4.5. InHire (e formulários 2 etapas com botão "Avançar"):
        # Preenche dropdown customizado de País (#country) -> Cidade (#district), aguarda upload e avança para etapa 2
        if ats_type == "inhire":
            try:
                country_dd = page.locator('#country .react-dropdown-select, [data-component-name="Dropdown"][name="country"] .react-dropdown-select').first
                if country_dd.count() > 0 and country_dd.is_visible():
                    country_dd.scroll_into_view_if_needed(timeout=2500)
                    country_dd.click(timeout=2500)
                    page.wait_for_timeout(500)
                    dd_inp = page.locator('#country input, .react-dropdown-select-input').first
                    if dd_inp.count() > 0 and dd_inp.is_visible():
                        dd_inp.fill("Brasil", timeout=2500)
                        page.wait_for_timeout(500)
                    for opt_sel in (
                        '.react-dropdown-select-item:has-text("Brasil")',
                        '.react-dropdown-select-item:has-text("Brazil")',
                        '.react-dropdown-select-dropdown span:has-text("Brasil")',
                        '.react-dropdown-select-dropdown div:has-text("Brasil")',
                    ):
                        opt = page.locator(opt_sel).first
                        if opt.count() > 0 and opt.is_visible():
                            opt.click(timeout=2500)
                            answers_log.append({"label": "País de origem *", "value": "Brasil", "source": "identity.country", "confidence": 0.95})
                            page.wait_for_timeout(600)
                            break

                # Agora que o país foi selecionado, Cidade (#district) vira um react-dropdown-select com DropdownOptionsSearch
                city_dd = page.locator('.react-dropdown-select:has-text("Informe sua cidade")').first
                if city_dd.count() > 0 and city_dd.is_visible():
                    city_dd.scroll_into_view_if_needed(timeout=2500)
                    city_dd.click(timeout=2500)
                    page.wait_for_timeout(500)
                    c_inp = page.locator('[data-component-name="DropdownOptionsSearch"] input').first
                    if c_inp.count() > 0 and c_inp.is_visible():
                        c_inp.fill("Rio de Janeiro", timeout=2500)
                        page.wait_for_timeout(700)
                    for c_opt in (
                        'button[data-component-name="DropdownOption"]:has-text("Rio de Janeiro - RJ")',
                        'button[data-component-name="DropdownOption"]:has-text("Rio de Janeiro")',
                        '.react-dropdown-select-item:has-text("Rio de Janeiro")',
                    ):
                        co = page.locator(c_opt).first
                        if co.count() > 0 and co.is_visible():
                            co.click(timeout=2500)
                            answers_log.append({"label": "Cidade *", "value": "Rio de Janeiro - RJ", "source": "identity.city", "confidence": 0.94})
                            page.wait_for_timeout(500)
                            break
            except Exception:
                pass

            for next_sel in ('button:has-text("Avançar")', 'button:has-text("Próximo")', 'button:has-text("Continuar")'):
                try:
                    nbtn = page.locator(next_sel).first
                    if nbtn.count() > 0 and nbtn.is_visible():
                        for _ in range(12):
                            if nbtn.is_enabled():
                                break
                            page.wait_for_timeout(500)
                        if nbtn.is_enabled():
                            nbtn.click(timeout=3500)
                            page.wait_for_timeout(1500)
                            extracted_step2 = _extract_form_fields(page)
                            for target, f in extracted_step2:
                                existing_val = (f.get("value") or "").strip()
                                if existing_val and not re.fullmatch(r"\+?\d{1,3}", existing_val):
                                    continue
                                val, conf, src = _match_deterministic_value(f, profile, job, lang, qa_map)
                                if val is not None and conf >= min_conf:
                                    if _apply_value_to_element(target, f, val):
                                        answers_log.append({"label": f["label"] or f["name"], "value": str(val)[:140], "source": src, "confidence": conf})
                            # InHire etapa 2 (Diversidade): marca "Prefiro não responder" e Política de Privacidade
                            try:
                                pref = page.locator('label:has-text("Prefiro não responder"), div:has-text("Prefiro não responder")').last
                                if pref.count() > 0 and pref.is_visible():
                                    pref.click(force=True, timeout=2500)
                                    answers_log.append({"label": "Diversidade (grupos)", "value": "Prefiro não responder", "source": "defaults.eeo", "confidence": 0.9})
                                    page.wait_for_timeout(300)
                                priv = page.locator('input[type="checkbox"]').last
                                if priv.count() > 0 and not priv.is_checked():
                                    priv.check(force=True, timeout=2500)
                                    answers_log.append({"label": "Política de Privacidade (InHire)", "value": "True", "source": "Consentimento de privacidade/LGPD", "confidence": 0.95})
                                    page.wait_for_timeout(300)
                            except Exception:
                                pass
                            page.wait_for_timeout(600)
                            break
                except Exception:
                    continue

        # 5. Re-inspeciona campos obrigatórios ainda vazios
        rechecked = _extract_form_fields(page)
        for _, f in rechecked:
            if f.get("required") and not (f.get("value") or "").strip():
                lbl = f.get("label") or f.get("name") or f.get("id") or "campo obrigatório"
                if lbl not in unfilled_required:
                    unfilled_required.append(lbl)

        # 6. Verifica CAPTCHA visível (nunca tenta burlar)
        captcha = _detect_visible_captcha(page)

        # Tira screenshot antes de qualquer envio
        try:
            page.screenshot(path=str(shot_before_path), full_page=True)
        except Exception:
            shot_before_name = ""

        # Decide status final
        if captcha:
            status = "paused_captcha"
            detail = f"CAPTCHA detectado ({captcha}). Pausado para revisão humana."
            _cleanup(close_tab_in_cdp=False)
            _record_attempt(
                db_path, job_id, target_url, ats_type, mode, status,
                len(answers_log), unfilled_required, answers_log,
                screenshot_before=shot_before_name, detail=detail,
            )
            if guardrails.get("notify_telegram", False):
                _notify_telegram(
                    f"⚠️ <b>Auto-Apply pausado (CAPTCHA)</b>\n"
                    f"Vaga: <b>{html_lib.escape(job['title'])}</b> — {html_lib.escape(job['company'])}\n"
                    f"Motivo: {html_lib.escape(detail)}\n"
                    f"🔗 <a href=\"{html_lib.escape(target_url, quote=True)}\">Abrir vaga</a>"
                )
            return {
                "ok": False,
                "status": status,
                "ats_type": ats_type,
                "mode": mode,
                "resume_uploaded": resume_uploaded,
                "filled_count": len(answers_log),
                "answers": answers_log,
                "unfilled_required": unfilled_required,
                "screenshot_before": shot_before_name,
                "detail": detail,
            }

        if unfilled_required:
            status = "paused_missing_required"
            detail = f"{len(unfilled_required)} campo(s) obrigatório(s) sem resposta automática."
            _cleanup(close_tab_in_cdp=False)
            _record_attempt(
                db_path, job_id, target_url, ats_type, mode, status,
                len(answers_log), unfilled_required, answers_log,
                screenshot_before=shot_before_name, detail=detail,
            )
            return {
                "ok": False,
                "status": status,
                "ats_type": ats_type,
                "mode": mode,
                "resume_uploaded": resume_uploaded,
                "filled_count": len(answers_log),
                "answers": answers_log,
                "unfilled_required": unfilled_required,
                "screenshot_before": shot_before_name,
                "detail": detail,
            }

        if dry_run:
            status = "dry_run_ready"
            detail = f"Dry-run concluído com sucesso: {len(answers_log)} campo(s) preenchido(s) e 0 obrigatórios pendentes. Pronto para auto-submit."
            _cleanup(close_tab_in_cdp=False)
            _record_attempt(
                db_path, job_id, target_url, ats_type, mode, status,
                len(answers_log), [], answers_log,
                screenshot_before=shot_before_name, detail=detail,
            )
            return {
                "ok": True,
                "status": status,
                "ats_type": ats_type,
                "mode": mode,
                "resume_uploaded": resume_uploaded,
                "filled_count": len(answers_log),
                "answers": answers_log,
                "unfilled_required": [],
                "screenshot_before": shot_before_name,
                "detail": detail,
            }

        # Modo real: clica em Submit!
        clicked = _click_submit_button(page)
        if not clicked:
            status = "error"
            detail = "Botão de envio (Submit) não encontrado na página."
            _cleanup(close_tab_in_cdp=False)
            _record_attempt(
                db_path, job_id, target_url, ats_type, mode, status,
                len(answers_log), [], answers_log,
                screenshot_before=shot_before_name, detail=detail,
            )
            return {
                "ok": False,
                "status": status,
                "ats_type": ats_type,
                "mode": mode,
                "filled_count": len(answers_log),
                "answers": answers_log,
                "screenshot_before": shot_before_name,
                "detail": detail,
            }

        # Aguarda confirmação real (no InHire o POST pode levar 6-10s após clicar em Continuar inscrição)
        wait_ms = 9000 if ats_type == "inhire" else 4500
        page.wait_for_timeout(wait_ms)
        try:
            page.screenshot(path=str(shot_after_path), full_page=True)
        except Exception:
            shot_after_name = ""

        # Verifica se após clicar apareceu CAPTCHA
        post_captcha = _detect_visible_captcha(page)
        _cleanup(close_tab_in_cdp=not bool(post_captcha))

        if post_captcha:
            status = "paused_captcha"
            detail = f"CAPTCHA apareceu após clique em Enviar ({post_captcha})."
            _record_attempt(
                db_path, job_id, target_url, ats_type, mode, status,
                len(answers_log), [], answers_log,
                screenshot_before=shot_before_name, screenshot_after=shot_after_name, detail=detail,
            )
            return {
                "ok": False,
                "status": status,
                "ats_type": ats_type,
                "mode": mode,
                "filled_count": len(answers_log),
                "screenshot_before": shot_before_name,
                "screenshot_after": shot_after_name,
                "detail": detail,
            }

        status = "submitted"
        detail = f"Candidatura enviada automaticamente ({len(answers_log)} campos preenchidos)."
        db.update_job_status(job_id, "applied", notes=f"[Auto-Apply {ats_type}] {detail}")
        try:
            now_iso = datetime.now(timezone.utc).isoformat()
            app_key = re.sub(r"\s+", " ", f"{(job.get('company') or '').lower()}::{(job.get('title') or '').lower()}").strip()
            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO applications (app_key, job_id, company, title, platform, stage, applied_at, last_update_at, last_email_subject, last_email_snippet, notes)
                    VALUES (?, ?, ?, ?, ?, 'candidatado', ?, ?, '', '', ?)
                    """,
                    (app_key, job_id, job.get("company") or "", job.get("title") or "", ats_type, now_iso, now_iso, detail),
                )
                conn.commit()
        except Exception:
            pass
        _record_attempt(
            db_path, job_id, target_url, ats_type, mode, status,
            len(answers_log), [], answers_log,
            screenshot_before=shot_before_name, screenshot_after=shot_after_name, detail=detail,
        )
        if guardrails.get("notify_telegram", True):
            _notify_telegram(
                f"✅ <b>Candidatura enviada automaticamente!</b>\n"
                f"Vaga: <b>{html_lib.escape(job['title'])}</b> — {html_lib.escape(job['company'])}\n"
                f"ATS: {ats_type} · Score: {float(job.get('total_score') or 0):.0f}%\n"
                f"🔗 <a href=\"{html_lib.escape(target_url, quote=True)}\">Ver vaga</a>"
            )
        return {
            "ok": True,
            "status": status,
            "ats_type": ats_type,
            "mode": mode,
            "resume_uploaded": resume_uploaded,
            "filled_count": len(answers_log),
            "answers": answers_log,
            "unfilled_required": [],
            "screenshot_before": shot_before_name,
            "screenshot_after": shot_after_name,
            "detail": detail,
        }


def build_campaign_queue(
    track: str = "ai_agents",
    min_score: float = 65.0,
    limit: int = 15,
    only_supported_ats: bool = False,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """Monta fila priorizada de vagas elegíveis para campanha em lote por trilha (ex: ai_agents)."""
    profile = load_candidate_profile()
    guardrails = profile.get("guardrails", {})
    supported = set(guardrails.get("supported_ats", ["greenhouse", "lever", "ashby", "smartrecruiters"]))

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT id, title, company, source, location, work_mode, url, description,
                   salary, total_score, status, tailored_resume_path
            FROM jobs
            WHERE status IN ('new', 'tailored') AND total_score >= ?
            ORDER BY total_score DESC, id DESC
            LIMIT 250
            """,
            (min_score,),
        ).fetchall()

    queue: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        detected_track = detect_track(item.get("title") or "", item.get("description") or "")
        if track and track != "all" and detected_track != track:
            continue
        ats_type = detect_ats(item.get("url") or "", item.get("source") or "")
        auto_supported = ats_type in supported
        if only_supported_ats and not auto_supported:
            continue
        queue.append(
            {
                "id": item["id"],
                "title": item["title"],
                "company": item["company"],
                "source": item["source"],
                "location": item["location"],
                "work_mode": item["work_mode"],
                "url": item["url"],
                "salary": item.get("salary") or "",
                "total_score": round(float(item.get("total_score") or 0.0), 1),
                "status": item["status"],
                "track": detected_track,
                "ats_type": ats_type,
                "auto_supported": auto_supported,
                "has_kit": bool(item.get("tailored_resume_path")),
            }
        )
        if len(queue) >= limit:
            break
    return queue


def prepare_campaign_kits(
    track: str = "ai_agents",
    min_score: float = 65.0,
    limit: int = 10,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Gera em lote PDFs ATS adaptados + DMs para as top vagas da campanha (human-in-the-loop)."""
    db = JobDatabase(db_path)
    queue = build_campaign_queue(track=track, min_score=min_score, limit=limit, db_path=db_path)
    prepared: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for item in queue:
        jid = int(item["id"])
        job = db.get_job_by_id(jid)
        if not job:
            continue
        try:
            kit = generate_tailored_kit(job)
            db.set_tailored_resume(jid, kit["pdf_path"], kit["linkedin_dm"])
            ats = kit.get("ats_report") or {}
            prepared.append(
                {
                    "job_id": jid,
                    "title": job["title"],
                    "company": job["company"],
                    "match_score": item["total_score"],
                    "ats_score": ats.get("ats_score"),
                    "doc_quality_score": ats.get("doc_quality_score"),
                    "job_fit_score": ats.get("job_fit_score"),
                    "ats_passed": ats.get("passed"),
                    "ats_type": item["ats_type"],
                    "auto_supported": item["auto_supported"],
                    "pdf_path": kit["pdf_path"],
                    "url": job["url"],
                }
            )
        except Exception as exc:
            errors.append({"job_id": jid, "title": item["title"], "error": str(exc)})

    return {
        "track": track,
        "min_score": min_score,
        "queued": len(queue),
        "prepared_count": len(prepared),
        "error_count": len(errors),
        "prepared": prepared,
        "errors": errors,
    }


def get_campaign_metrics(track: str = "ai_agents", db_path: Path = DB_PATH) -> dict[str, Any]:
    """Calcula funil de conversão da campanha por trilha (coletadas -> kits -> aplicadas -> respostas/entrevistas)."""
    init_apply_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        jobs_rows = conn.execute(
            """
            SELECT id, title, description, total_score, status, feedback_stage, tailored_resume_path
            FROM jobs
            """
        ).fetchall()
        attempts_rows = conn.execute(
            "SELECT job_id, status, ats_type FROM apply_attempts"
        ).fetchall()

    matched_ids: set[int] = set()
    eligible_65 = 0
    kits_ready = 0
    applied = 0
    interviews = 0
    responses = 0
    rejected = 0

    for row in jobs_rows:
        t = detect_track(row["title"] or "", row["description"] or "")
        if track and track != "all" and t != track:
            continue
        jid = int(row["id"])
        matched_ids.add(jid)
        score = float(row["total_score"] or 0.0)
        status = (row["status"] or "").lower()
        stage = (row["feedback_stage"] or "").lower()

        if score >= 65.0 and status in ("new", "tailored"):
            eligible_65 += 1
        if row["tailored_resume_path"]:
            kits_ready += 1
        if status == "applied":
            applied += 1
        if status == "rejected" or stage in ("rejeitado", "rejected"):
            rejected += 1
        if any(k in stage for k in ("entrevista", "interview", "tecnica", "técnica", "offer", "proposta")):
            interviews += 1
            responses += 1
        elif stage and stage not in ("aguardando", ""):
            responses += 1

    attempt_counts: dict[str, int] = {}
    for a in attempts_rows:
        if int(a["job_id"]) in matched_ids:
            st = str(a["status"] or "unknown")
            attempt_counts[st] = attempt_counts.get(st, 0) + 1

    response_rate = round((responses / applied) * 100.0, 1) if applied > 0 else 0.0
    interview_rate = round((interviews / applied) * 100.0, 1) if applied > 0 else 0.0

    return {
        "track": track,
        "total_jobs": len(matched_ids),
        "eligible_queue": eligible_65,
        "kits_ready": kits_ready,
        "applied": applied,
        "responses": responses,
        "interviews": interviews,
        "rejected": rejected,
        "response_rate_pct": response_rate,
        "interview_rate_pct": interview_rate,
        "auto_apply_attempts": attempt_counts,
    }


def run_batch_auto_apply(
    limit: int = 5,
    dry_run: bool = True,
    db_path: Path = DB_PATH,
    track: str | None = None,
    min_score: float | None = None,
    cdp_url: str | None = None,
) -> list[dict[str, Any]]:
    profile = load_candidate_profile()
    guardrails = profile.get("guardrails", {})
    eff_min_score = float(min_score if min_score is not None else guardrails.get("min_score_auto_submit", 75.0))

    queue = build_campaign_queue(
        track=track or "all",
        min_score=eff_min_score,
        limit=limit,
        only_supported_ats=True,
        db_path=db_path,
    )

    results = []
    for item in queue:
        jid = int(item["id"])
        results.append({"job_id": jid, **run_auto_apply(jid, dry_run=dry_run, db_path=db_path, cdp_url=cdp_url)})
    return results


def run_campaign_semi_auto(
    track: str = "ai_agents",
    min_score: float = 65.0,
    limit: int = 10,
    db_path: Path = DB_PATH,
    chrome_profile_dir: Path | None = None,
) -> dict[str, Any]:
    """Disparo semi-automático em lote usando Chrome persistente (logado no LinkedIn/Gupy/InHire).

    Fluxo seguro (Human-in-the-Loop):
      1. Pré-gera os PDFs ATS sob medida para toda a fila.
      2. Abre 1 janela persistente do Chrome em data/chrome_profile (mantém login entre sessões).
      3. Para cada vaga: abre, clica em Apply/Candidatar-se, preenche campos + anexa PDF e pausa
         para revisão humana / CAPTCHA / clique em Enviar.
      4. [Enter/a] marca como applied e avança | [s] pula | [r] rejeita | [q] encerra.
    """
    from playwright.sync_api import sync_playwright

    init_apply_db(db_path)
    db = JobDatabase(db_path)
    queue = build_campaign_queue(
        track=track,
        min_score=min_score,
        limit=limit,
        only_supported_ats=False,
        db_path=db_path,
    )
    if not queue:
        print(f"[AVISO] Nenhuma vaga elegível (track={track}, min_score={min_score}).")
        return {"track": track, "total": 0, "applied": 0, "skipped": 0, "rejected": 0}

    print(f"\n=== CAMPANHA SEMI-AUTOMÁTICA ({len(queue)} vagas · track={track} · min={min_score}%) ===")
    print("[1/2] Garantindo PDFs ATS sob medida para toda a fila...")
    prepared_kits: dict[int, dict[str, Any]] = {}
    for item in queue:
        jid = int(item["id"])
        job = db.get_job_by_id(jid)
        if not job:
            continue
        existing_pdf = job.get("tailored_resume_path") or ""
        if existing_pdf and Path(existing_pdf).exists():
            prepared_kits[jid] = {"pdf_path": existing_pdf, "linkedin_dm": job.get("notes") or ""}
        else:
            try:
                kit = generate_tailored_kit(job)
                db.set_tailored_resume(jid, kit["pdf_path"], kit["linkedin_dm"])
                prepared_kits[jid] = kit
                print(f"  [OK] Kit gerado para #{jid} {job['title']} @ {job['company']}")
            except Exception as exc:
                print(f"  [ERRO] Falha ao gerar kit #{jid}: {exc}")

    prof_dir = chrome_profile_dir or (BASE_DIR / "data" / "chrome_profile")
    prof_dir.mkdir(parents=True, exist_ok=True)
    print(f"\n[2/2] Abrindo Chrome persistente ({prof_dir})...")
    print("Dica: se for a primeira vez, faça login no LinkedIn/Gupy/InHire nessa janela — ficará salvo!\n")

    applied_count = 0
    skipped_count = 0
    rejected_count = 0

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(prof_dir),
            channel="chrome",
            headless=False,
            no_viewport=True,
            args=["--start-maximized"],
        )
        page = context.pages[0] if context.pages else context.new_page()

        for idx, item in enumerate(queue, 1):
            jid = int(item["id"])
            job = db.get_job_by_id(jid)
            if not job:
                continue

            kit_info = prepared_kits.get(jid) or {}
            pdf_path = Path(kit_info.get("pdf_path") or job.get("tailored_resume_path") or "")
            lang = detect_language(job.get("title") or "", job.get("description") or "", job.get("country") or "")
            url = job.get("url") or ""
            if job.get("source") == "linkedin_posts" or "linkedin.com/posts/" in url.lower():
                post_urls = extract_post_apply_urls(job.get("description") or "")
                if post_urls:
                    url = post_urls[0]

            ats_type = detect_ats(url, job.get("source") or "")
            print(f"\n[{idx}/{len(queue)}] #{jid} ({item['total_score']}% · {ats_type}) {job['title']} @ {job['company']}")
            print(f"  URL : {url}")
            print(f"  PDF : {pdf_path.name if pdf_path.exists() else '(não encontrado)'}")

            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(2000)
                _maybe_open_apply_tab(page)
                filled = fill_standard_fields_on_page(page, pdf_path, lang=lang)
                print(f"  Pré-preenchido: {', '.join(filled) if filled else 'nenhum campo automático (login ou formulário customizado)'}")
            except Exception as exc:
                filled = []
                print(f"  [AVISO] Erro ao abrir/preencher: {exc}")

            choice = input("  Ação -> [Enter/a] Aplicada | [s] Pular | [r] Rejeitar | [q] Sair: ").strip().lower()
            if choice == "q":
                print("[OK] Campanha pausada pelo usuário.")
                break
            elif choice == "s":
                skipped_count += 1
                _record_attempt(
                    db_path, jid, url, ats_type, "semi_auto_campaign", "skipped",
                    len(filled), [], [], detail="Pulado na fila semi-automática.",
                )
            elif choice == "r":
                rejected_count += 1
                db.update_job_status(jid, "rejected", notes="[Campanha] Descartada na revisão.")
                _record_attempt(
                    db_path, jid, url, ats_type, "semi_auto_campaign", "rejected",
                    len(filled), [], [], detail="Rejeitada na fila semi-automática.",
                )
            else:
                applied_count += 1
                db.update_job_status(jid, "applied", notes=f"[Campanha Semi-Auto {ats_type}] Enviada via fila assistida.")
                _record_attempt(
                    db_path, jid, url, ats_type, "semi_auto_campaign", "submitted",
                    len(filled), [], [], detail=f"Enviada na fila semi-automática ({len(filled)} campos pré-preenchidos).",
                )

        context.close()

    summary = {
        "track": track,
        "total": len(queue),
        "applied": applied_count,
        "skipped": skipped_count,
        "rejected": rejected_count,
    }
    print(f"\n=== RESUMO DA CAMPANHA: {applied_count} aplicadas | {skipped_count} puladas | {rejected_count} rejeitadas ===")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Auto-Applier com Guardrails (Greenhouse, Lever, Ashby, SmartRecruiters, InHire, Gupy, LinkedIn)")
    parser.add_argument("--job-id", type=int, help="ID da vaga em data/jobs.db")
    parser.add_argument("--batch", action="store_true", help="Roda em lote nas top vagas ATS elegíveis")
    parser.add_argument("--campaign", action="store_true", help="Mostra fila + funil da campanha por trilha")
    parser.add_argument("--campaign-apply", action="store_true", help="Abre fila semi-automática em lote no Chrome persistente (Human-in-the-Loop)")
    parser.add_argument("--prepare-kits", action="store_true", help="Gera PDFs ATS + DMs em lote para a campanha")
    parser.add_argument("--track", type=str, default="ai_agents", help="Trilha da campanha (ai_agents, data_analytics_pm, all)")
    parser.add_argument("--min-score", type=float, default=None, help="Score mínimo para fila/batch")
    parser.add_argument("--limit", type=int, default=5, help="Limite no modo --batch / --campaign")
    parser.add_argument("--submit", action="store_true", help="Clica em ENVIAR de verdade (padrão é dry-run seguro)")
    parser.add_argument("--force", action="store_true", help="Ignora limite de score/ATS")
    parser.add_argument("--show-browser", action="store_true", help="Mostra a janela do navegador")
    parser.add_argument("--cdp", nargs="?", const="http://localhost:9222", default=None, help="Conecta no Chrome real via CDP (padrão: http://localhost:9222)")
    args = parser.parse_args()

    dry_run = not args.submit
    if args.job_id:
        res = run_auto_apply(args.job_id, dry_run=dry_run, force=args.force, headless=not args.show_browser, cdp_url=args.cdp)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.campaign_apply:
        res = run_campaign_semi_auto(
            track=args.track,
            min_score=args.min_score if args.min_score is not None else 65.0,
            limit=args.limit,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.prepare_kits:
        res = prepare_campaign_kits(
            track=args.track,
            min_score=args.min_score if args.min_score is not None else 65.0,
            limit=args.limit,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.campaign:
        payload = {
            "metrics": get_campaign_metrics(track=args.track),
            "queue": build_campaign_queue(
                track=args.track,
                min_score=args.min_score if args.min_score is not None else 65.0,
                limit=args.limit,
            ),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.batch:
        res = run_batch_auto_apply(
            limit=args.limit,
            dry_run=dry_run,
            track=args.track if args.track != "all" else None,
            min_score=args.min_score,
            cdp_url=args.cdp,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        parser.error("Informe --job-id <ID>, --batch, --campaign, --campaign-apply ou --prepare-kits")


if __name__ == "__main__":
    main()
