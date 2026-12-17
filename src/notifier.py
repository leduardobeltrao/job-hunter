from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Template

from .models import MatchResult


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Job Hunter · {{ date_str }}</title>
  <style>
    :root {
      --bg: #0b1020;
      --panel: #131a2e;
      --panel-hover: #19223c;
      --border: #253154;
      --text: #e6ecf8;
      --muted: #93a2c4;
      --accent: #6366f1;
      --accent-soft: rgba(99, 102, 241, 0.16);
      --green: #10b981;
      --blue: #38bdf8;
      --amber: #f59e0b;
      --purple: #a855f7;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .container {
      max-width: 1120px;
      margin: 0 auto;
      padding: 28px 20px 60px;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: flex-end;
      gap: 16px;
      margin-bottom: 24px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 18px;
    }
    h1 {
      margin: 0;
      font-size: 1.7rem;
      letter-spacing: -0.02em;
    }
    .subtitle {
      color: var(--muted);
      font-size: 0.92rem;
      margin-top: 4px;
    }
    .kpis {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 12px;
      margin-bottom: 22px;
    }
    .kpi {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px 16px;
    }
    .kpi-label {
      color: var(--muted);
      font-size: 0.78rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
    }
    .kpi-val {
      font-size: 1.6rem;
      font-weight: 700;
      margin-top: 4px;
    }
    .filters {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px 14px;
      margin-bottom: 20px;
    }
    .filters input, .filters select {
      background: var(--bg);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 12px;
      font-size: 0.9rem;
    }
    .filters input { flex: 1; min-width: 220px; }
    .chip-btn {
      background: var(--bg);
      color: var(--muted);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 7px 13px;
      font-size: 0.85rem;
      cursor: pointer;
    }
    .chip-btn.active {
      background: var(--accent-soft);
      color: #c7d2fe;
      border-color: var(--accent);
    }
    .job-list {
      display: flex;
      flex-direction: column;
      gap: 14px;
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 18px 20px;
      transition: border-color 0.15s ease, background 0.15s ease;
    }
    .card:hover {
      border-color: #3b4f85;
      background: var(--panel-hover);
    }
    .card-top {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
    }
    .job-title {
      font-size: 1.12rem;
      font-weight: 650;
      color: #f8fafc;
      text-decoration: none;
    }
    .job-title:hover { color: #a5b4fc; text-decoration: underline; }
    .company-line {
      color: var(--muted);
      font-size: 0.9rem;
      margin-top: 3px;
    }
    .score-pill {
      font-weight: 700;
      font-size: 0.95rem;
      padding: 6px 12px;
      border-radius: 10px;
      white-space: nowrap;
      border: 1px solid transparent;
    }
    .score-high { background: rgba(16,185,129,0.15); color: #34d399; border-color: rgba(16,185,129,0.35); }
    .score-mid  { background: rgba(56,189,248,0.15); color: #38bdf8; border-color: rgba(56,189,248,0.35); }
    .score-low  { background: rgba(245,158,11,0.15); color: #fbbf24; border-color: rgba(245,158,11,0.35); }
    .badges {
      display: flex;
      flex-wrap: wrap;
      gap: 7px;
      margin-top: 10px;
    }
    .badge {
      font-size: 0.76rem;
      padding: 3px 9px;
      border-radius: 999px;
      background: rgba(148,163,184,0.12);
      color: #cbd5e1;
      border: 1px solid rgba(148,163,184,0.2);
    }
    .badge-new { background: rgba(16,185,129,0.2); color: #6ee7b7; border-color: rgba(16,185,129,0.4); font-weight: 600; }
    .badge-remote { background: rgba(99,102,241,0.18); color: #c7d2fe; border-color: rgba(99,102,241,0.35); }
    .badge-rj { background: rgba(56,189,248,0.18); color: #7dd3fc; border-color: rgba(56,189,248,0.35); }
    .badge-highlight { background: rgba(168,85,247,0.2); color: #d8b4fe; border-color: rgba(168,85,247,0.4); }
    .skills {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 10px;
    }
    .skill {
      font-size: 0.75rem;
      padding: 2px 8px;
      border-radius: 6px;
      background: #0f172a;
      color: #93c5fd;
      border: 1px solid #1e293b;
    }
    .llm-box {
      margin-top: 11px;
      padding: 10px 12px;
      background: rgba(99, 102, 241, 0.08);
      border-left: 3px solid var(--accent);
      border-radius: 6px;
      font-size: 0.86rem;
      color: #dbeafe;
    }
    .card-footer {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-top: 14px;
      padding-top: 10px;
      border-top: 1px solid rgba(37, 49, 84, 0.7);
      font-size: 0.82rem;
      color: var(--muted);
    }
    .btn-apply {
      display: inline-block;
      background: var(--accent);
      color: #fff;
      text-decoration: none;
      font-weight: 600;
      padding: 7px 14px;
      border-radius: 8px;
      font-size: 0.85rem;
    }
    .btn-apply:hover { background: #4f46e5; }
    .empty {
      text-align: center;
      padding: 40px;
      color: var(--muted);
      background: var(--panel);
      border-radius: 14px;
      border: 1px dashed var(--border);
    }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>Radar Diário de Vagas · {{ candidate_name }}</h1>
        <div class="subtitle">Gerado em {{ generated_at }} · Fontes: {{ sources_text }}</div>
      </div>
      <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
        <a class="btn-apply" href="http://127.0.0.1:8765" target="_blank" rel="noopener">📋 Abrir Painel CRM (Salvar Candidaturas &amp; Feedback)</a>
      </div>
    </header>

    <section class="kpis">
      <div class="kpi">
        <div class="kpi-label">Vagas no Radar</div>
        <div class="kpi-val">{{ items|length }}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Novas Hoje</div>
        <div class="kpi-val" style="color:#34d399">{{ new_count }}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Remoto</div>
        <div class="kpi-val" style="color:#a5b4fc">{{ remote_count }}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Estado do RJ</div>
        <div class="kpi-val" style="color:#38bdf8">{{ rj_count }}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Destaques Fora RJ</div>
        <div class="kpi-val" style="color:#d8b4fe">{{ highlight_count }}</div>
      </div>
    </section>

    <section class="filters">
      <input id="searchInput" type="text" placeholder="Filtrar por cargo, empresa ou skill (ex: Python, LLM, Nubank)..." />
      <select id="bucketFilter">
        <option value="all">Todas localizações</option>
        <option value="remote">Remoto</option>
        <option value="rj">Estado do RJ</option>
        <option value="out_of_state_highlight">Destaques fora do RJ</option>
      </select>
      <select id="sourceFilter">
        <option value="all">Todas fontes</option>
        {% for src in unique_sources %}
        <option value="{{ src }}">{{ src }}</option>
        {% endfor %}
      </select>
      <button id="onlyNewBtn" class="chip-btn" type="button">Apenas novas</button>
    </section>

    <section class="job-list" id="jobList">
      {% if not items %}
      <div class="empty">Nenhuma vaga atingiu a pontuação mínima nesta varredura.</div>
      {% endif %}
      {% for item in items %}
      {% set m = item.match %}
      {% set j = m.job %}
      <article class="card"
               data-bucket="{{ m.location_bucket }}"
               data-source="{{ j.source }}"
               data-new="{{ '1' if item.is_new else '0' }}"
               data-search="{{ (j.title ~ ' ' ~ j.company ~ ' ' ~ j.location ~ ' ' ~ (m.matched_skills|join(' ')))|lower }}">
        <div class="card-top">
          <div>
            <a class="job-title" href="{{ j.url }}" target="_blank" rel="noopener">{{ j.title }}</a>
            <div class="company-line">
              <strong>{{ j.company }}</strong> · {{ j.location }}
              {% if j.published_at %} · 📅 {{ j.published_at }}{% endif %}
              {% if j.salary %} · <span style="color:#34d399">{{ j.salary }}</span>{% endif %}
            </div>
          </div>
          <div class="score-pill {% if m.total_score >= 75 %}score-high{% elif m.total_score >= 58 %}score-mid{% else %}score-low{% endif %}">
            {{ "%.0f"|format(m.total_score) }}% fit
          </div>
        </div>

        <div class="badges">
          {% if item.is_new %}<span class="badge badge-new">NOVA</span>{% endif %}
          {% if m.location_bucket == 'remote' %}
            <span class="badge badge-remote">Remoto</span>
          {% elif m.location_bucket == 'rj' %}
            <span class="badge badge-rj">Rio de Janeiro</span>
          {% elif m.location_bucket == 'out_of_state_highlight' %}
            <span class="badge badge-highlight">Destaque fora do RJ</span>
          {% endif %}
          <span class="badge">{{ j.source }}</span>
          {% for r in m.reasons %}
            <span class="badge">{{ r }}</span>
          {% endfor %}
        </div>

        {% if m.matched_skills %}
        <div class="skills">
          {% for sk in m.matched_skills %}
            <span class="skill">{{ sk }}</span>
          {% endfor %}
        </div>
        {% endif %}

        {% if m.llm_summary %}
        <div class="llm-box">
          <div><strong>Análise IA:</strong> {{ m.llm_summary }}</div>
          {% if m.llm_resume_tips %}
          <div style="margin-top:4px"><strong>Dica p/ Currículo:</strong> {{ m.llm_resume_tips }}</div>
          {% endif %}
        </div>
        {% endif %}

        <div class="card-footer">
          <span>Título: {{ "%.0f"|format(m.title_score) }}/30 · Skills: {{ "%.0f"|format(m.skills_score) }}/35 · Local: {{ "%.0f"|format(m.location_score) }}/12</span>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <button type="button" class="btn-apply" style="background:rgba(16,185,129,0.2);border:1px solid rgba(16,185,129,0.5);color:#6ee7b7;cursor:pointer;"
              onclick="markAppliedFromReport(this, {{ j.title|tojson }}, {{ j.company|tojson }}, {{ j.url|tojson }})">✅ Me cadastrei</button>
            <a class="btn-apply" href="{{ j.url }}" target="_blank" rel="noopener">Abrir vaga &rarr;</a>
          </div>
        </div>
      </article>
      {% endfor %}
    </section>
  </div>

  <script>
    const searchInput = document.getElementById('searchInput');
    const bucketFilter = document.getElementById('bucketFilter');
    const sourceFilter = document.getElementById('sourceFilter');
    const onlyNewBtn = document.getElementById('onlyNewBtn');
    let onlyNew = false;

    function applyFilters() {
      const q = (searchInput.value || '').toLowerCase().trim();
      const bucket = bucketFilter.value;
      const source = sourceFilter.value;
      document.querySelectorAll('.card').forEach(card => {
        const matchQ = !q || card.dataset.search.includes(q);
        const matchBucket = bucket === 'all' || card.dataset.bucket === bucket;
        const matchSource = source === 'all' || card.dataset.source === source;
        const matchNew = !onlyNew || card.dataset.new === '1';
        card.style.display = (matchQ && matchBucket && matchSource && matchNew) ? '' : 'none';
      });
    }

    searchInput.addEventListener('input', applyFilters);
    bucketFilter.addEventListener('change', applyFilters);
    sourceFilter.addEventListener('change', applyFilters);
    onlyNewBtn.addEventListener('click', () => {
      onlyNew = !onlyNew;
      onlyNewBtn.classList.toggle('active', onlyNew);
      applyFilters();
    });

    async function markAppliedFromReport(btn, title, company, url) {
      btn.disabled = true;
      btn.textContent = '⏳ Salvando...';
      try {
        const res = await fetch('http://127.0.0.1:8765/api/jobs/mark-applied', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title, company, url })
        });
        if (res.ok) {
          btn.textContent = '✅ Candidatura salva!';
          btn.style.background = 'rgba(16,185,129,0.35)';
          return;
        }
        throw new Error('HTTP ' + res.status);
      } catch (err) {
        btn.disabled = false;
        btn.textContent = '✅ Me cadastrei';
        alert('Abra primeiro o Painel CRM (scripts/abrir_painel.bat) para salvar a candidatura no banco local.');
      }
    }
  </script>
</body>
</html>
"""


def generate_html_report(
    items: list[dict[str, Any]],
    reports_dir: Path,
    candidate_name: str,
    sources_summary: dict[str, int],
) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    report_path = reports_dir / f"vagas_{date_str}.html"
    latest_path = reports_dir / "latest.html"

    new_count = sum(1 for it in items if it["is_new"])
    remote_count = sum(1 for it in items if it["match"].location_bucket == "remote")
    rj_count = sum(1 for it in items if it["match"].location_bucket == "rj")
    highlight_count = sum(1 for it in items if it["match"].location_bucket == "out_of_state_highlight")
    unique_sources = sorted({it["match"].job.source for it in items})
    sources_text = ", ".join(f"{k} ({v})" for k, v in sources_summary.items())

    template = Template(HTML_TEMPLATE)
    html = template.render(
        date_str=date_str,
        generated_at=now.strftime("%d/%m/%Y às %H:%M"),
        candidate_name=candidate_name,
        sources_text=sources_text,
        items=items,
        new_count=new_count,
        remote_count=remote_count,
        rj_count=rj_count,
        highlight_count=highlight_count,
        unique_sources=unique_sources,
    )

    report_path.write_text(html, encoding="utf-8")
    latest_path.write_text(html, encoding="utf-8")
    return report_path


def send_windows_toast(title: str, message: str) -> None:
    """Envia notificação nativa do Windows (sem nenhum app terceiro)."""
    safe_title = title.replace("'", "''").replace('"', "")
    safe_msg = message.replace("'", "''").replace('"', "")
    ps_script = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml('<toast><visual><binding template="ToastText02"><text id="1">{safe_title}</text><text id="2">{safe_msg}</text></binding></visual></toast>')
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Windows PowerShell')
$notifier.Show($toast)
"""
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except Exception:
        pass


def open_report_in_browser(report_path: Path) -> None:
    chrome_candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for chrome in chrome_candidates:
        if chrome.exists():
            try:
                subprocess.Popen([str(chrome), "--profile-directory=Default", str(report_path)])
                return
            except Exception:
                break
    try:
        os.startfile(str(report_path))  # type: ignore[attr-defined]
    except Exception:
        pass
