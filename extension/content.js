(() => {
  if (window.__JH_EXT_LOADED__) return;
  window.__JH_EXT_LOADED__ = true;

  const GENERIC_LABEL_RE =
    /^(single line text|multi ?line text|texto de linha [uú]nica|texto de v[aá]rias linhas|enter your answer|insira sua resposta|sua resposta|your answer|select\b.*|selecione\b.*|escolha\b.*|digite sua resposta|busque\b.*)$/i;

  function normText(s) {
    return String(s || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/\s+/g, " ")
      .trim()
      .toLowerCase();
  }

  function isGenericText(s) {
    const clean = String(s || "").replace(/\s+/g, " ").trim();
    return !clean || GENERIC_LABEL_RE.test(clean);
  }

  function isVisible(el) {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function getQuestionContainer(el) {
    return el.closest(
      '[data-automation-id="questionItem"], [role="listitem"], .Qr7Oae, .field, .application-question, .form-field, li, .ashby-application-form-field-entry'
    );
  }

  function getContainerQuestionTitle(container) {
    if (!container) return "";
    const q = container.querySelector(
      '[data-automation-id="questionTitle"], .text-format-content, [role="heading"], .M7eMe, legend, .application-label, h4, h5, label, .text'
    );
    if (q && q.innerText && q.innerText.trim() && q.innerText.trim().length < 260) {
      return q.innerText.trim();
    }
    return "";
  }

  function isRequired(el, label) {
    if (el.required || el.getAttribute("aria-required") === "true") return true;
    if (/\*/.test(label) || /\bobrigat[oó]ri/i.test(label) || /\brequired\b/i.test(label)) return true;
    const container = getQuestionContainer(el);
    if (
      container &&
      container.querySelector('[data-automation-id="requiredStar"], .required-star, [aria-label*="Obrigat"], [aria-label*="Required"]')
    ) {
      return true;
    }
    return false;
  }

  function getLabel(el) {
    const parts = [];
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && !isGenericText(lbl.innerText)) parts.push(lbl.innerText.trim());
      } catch (_e) {}
    }
    if (parts.length === 0) {
      const parentLabel = el.closest("label");
      if (parentLabel && !isGenericText(parentLabel.innerText)) parts.push(parentLabel.innerText.trim());
    }
    // Prioriza aria-labelledby ANTES de aria-label (no Microsoft Forms, aria-label é genérico como "Texto de linha única"
    // enquanto aria-labelledby aponta para o título real da pergunta!)
    if (parts.length === 0) {
      const ariaLblBy = el.getAttribute("aria-labelledby");
      if (ariaLblBy) {
        const ids = ariaLblBy.split(/\s+/).filter(Boolean);
        for (const id of ids) {
          const ref = document.getElementById(id);
          if (ref && !isGenericText(ref.innerText)) parts.push(ref.innerText.trim());
        }
      }
    }
    if (parts.length === 0) {
      const ariaLbl = el.getAttribute("aria-label");
      if (ariaLbl && !isGenericText(ariaLbl)) parts.push(ariaLbl.trim());
    }
    if (parts.length === 0) {
      const container = getQuestionContainer(el);
      const title = getContainerQuestionTitle(container);
      if (title && !isGenericText(title)) parts.push(title);
    }
    if (parts.length === 0 && el.placeholder && !isGenericText(el.placeholder)) {
      parts.push(el.placeholder.trim());
    }
    const uniq = [];
    for (const p of parts) {
      const clean = p.replace(/\s+/g, " ").trim();
      if (clean && !uniq.includes(clean)) uniq.push(clean);
    }
    return uniq.join(" | ").slice(0, 260);
  }

  function getRadioOptionText(r) {
    const dataVal = r.getAttribute("data-value");
    if (dataVal && dataVal.trim()) return dataVal.trim();
    const ariaLbl = r.getAttribute("aria-label");
    if (ariaLbl && !isGenericText(ariaLbl)) return ariaLbl.trim();
    if (r.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
        if (lbl && lbl.innerText.trim()) return lbl.innerText.trim();
      } catch (_e) {}
    }
    const parentLabel = r.closest("label");
    if (parentLabel && parentLabel.innerText.trim()) return parentLabel.innerText.trim();
    if (r.innerText && r.innerText.trim()) return r.innerText.trim();
    if (r.value && r.value !== "on") return r.value.trim();
    return "";
  }

  function extractFields() {
    const fields = [];
    let seq = 0;
    const els = document.querySelectorAll("input, textarea, select");
    for (const el of els) {
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute("type") || (tag === "select" ? "select" : tag)).toLowerCase();
      // Radios são extraídos como radiogroups abaixo
      if (["hidden", "submit", "button", "image", "reset", "file", "radio"].includes(type)) continue;
      if (el.disabled || el.readOnly) continue;
      if (!isVisible(el)) continue;

      const uid = `jh_ext_${++seq}`;
      el.setAttribute("data-jh-uid", uid);
      const label = getLabel(el);
      const req = isRequired(el, label);
      const options = [];
      if (tag === "select") {
        for (const opt of el.options) {
          if (opt.value || opt.text) {
            options.push({ value: opt.value, text: (opt.text || "").trim() });
          }
        }
      }
      fields.push({
        uid,
        tag,
        type,
        role: (el.getAttribute("role") || "").toLowerCase(),
        name: el.getAttribute("name") || "",
        id: el.id || "",
        placeholder: el.getAttribute("placeholder") || "",
        label,
        required: req,
        value: type === "checkbox" ? (el.checked ? "checked" : "") : el.value || "",
        options: options.slice(0, 40),
      });
    }

    // Google Forms / Microsoft Forms / ARIA radiogroups (div[role="radiogroup"] com [role="radio"] ou input[type="radio"])
    const handledNativeRadios = new Set();
    const radioGroups = document.querySelectorAll('[role="radiogroup"]');
    for (const rg of radioGroups) {
      if (!isVisible(rg)) continue;
      const radios = Array.from(rg.querySelectorAll('[role="radio"], input[type="radio"]')).filter(
        (r) => !r.disabled && (isVisible(r) || (r.closest("label") && isVisible(r.closest("label"))))
      );
      if (radios.length === 0) continue;
      for (const r of radios) {
        if (r.tagName.toLowerCase() === "input") handledNativeRadios.add(r);
      }
      const uid = `jh_ext_${++seq}`;
      rg.setAttribute("data-jh-uid", uid);
      rg.setAttribute("data-jh-kind", "radiogroup");
      const label = getLabel(rg);
      const req = isRequired(rg, label);
      const checked = radios.some((r) => r.getAttribute("aria-checked") === "true" || Boolean(r.checked));
      const options = radios
        .map((r) => {
          const txt = getRadioOptionText(r);
          return { value: txt, text: txt };
        })
        .filter((o) => o.text);
      fields.push({
        uid,
        tag: "radiogroup",
        type: "radiogroup",
        role: "radiogroup",
        name: "",
        id: rg.id || "",
        placeholder: "",
        label,
        required: req,
        value: checked ? "checked" : "",
        options: options.slice(0, 30),
      });
    }

    // Native input[type="radio"] fora de [role="radiogroup"], agrupados por name
    const nativeGroups = new Map();
    for (const r of document.querySelectorAll('input[type="radio"]')) {
      if (handledNativeRadios.has(r) || r.disabled) continue;
      if (!isVisible(r) && !(r.closest("label") && isVisible(r.closest("label")))) continue;
      const key = r.name || `__unnamed_${getQuestionContainer(r)?.id || seq}`;
      if (!nativeGroups.has(key)) nativeGroups.set(key, []);
      nativeGroups.get(key).push(r);
    }
    for (const [groupName, radios] of nativeGroups.entries()) {
      if (radios.length === 0) continue;
      const container = getQuestionContainer(radios[0]) || radios[0].parentElement || radios[0];
      const uid = `jh_ext_${++seq}`;
      container.setAttribute("data-jh-uid", uid);
      container.setAttribute("data-jh-kind", "radiogroup");
      for (const r of radios) r.setAttribute("data-jh-group-uid", uid);
      const label = getContainerQuestionTitle(container) || getLabel(radios[0]);
      const req = isRequired(radios[0], label);
      const checked = radios.some((r) => Boolean(r.checked));
      const options = radios
        .map((r) => {
          const txt = getRadioOptionText(r);
          return { value: txt, text: txt };
        })
        .filter((o) => o.text);
      fields.push({
        uid,
        tag: "radiogroup",
        type: "radiogroup",
        role: "radiogroup",
        name: groupName,
        id: container.id || "",
        placeholder: "",
        label,
        required: req,
        value: checked ? "checked" : "",
        options: options.slice(0, 30),
      });
    }

    // Dropdowns customizados (Microsoft Forms Fluent UI, Ashby, Workday)
    const combos = document.querySelectorAll('[role="combobox"], [aria-haspopup="listbox"], [data-automation-id="dropdown"]');
    for (const cb of combos) {
      const tag = cb.tagName.toLowerCase();
      if (tag === "input" || tag === "select" || tag === "textarea") continue;
      if (cb.getAttribute("data-jh-uid")) continue;
      if (cb.getAttribute("aria-disabled") === "true" || !isVisible(cb)) continue;
      const uid = `jh_ext_${++seq}`;
      cb.setAttribute("data-jh-uid", uid);
      cb.setAttribute("data-jh-kind", "combobox");
      const label = getLabel(cb);
      const req = isRequired(cb, label);
      const curText = (cb.innerText || "").replace(/\s+/g, " ").trim();
      const value = isGenericText(curText) ? "" : curText;
      fields.push({
        uid,
        tag: "select",
        type: "combobox",
        role: "combobox",
        name: "",
        id: cb.id || "",
        placeholder: "",
        label,
        required: req,
        value,
        options: [],
      });
    }

    return fields;
  }

  function setNativeValue(el, value) {
    try {
      el.focus();
    } catch (_e) {}
    const proto =
      el.tagName === "TEXTAREA"
        ? window.HTMLTextAreaElement.prototype
        : el.tagName === "SELECT"
          ? window.HTMLSelectElement.prototype
          : window.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, "value");
    if (desc && desc.set) {
      desc.set.call(el, value);
    } else {
      el.value = value;
    }
    try {
      el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: value }));
    } catch (_e) {
      el.dispatchEvent(new Event("input", { bubbles: true }));
    }
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("blur", { bubbles: true }));
  }

  function highlightEl(el, color) {
    el.style.outline = `2px solid ${color}`;
    el.style.outlineOffset = "1px";
    el.style.transition = "outline 0.2s ease";
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function findBestOptionMatch(items, getText, desiredRaw) {
    const desired = normText(desiredRaw);
    if (!desired) return null;
    // 1. Match exato normalizado
    let match = items.find((item) => normText(getText(item)) === desired);
    if (match) return match;
    // 2. Match parcial
    match = items.find((item) => {
      const txt = normText(getText(item));
      return txt && (txt.includes(desired) || desired.includes(txt));
    });
    return match || null;
  }

  async function applyFillItem(item) {
    const el = document.querySelector(`[data-jh-uid="${item.uid}"]`);
    if (!el) return false;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    const kind = el.getAttribute("data-jh-kind") || "";

    try {
      if (kind === "radiogroup" || el.getAttribute("role") === "radiogroup") {
        let radios = Array.from(document.querySelectorAll(`[data-jh-group-uid="${item.uid}"]`));
        if (radios.length === 0) {
          radios = Array.from(el.querySelectorAll('[role="radio"], input[type="radio"]'));
        }
        const match = findBestOptionMatch(radios, getRadioOptionText, item.value);
        if (match) {
          const clickTarget = match.tagName.toLowerCase() === "input" && !isVisible(match) ? match.closest("label") || match : match;
          clickTarget.click();
          highlightEl(el, "#22c55e");
          return true;
        }
        return false;
      }

      if (kind === "combobox") {
        el.click();
        await sleep(250);
        const searchInp = el.querySelector("input") || document.activeElement;
        if (searchInp && searchInp.tagName === "INPUT" && searchInp.type !== "hidden") {
          const query = String(item.value || "").split(",")[0].trim();
          setNativeValue(searchInp, query);
          await sleep(450);
        }
        const optEls = Array.from(
          document.querySelectorAll('[role="option"], [role="listbox"] li, [class*="option"]')
        ).filter((o) => isVisible(o) && (o.innerText || "").trim().length < 120);
        const match = findBestOptionMatch(optEls, (o) => o.innerText || o.getAttribute("aria-label") || "", item.value);
        if (match) {
          match.click();
          await sleep(120);
          highlightEl(el, "#22c55e");
          return true;
        }
        // Fecha o dropdown se não encontrou opção compatível
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        return false;
      }

      if (type === "checkbox") {
        if (Boolean(item.value) && !el.checked) {
          el.click();
        }
        highlightEl(el, "#22c55e");
        return true;
      }

      if (tag === "select") {
        const desired = normText(item.value);
        let matched = null;
        for (const opt of el.options) {
          const t = normText(opt.text);
          const v = normText(opt.value);
          if (t === desired || v === desired || (t && t.includes(desired))) {
            matched = opt.value;
            break;
          }
        }
        if (matched !== null) {
          setNativeValue(el, matched);
          highlightEl(el, "#22c55e");
          return true;
        }
        return false;
      }

      setNativeValue(el, String(item.value));
      highlightEl(el, "#22c55e");
      return true;
    } catch (_e) {
      return false;
    }
  }

  function attachResumePdf(resume) {
    if (!resume || !resume.base64) return false;
    const fileInputs = Array.from(document.querySelectorAll('input[type="file"]')).filter((el) => !el.disabled);
    if (fileInputs.length === 0) return false;

    const preferred =
      fileInputs.find((el) => /resume|cv|curric/i.test(`${el.name} ${el.id} ${el.getAttribute("aria-label") || ""}`)) ||
      fileInputs[0];

    try {
      const bin = atob(resume.base64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const file = new File([bytes], resume.filename || "Curriculo_Luiz_Eduardo_Beltrao.pdf", {
        type: resume.mime || "application/pdf",
      });
      const dt = new DataTransfer();
      dt.items.add(file);
      preferred.files = dt.files;
      preferred.dispatchEvent(new Event("change", { bubbles: true }));
      preferred.dispatchEvent(new Event("input", { bubbles: true }));
      highlightEl(preferred, "#22c55e");
      return true;
    } catch (_e) {
      return false;
    }
  }

  function runFillFlow() {
    return new Promise((resolve) => {
      const fields = extractFields();
      const payload = {
        url: window.location.href,
        title: document.title || "",
        page_text: (document.body ? document.body.innerText : "").slice(0, 3000),
        fields,
      };

      chrome.runtime.sendMessage({ type: "JH_PLAN_FILL", payload }, async (resp) => {
        if (chrome.runtime.lastError || !resp || !resp.ok || !resp.data || !resp.data.ok) {
          resolve({
            ok: false,
            error:
              (resp && resp.error) ||
              (chrome.runtime.lastError && chrome.runtime.lastError.message) ||
              "Servidor Job Hunter (127.0.0.1:8765) offline.",
          });
          return;
        }

        const data = resp.data;
        let appliedCount = 0;
        const filledUids = new Set();

        for (const item of data.fills || []) {
          if (await applyFillItem(item)) {
            appliedCount++;
            filledUids.add(item.uid);
          }
        }

        // Destaca campos obrigatórios ainda vazios em âmbar
        for (const f of fields) {
          if (f.required && !f.value && !filledUids.has(f.uid)) {
            const el = document.querySelector(`[data-jh-uid="${f.uid}"]`);
            if (el) highlightEl(el, "#f59e0b");
          }
        }

        const pdfAttached = attachResumePdf(data.resume);

        resolve({
          ok: true,
          filled_count: appliedCount,
          pdf_attached: pdfAttached,
          resume_name: data.resume ? data.resume.filename : null,
          unfilled_required: data.unfilled_required || [],
          job: data.job || null,
          qa: data.qa || [],
          ats_type: data.ats_type || "other",
        });
      });
    });
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg && msg.type === "JH_TRIGGER_FILL") {
      runFillFlow().then((res) => sendResponse(res));
      return true;
    }
    return false;
  });

  // Botão flutuante discreto apenas no frame principal de sites de vagas
  if (window.top === window.self) {
    const btn = document.createElement("button");
    btn.id = "jh-floating-btn";
    btn.type = "button";
    btn.textContent = "⚡ Preencher Vaga";
    Object.assign(btn.style, {
      position: "fixed",
      bottom: "20px",
      right: "20px",
      zIndex: "2147483647",
      background: "#131a2e",
      color: "#e2e8f0",
      border: "1px solid #38bdf8",
      borderRadius: "999px",
      padding: "10px 16px",
      fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
      fontSize: "13px",
      fontWeight: "600",
      cursor: "pointer",
      boxShadow: "0 8px 24px rgba(0,0,0,0.35)",
    });

    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "⏳ Preenchendo...";
      const res = await runFillFlow();
      btn.disabled = false;
      if (!res.ok) {
        btn.textContent = "🔴 Job Hunter offline";
        btn.style.borderColor = "#ef4444";
      } else {
        const pdfTxt = res.pdf_attached ? " + PDF" : "";
        btn.textContent = `✅ ${res.filled_count} campos${pdfTxt}`;
        btn.style.borderColor = "#22c55e";
      }
      setTimeout(() => {
        btn.textContent = "⚡ Preencher Vaga";
        btn.style.borderColor = "#38bdf8";
      }, 4500);
    });

    document.body.appendChild(btn);
  }
})();
