const statusBadge = document.getElementById("statusBadge");
const fillBtn = document.getElementById("fillBtn");
const appliedBtn = document.getElementById("appliedBtn");
const resultBox = document.getElementById("resultBox");
const qaBox = document.getElementById("qaBox");

let currentJobId = null;

function setStatus(ok, text) {
  statusBadge.className = "badge " + (ok ? "ok" : "err");
  statusBadge.textContent = text;
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

chrome.runtime.sendMessage({ type: "JH_HEALTH" }, (resp) => {
  if (resp && resp.ok && resp.data && resp.data.ok) {
    setStatus(true, "🟢 Conectado");
  } else {
    setStatus(false, "🔴 Offline");
  }
});

async function getActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

fillBtn.addEventListener("click", async () => {
  fillBtn.disabled = true;
  fillBtn.textContent = "⏳ Preenchendo...";
  resultBox.style.display = "none";
  qaBox.style.display = "none";

  try {
    const tab = await getActiveTab();
    if (!tab || !tab.id) throw new Error("Nenhuma aba ativa encontrada.");

    // Garante que content.js está injetado mesmo em sites fora da lista padrão
    try {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        files: ["content.js"],
      });
    } catch (_e) {
      // Pode já estar injetado ou alguns frames cross-origin não aceitarem
    }

    const res = await new Promise((resolve) => {
      chrome.tabs.sendMessage(tab.id, { type: "JH_TRIGGER_FILL" }, (r) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message });
        } else {
          resolve(r || { ok: false, error: "Sem resposta da página." });
        }
      });
    });

    resultBox.style.display = "block";
    if (!res.ok) {
      resultBox.innerHTML = `<div class="warn">⚠️ ${escapeHtml(res.error || "Erro ao preencher.")}</div>`;
    } else {
      currentJobId = res.job ? res.job.id : null;
      const lines = [];
      lines.push(`<div class="ok-txt">✅ <b>${res.filled_count}</b> campo(s) preenchido(s)</div>`);
      if (res.pdf_attached) {
        lines.push(`<div class="ok-txt">📄 CV anexado: <b>${escapeHtml(res.resume_name || "PDF")}</b></div>`);
      } else {
        lines.push(`<div class="muted">📄 Nenhum campo de upload de CV visível nesta etapa.</div>`);
      }
      if (res.job) {
        lines.push(`<div class="muted" style="margin-top:4px;">🎯 CRM: ${escapeHtml(res.job.title)} — ${escapeHtml(res.job.company)}</div>`);
      }
      if (res.unfilled_required && res.unfilled_required.length > 0) {
        const preview = res.unfilled_required.slice(0, 4).map(escapeHtml).join("<br>• ");
        lines.push(`<div class="warn" style="margin-top:6px;">⚠️ Pendentes (${res.unfilled_required.length}):<br>• ${preview}</div>`);
      }
      resultBox.innerHTML = lines.join("");

      if (res.qa && res.qa.length > 0) {
        qaBox.style.display = "block";
        qaBox.innerHTML = `<div style="font-weight:700; margin-bottom:4px;">💬 Respostas rápidas</div>` +
          res.qa.slice(0, 3).map((item, idx) => `
            <div class="qa-item">
              <div class="qa-q">${escapeHtml(item.question)}</div>
              <button class="copy-btn" data-qa-idx="${idx}">📋 Copiar resposta</button>
            </div>
          `).join("");
        qaBox.querySelectorAll(".copy-btn").forEach((b) => {
          b.addEventListener("click", async () => {
            const idx = Number(b.getAttribute("data-qa-idx"));
            await navigator.clipboard.writeText(res.qa[idx].answer || "");
            b.textContent = "✅ Copiado!";
            setTimeout(() => { b.textContent = "📋 Copiar resposta"; }, 1800);
          });
        });
      }
    }
  } catch (err) {
    resultBox.style.display = "block";
    resultBox.innerHTML = `<div class="warn">⚠️ ${escapeHtml(err.message || String(err))}</div>`;
  } finally {
    fillBtn.disabled = false;
    fillBtn.textContent = "⚡ Preencher Formulário + Anexar CV";
  }
});

appliedBtn.addEventListener("click", async () => {
  appliedBtn.disabled = true;
  appliedBtn.textContent = "⏳ Salvando...";
  try {
    const tab = await getActiveTab();
    const resp = await new Promise((resolve) => {
      chrome.runtime.sendMessage(
        {
          type: "JH_MARK_APPLIED",
          payload: { url: tab ? tab.url : "", title: tab ? tab.title : "", job_id: currentJobId },
        },
        (r) => resolve(r)
      );
    });
    resultBox.style.display = "block";
    if (resp && resp.ok && resp.data && resp.data.ok) {
      resultBox.innerHTML = `<div class="ok-txt">✅ Vaga #${resp.data.job_id} marcada como <b>Aplicada</b> no CRM!</div>`;
    } else {
      const msg = (resp && resp.data && resp.data.detail) || "Vaga não encontrada no CRM local para esta URL.";
      resultBox.innerHTML = `<div class="warn">ℹ️ ${escapeHtml(msg)}</div>`;
    }
  } finally {
    appliedBtn.disabled = false;
    appliedBtn.textContent = "✅ Marcar como Aplicada no CRM";
  }
});
