/* Unified DOI & Zotero-friendly export dialog shared by Explorer and Monitor. */
"use strict";
const ExportDialog = (() => {
  const esc = API.esc;
  const PREFS_KEY = "daily.export.prefs.v1";
  const DEFAULTS = {
    format: "ris",
    doi_style: "plain",
    doi_sep: "newline",
    include_abstract: true,
    include_tags: true,
    include_notes: true,
    only_with_doi: false,
  };
  let dialogEl = null;
  let currentCfg = null;

  function loadPrefs() {
    try {
      const saved = JSON.parse(localStorage.getItem(PREFS_KEY) || "null");
      if (saved && typeof saved === "object") return { ...DEFAULTS, ...saved };
    } catch { /* ignore storage errors */ }
    return { ...DEFAULTS };
  }

  function savePrefs(p) {
    try { localStorage.setItem(PREFS_KEY, JSON.stringify({ ...DEFAULTS, ...p })); } catch { /* ignore */ }
  }

  function ensureDialog() {
    if (dialogEl && dialogEl.isConnected) return dialogEl;
    dialogEl = document.createElement("dialog");
    dialogEl.id = "pnExportDialog";
    dialogEl.className = "xp-dialog exp-dialog";
    dialogEl.setAttribute("aria-labelledby", "expTitle");
    document.body.appendChild(dialogEl);
    return dialogEl;
  }

  async function copyText(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }

  function downloadFile(content, filename, mime) {
    const blob = new Blob([content], { type: mime || "text/plain; charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename || "papers.txt";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function quickCopyDoi({ fetchExport, label = "当前文献" }) {
    const prefs = loadPrefs();
    const res = await fetchExport({
      format: "doi",
      doi_style: prefs.doi_style || "plain",
      doi_sep: prefs.doi_sep || "newline",
      only_with_doi: true,
    });
    if (!res?.ok) throw new Error(API.errorMessage(res?.error || "导出失败"));
    if (!res.exported) {
      return `${label}中没有可导出的 DOI（跳过 ${Number(res.skipped_no_doi || 0)} 篇无 DOI 文献）。`;
    }
    await copyText(res.content || "");
    const skipped = Number(res.skipped_no_doi || 0);
    return `已复制 ${res.exported} 个 DOI 到剪贴板（可直接粘贴到 Zotero 魔棒「按标识符添加」）${skipped ? `，已跳过 ${skipped} 篇无 DOI 文献` : ""}。`;
  }

  function open(cfg) {
    // cfg: { title, scopes: [{id, label, count, fetchExport}], defaultScope }
    currentCfg = cfg;
    const d = ensureDialog();
    const prefs = loadPrefs();
    const scopes = (cfg.scopes || []).filter(s => s.count > 0);
    if (!scopes.length) {
      if (typeof msgFlash === "function") msgFlash("没有可导出的文献");
      return;
    }
    const initialScope = scopes.some(s => s.id === cfg.defaultScope) ? cfg.defaultScope : scopes[0].id;
    d.innerHTML = `<div class="panel-heading">
        <h3 id="expTitle">${esc(cfg.title || "导出文献 / DOI 与 Zotero 格式")}</h3>
        <button type="button" class="secondary small-btn" id="expClose">关闭</button>
      </div>
      <div class="exp-section">
        <label class="exp-label">导出范围</label>
        <div class="exp-scopes" id="expScopes">
          ${scopes.map(s => `<label class="exp-chip"><input type="radio" name="expScope" value="${esc(s.id)}" ${s.id === initialScope ? "checked" : ""}> ${esc(s.label)}（${Number(s.count)} 篇）</label>`).join("")}
        </div>
      </div>
      <div class="exp-section">
        <label class="exp-label">导出格式</label>
        <div class="exp-formats" id="expFormats">
          <label class="exp-fmt-card"><input type="radio" name="expFmt" value="ris" ${prefs.format === "ris" ? "checked" : ""}><b>RIS (.ris)</b><small>推荐：Zotero 桌面端直接导入，带摘要/标签/笔记</small></label>
          <label class="exp-fmt-card"><input type="radio" name="expFmt" value="bibtex" ${prefs.format === "bibtex" ? "checked" : ""}><b>BibTeX (.bib)</b><small>Zotero / LaTeX / Overleaf 通用，citekey 自动去重</small></label>
          <label class="exp-fmt-card"><input type="radio" name="expFmt" value="csljson" ${prefs.format === "csljson" ? "checked" : ""}><b>CSL-JSON (.json)</b><small>Zotero 原生无损结构化题录</small></label>
          <label class="exp-fmt-card"><input type="radio" name="expFmt" value="doi" ${prefs.format === "doi" ? "checked" : ""}><b>一键导出 DOI</b><small>支持纯 DOI（Zotero 魔棒直粘）/ DOI 链接 / Markdown</small></label>
          <label class="exp-fmt-card"><input type="radio" name="expFmt" value="csv" ${prefs.format === "csv" ? "checked" : ""}><b>Excel 表格 (.csv)</b><small>UTF-8 BOM，含 DOI、分区、IF、评分与中英摘要</small></label>
        </div>
      </div>
      <div class="exp-section" id="expDoiOpts">
        <label class="exp-label">DOI 导出设置</label>
        <div class="xp-group" style="margin:6px 0;">
          <label>样式 <select id="expDoiStyle">
            <option value="plain" ${prefs.doi_style === "plain" ? "selected" : ""}>纯 DOI（10.xxxx/...，Zotero 魔棒推荐）</option>
            <option value="url" ${prefs.doi_style === "url" ? "selected" : ""}>DOI 链接（https://doi.org/...）</option>
            <option value="markdown" ${prefs.doi_style === "markdown" ? "selected" : ""}>Markdown 列表（标题 + 链接 + DOI）</option>
          </select></label>
          <label id="expDoiSepWrap">分隔符 <select id="expDoiSep">
            <option value="newline" ${prefs.doi_sep === "newline" ? "selected" : ""}>每行一个</option>
            <option value="comma" ${prefs.doi_sep === "comma" ? "selected" : ""}>英文逗号 (, )</option>
            <option value="semicolon" ${prefs.doi_sep === "semicolon" ? "selected" : ""}>分号 (; )</option>
          </select></label>
        </div>
      </div>
      <div class="exp-section" id="expMetaOpts">
        <label class="exp-label">Zotero / 题录内容选项</label>
        <div class="exp-checks">
          <label><input type="checkbox" id="expAbs" ${prefs.include_abstract ? "checked" : ""}> 包含原文摘要（AB / abstract）</label>
          <label><input type="checkbox" id="expTags" ${prefs.include_tags ? "checked" : ""}> 包含探索主题与期刊分区标签（KW / keywords）</label>
          <label><input type="checkbox" id="expNotes" ${prefs.include_notes ? "checked" : ""}> 包含中文标题、摘要译文与评分笔记（N1 / note）</label>
          <label><input type="checkbox" id="expOnlyDoi" ${prefs.only_with_doi ? "checked" : ""}> 仅导出有 DOI 的文献</label>
        </div>
      </div>
      <p class="xp-meta" id="expStatus" role="status" aria-live="polite">点击下方按钮一键复制或下载文件；本次设置会自动记住。</p>
      <div class="zot-dialog-actions">
        <button type="button" class="secondary" id="expCancel">取消</button>
        <button type="button" class="secondary" id="expCopy">一键复制</button>
        <button type="button" id="expDownload">下载文件</button>
      </div>`;

    const q = sel => d.querySelector(sel);
    const readOptions = () => ({
      format: q('input[name="expFmt"]:checked')?.value || "ris",
      doi_style: q("#expDoiStyle").value,
      doi_sep: q("#expDoiSep").value,
      include_abstract: q("#expAbs").checked,
      include_tags: q("#expTags").checked,
      include_notes: q("#expNotes").checked,
      only_with_doi: q("#expOnlyDoi").checked,
    });
    const syncVisibility = () => {
      const opts = readOptions();
      const isDoi = opts.format === "doi";
      q("#expDoiOpts").hidden = !isDoi;
      q("#expMetaOpts").hidden = isDoi;
      q("#expDoiSepWrap").hidden = opts.doi_style === "markdown";
      savePrefs(opts);
    };
    const runExport = async (mode) => {
      const scopeId = q('input[name="expScope"]:checked')?.value;
      const scope = scopes.find(s => s.id === scopeId) || scopes[0];
      const opts = readOptions();
      savePrefs(opts);
      const status = q("#expStatus");
      status.textContent = "正在生成导出内容…";
      q("#expCopy").disabled = true;
      q("#expDownload").disabled = true;
      try {
        const res = await scope.fetchExport(opts);
        if (!res?.ok) throw new Error(API.errorMessage(res?.error || "导出失败"));
        if (!res.exported) {
          status.textContent = `未找到符合条件的文献（已跳过 ${Number(res.skipped_no_doi || 0)} 篇无 DOI 文献）。`;
          return;
        }
        const skipNote = res.skipped_no_doi ? `，已跳过 ${Number(res.skipped_no_doi)} 篇无 DOI` : "";
        if (mode === "copy") {
          await copyText(res.content || "");
          status.textContent = `已复制 ${res.exported} 篇（${opts.format.toUpperCase()}）到剪贴板${skipNote}。`;
        } else {
          downloadFile(res.content || "", res.filename, res.mime);
          status.textContent = `已下载 ${res.filename}（共 ${res.exported} 篇${skipNote}）。`;
        }
      } catch (e) {
        status.textContent = "导出失败：" + API.errorMessage(e);
      } finally {
        q("#expCopy").disabled = false;
        q("#expDownload").disabled = false;
      }
    };

    d.querySelectorAll('input[name="expFmt"], #expDoiStyle, #expDoiSep, #expMetaOpts input').forEach(el => {
      el.onchange = syncVisibility;
    });
    q("#expClose").onclick = () => d.close();
    q("#expCancel").onclick = () => d.close();
    q("#expCopy").onclick = () => runExport("copy");
    q("#expDownload").onclick = () => runExport("download");
    syncVisibility();
    d.showModal();
  }

  return { open, quickCopyDoi, loadPrefs, savePrefs };
})();
