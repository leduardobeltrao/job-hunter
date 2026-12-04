from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from .applier import build_form_answers
from .db import JobDatabase
from .main import run_hunt
from .resume_tailor import _find_chrome, generate_tailored_kit


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

app = FastAPI(title="Job Hunter · CRM & Agente de Currículo")
db = JobDatabase(BASE_DIR / "data" / "jobs.db")


class StatusUpdate(BaseModel):
    status: str
    notes: str | None = None


class TailorOptions(BaseModel):
    lang: str | None = None
    track: str | None = None


class ManualJobRequest(BaseModel):
    title: str
    company: str
    location: str = "Remoto"
    url: str = ""
    description: str = ""
    lang: str | None = None
    track: str | None = None


PANEL_HTML = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Job Hunter · Central de Vagas & Currículo</title>
  <style>
    :root {
      --bg: #0b1020;
      --panel: #131a2e;
      --panel-2: #19223c;
      --border: #253154;
      --text: #e6ecf8;
      --muted: #93a2c4;
      --accent: #6366f1;
      --green: #10b981;
      --blue: #38bdf8;
      --amber: #f59e0b;
      --purple: #a855f7;
      --red: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: 'Segoe UI', system-ui, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    .container { max-width: 1160px; margin: 0 auto; padding: 24px 20px 60px; }
    header {
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      gap: 14px; border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 20px;
    }
    h1 { margin: 0; font-size: 1.6rem; }
    .sub { color: var(--muted); font-size: 0.88rem; margin-top: 3px; }
    .header-actions { display: flex; gap: 10px; flex-wrap: wrap; }
    .btn {
      border: 1px solid var(--border); background: var(--panel); color: var(--text);
      padding: 8px 14px; border-radius: 8px; font-size: 0.86rem; font-weight: 600;
      cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
    }
    .btn:hover { background: var(--panel-2); border-color: #3f528a; }
    .btn-primary { background: var(--accent); border-color: var(--accent); color: #fff; }
    .btn-primary:hover { background: #4f46e5; }
    .btn-green { background: rgba(16,185,129,0.16); border-color: rgba(16,185,129,0.4); color: #6ee7b7; }
    .btn-green:hover { background: rgba(16,185,129,0.28); }
    .btn-red { background: rgba(239,68,68,0.12); border-color: rgba(239,68,68,0.35); color: #fca5a5; }
    .btn-red:hover { background: rgba(239,68,68,0.25); }
    .kpis {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 12px; margin-bottom: 18px;
    }
    .kpi {
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px 15px;
    }
    .kpi-label { color: var(--muted); font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.05em; }
    .kpi-val { font-size: 1.5rem; font-weight: 700; margin-top: 3px; }
    .toolbar {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
      padding: 12px 14px; margin-bottom: 18px;
    }
    .toolbar input, .toolbar select {
      background: var(--bg); color: var(--text); border: 1px solid var(--border);
      border-radius: 8px; padding: 8px 12px; font-size: 0.88rem;
    }
    .toolbar input { flex: 1; min-width: 220px; }
    .tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 16px; }
    .tab {
      background: var(--panel); border: 1px solid var(--border); color: var(--muted);
      border-radius: 999px; padding: 6px 14px; font-size: 0.84rem; cursor: pointer; font-weight: 600;
    }
    .tab.active { background: rgba(99,102,241,0.2); border-color: var(--accent); color: #c7d2fe; }
    .list { display: flex; flex-direction: column; gap: 12px; }
    .card {
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 16px 18px;
    }
    .card-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
    .job-title { font-size: 1.08rem; font-weight: 650; color: #f8fafc; text-decoration: none; }
    .job-title:hover { color: #a5b4fc; text-decoration: underline; }
    .meta { color: var(--muted); font-size: 0.88rem; margin-top: 2px; }
    .score {
      font-weight: 700; padding: 5px 11px; border-radius: 10px; font-size: 0.9rem; white-space: nowrap;
      background: rgba(56,189,248,0.14); color: #38bdf8; border: 1px solid rgba(56,189,248,0.35);
    }
    .score.high { background: rgba(16,185,129,0.16); color: #34d399; border-color: rgba(16,185,129,0.4); }
    .badges { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
    .badge {
      font-size: 0.74rem; padding: 2px 9px; border-radius: 999px;
      background: rgba(148,163,184,0.12); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.2);
    }
    .badge.tailored { background: rgba(168,85,247,0.2); color: #d8b4fe; border-color: rgba(168,85,247,0.45); }
    .badge.applied { background: rgba(16,185,129,0.2); color: #6ee7b7; border-color: rgba(16,185,129,0.45); }
    .badge.remote { background: rgba(99,102,241,0.18); color: #c7d2fe; border-color: rgba(99,102,241,0.35); }
    .badge.rj { background: rgba(56,189,248,0.18); color: #7dd3fc; border-color: rgba(56,189,248,0.35); }
    .card-actions {
      display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; align-items: center;
      margin-top: 13px; padding-top: 11px; border-top: 1px solid rgba(37,49,84,0.7);
    }
    .left-btns, .right-btns { display: flex; gap: 8px; flex-wrap: wrap; }
    .modal-backdrop {
      position: fixed; inset: 0; background: rgba(0,0,0,0.72); display: none;
      align-items: center; justify-content: center; padding: 20px; z-index: 999;
    }
    .modal-backdrop.open { display: flex; }
    .modal {
      background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
      max-width: 680px; width: 100%; padding: 22px; max-height: 90vh; overflow-y: auto;
    }
    .modal h2 { margin: 0 0 10px 0; font-size: 1.2rem; }
    .modal textarea, .modal input, .modal select {
      width: 100%; background: var(--bg); color: var(--text); border: 1px solid var(--border);
      border-radius: 8px; padding: 10px; font-family: inherit; font-size: 0.9rem; margin-bottom: 10px;
    }
    .modal label { display: block; font-size: 0.82rem; color: var(--muted); margin-bottom: 4px; }
    .dm-box {
      background: var(--bg); border: 1px solid var(--border); border-radius: 10px;
      padding: 12px; white-space: pre-wrap; font-size: 0.9rem; margin: 10px 0;
    }
    .toast {
      position: fixed; bottom: 20px; right: 20px; background: #1e293b; color: #f8fafc;
      border: 1px solid var(--accent); padding: 10px 16px; border-radius: 10px;
      display: none; z-index: 1000; font-size: 0.88rem;
    }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>Job Hunter · Central de Vagas & Agente de Currículo</h1>
        <div class="sub">Luiz Eduardo Beltrão · Gere currículos PDF sob medida + DM de abordagem em 1 clique</div>
      </div>
      <div class="header-actions">
        <button class="btn btn-primary" onclick="openManualModal()">+ Colar Vaga Avulsa</button>
        <button class="btn" id="huntBtn" onclick="triggerHunt()">🔄 Rodar Busca Agora</button>
      </div>
    </header>

    <section class="kpis">
      <div class="kpi"><div class="kpi-label">Vagas Ativas</div><div class="kpi-val" id="kActive">0</div></div>
      <div class="kpi"><div class="kpi-label">Currículos Gerados</div><div class="kpi-val" style="color:#d8b4fe" id="kTailored">0</div></div>
      <div class="kpi"><div class="kpi-label">Candidaturas</div><div class="kpi-val" style="color:#34d399" id="kApplied">0</div></div>
      <div class="kpi"><div class="kpi-label">Remoto / RJ</div><div class="kpi-val" style="color:#38bdf8" id="kLocal">0</div></div>
    </section>

    <div class="tabs">
      <button class="tab active" data-tab="active" onclick="setTab('active', this)">Ativas</button>
      <button class="tab" data-tab="tailored" onclick="setTab('tailored', this)">Currículo Gerado</button>
      <button class="tab" data-tab="applied" onclick="setTab('applied', this)">Candidatadas</button>
      <button class="tab" data-tab="rejected" onclick="setTab('rejected', this)">Descartadas</button>
    </div>

    <section class="toolbar">
      <input id="qInput" type="text" placeholder="Buscar por cargo, empresa, cidade ou skill..." oninput="render()" />
      <select id="bucketSel" onchange="render()">
        <option value="all">Todas localizações</option>
        <option value="remote">Remoto</option>
        <option value="rj">Estado do RJ</option>
        <option value="out_of_state_highlight">Destaque fora do RJ</option>
      </select>
    </section>

    <section class="list" id="jobList"></section>
  </div>

  <!-- Modal Kit de Candidatura -->
  <div class="modal-backdrop" id="kitModal">
    <div class="modal">
      <h2 id="kitTitle">Kit de Candidatura Pronto</h2>
      <div class="sub" id="kitMeta"></div>
      <div style="display:flex; gap:8px; flex-wrap:wrap; margin:14px 0;">
        <a class="btn btn-primary" id="kitPdfLink" href="#" target="_blank">📄 Abrir Currículo PDF</a>
        <button class="btn btn-green" id="kitApplyBtn" onclick="launchAssist(currentKitJobId)">🚀 Pré-preencher Candidatura</button>
        <a class="btn" id="kitJobLink" href="#" target="_blank">🔗 Abrir Página da Vaga</a>
        <button class="btn" id="kitRegenEn" onclick="regenKit('en')">🇺🇸 Gerar em Inglês</button>
        <button class="btn" id="kitRegenPt" onclick="regenKit('pt')">🇧🇷 Gerar em Português</button>
      </div>
      <label>Mensagem pronta para enviar ao recrutador / gestor no LinkedIn:</label>
      <div class="dm-box" id="kitDm"></div>
      <div style="display:flex; gap:8px; justify-content:flex-end; margin-top:10px;">
        <button class="btn btn-green" onclick="copyDm()">📋 Copiar Mensagem</button>
      </div>
      <hr style="border:0;border-top:1px solid var(--border);margin:16px 0;" />
      <label style="font-weight:600;color:var(--text);margin-bottom:8px;">Respostas prontas para perguntas abertas de formulário (Gupy / Greenhouse / Ashby):</label>
      <div id="kitQaList"></div>
      <div style="display:flex; gap:8px; justify-content:flex-end; margin-top:12px;">
        <button class="btn" onclick="closeModal('kitModal')">Fechar</button>
      </div>
    </div>
  </div>

  <!-- Modal Vaga Avulsa -->
  <div class="modal-backdrop" id="manualModal">
    <div class="modal">
      <h2>Colar Vaga Avulsa (LinkedIn / Gupy / WhatsApp)</h2>
      <label>Cargo *</label>
      <input id="mTitle" placeholder="Ex: Engenheiro de Processos Pleno / AI Engineer" />
      <label>Empresa *</label>
      <input id="mCompany" placeholder="Ex: Petrobras, Raízen, Nubank..." />
      <label>Localização</label>
      <input id="mLocation" placeholder="Ex: Rio de Janeiro, RJ ou Remoto" value="Remoto" />
      <label>Link da vaga</label>
      <input id="mUrl" placeholder="https://..." />
      <label>Descrição da vaga (cole aqui para otimizar palavras-chave ATS)</label>
      <textarea id="mDesc" rows="6" placeholder="Cole os requisitos e responsabilidades da vaga..."></textarea>
      <div style="display:flex; gap:8px; justify-content:flex-end;">
        <button class="btn" onclick="closeModal('manualModal')">Cancelar</button>
        <button class="btn btn-primary" id="mSubmitBtn" onclick="submitManualJob()">Salvar e Gerar Currículo PDF</button>
      </div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    let allJobs = [];
    let currentTab = 'active';
    let currentKitJobId = null;

    function showToast(msg) {
      const t = document.getElementById('toast');
      t.textContent = msg;
      t.style.display = 'block';
      setTimeout(() => { t.style.display = 'none'; }, 3200);
    }

    async function loadJobs() {
      const res = await fetch('/api/jobs');
      allJobs = await res.json();
      updateKpis();
      render();
    }

    function updateKpis() {
      const active = allJobs.filter(j => j.status !== 'rejected').length;
      const tailored = allJobs.filter(j => j.status === 'tailored' || j.tailored_resume_path).length;
      const applied = allJobs.filter(j => j.status === 'applied').length;
      const local = allJobs.filter(j => j.status !== 'rejected' && (j.location_bucket === 'remote' || j.location_bucket === 'rj')).length;
      document.getElementById('kActive').textContent = active;
      document.getElementById('kTailored').textContent = tailored;
      document.getElementById('kApplied').textContent = applied;
      document.getElementById('kLocal').textContent = local;
    }

    function setTab(tab, el) {
      currentTab = tab;
      document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
      el.classList.add('active');
      render();
    }

    function render() {
      const q = (document.getElementById('qInput').value || '').toLowerCase().trim();
      const bucket = document.getElementById('bucketSel').value;
      const filtered = allJobs.filter(j => {
        if (currentTab === 'active' && (j.status === 'rejected' || j.status === 'applied')) return false;
        if (currentTab === 'tailored' && !j.tailored_resume_path) return false;
        if (currentTab === 'applied' && j.status !== 'applied') return false;
        if (currentTab === 'rejected' && j.status !== 'rejected') return false;
        if (bucket !== 'all' && j.location_bucket !== bucket) return false;
        if (q) {
          const hay = `${j.title} ${j.company} ${j.location} ${j.matched_skills || ''}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      const list = document.getElementById('jobList');
      if (!filtered.length) {
        list.innerHTML = '<div class="card" style="text-align:center;color:var(--muted)">Nenhuma vaga nesta aba.</div>';
        return;
      }

      list.innerHTML = filtered.map(j => {
        const skills = (() => { try { return JSON.parse(j.matched_skills || '[]'); } catch { return []; } })();
        const bucketBadge = j.location_bucket === 'remote' ? '<span class="badge remote">Remoto</span>'
          : j.location_bucket === 'rj' ? '<span class="badge rj">Rio de Janeiro</span>'
          : '<span class="badge">Destaque fora RJ</span>';
        const statusBadge = j.status === 'applied' ? '<span class="badge applied">Candidatado</span>'
          : j.tailored_resume_path ? '<span class="badge tailored">Currículo Pronto</span>' : '';
        const daysSinceApplied = j.applied_at ? Math.floor((Date.now() - new Date(j.applied_at).getTime()) / 86400000) : 0;
        const followUpBadge = (j.status === 'applied' && daysSinceApplied >= 5) ? `<span class="badge" style="background:rgba(245,158,11,0.2);color:#fbbf24;border-color:rgba(245,158,11,0.45)">⏰ Follow-up (${daysSinceApplied}d)</span>` : '';

        return `
          <article class="card">
            <div class="card-top">
              <div>
                <a class="job-title" href="${j.url}" target="_blank" rel="noopener">${j.title}</a>
                <div class="meta"><strong>${j.company}</strong> · ${j.location || ''} ${j.salary ? '· <span style="color:#34d399">' + j.salary + '</span>' : ''}</div>
              </div>
              <div class="score ${j.total_score >= 75 ? 'high' : ''}">${Math.round(j.total_score)}% fit</div>
            </div>
            <div class="badges">
              ${statusBadge}
              ${followUpBadge}
              ${bucketBadge}
              <span class="badge">${j.source}</span>
              ${skills.slice(0, 6).map(s => `<span class="badge">${s}</span>`).join('')}
            </div>
            <div class="card-actions">
              <div class="left-btns">
                <button class="btn btn-primary" onclick="tailorJob(${j.id})">📄 ${j.tailored_resume_path ? 'Ver Currículo + Kit' : 'Gerar Currículo + DM'}</button>
                <button class="btn btn-green" onclick="launchAssist(${j.id})">🚀 Pré-preencher Vaga</button>
                ${j.tailored_resume_path ? `<a class="btn" href="/api/jobs/${j.id}/pdf" target="_blank">Abrir PDF</a>` : ''}
                ${j.status !== 'applied' ? `<button class="btn" onclick="setStatus(${j.id}, 'applied')">✅ Candidatei</button>` : ''}
                ${j.status !== 'rejected' ? `<button class="btn btn-red" onclick="setStatus(${j.id}, 'rejected')">❌ Descartar</button>` : `<button class="btn" onclick="setStatus(${j.id}, 'new')">↩️ Restaurar</button>`}
              </div>
              <div class="right-btns">
                <a class="btn" href="${j.url}" target="_blank" rel="noopener">Abrir vaga →</a>
              </div>
            </div>
          </article>
        `;
      }).join('');
    }

    async function tailorJob(jobId, opts = {}) {
      currentKitJobId = jobId;
      showToast('Gerando currículo PDF sob medida + DM...');
      const res = await fetch(`/api/jobs/${jobId}/tailor`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(opts)
      });
      if (!res.ok) { showToast('Erro ao gerar currículo.'); return; }
      const data = await res.json();
      const job = allJobs.find(x => x.id === jobId) || data.job;
      document.getElementById('kitTitle').textContent = `${job.title} — ${job.company}`;
      document.getElementById('kitMeta').textContent = `Trilha: ${data.track} · Idioma: ${data.lang.toUpperCase()} · PDF salvo em: ${data.pdf_path}`;
      document.getElementById('kitPdfLink').href = `/api/jobs/${jobId}/pdf?t=${Date.now()}`;
      document.getElementById('kitJobLink').href = job.url || '#';
      document.getElementById('kitDm').textContent = data.linkedin_dm;
      renderQaList(data.answers || []);
      document.getElementById('kitModal').classList.add('open');
      showToast('Currículo PDF pronto!');
      loadJobs();
    }

    function renderQaList(answers) {
      const box = document.getElementById('kitQaList');
      if (!answers || !answers.length) { box.innerHTML = ''; return; }
      box.innerHTML = answers.map((a, idx) => `
        <div style="margin-bottom:10px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px;">
            <span style="font-size:0.82rem;color:#93c5fd;font-weight:600;">${a.question}</span>
            <button class="btn" style="padding:3px 9px;font-size:0.75rem;" onclick="copyQa(${idx})">Copiar</button>
          </div>
          <div class="dm-box" id="qa_${idx}" style="margin:0;font-size:0.84rem;">${a.answer}</div>
        </div>
      `).join('');
    }

    async function copyQa(idx) {
      const el = document.getElementById('qa_' + idx);
      if (el) {
        await navigator.clipboard.writeText(el.textContent);
        showToast('Resposta copiada!');
      }
    }

    async function launchAssist(jobId) {
      if (!jobId) return;
      showToast('Abrindo Chrome com pré-preenchimento + PDF anexado...');
      const res = await fetch(`/api/jobs/${jobId}/apply-assist`, { method: 'POST' });
      if (res.ok) {
        const data = await res.json();
        showToast('Chrome aberto! Revise os campos e clique em Enviar.');
        if (data.answers) renderQaList(data.answers);
        loadJobs();
      } else {
        showToast('Erro ao iniciar pré-preenchimento.');
      }
    }

    function regenKit(lang) {
      if (currentKitJobId) tailorJob(currentKitJobId, { lang });
    }

    async function copyDm() {
      const txt = document.getElementById('kitDm').textContent;
      await navigator.clipboard.writeText(txt);
      showToast('Mensagem copiada para a área de transferência!');
    }

    async function setStatus(jobId, status) {
      await fetch(`/api/jobs/${jobId}/status`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status })
      });
      showToast(status === 'applied' ? 'Marcada como candidatada!' : status === 'rejected' ? 'Vaga descartada.' : 'Vaga restaurada.');
      loadJobs();
    }

    function openManualModal() { document.getElementById('manualModal').classList.add('open'); }
    function closeModal(id) { document.getElementById(id).classList.remove('open'); }

    async function submitManualJob() {
      const title = document.getElementById('mTitle').value.trim();
      const company = document.getElementById('mCompany').value.trim();
      if (!title || !company) { showToast('Preencha Cargo e Empresa.'); return; }
      const btn = document.getElementById('mSubmitBtn');
      btn.disabled = true; btn.textContent = 'Gerando PDF...';
      const res = await fetch('/api/jobs/manual', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title,
          company,
          location: document.getElementById('mLocation').value.trim(),
          url: document.getElementById('mUrl').value.trim(),
          description: document.getElementById('mDesc').value.trim(),
        })
      });
      btn.disabled = false; btn.textContent = 'Salvar e Gerar Currículo PDF';
      if (!res.ok) { showToast('Erro ao salvar vaga.'); return; }
      const data = await res.json();
      closeModal('manualModal');
      await loadJobs();
      currentKitJobId = data.job_id;
      document.getElementById('kitTitle').textContent = `${title} — ${company}`;
      document.getElementById('kitMeta').textContent = `Trilha: ${data.track} · Idioma: ${data.lang.toUpperCase()} · PDF salvo em: ${data.pdf_path}`;
      document.getElementById('kitPdfLink').href = `/api/jobs/${data.job_id}/pdf?t=${Date.now()}`;
      document.getElementById('kitJobLink').href = document.getElementById('mUrl').value.trim() || '#';
      document.getElementById('kitDm').textContent = data.linkedin_dm;
      document.getElementById('kitModal').classList.add('open');
      showToast('Currículo PDF gerado para a vaga avulsa!');
    }

    async function triggerHunt() {
      const btn = document.getElementById('huntBtn');
      btn.disabled = true; btn.textContent = '⏳ Buscando vagas...';
      const res = await fetch('/api/hunt', { method: 'POST' });
      btn.disabled = false; btn.textContent = '🔄 Rodar Busca Agora';
      if (res.ok) {
        const d = await res.json();
        showToast(`Busca concluída! ${d.new} novas vagas.`);
        loadJobs();
      } else {
        showToast('Erro ao executar busca.');
      }
    }

    loadJobs();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return PANEL_HTML


@app.get("/api/jobs")
def list_jobs() -> list[dict[str, Any]]:
    return db.get_recent_jobs(limit=150, min_score=0.0)


@app.post("/api/jobs/{job_id}/status")
def change_status(job_id: int, body: StatusUpdate) -> dict[str, Any]:
    job = db.get_job_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Vaga não encontrada")
    db.update_job_status(job_id, body.status, body.notes)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/tailor")
def tailor_existing_job(job_id: int, opts: TailorOptions) -> dict[str, Any]:
    job = db.get_job_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Vaga não encontrada")
    result = generate_tailored_kit(job, force_lang=opts.lang, force_track=opts.track)
    db.set_tailored_resume(job_id, result["pdf_path"], result["linkedin_dm"])
    answers = build_form_answers(job, track=result["track"], lang=result["lang"])
    return {**result, "answers": answers, "job": job}


@app.post("/api/jobs/{job_id}/apply-assist")
def apply_assist_job(job_id: int) -> dict[str, Any]:
    job = db.get_job_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Vaga não encontrada")
    if not job.get("tailored_resume_path") or not Path(job["tailored_resume_path"]).exists():
        kit = generate_tailored_kit(job)
        db.set_tailored_resume(job_id, kit["pdf_path"], kit["linkedin_dm"])
    subprocess.Popen(
        [sys.executable, "-m", "src.applier", "--job-id", str(job_id)],
        cwd=str(BASE_DIR),
    )
    answers = build_form_answers(job)
    return {"ok": True, "job_id": job_id, "answers": answers}


@app.get("/api/jobs/{job_id}/pdf")
def serve_tailored_pdf(job_id: int) -> FileResponse:
    job = db.get_job_by_id(job_id)
    if not job or not job.get("tailored_resume_path"):
        raise HTTPException(status_code=404, detail="Currículo ainda não gerado para esta vaga")
    p = Path(job["tailored_resume_path"])
    if not p.exists():
        raise HTTPException(status_code=404, detail="Arquivo PDF não encontrado no disco")
    media = "application/pdf" if p.suffix.lower() == ".pdf" else "text/html"
    return FileResponse(str(p), media_type=media, filename=p.name)


@app.post("/api/jobs/manual")
def create_and_tailor_manual(req: ManualJobRequest) -> dict[str, Any]:
    job_id = db.insert_manual_job(
        title=req.title,
        company=req.company,
        location=req.location,
        url=req.url,
        description=req.description,
    )
    job = db.get_job_by_id(job_id)
    assert job is not None
    result = generate_tailored_kit(job, force_lang=req.lang, force_track=req.track)
    db.set_tailored_resume(job_id, result["pdf_path"], result["linkedin_dm"])
    return {**result, "job_id": job_id}


@app.post("/api/hunt")
def api_hunt() -> dict[str, Any]:
    return run_hunt(open_browser=False, notify=False)


def _open_chrome_later(url: str) -> None:
    time.sleep(1.2)
    chrome = _find_chrome()
    if chrome:
        subprocess.Popen([str(chrome), url])
    else:
        os.startfile(url)  # type: ignore[attr-defined]


def main() -> None:
    url = "http://127.0.0.1:8765"
    threading.Thread(target=_open_chrome_later, args=(url,), daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")


if __name__ == "__main__":
    main()
