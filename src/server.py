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
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from .applier import build_form_answers
from .ats_optimizer import load_latest_audit, run_ats_audit
from .collectors.linkedin_posts import _extract_emails, extract_post_apply_urls
from .db import JobDatabase
from .email_tracker import get_funnel_stats, list_applications, sync_applied_from_jobs, update_application_stage
from .interview_prep import generate_for_application_id
from .main import run_hunt
from .resume_tailor import _find_chrome, generate_tailored_kit


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

app = FastAPI(title="Job Hunter · CRM & Agente de Currículo")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
db = JobDatabase(BASE_DIR / "data" / "jobs.db")


class StatusUpdate(BaseModel):
    status: str
    notes: str | None = None


class FeedbackUpdate(BaseModel):
    feedback_stage: str
    feedback_notes: str | None = None
    mark_applied: bool = True


class QuickApplyRequest(BaseModel):
    title: str
    company: str = ""
    url: str = ""


class TailorOptions(BaseModel):
    lang: str | None = None
    track: str | None = None


class AnswerQuestionRequest(BaseModel):
    question: str
    max_chars: int | None = None


class ManualJobRequest(BaseModel):
    title: str
    company: str
    location: str = "Remoto"
    url: str = ""
    description: str = ""
    lang: str | None = None
    track: str | None = None


class ApplicationStageUpdate(BaseModel):
    stage: str
    notes: str | None = None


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
    .badge.stage-wait { background: rgba(245,158,11,0.18); color: #fcd34d; border-color: rgba(245,158,11,0.4); }
    .badge.stage-active { background: rgba(56,189,248,0.2); color: #7dd3fc; border-color: rgba(56,189,248,0.45); }
    .badge.stage-offer { background: rgba(16,185,129,0.24); color: #6ee7b7; border-color: rgba(16,185,129,0.5); }
    .badge.stage-closed { background: rgba(239,68,68,0.16); color: #fca5a5; border-color: rgba(239,68,68,0.38); }
    .feedback-preview {
      margin-top: 10px; padding: 9px 12px; border-radius: 9px;
      background: rgba(11,16,32,0.75); border: 1px solid var(--border);
      font-size: 0.85rem; color: #cbd5e1; white-space: pre-wrap;
    }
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
        <button class="btn" id="atsBtn" onclick="openAtsModal()">🧪 Auditoria ATS (Agente 4)</button>
        <button class="btn btn-primary" onclick="openManualModal()">+ Colar Vaga Avulsa</button>
        <button class="btn" id="huntBtn" onclick="triggerHunt()">🔄 Rodar Busca Agora</button>
      </div>
    </header>

    <section class="kpis">
      <div class="kpi"><div class="kpi-label">Vagas Ativas</div><div class="kpi-val" id="kActive">0</div></div>
      <div class="kpi"><div class="kpi-label">Currículos Gerados</div><div class="kpi-val" style="color:#d8b4fe" id="kTailored">0</div></div>
      <div class="kpi"><div class="kpi-label">Candidatadas</div><div class="kpi-val" style="color:#34d399" id="kApplied">0</div></div>
      <div class="kpi"><div class="kpi-label">Em Processo / Entrevista</div><div class="kpi-val" style="color:#38bdf8" id="kInterview">0</div></div>
    </section>

    <div class="tabs">
      <button class="tab active" data-tab="active" onclick="setTab('active', this)">Ativas</button>
      <button class="tab" data-tab="posts" onclick="setTab('posts', this)">📣 Posts LinkedIn</button>
      <button class="tab" data-tab="tailored" onclick="setTab('tailored', this)">Currículo Gerado</button>
      <button class="tab" data-tab="applied" onclick="setTab('applied', this)">Candidatadas & Feedback</button>
      <button class="tab" data-tab="funnel" onclick="setTab('funnel', this)">📊 Funil Outlook & Retornos</button>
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
      <select id="stageSel" onchange="render()" style="display:none">
        <option value="all">Todas etapas</option>
        <option value="aguardando">⏳ Aguardando retorno</option>
        <option value="contato_rh">📞 Contato / Triagem RH</option>
        <option value="teste_tecnico">💻 Teste Técnico / Case</option>
        <option value="entrevista">🗣️ Entrevista Gestor / Técnica</option>
        <option value="proposta">🎉 Proposta Recebida</option>
        <option value="sem_retorno">👻 Sem retorno</option>
        <option value="reprovado">❌ Reprovado / Encerrada</option>
      </select>
    </section>

    <section class="list" id="jobList"></section>
  </div>

  <!-- Modal Kit de Candidatura -->
  <div class="modal-backdrop" id="kitModal">
    <div class="modal">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;">
        <h2 id="kitTitle" style="margin:0;">Kit de Candidatura Pronto</h2>
        <button class="btn" onclick="closeModal('kitModal')" title="Fechar (Esc)">✕ Fechar</button>
      </div>
      <div class="sub" id="kitMeta" style="margin-top:6px;"></div>
      <div style="display:flex; gap:8px; flex-wrap:wrap; margin:14px 0;">
        <a class="btn btn-primary" id="kitPdfLink" href="#" target="_blank">📄 Abrir Currículo PDF</a>
        <button class="btn btn-green" id="kitApplyBtn" onclick="launchAssist(currentKitJobId)">🚀 Pré-preencher Candidatura</button>
        <button class="btn btn-green" onclick="markAppliedAndCloseKit()">✅ Me cadastrei na vaga</button>
        <a class="btn" id="kitJobLink" href="#" target="_blank">🔗 Abrir Página da Vaga</a>
        <button class="btn" id="kitRegenEn" onclick="regenKit({lang:'en'})">🇺🇸 Inglês</button>
        <button class="btn" id="kitRegenPt" onclick="regenKit({lang:'pt'})">🇧🇷 Português</button>
        <button class="btn" onclick="regenKit({track:'ai_agents'})">🤖 Trilha IA</button>
        <button class="btn" onclick="regenKit({track:'data_analytics_pm'})">📊 Trilha Dados/PM</button>
        <button class="btn" onclick="regenKit({track:'chemical_process_env'})">🧪 Trilha Eng. Química</button>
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
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:10px;">
        <h2 style="margin:0;">Colar Vaga Avulsa (LinkedIn / Gupy / WhatsApp)</h2>
        <button class="btn" onclick="closeModal('manualModal')" title="Fechar (Esc)">✕</button>
      </div>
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

  <!-- Modal Feedback / Acompanhamento da Candidatura -->
  <div class="modal-backdrop" id="feedbackModal">
    <div class="modal">
      <h2 id="fbTitle">Acompanhamento & Feedback</h2>
      <div class="sub" id="fbMeta" style="margin-bottom:14px;"></div>
      <label>Etapa atual do processo</label>
      <select id="fbStage">
        <option value="aguardando">⏳ Aguardando retorno</option>
        <option value="contato_rh">📞 Contato / Triagem RH</option>
        <option value="teste_tecnico">💻 Teste Técnico / Case</option>
        <option value="entrevista">🗣️ Entrevista Gestor / Técnica</option>
        <option value="proposta">🎉 Proposta Recebida</option>
        <option value="sem_retorno">👻 Sem retorno (Ghosting)</option>
        <option value="reprovado">❌ Reprovado / Vaga encerrada</option>
      </select>
      <label>Notas / Feedback (recrutador, data da entrevista, faixa salarial, retorno recebido...)</label>
      <textarea id="fbNotes" rows="5" placeholder="Ex: Enviei currículo + DM para a recrutadora Ana no LinkedIn. Entrevista marcada para quinta às 14h..."></textarea>
      <div style="display:flex; gap:8px; justify-content:flex-end;">
        <button class="btn" onclick="closeModal('feedbackModal')">Cancelar</button>
        <button class="btn btn-primary" onclick="saveFeedback()">💾 Salvar Acompanhamento</button>
      </div>
    </div>
  </div>

  <!-- Modal Agente 4 - Auditoria ATS -->
  <div class="modal-backdrop" id="atsModal">
    <div class="modal" style="max-width:780px;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px;">
        <h2 style="margin:0;">🧪 Agente 4 · Auditor &amp; Otimizador ATS</h2>
        <button class="btn btn-primary" id="runAtsBtn" onclick="triggerAtsAudit()">🔄 Rodar Auditoria Agora</button>
      </div>
      <div class="sub" id="atsMeta" style="margin-bottom:14px;">Analisa seu modelo de currículo contra as vagas reais coletadas e regras ATS (Gupy, Greenhouse, Workday, LinkedIn).</div>
      <div id="atsBody">Carregando...</div>
      <div style="display:flex;justify-content:flex-end;margin-top:14px;">
        <button class="btn" onclick="closeModal('atsModal')">Fechar</button>
      </div>
    </div>
  </div>

  <!-- Modal Dossiê de Entrevista -->
  <div class="modal-backdrop" id="prepModal">
    <div class="modal" style="max-width:780px;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px;">
        <h2 style="margin:0;" id="prepTitle">🎯 Dossiê de Entrevista</h2>
        <button class="btn btn-primary" onclick="copyPrepMd()">📋 Copiar Dossiê</button>
      </div>
      <div class="sub" id="prepMeta" style="margin-bottom:10px;"></div>
      <div class="dm-box" id="prepBody" style="max-height:58vh;overflow-y:auto;font-size:0.86rem;"></div>
      <div style="display:flex;justify-content:flex-end;margin-top:12px;">
        <button class="btn" onclick="closeModal('prepModal')">Fechar</button>
      </div>
    </div>
  </div>

  <!-- Modal Assistente de Perguntas de Formulário -->
  <div class="modal-backdrop" id="qaModal">
    <div class="modal" style="max-width:740px;">
      <h2 style="margin:0 0 6px 0;" id="qaModalTitle">💬 Responder Pergunta do Formulário</h2>
      <div class="sub" id="qaModalMeta" style="margin-bottom:12px;">Cole qualquer pergunta aberta (PT ou EN) do formulário da vaga — respondo usando seus números reais da Seazone, P&amp;G e INEA.</div>
      <label>Pergunta do formulário</label>
      <textarea id="qaQuestionInput" rows="3" placeholder="Ex: Describe one AI or workflow automation initiative you implemented..."></textarea>
      <div style="display:flex;gap:8px;align-items:center;margin-bottom:12px;">
        <button class="btn btn-primary" id="qaGenBtn" onclick="submitCustomQuestion()">✨ Gerar Resposta</button>
        <button class="btn" id="qaCopyBtn" onclick="copyCustomAnswer()" style="display:none;">📋 Copiar Resposta</button>
        <span style="font-size:0.78rem;color:#94a3b8;" id="qaCharCount"></span>
      </div>
      <div class="dm-box" id="qaAnswerBox" style="display:none;max-height:46vh;overflow-y:auto;white-space:pre-wrap;font-size:0.86rem;"></div>
      <div style="display:flex;justify-content:flex-end;margin-top:12px;">
        <button class="btn" onclick="closeModal('qaModal')">Fechar</button>
      </div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    let allJobs = [];
    let allApplications = [];
    let funnelStats = null;
    let currentTab = 'active';
    let currentKitJobId = null;
    let currentFbJobId = null;
    let currentPrepMd = '';

    const STAGE_META = {
      aguardando: { label: '⏳ Aguardando retorno', cls: 'stage-wait' },
      contato_rh: { label: '📞 Contato / Triagem RH', cls: 'stage-active' },
      teste_tecnico: { label: '💻 Teste Técnico / Case', cls: 'stage-active' },
      entrevista: { label: '🗣️ Entrevista', cls: 'stage-active' },
      proposta: { label: '🎉 Proposta Recebida', cls: 'stage-offer' },
      sem_retorno: { label: '👻 Sem retorno', cls: 'stage-closed' },
      reprovado: { label: '❌ Reprovado / Encerrada', cls: 'stage-closed' }
    };

    function formatBrDate(iso) {
      if (!iso) return '';
      const d = new Date(iso);
      if (isNaN(d.getTime())) return iso.slice(0, 10);
      return d.toLocaleDateString('pt-BR');
    }

    function escapeHtml(str) {
      return (str || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    function showToast(msg) {
      const t = document.getElementById('toast');
      t.textContent = msg;
      t.style.display = 'block';
      setTimeout(() => { t.style.display = 'none'; }, 3200);
    }

    async function loadJobs() {
      const [resJobs, resApps] = await Promise.all([
        fetch('/api/jobs'),
        fetch('/api/applications')
      ]);
      allJobs = await resJobs.json();
      if (resApps.ok) {
        const d = await resApps.json();
        allApplications = d.applications || [];
        funnelStats = d.stats || null;
      }
      updateKpis();
      render();
    }

    function updateKpis() {
      const active = allJobs.filter(j => j.status !== 'rejected' && j.status !== 'applied').length;
      const tailored = allJobs.filter(j => j.status === 'tailored' || j.tailored_resume_path).length;
      const applied = allJobs.filter(j => j.status === 'applied').length;
      const interview = allJobs.filter(j => j.status === 'applied' && ['contato_rh', 'teste_tecnico', 'entrevista', 'proposta'].includes(j.feedback_stage)).length;
      document.getElementById('kActive').textContent = active;
      document.getElementById('kTailored').textContent = tailored;
      document.getElementById('kApplied').textContent = applied;
      document.getElementById('kInterview').textContent = interview;
    }

    function setTab(tab, el) {
      currentTab = tab;
      document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
      el.classList.add('active');
      document.getElementById('stageSel').style.display = tab === 'applied' ? '' : 'none';
      document.getElementById('bucketSel').style.display = tab === 'funnel' ? 'none' : '';
      render();
    }

    const APP_STAGE_BADGE = {
      indicado: { label: '🤝 Indicado', cls: 'stage-active' },
      candidatado: { label: '⏳ Candidatado', cls: 'stage-wait' },
      em_analise: { label: '🔎 Em Análise', cls: 'stage-active' },
      teste: { label: '💻 Teste / Etapa', cls: 'stage-active' },
      entrevista: { label: '🗣️ Entrevista', cls: 'stage-active' },
      proposta: { label: '🎉 Proposta', cls: 'stage-offer' },
      rejeitada: { label: '❌ Rejeitada', cls: 'stage-closed' },
      encerrada: { label: '🔒 Encerrada', cls: 'stage-closed' }
    };

    function renderFunnel() {
      const list = document.getElementById('jobList');
      const q = (document.getElementById('qInput').value || '').toLowerCase().trim();
      const s = funnelStats || { total: 0, response_rate_pct: 0, advance_rate_pct: 0, by_stage: {}, platforms: [], winning_keywords: [] };
      const platHtml = (s.platforms || []).map(p => `
        <span class="badge">${escapeHtml(p.platform)}: <strong>${p.total}</strong> · Resp ${p.response_rate_pct}% · Avanço ${p.advance_rate_pct}%</span>
      `).join(' ');
      const winHtml = (s.winning_keywords || []).length
        ? `<div style="margin-top:8px;font-size:0.82rem;color:#6ee7b7;"><strong>🔥 Feedback Loop (keywords em vagas que avançaram):</strong> ${s.winning_keywords.slice(0, 10).map(escapeHtml).join(', ')}</div>`
        : '';

      const summaryCard = `
        <div class="card" style="border-color:rgba(99,102,241,0.45);">
          <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;">
            <div>
              <strong>📊 Funil Consolidado (Outlook + Job Hunter)</strong>
              <div class="sub">Total: ${s.total} candidaturas · Taxa de retorno: ${s.response_rate_pct}% · Taxa de avanço (teste/entrevista/proposta): ${s.advance_rate_pct}%</div>
            </div>
            <div class="badges" style="margin-top:0;">
              <span class="badge stage-wait">Candidatado: ${s.by_stage.candidatado || 0}</span>
              <span class="badge stage-active">Teste: ${s.by_stage.teste || 0}</span>
              <span class="badge stage-active">Entrevista: ${s.by_stage.entrevista || 0}</span>
              <span class="badge stage-offer">Proposta: ${s.by_stage.proposta || 0}</span>
              <span class="badge stage-closed">Encerrada/Rej: ${(s.by_stage.encerrada || 0) + (s.by_stage.rejeitada || 0)}</span>
            </div>
          </div>
          <div class="badges" style="margin-top:10px;">${platHtml}</div>
          ${winHtml}
        </div>
      `;

      const filtered = allApplications.filter(a => {
        if (!q) return true;
        return `${a.company} ${a.title} ${a.platform} ${a.stage} ${a.last_email_subject}`.toLowerCase().includes(q);
      });

      const cards = filtered.map(a => {
        const st = APP_STAGE_BADGE[a.stage] || APP_STAGE_BADGE.candidatado;
        return `
          <article class="card">
            <div class="card-top">
              <div>
                <div class="job-title">${escapeHtml(a.title)}</div>
                <div class="meta">${escapeHtml(a.company)} · ${escapeHtml(a.platform || 'Email')} · Atualizado em ${formatBrDate(a.last_update_at)}</div>
              </div>
              <span class="badge ${st.cls}">${st.label}</span>
            </div>
            ${a.last_email_subject ? `<div class="feedback-preview"><strong>✉️ Último e-mail:</strong> ${escapeHtml(a.last_email_subject)}</div>` : ''}
            ${a.notes && a.notes.trim() ? `<div class="feedback-preview"><strong>📝 Notas / Feedback:</strong> ${escapeHtml(a.notes.trim())}</div>` : ''}
            <div class="card-actions">
              <div class="left-btns">
                <select onchange="updateAppStage(${a.id}, this.value)" style="background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:6px 10px;font-size:0.82rem;">
                  ${Object.entries(APP_STAGE_BADGE).map(([k, v]) => `<option value="${k}" ${a.stage === k ? 'selected' : ''}>${v.label}</option>`).join('')}
                </select>
              </div>
              <div class="right-btns">
                <button class="btn btn-primary" onclick="openInterviewPrep(${a.id}, '${escapeHtml(a.company)}', '${escapeHtml(a.title)}')">🎯 Preparar Entrevista</button>
              </div>
            </div>
          </article>
        `;
      }).join('');

      list.innerHTML = summaryCard + (cards || '<div class="card" style="text-align:center;color:var(--muted)">Nenhuma candidatura encontrada.</div>');
    }

    async function updateAppStage(appId, stage) {
      const res = await fetch(`/api/applications/${appId}/stage`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ stage })
      });
      if (res.ok) {
        showToast('Estágio atualizado no banco!');
        await loadJobs();
      }
    }

    async function openInterviewPrep(appId, company, title) {
      document.getElementById('prepTitle').textContent = `🎯 Dossiê — ${company}`;
      document.getElementById('prepMeta').textContent = `Gerando roteiro personalizado para ${title}...`;
      document.getElementById('prepBody').textContent = 'Carregando...';
      document.getElementById('prepModal').classList.add('open');
      const res = await fetch(`/api/applications/${appId}/interview-prep`, { method: 'POST' });
      if (!res.ok) {
        document.getElementById('prepBody').textContent = 'Erro ao gerar dossiê.';
        return;
      }
      const d = await res.json();
      currentPrepMd = d.markdown || '';
      document.getElementById('prepMeta').textContent = `Trilha: ${d.track} · Salvo em: ${d.path}`;
      document.getElementById('prepBody').textContent = currentPrepMd;
      showToast('Dossiê de entrevista gerado e salvo em output/entrevistas!');
    }

    async function copyPrepMd() {
      await navigator.clipboard.writeText(currentPrepMd || '');
      showToast('Dossiê copiado!');
    }

    function render() {
      if (currentTab === 'funnel') {
        renderFunnel();
        return;
      }
      const q = (document.getElementById('qInput').value || '').toLowerCase().trim();
      const bucket = document.getElementById('bucketSel').value;
      const stageFilter = document.getElementById('stageSel').value;
      const filtered = allJobs.filter(j => {
        if (currentTab === 'active' && (j.status === 'rejected' || j.status === 'applied')) return false;
        if (currentTab === 'posts' && (j.source !== 'linkedin_posts' || j.status === 'rejected' || j.status === 'applied')) return false;
        if (currentTab === 'tailored' && !j.tailored_resume_path) return false;
        if (currentTab === 'applied' && j.status !== 'applied') return false;
        if (currentTab === 'rejected' && j.status !== 'rejected') return false;
        if (bucket !== 'all' && j.location_bucket !== bucket) return false;
        if (currentTab === 'applied' && stageFilter !== 'all') {
          const st = j.feedback_stage || 'aguardando';
          if (st !== stageFilter) return false;
        }
        if (q) {
          const hay = `${j.title} ${j.company} ${j.location} ${j.matched_skills || ''} ${j.feedback_notes || ''}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      }).sort((a, b) => (Number(b.total_score) || 0) - (Number(a.total_score) || 0));

      const list = document.getElementById('jobList');
      if (!filtered.length) {
        list.innerHTML = '<div class="card" style="text-align:center;color:var(--muted)">Nenhuma vaga nesta aba.</div>';
        return;
      }

      list.innerHTML = filtered.map(j => {
        const skills = (() => { try { return JSON.parse(j.matched_skills || '[]'); } catch { return []; } })();
        const reasons = (() => { try { return JSON.parse(j.reasons || '[]'); } catch { return []; } })();
        const gaps = (() => { try { return JSON.parse(j.missing_hints || '[]'); } catch { return []; } })();
        const bucketBadge = j.location_bucket === 'remote' ? '<span class="badge remote">Remoto</span>'
          : j.location_bucket === 'rj' ? '<span class="badge rj">Rio de Janeiro</span>'
          : '<span class="badge">Destaque fora RJ</span>';
        const statusBadge = j.status === 'applied'
          ? `<span class="badge applied">✅ Candidatado${j.applied_at ? ' em ' + formatBrDate(j.applied_at) : ''}</span>`
          : j.tailored_resume_path ? '<span class="badge tailored">Currículo Pronto</span>' : '';
        const stageKey = j.feedback_stage || 'aguardando';
        const stageInfo = STAGE_META[stageKey] || STAGE_META.aguardando;
        const stageBadge = j.status === 'applied' ? `<span class="badge ${stageInfo.cls}">${stageInfo.label}</span>` : '';
        const daysSinceApplied = j.applied_at ? Math.floor((Date.now() - new Date(j.applied_at).getTime()) / 86400000) : 0;
        const followUpBadge = (j.status === 'applied' && stageKey === 'aguardando' && daysSinceApplied >= 5)
          ? `<span class="badge" style="background:rgba(245,158,11,0.2);color:#fbbf24;border-color:rgba(245,158,11,0.45)">⏰ Follow-up (${daysSinceApplied}d)</span>` : '';
        const fbPreview = (j.feedback_notes && j.feedback_notes.trim())
          ? `<div class="feedback-preview"><strong>📝 Notas / Feedback:</strong> ${escapeHtml(j.feedback_notes.trim())}</div>` : '';
        const reasonsLine = reasons.length
          ? `<div class="meta" style="margin-top:6px;font-size:0.8rem;">${escapeHtml(reasons.join(' · '))}${gaps.length ? ' · <span style="color:#fca5a5">Gaps: ' + escapeHtml(gaps.slice(0, 4).join(', ')) + '</span>' : ''}</div>`
          : '';

        const targetUrl = j.apply_url || j.url;
        const hasSeparatePostUrl = j.source === 'linkedin_posts' && j.apply_url && j.apply_url !== j.url;

        return `
          <article class="card">
            <div class="card-top">
              <div>
                <a class="job-title" href="${escapeHtml(targetUrl)}" target="_blank" rel="noopener">${escapeHtml(j.title)}</a>
                <div class="meta"><strong>${escapeHtml(j.company)}</strong> · ${escapeHtml(j.location || '')} ${j.published_at ? '· 📅 ' + escapeHtml(j.published_at) : ''} ${j.salary ? '· <span style="color:#34d399">' + escapeHtml(j.salary) + '</span>' : ''}</div>
              </div>
              <div class="score ${j.total_score >= 75 ? 'high' : ''}">${Math.round(j.total_score)}% fit</div>
            </div>
            <div class="badges">
              ${statusBadge}
              ${stageBadge}
              ${followUpBadge}
              ${bucketBadge}
              <span class="badge">${escapeHtml(j.source)}</span>
              ${skills.slice(0, 6).map(s => `<span class="badge">${escapeHtml(s)}</span>`).join('')}
            </div>
            ${reasonsLine}
            ${fbPreview}
            <div class="card-actions">
              <div class="left-btns">
                ${j.status !== 'applied'
                  ? `<button class="btn btn-green" onclick="markApplied(${j.id})">✅ Me cadastrei</button>`
                  : `<button class="btn btn-primary" onclick="openFeedbackModal(${j.id})">📝 Feedback / Etapa</button>`}
                <button class="btn ${j.status === 'applied' ? '' : 'btn-primary'}" onclick="tailorJob(${j.id})">📄 ${j.tailored_resume_path ? 'Ver Currículo + Kit' : 'Gerar Currículo + DM'}</button>
                <button class="btn" onclick="openQaModal(${j.id})">💬 Pergunta</button>
                <a class="btn" href="https://www.linkedin.com/search/results/people/?keywords=${encodeURIComponent('(Recruiter OR "Talent Acquisition" OR Head OR Manager) ' + (j.company || '').replace(/\s*\(Post LinkedIn\)/i, ''))}" target="_blank" rel="noopener">🔍 Recrutador</a>
                ${j.status !== 'applied' ? `<button class="btn" onclick="launchAssist(${j.id})">🚀 Pré-preencher</button>` : ''}
                ${j.direct_email ? `<button class="btn" onclick="copyText('${escapeHtml(j.direct_email)}', 'E-mail copiado!')">✉️ Copiar e-mail</button>` : ''}
                ${j.tailored_resume_path ? `<a class="btn" href="/api/jobs/${j.id}/pdf" target="_blank">Abrir PDF</a>` : ''}
                ${j.status !== 'rejected' ? `<button class="btn btn-red" onclick="setStatus(${j.id}, 'rejected')">❌ Descartar</button>` : `<button class="btn" onclick="setStatus(${j.id}, 'new')">↩️ Restaurar</button>`}
              </div>
              <div class="right-btns">
                ${hasSeparatePostUrl ? `<a class="btn" href="${escapeHtml(j.url)}" target="_blank" rel="noopener">📣 Ver post</a>` : ''}
                <a class="btn" href="${escapeHtml(targetUrl)}" target="_blank" rel="noopener">${hasSeparatePostUrl ? 'Abrir formulário →' : 'Abrir vaga →'}</a>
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
      document.getElementById('kitJobLink').href = (job.apply_url || job.url) || '#';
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
            <span style="font-size:0.82rem;color:#93c5fd;font-weight:600;">${escapeHtml(a.question)}</span>
            <button class="btn" style="padding:3px 9px;font-size:0.75rem;" onclick="copyQa(${idx})">Copiar</button>
          </div>
          <div class="dm-box" id="qa_${idx}" style="margin:0;font-size:0.84rem;">${escapeHtml(a.answer)}</div>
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

    let currentQaJobId = null;
    function openQaModal(jobId) {
      currentQaJobId = jobId;
      const job = allJobs.find(x => x.id === jobId);
      document.getElementById('qaModalTitle').textContent = `💬 Responder Pergunta — ${job ? job.company : ''}`;
      document.getElementById('qaModalMeta').textContent = job ? `${job.title} · Cole a pergunta do formulário (PT ou EN)` : '';
      document.getElementById('qaQuestionInput').value = '';
      document.getElementById('qaAnswerBox').style.display = 'none';
      document.getElementById('qaAnswerBox').textContent = '';
      document.getElementById('qaCopyBtn').style.display = 'none';
      document.getElementById('qaCharCount').textContent = '';
      document.getElementById('qaModal').classList.add('open');
    }

    async function submitCustomQuestion() {
      const q = (document.getElementById('qaQuestionInput').value || '').trim();
      if (!q || !currentQaJobId) { showToast('Cole uma pergunta primeiro.'); return; }
      const btn = document.getElementById('qaGenBtn');
      btn.disabled = true; btn.textContent = '⏳ Gerando...';
      try {
        const res = await fetch(`/api/jobs/${currentQaJobId}/answer-question`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ question: q })
        });
        const data = await res.json();
        if (!res.ok) { showToast(data.detail || 'Erro ao gerar resposta.'); return; }
        const box = document.getElementById('qaAnswerBox');
        box.textContent = data.answer || '';
        box.style.display = 'block';
        document.getElementById('qaCopyBtn').style.display = 'inline-flex';
        document.getElementById('qaCharCount').textContent = `${(data.answer || '').length} caracteres`;
      } finally {
        btn.disabled = false; btn.textContent = '✨ Gerar Resposta';
      }
    }

    async function copyCustomAnswer() {
      const txt = document.getElementById('qaAnswerBox').textContent;
      if (txt) {
        await navigator.clipboard.writeText(txt);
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

    function regenKit(opts) {
      if (currentKitJobId) tailorJob(currentKitJobId, opts || {});
    }

    async function copyText(txt, msg) {
      await navigator.clipboard.writeText(txt || '');
      showToast(msg || 'Copiado!');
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
      showToast(status === 'applied' ? 'Salva em Candidatadas & Feedback!' : status === 'rejected' ? 'Vaga descartada.' : 'Vaga restaurada.');
      loadJobs();
    }

    async function markApplied(jobId) {
      await fetch(`/api/jobs/${jobId}/status`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: 'applied' })
      });
      await loadJobs();
      showToast('✅ Candidatura salva! Você pode registrar feedback/etapa na aba Candidatadas.');
    }

    async function markAppliedAndCloseKit() {
      if (!currentKitJobId) return;
      await markApplied(currentKitJobId);
      closeModal('kitModal');
    }

    function openFeedbackModal(jobId) {
      const job = allJobs.find(x => x.id === jobId);
      if (!job) return;
      currentFbJobId = jobId;
      document.getElementById('fbTitle').textContent = `${job.title} — ${job.company}`;
      const appliedStr = job.applied_at ? `Candidatado em ${formatBrDate(job.applied_at)}` : 'Candidatura registrada';
      document.getElementById('fbMeta').textContent = `${appliedStr} · ${job.location || ''}`;
      document.getElementById('fbStage').value = job.feedback_stage || 'aguardando';
      document.getElementById('fbNotes').value = job.feedback_notes || '';
      document.getElementById('feedbackModal').classList.add('open');
    }

    async function saveFeedback() {
      if (!currentFbJobId) return;
      const stage = document.getElementById('fbStage').value;
      const notes = document.getElementById('fbNotes').value;
      const res = await fetch(`/api/jobs/${currentFbJobId}/feedback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ feedback_stage: stage, feedback_notes: notes, mark_applied: true })
      });
      if (res.ok) {
        closeModal('feedbackModal');
        showToast('💾 Acompanhamento e feedback salvos!');
        loadJobs();
      } else {
        showToast('Erro ao salvar acompanhamento.');
      }
    }

    function openManualModal() { document.getElementById('manualModal').classList.add('open'); }
    function closeModal(id) { document.getElementById(id).classList.remove('open'); }
    function closeAllModals() {
      document.querySelectorAll('.modal-backdrop.open').forEach(el => el.classList.remove('open'));
    }
    document.addEventListener('click', (e) => {
      if (e.target && e.target.classList && e.target.classList.contains('modal-backdrop')) {
        e.target.classList.remove('open');
      }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeAllModals();
    });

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
      renderQaList(data.answers || []);
      document.getElementById('kitModal').classList.add('open');
      showToast('Currículo PDF gerado para a vaga avulsa!');
    }

    async function openAtsModal() {
      document.getElementById('atsModal').classList.add('open');
      const body = document.getElementById('atsBody');
      body.innerHTML = '<div class="sub">Carregando última auditoria ATS...</div>';
      const res = await fetch('/api/ats-audit');
      if (res.ok) {
        const data = await res.json();
        if (data && data.tracks) {
          renderAtsReport(data);
          return;
        }
      }
      await triggerAtsAudit();
    }

    async function triggerAtsAudit() {
      const btn = document.getElementById('runAtsBtn');
      const body = document.getElementById('atsBody');
      btn.disabled = true; btn.textContent = '⏳ Auditando PDFs e vagas...';
      body.innerHTML = '<div class="sub">Testando geração dos currículos de cada trilha contra as vagas reais do banco...</div>';
      const res = await fetch('/api/ats-audit', { method: 'POST' });
      btn.disabled = false; btn.textContent = '🔄 Rodar Auditoria Agora';
      if (res.ok) {
        const data = await res.json();
        renderAtsReport(data);
        showToast(`Auditoria ATS concluída! Score geral: ${data.overall_ats_score}/100`);
      } else {
        body.innerHTML = '<div class="sub" style="color:#fca5a5">Erro ao rodar auditoria ATS.</div>';
      }
    }

    function renderAtsReport(rep) {
      document.getElementById('atsMeta').textContent = `Score ATS Geral: ${rep.overall_ats_score}/100 · ${rep.jobs_analyzed} vagas reais analisadas · Atualizado em ${formatBrDate(rep.generated_at)}`;
      const html = (rep.tracks || []).map(t => {
        const pageBadge = t.pages === 1
          ? '<span class="badge applied">1 pág A4 ✓</span>'
          : `<span class="badge stage-closed">${t.pages} págs (ideal: 1)</span>`;
        const missHtml = (t.missing_keywords || []).length
          ? `<div style="margin-top:6px;font-size:0.82rem;color:#fcd34d;"><strong>Keywords em alta ausentes:</strong> ${t.missing_keywords.slice(0, 6).map(m => `${escapeHtml(m.keyword)} (${m.pct}%)`).join(', ')}</div>`
          : '<div style="margin-top:6px;font-size:0.82rem;color:#6ee7b7;">Ótima cobertura das principais keywords!</div>';
        const recsHtml = (t.recommendations || []).length
          ? `<ul style="margin:6px 0 0 18px;padding:0;font-size:0.83rem;color:#cbd5e1;">${t.recommendations.map(r => `<li style="margin-bottom:3px;">${escapeHtml(r)}</li>`).join('')}</ul>`
          : '';
        return `
          <div class="card" style="margin-bottom:10px;padding:12px 14px;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <strong>${escapeHtml(t.track)} (${escapeHtml(t.lang.toUpperCase())})</strong>
              <div style="display:flex;gap:6px;align-items:center;">
                ${pageBadge}
                <span class="badge">Keywords: ${t.coverage_pct}%</span>
                <span class="badge">Métricas: ${t.metrics_pct}%</span>
                <span class="score ${t.ats_score >= 80 ? 'high' : ''}" style="padding:3px 9px;font-size:0.82rem;">${t.ats_score}/100</span>
              </div>
            </div>
            ${missHtml}
            ${recsHtml}
          </div>
        `;
      }).join('');
      const llmHtml = rep.llm_advice
        ? `<div class="feedback-preview" style="margin-top:10px;"><strong>💡 Recomendações IA:</strong><br/>${escapeHtml(rep.llm_advice)}</div>`
        : '';
      document.getElementById('atsBody').innerHTML = html + llmHtml;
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
    rows = db.get_recent_jobs(limit=200, min_score=45.0)
    for r in rows:
        if r.get("source") == "linkedin_posts":
            desc = r.get("description") or ""
            apply_urls = extract_post_apply_urls(desc)
            emails = _extract_emails(desc)
            r["apply_url"] = apply_urls[0] if apply_urls else (r.get("url") or "")
            r["direct_email"] = emails[0] if emails else ""
        else:
            r["apply_url"] = r.get("url") or ""
            r["direct_email"] = ""
    return rows


@app.post("/api/jobs/mark-applied")
def quick_mark_applied(body: QuickApplyRequest) -> dict[str, Any]:
    """Permite marcar como candidatada direto do relatório HTML estático."""
    jobs = db.get_recent_jobs(limit=300, min_score=0.0)
    target = None
    url_clean = (body.url or "").strip()
    title_low = (body.title or "").strip().lower()
    comp_low = (body.company or "").strip().lower()
    for j in jobs:
        if url_clean and (j.get("url") or "").strip() == url_clean:
            target = j
            break
    if target is None:
        for j in jobs:
            if (j.get("title") or "").strip().lower() == title_low and (not comp_low or (j.get("company") or "").strip().lower() == comp_low):
                target = j
                break
    if not target:
        raise HTTPException(status_code=404, detail="Vaga não encontrada no banco")
    db.update_job_status(int(target["id"]), "applied")
    sync_applied_from_jobs()
    return {"ok": True, "job_id": int(target["id"])}


@app.post("/api/jobs/{job_id}/status")
def change_status(job_id: int, body: StatusUpdate) -> dict[str, Any]:
    job = db.get_job_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Vaga não encontrada")
    db.update_job_status(job_id, body.status, body.notes)
    if body.status == "applied":
        sync_applied_from_jobs()
    return {"ok": True}


@app.post("/api/jobs/{job_id}/feedback")
def save_feedback(job_id: int, body: FeedbackUpdate) -> dict[str, Any]:
    job = db.get_job_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Vaga não encontrada")
    db.update_application_feedback(
        job_id=job_id,
        feedback_stage=body.feedback_stage,
        feedback_notes=body.feedback_notes,
        mark_applied=body.mark_applied,
    )
    if body.mark_applied:
        sync_applied_from_jobs()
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


@app.post("/api/jobs/{job_id}/answer-question")
def answer_form_question(job_id: int, body: AnswerQuestionRequest) -> dict[str, Any]:
    import requests as _req
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
    job = db.get_job_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Vaga não encontrada")
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        raise HTTPException(status_code=400, detail="Defina GEMINI_API_KEY no .env para usar o assistente de respostas.")

    master_txt = (BASE_DIR / "config" / "resume_master.json").read_text(encoding="utf-8", errors="ignore")
    portfolio_path = BASE_DIR / "config" / "portfolio_agentes.txt"
    portfolio_txt = portfolio_path.read_text(encoding="utf-8", errors="ignore") if portfolio_path.exists() else ""

    prompt = (
        "Você é o assistente de candidaturas de Luiz Eduardo Beltrão. "
        "Responda à pergunta do formulário de candidatura em PRIMEIRA PESSOA, no MESMO IDIOMA da pergunta (inglês ou português), "
        "usando EXCLUSIVAMENTE fatos e números reais do currículo e portfólio abaixo (nunca invente métricas). "
        "Seja direto, executivo, orientado a resultados e pronto para copiar e colar no formulário.\n\n"
        f"VAGA: {job.get('title')} @ {job.get('company')} ({job.get('location')})\n"
        f"DESCRIÇÃO DA VAGA (trecho): {(job.get('description') or '')[:1800]}\n\n"
        f"CURRÍCULO MASTER:\n{master_txt[:5500]}\n\n"
        f"PORTFÓLIO DE AGENTES (SEAZONE):\n{portfolio_txt[:4500]}\n\n"
        f"PERGUNTA DO FORMULÁRIO:\n{body.question}\n"
    )
    model = os.getenv("LLM_MODEL", "").strip() or "gemini-2.5-flash"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
    resp = _req.post(
        url,
        json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.3}},
        timeout=45,
    )
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Gemini retornou HTTP {resp.status_code}")
    data = resp.json()
    answer = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    return {"ok": True, "answer": answer}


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
    answers = build_form_answers(job, track=result["track"], lang=result["lang"])
    return {**result, "answers": answers, "job_id": job_id}


@app.get("/api/ats-audit")
def get_ats_audit() -> dict[str, Any] | None:
    return load_latest_audit()


@app.post("/api/ats-audit")
def post_ats_audit() -> dict[str, Any]:
    return run_ats_audit()


@app.post("/api/hunt")
def api_hunt() -> dict[str, Any]:
    return run_hunt(open_browser=False, notify=False)


@app.get("/api/applications")
def api_list_applications() -> dict[str, Any]:
    return {
        "applications": list_applications(),
        "stats": get_funnel_stats(),
    }


@app.post("/api/applications/{app_id}/stage")
def api_update_application_stage(app_id: int, body: ApplicationStageUpdate) -> dict[str, Any]:
    updated = update_application_stage(app_id, body.stage, body.notes)
    if not updated:
        raise HTTPException(status_code=404, detail="Candidatura não encontrada")
    return {"ok": True, "application": updated}


@app.post("/api/applications/{app_id}/interview-prep")
def api_interview_prep(app_id: int) -> dict[str, Any]:
    res = generate_for_application_id(app_id)
    if not res:
        raise HTTPException(status_code=404, detail="Candidatura não encontrada")
    return res


def _open_chrome_later(url: str) -> None:
    time.sleep(1.2)
    chrome = _find_chrome()
    if chrome:
        subprocess.Popen([str(chrome), "--profile-directory=Default", url])
    else:
        os.startfile(url)  # type: ignore[attr-defined]


def main() -> None:
    url = "http://127.0.0.1:8765"
    threading.Thread(target=_open_chrome_later, args=(url,), daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")


if __name__ == "__main__":
    main()
