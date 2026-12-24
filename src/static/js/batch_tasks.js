/* Shared background operations: server-side progress survives browser reloads. */
"use strict";
const BatchTasks = {
  loading: false,
  posting: false,
  previous: new Map(),
  applied: new Set(),
  expanded: new Set(),
  requestId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const h = [...bytes].map(b => b.toString(16).padStart(2, "0")).join("");
    return `${h.slice(0,8)}-${h.slice(8,12)}-${h.slice(12,16)}-${h.slice(16,20)}-${h.slice(20)}`;
  },
  async submit(kind, ids, options) {
    if (this.posting) throw new Error("正在提交后台任务，请稍后");
    this.posting = true;
    try {
      const body = {kind, ids, request_id: this.requestId()};
      if (options && typeof options === "object" && Object.keys(options).length) body.options = options;
      const res = await API.post("/api/batch-tasks", body);
      if (!res.ok) throw new Error(API.errorMessage(res.error));
      this.previous.set(res.task_id, "running");
      await this.load();
      return res.task;
    } finally { this.posting = false; }
  },
  async retry(taskId) {
    if (this.posting) return;
    this.posting = true;
    try {
      const res = await API.post(`/api/batch-tasks/${encodeURIComponent(taskId)}/retry`, {});
      if (!res.ok) throw new Error(API.errorMessage(res.error));
      this.previous.set(res.task_id, "running");
      await this.load();
    } catch (error) { alert("重试未提交：" + API.errorMessage(error)); }
    finally { this.posting = false; }
  },
  async load() {
    if (this.loading) return;
    const targets = [document.getElementById("batchTaskList"), document.getElementById("batchTaskNotice")].filter(Boolean);
    if (!targets.length) return;
    this.loading = true;
    try {
      const res = await API.get("/api/batch-tasks");
      if (!res.ok) throw new Error(API.errorMessage(res.error));
      const items = Array.isArray(res.items) ? res.items : [];
      let reload = false;
      for (const task of items) {
        const known = this.previous.has(task.task_id);
        if (this.previous.get(task.task_id) === "running" && task.status !== "running") reload = true;
        this.previous.set(task.task_id, task.status);
        if (task.kind === "zotero" && typeof Library !== "undefined") {
          for (const r of Array.isArray(task.results) ? task.results : []) {
            const key = `${task.task_id}:${r.id}`;
            if (!this.applied.has(key) && known && r.ok && !r.warnings?.length) Library.selection.delete(r.id);
            this.applied.add(key);
          }
        }
      }
      for (const target of targets) this.render(target, target.id === "batchTaskNotice" ? items.slice(0, 1) : items);
      if (typeof Library !== "undefined") {
        Library.renderBatchBar();
        if (reload) Library.load();
      }
    } catch (error) {
      for (const target of targets) {
        target.innerHTML = `<p class="err">后台任务加载失败：${API.esc(API.errorMessage(error))}</p><button class="secondary">重试加载</button>`;
        target.querySelector("button").onclick = () => this.load();
      }
    } finally { this.loading = false; }
  },
  zoteroKeyValid(key) {
    return typeof key === "string" && /^[A-Z0-9]{8}$/.test(key);
  },
  zoteroFullPath(path) {
    const value = String(path || "").trim();
    if (!value) return "";
    return value.startsWith("我的文库") ? value : `我的文库 / ${value}`;
  },
  zoteroResultHtml(r) {
    const esc = API.esc;
    const parts = [];
    if (typeof r.already === "boolean") parts.push(r.already ? "复用已有条目" : "新建条目");
    if (r.kept_original) {
      const paths = (r.existing_paths || []).map(p => esc(this.zoteroFullPath(p)));
      parts.push(paths.length ? "保留原分类：" + paths.join("、") : "未更改分类，请打开条目查看");
    } else if (r.collection_path) {
      const label = !r.ok || (r.collection_key && !r.filed) ? "目标分类（未确认归入）" : "分类";
      parts.push(`${label}：${esc(this.zoteroFullPath(r.collection_path))}`);
    }
    else if (r.collection_unknown) parts.push("目标分类未知（未写入）");
    const noteLabels = {created: "已创建", present: "已存在", failed: "写入失败", disabled: "未启用", unknown: "状态未知"};
    const pdfLabels = {uploaded: "已上传", present: "已存在", unavailable: "未找到开放 PDF", failed: "附加失败", disabled: "未启用", unknown: "状态未知"};
    if (r.note !== undefined && r.note !== null && r.note !== "") {
      parts.push(`笔记：${esc(noteLabels[r.note] || r.note)}`);
    }
    if (r.pdf !== undefined && r.pdf !== null && r.pdf !== "") {
      parts.push(`PDF：${esc(pdfLabels[r.pdf] || r.pdf)}`);
    }
    if (r.error) parts.push(`<span class="err">${esc(r.error)}</span>`);
    const warnings = Array.isArray(r.warnings) ? r.warnings.filter(Boolean) : [];
    if (warnings.length) parts.push(`<span class="batch-warning">警告：${warnings.map(w => esc(w)).join("；")}</span>`);
    if (!parts.length) parts.push(r.outcome === "skipped" ? "已有译文，跳过" : "完成");
    if (this.zoteroKeyValid(r.key)) {
      parts.push(`<a href="zotero://select/library/items/${r.key}" target="_blank" rel="noopener">在 Zotero 中打开</a>`);
    }
    return parts.join(" · ");
  },
  render(target, tasks) {
    const statuses = {running: "运行中", success: "完成", partial: "部分完成", failed: "失败", interrupted: "已中断"};
    const esc = API.esc;
    target.innerHTML = tasks.length ? tasks.map(task => {
      const results = Array.isArray(task.results) ? task.results : [];
      const pending = Array.isArray(task.pending_ids) ? task.pending_ids : [];
      const incomplete = results.filter(r => !r.ok || r.warnings?.length);
      const retryable = incomplete.length || pending.length;
      const resultText = r => r.error || r.warnings?.join("；") || (r.outcome === "skipped" ? "已有译文，跳过" : "完成");
      const paths = [...new Set(results.map(r => r.collection_path).filter(Boolean))];
      const collectionKeys = [...new Set(results.map(r => r.collection_key).filter(k => this.zoteroKeyValid(k)))];
      return `<div class="card small">
        <strong>${task.kind === "zotero" ? "Zotero 推送" : "标题翻译"} · ${esc(statuses[task.status] || task.status)}</strong>
        <p class="muted">${esc(task.started_at || "")}</p>
        <p role="status">已处理 ${esc(task.completed)} / ${esc(task.total)} 篇 · 未完成 ${esc(incomplete.length + pending.length)} 篇</p>
        <progress max="${esc(task.total || 1)}" value="${esc(task.completed)}" aria-label="后台任务进度"></progress>
        ${paths.length ? `<p class="small">目标分类：${paths.map(p => esc(this.zoteroFullPath(p))).join("；")}</p>` : ""}
        ${collectionKeys.length ? `<p class="small">${collectionKeys.map(k => `<a href="zotero://select/library/collections/${k}" target="_blank" rel="noopener">在 Zotero 中查看目标分类</a>`).join(" ")}</p>` : ""}
        <p>${esc(task.error || "")}</p>
        ${task.status === "interrupted" ? "<p>服务曾中断；请核对结果后手动重试。无 DOI 且未保存关联的 Zotero 条目需先人工核对。</p>" : ""}
        <details data-batch-details="${esc(task.task_id)}" ${this.expanded.has(task.task_id) ? "open" : ""}><summary>逐项结果</summary><ul>
          ${results.map(r => `<li><a href="/article/${encodeURIComponent(r.id)}" target="_blank" rel="noopener">${esc(r.title || `文献 ${r.id}`)}</a>：${task.kind === "zotero" ? this.zoteroResultHtml(r) : esc(resultText(r))}</li>`).join("")}
          ${pending.map(id => `<li>文献 ${esc(id)}：${task.status === "running" ? "待完成" : "未完成，请核对后重试"}</li>`).join("")}
        </ul></details>
        ${task.retry_task_id ? "<p>已提交重试任务，请查看最新记录。</p>" : task.status !== "running" && retryable ? `<button class="secondary" data-batch-retry="${esc(task.task_id)}">仅重试失败 / 未完成项</button>` : ""}
        ${incomplete.some(r => r.retryable === false) ? "<p>部分条目需先人工恢复 Zotero 关联，未纳入自动重试。</p>" : ""}
      </div>`;
    }).join("") : '<p class="small muted">暂无后台操作。批量推送和标题翻译的进度将在这里显示。</p>';
    for (const details of target.querySelectorAll("[data-batch-details]")) {
      details.ontoggle = () => {
        if (details.open) this.expanded.add(details.dataset.batchDetails);
        else this.expanded.delete(details.dataset.batchDetails);
      };
    }
    for (const button of target.querySelectorAll("[data-batch-retry]")) {
      button.onclick = async () => { button.disabled = true; try { await this.retry(button.dataset.batchRetry); } finally { button.disabled = false; } };
    }
  },
};
