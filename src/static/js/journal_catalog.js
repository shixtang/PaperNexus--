/* journal_catalog.js - 期刊订阅中心：公共目录、兴趣推荐、添加检索源 */
"use strict";

const JournalCatalog = {
  _inited: false,
  _view: null,
  _tab: "catalog",
  _busy: false,
  _keywordBusy: false,
  _filterTimer: null,
  _catalog: {
    seq: 0, page: 1, size: 20, total: 0, catalog_count: 0,
    items: [], fields: [], selected: new Map(),
    loaded: false, stale: false, loading: false, readonly: false,
  },
  _recommend: {
    seq: 0, page: 1, size: 20, total: 0, items: [],
    loaded: false, stale: false, loading: false,
  },
  _preview: {
    seq: 0, mode: "", loading: false, loaded: false, running: false,
    items: [], eligibleIds: [], total: 0, eligibleCount: 0,
    skippedCount: 0, skippedDisabledCount: 0, failedIds: [],
    totals: null, lastChannel: "crossref", message: "", messageOk: null,
  },

  init() {
    const view = document.getElementById("view-subscriptions");
    if (!view) return;
    this._view = view;
    if (view.dataset.jcInit === "1") return;
    view.dataset.jcInit = "1";
    view.addEventListener("click", (e) => this._onClick(e));
    view.addEventListener("change", (e) => this._onChange(e));
    view.addEventListener("input", (e) => this._onInput(e));
    view.addEventListener("submit", (e) => this._onSubmit(e));
    this._inited = true;
    this._syncTabs();
    this._renderPackFields();
    this._updateSelectionUI();
    this._ensureLoaded();
  },

  _el(id) {
    return document.getElementById(id);
  },

  _setMsg(id, text, ok) {
    const el = this._el(id);
    if (!el) return;
    el.textContent = text || "";
    el.className = "jc-msg small " + (ok === true ? "ok" : (ok === false ? "err" : "muted"));
  },

  _clearFilterTimer() {
    if (this._filterTimer) {
      clearTimeout(this._filterTimer);
      this._filterTimer = null;
    }
  },

  _ensureLoaded() {
    if (!this._inited) return;
    if (this._tab === "catalog") {
      if ((!this._catalog.loaded || this._catalog.stale) && !this._catalog.loading) {
        this._loadCatalog(this._catalog.loaded ? (this._catalog.page || 1) : 1);
      }
    } else if (this._tab === "recommend") {
      if ((!this._recommend.loaded || this._recommend.stale) && !this._recommend.loading) {
        this._loadRecommend(this._recommend.loaded ? (this._recommend.page || 1) : 1);
      }
    }
  },

  _syncTabs() {
    if (!this._view) return;
    for (const btn of this._view.querySelectorAll("[data-jc-tab]")) {
      const on = btn.dataset.jcTab === this._tab;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", String(on));
    }
    for (const panel of this._view.querySelectorAll("[data-jc-panel]")) {
      panel.hidden = panel.dataset.jcPanel !== this._tab;
    }
  },

  switchTab(tab) {
    const allowed = ["catalog", "recommend", "mine", "add"];
    this._tab = allowed.includes(tab) ? tab : "catalog";
    this._syncTabs();
    if (this._tab === "catalog") {
      if ((!this._catalog.loaded || this._catalog.stale) && !this._catalog.loading) {
        this._loadCatalog(this._catalog.loaded ? (this._catalog.page || 1) : 1);
      }
    } else if (this._tab === "recommend") {
      if ((!this._recommend.loaded || this._recommend.stale) && !this._recommend.loading) {
        this._loadRecommend(this._recommend.loaded ? (this._recommend.page || 1) : 1);
      }
    } else if (this._tab === "mine") {
      if (typeof Journals !== "undefined" && Array.isArray(Journals._items)) Journals.renderMine();
    }
  },

  refreshAfterChange() {
    this._catalog.stale = true;
    this._recommend.stale = true;
    this._catalog.selected.clear();
    this._updateSelectionUI();
    if (!this._inited) return;
    if (this._tab === "catalog" && this._catalog.loaded) {
      this._loadCatalog(this._catalog.page || 1);
    } else if (this._tab === "recommend" && this._recommend.loaded) {
      this._loadRecommend(this._recommend.page || 1);
    }
  },

  _onClick(e) {
    const btn = e.target && e.target.closest ? e.target.closest("button") : null;
    if (!btn || (this._view && !this._view.contains(btn))) return;
    const tabBtn = btn.closest("[data-jc-tab]");
    if (tabBtn) {
      this.switchTab(tabBtn.dataset.jcTab);
      return;
    }
    if (btn.id === "jcResetBtn") {
      this._resetFilters();
      return;
    }
    if (btn.id === "jcSelectPage") {
      this._selectPage();
      return;
    }
    if (btn.id === "jcClearSelection") {
      this._clearSelection();
      return;
    }
    if (btn.id === "jcBatchSubscribe") {
      this._batchSubscribe(btn);
      return;
    }
    if (btn.id === "jcSmartPreview") {
      this._previewBatch("chemistry");
      return;
    }
    if (btn.id === "jcFilteredPreview") {
      this._previewBatch("filtered");
      return;
    }
    if (btn.id === "jcSmartClear") {
      if(this._preview.running)return;
      this._clearPreview();
      return;
    }
    if (btn.id === "jcSmartConfirm") {
      this._confirmPreview();
      return;
    }
    if (btn.id === "jcSmartRetry") {
      this._retryFailed();
      return;
    }
    if (btn.dataset.jcPreviewRetry) {
      this._previewBatch(btn.dataset.jcPreviewRetry === "chemistry" ? "chemistry" : "filtered");
      return;
    }
    if (btn.id === "jcRefreshMine") {
      if (typeof Journals !== "undefined" && Journals.load) Journals.load();
      return;
    }
    if (btn.dataset.jcField !== undefined) {
      this._setField(btn.dataset.jcField || "");
      return;
    }
    if (btn.dataset.jcPage !== undefined) {
      const page = Number(btn.dataset.jcPage);
      if (!Number.isFinite(page) || page < 1) return;
      if (btn.dataset.jcList === "recommend") this._loadRecommend(page);
      else this._loadCatalog(page);
      return;
    }
    if (btn.dataset.jcRetry) {
      if (btn.dataset.jcRetry === "recommend") this._loadRecommend(this._recommend.page || 1);
      else this._loadCatalog(this._catalog.page || 1);
      return;
    }
    if (btn.dataset.jcSubscribe !== undefined) {
      this._subscribeSingle(btn.dataset.jcSubscribe, btn.dataset.jcList || "catalog", btn);
    }
  },

  _onChange(e) {
    const t = e.target;
    if (!t) return;
    if (t.matches && t.matches("[data-jc-pick]")) {
      const id = t.dataset.jcPick;
      if (!id) return;
      if (t.checked) {
        if (this._catalog.selected.size >= 50 && !this._catalog.selected.has(id)) {
          t.checked = false;
          this._setMsg("jcCatalogMsg", "最多选择 50 个期刊，请先取消部分已选项。", false);
          return;
        }
        const item = (this._catalog.items || []).find((x) => String(x.id) === id);
        if (!item || item.subscribed) {
          t.checked = false;
          return;
        }
        this._catalog.selected.set(id, item);
      } else {
        this._catalog.selected.delete(id);
      }
      const row = t.closest(".jc-item");
      if (row) row.classList.toggle("is-selected", t.checked);
      this._updateSelectionUI();
      return;
    }
    if (!t.id) return;
    if (["jcField", "jcCas", "jcJcr", "jcScu", "jcRecommended", "jcUnsubscribed"].includes(t.id)) {
      this._clearFilterTimer();
      this._loadCatalog(1);
      return;
    }
    if (t.id === "jcMineStatus") {
      if (typeof Journals !== "undefined" && Journals.renderMine) Journals.renderMine();
    }
  },

  _onInput(e) {
    const t = e.target;
    if (!t || !t.id) return;
    if (t.id === "jcMineSearch") {
      if (typeof Journals !== "undefined" && Journals.renderMine) Journals.renderMine();
      return;
    }
    if (["jcQ", "jcPublisher", "jcMinIf"].includes(t.id)) {
      this._clearFilterTimer();
      this._filterTimer = setTimeout(() => {
        this._filterTimer = null;
        this._loadCatalog(1);
      }, 350);
    }
  },

  _onSubmit(e) {
    const form = e.target;
    if (!form) return;
    if (form.id === "jcFilterForm") {
      e.preventDefault();
      this._clearFilterTimer();
      this._setMsg("jcCatalogMsg", "", null);
      this._loadCatalog(1);
    } else if (form.id === "jcKeywordForm") {
      e.preventDefault();
      this._submitKeyword();
    }
  },

  _readFilters(page, size) {
    const val = (id) => {
      const el = this._el(id);
      return el ? el.value.trim() : "";
    };
    const checked = (id) => {
      const el = this._el(id);
      return !!(el && el.checked);
    };
    const params = new URLSearchParams();
    const q = val("jcQ");
    if (q) params.set("q", q);
    const field = val("jcField");
    if (field) params.set("field", field);
    const publisher = val("jcPublisher");
    if (publisher) params.set("publisher", publisher);
    const cas = val("jcCas");
    if (cas) params.set("cas", cas);
    const jcr = val("jcJcr");
    if (jcr) params.set("jcr", jcr);
    const scu = val("jcScu");
    if (scu) params.set("scu", scu);
    const minIf = val("jcMinIf");
    if (minIf !== "" && Number.isFinite(Number(minIf)) && Number(minIf) >= 0) {
      params.set("min_if", minIf);
    }
    if (checked("jcRecommended")) params.set("recommended", "1");
    if (checked("jcUnsubscribed")) params.set("unsubscribed", "1");
    params.set("page", String(Math.max(1, Number(page) || 1)));
    params.set("size", String(Math.max(1, Number(size) || 20)));
    return params;
  },

  _resetFilters() {
    for (const id of ["jcQ", "jcPublisher", "jcMinIf", "jcField", "jcCas", "jcJcr", "jcScu"]) {
      const el = this._el(id);
      if (el) el.value = "";
    }
    for (const id of ["jcRecommended", "jcUnsubscribed"]) {
      const el = this._el(id);
      if (el) el.checked = false;
    }
    this._clearFilterTimer();
    this._setMsg("jcCatalogMsg", "", null);
    this._renderPackFields();
    this._loadCatalog(1);
  },

  _setField(field) {
    const sel = this._el("jcField");
    if (sel) sel.value = field;
    this._renderPackFields();
    this._clearFilterTimer();
    this._loadCatalog(1);
  },

  _populateFields(fields, current) {
    const sel = this._el("jcField");
    if (!sel) return;
    const list = Array.isArray(fields) ? fields : [];
    const keep = current || "";
    sel.innerHTML = ['<option value="">全部学科</option>']
      .concat(list.map((f) => `<option value="${API.esc(f)}">${API.esc(f)}</option>`))
      .join("");
    if (keep && !list.includes(keep)) {
      const opt = document.createElement("option");
      opt.value = keep;
      opt.textContent = keep;
      sel.appendChild(opt);
    }
    sel.value = keep;
  },

  _renderPackFields() {
    const el = this._el("jcPackFields");
    if (!el) return;
    const sel = this._el("jcField");
    const current = sel ? sel.value : "";
    const fields = Array.isArray(this._catalog.fields) ? this._catalog.fields : [];
    const parts = [`<button type="button" class="jc-pack-field" data-jc-field="" aria-pressed="${current === "" ? "true" : "false"}">全部</button>`];
    for (const f of fields) {
      parts.push(`<button type="button" class="jc-pack-field" data-jc-field="${API.esc(f)}" aria-pressed="${current === f ? "true" : "false"}">${API.esc(f)}</button>`);
    }
    el.innerHTML = parts.join("");
  },

  async _loadCatalog(page) {
    const seq = ++this._catalog.seq;
    const targetPage = Math.max(1, Number(page) || 1);
    this._catalog.loading = true;
    const listEl = this._el("jcCatalogList");
    if (listEl) listEl.innerHTML = '<div class="jc-empty">正在加载期刊目录…</div>';
    const pagerEl = this._el("jcCatalogPager");
    if (pagerEl) pagerEl.innerHTML = "";
    const params = this._readFilters(targetPage, this._catalog.size || 20);
    try {
      const data = await API.get("/api/journal-catalog?" + params.toString());
      if (seq !== this._catalog.seq) return;
      this._catalog.loading = false;
      this._catalog.loaded = true;
      this._catalog.stale = false;
      this._applyCatalogData(data, targetPage);
      this._renderCatalog();
    } catch (err) {
      if (seq !== this._catalog.seq) return;
      this._catalog.loading = false;
      const text = err && err.message ? err.message : "加载失败";
      if (listEl) {
        listEl.innerHTML = `<div class="jc-empty">期刊目录加载失败：${API.esc(text)}<br><button type="button" class="secondary jc-btn" data-jc-retry="catalog">重试</button></div>`;
      }
      const countEl = this._el("jcCatalogCount");
      if (countEl) countEl.textContent = "目录暂不可用";
      const pagerEl2 = this._el("jcCatalogPager");
      if (pagerEl2) pagerEl2.innerHTML = "";
    }
  },

  _applyCatalogData(data, requestedPage) {
    const items = Array.isArray(data && data.items) ? data.items : [];
    const total = Math.max(0, Number(data && data.total) || 0);
    const page = Math.max(1, Number(data && data.page) || requestedPage || 1);
    const size = Math.max(1, Number(data && data.size) || this._catalog.size || 20);
    const catalogCount = Math.max(0, Number(data && data.catalog_count) || 0);
    const fields = Array.isArray(data && data.fields)
      ? data.fields.filter((f) => typeof f === "string" && f.trim())
      : [];
    this._catalog.page = page;
    this._catalog.total = total;
    this._catalog.size = size;
    this._catalog.catalog_count = catalogCount;
    this._catalog.items = items;
    if (fields.length) this._catalog.fields = fields;
    if (data && typeof data.readonly === "boolean") this._setReadonly(data.readonly);
    for (const item of items) {
      const id = String(item && item.id != null ? item.id : "");
      if (id && item.subscribed && this._catalog.selected.has(id)) {
        this._catalog.selected.delete(id);
      }
    }
    const countEl = this._el("jcCatalogCount");
    if (countEl) countEl.textContent = `目录 ${catalogCount} 刊 · 匹配 ${total} 刊`;
    const fieldEl = this._el("jcField");
    const currentField = fieldEl ? fieldEl.value : "";
    this._populateFields(this._catalog.fields, currentField);
    this._renderPackFields();
  },

  _renderCatalog() {
    const listEl = this._el("jcCatalogList");
    if (!listEl) return;
    const items = this._catalog.items || [];
    if (!items.length) {
      listEl.innerHTML = '<div class="jc-empty">没有匹配的期刊，试试放宽筛选条件或重置筛选。</div>';
    } else {
      listEl.innerHTML = items.map((item) => this._renderItem(item, "catalog", true)).join("");
    }
    this._renderPager("jcCatalogPager", "catalog", this._catalog.page, this._catalog.size, this._catalog.total);
    this._updateSelectionUI();
  },

  _renderItem(item, listName, withPick) {
    const id = String(item && item.id != null ? item.id : "");
    const name = String(item && item.name != null ? item.name : "未命名期刊");
    const issns = Array.isArray(item && item.issns)
      ? item.issns.map((x) => String(x)).filter(Boolean)
      : [];
    const primary = id || (issns[0] || "");
    const subscribed = !!(item && item.subscribed);
    const selected = withPick && primary && this._catalog.selected.has(primary);
    const pick = withPick
      ? `<label class="jc-pick" title="${subscribed ? "已订阅" : "选择期刊"}"><input type="checkbox" data-jc-pick="${API.esc(primary)}"${selected ? " checked" : ""}${(subscribed || !primary) ? " disabled" : ""} aria-label="选择 ${API.esc(name)}" /></label>`
      : "";
    const issnList = issns.slice();
    if (primary && !issnList.includes(primary)) issnList.unshift(primary);
    const subParts = [];
    if (issnList.length) subParts.push(`<span class="mono">ISSN ${API.esc(issnList.join(" · "))}</span>`);
    if (item && item.publisher) subParts.push(`<span>${API.esc(item.publisher)}</span>`);
    if (item && item.origin) subParts.push(`<span>目录来源：${API.esc(({doaj:"DOAJ",openalex:"OpenAlex",cas2025:"本地分区目录"})[item.origin] || item.origin)}</span>`);
    const badges = [];
    if (item && item.field) badges.push(`<span class="jc-chip blue">${API.esc(item.field)}</span>`);
    const zone = Number(item && item.cas_zone);
    if (Number.isInteger(zone) && zone >= 1 && zone <= 4) {
      badges.push(`<span class="jc-chip">中科院 ${zone}区</span>`);
    }
    if (/^Q[1-4]$/.test(String(item && item.jcr || ""))) {
      badges.push(`<span class="jc-chip">JCR ${API.esc(item.jcr)}</span>`);
    }
    if (item && item.scu_grade) {
      badges.push(`<span class="jc-chip green">川大 ${API.esc(item.scu_grade)}</span>`);
    }
    const ifv = item ? item.impact_factor : null;
    if (ifv !== null && ifv !== undefined && ifv !== "" && Number.isFinite(Number(ifv))) {
      badges.push(`<span class="jc-chip amber">IF ${API.esc(ifv)}</span>`);
    }
    if (subscribed) {
      badges.push(`<span class="jc-chip ${item.enabled === false ? "muted" : "green"}">${item.enabled === false ? "已订阅 · 停用" : "已订阅"}</span>`);
    }
    const reason = item && item.reason ? String(item.reason) : "";
    const reasonHtml = reason
      ? `<div class="jc-reason"><b>推荐依据</b>${API.esc(reason)}</div>`
      : (listName === "recommend" ? '<div class="jc-reason"><b>推荐依据</b>暂无推荐说明</div>' : "");
    let action;
    if (subscribed) {
      action = `<button type="button" class="secondary jc-btn" disabled>已订阅${item.enabled === false ? " · 停用" : ""}</button>`;
    } else if (!primary) {
      action = '<button type="button" class="secondary jc-btn" disabled>无法订阅</button>';
    } else if (this._catalog.readonly) {
      action = '<button type="button" class="secondary jc-btn" disabled title="只读模式不可订阅">只读模式</button>';
    } else {
      action = `<button type="button" class="jc-btn" data-jc-subscribe="${API.esc(primary)}" data-jc-list="${listName}">订阅</button>`;
    }
    return `<div class="jc-item${selected ? " is-selected" : ""}" data-jc-item="${API.esc(primary)}">
      ${pick}
      <div class="jc-item-main">
        <div class="jc-item-title"><span class="jc-name">${API.esc(name)}</span></div>
        <div class="jc-item-sub">${subParts.join("")}</div>
        ${badges.length ? `<div class="jc-badges">${badges.join("")}</div>` : ""}
        ${reasonHtml}
      </div>
      <div class="jc-item-actions">${action}</div>
    </div>`;
  },

  _renderPager(id, listName, page, size, total) {
    const el = this._el(id);
    if (!el) return;
    const count = Math.max(0, Number(total) || 0);
    if (!count) {
      el.innerHTML = "";
      return;
    }
    const sz = Math.max(1, Number(size) || 20);
    const pages = Math.max(1, Math.ceil(count / sz));
    const cur = Math.min(Math.max(1, Number(page) || 1), pages);
    el.innerHTML = `<span>第 ${cur} / ${pages} 页 · 共 ${count} 刊</span>
      <span class="jc-pager-btns">
        <button type="button" class="secondary jc-btn" data-jc-list="${listName}" data-jc-page="${cur - 1}"${cur <= 1 ? " disabled" : ""}>上一页</button>
        <button type="button" class="secondary jc-btn" data-jc-list="${listName}" data-jc-page="${cur + 1}"${cur >= pages ? " disabled" : ""}>下一页</button>
      </span>`;
  },

  _setReadonly(value) {
    this._catalog.readonly = !!value;
    const hint = this._el("jcReadonlyHint");
    if (hint) hint.hidden = !this._catalog.readonly;
    if (this._catalog.readonly && this._view) {
      for (const btn of this._view.querySelectorAll("[data-jc-subscribe]")) btn.disabled = true;
    }
    this._updateSelectionUI();
    this._updatePreviewButtons();
  },

  _updateSelectionUI() {
    const n = this._catalog.selected.size;
    const countEl = this._el("jcSelectedCount");
    if (countEl) countEl.textContent = `已选 ${n} / 50`;
    const btn = this._el("jcBatchSubscribe");
    if (btn) btn.disabled = n === 0 || n > 50 || this._busy || this._catalog.readonly;
    if (!this._view) return;
    for (const cb of this._view.querySelectorAll("[data-jc-pick]")) {
      const id = cb.dataset.jcPick;
      const on = this._catalog.selected.has(id);
      cb.checked = on;
      const row = cb.closest(".jc-item");
      if (row) row.classList.toggle("is-selected", on);
    }
  },

  _selectPage() {
    const items = this._catalog.items || [];
    let added = 0;
    let full = false;
    for (const item of items) {
      if (!item || item.subscribed) continue;
      const id = String(item.id != null ? item.id : "");
      if (!id || this._catalog.selected.has(id)) continue;
      if (this._catalog.selected.size >= 50) {
        full = true;
        break;
      }
      this._catalog.selected.set(id, item);
      added += 1;
    }
    this._renderCatalog();
    if (full) this._setMsg("jcCatalogMsg", "最多选择 50 个期刊，已选满 50 个。", false);
    else if (added === 0) this._setMsg("jcCatalogMsg", "本页没有可新增的未订阅期刊。", null);
    else this._setMsg("jcCatalogMsg", `已勾选本页 ${added} 个未订阅期刊。`, true);
  },

  _clearSelection() {
    if (!this._catalog.selected.size) return;
    this._catalog.selected.clear();
    this._updateSelectionUI();
    this._setMsg("jcCatalogMsg", "已清空选择。", null);
  },

  _channel(id) {
    const el = this._el(id);
    const value = el ? el.value : "";
    return value === "openalex" || value === "crossref" ? value : "crossref";
  },

  _batchSubscribe(btn) {
    if (this._busy) return;
    if (this._catalog.readonly) {
      this._setMsg("jcCatalogMsg", "只读模式：当前服务禁止写入订阅。", false);
      return;
    }
    const ids = Array.from(this._catalog.selected.keys());
    if (!ids.length) {
      this._setMsg("jcCatalogMsg", "请先勾选要订阅的期刊。", false);
      return;
    }
    if (ids.length > 50) {
      this._setMsg("jcCatalogMsg", "单次最多订阅 50 个期刊。", false);
      return;
    }
    const channel = this._channel("jcBatchChannel");
    if (!confirm(`将通过 ${channel === "openalex" ? "OpenAlex" : "Crossref"} 订阅 ${ids.length} 本期刊，包含跨页选择。下次采集生效，是否继续？`)) return;
    this._subscribe({ ids, channel }, "catalog", btn);
  },

  _subscribeSingle(id, listName, btn) {
    if (!id || this._busy) return;
    if (this._catalog.readonly) {
      this._setMsg(listName === "recommend" ? "jcRecommendMsg" : "jcCatalogMsg", "只读模式：当前服务禁止写入订阅。", false);
      return;
    }
    const channel = this._channel(listName === "recommend" ? "jcRecommendChannel" : "jcBatchChannel");
    this._subscribe({ ids: [id], channel: channel }, listName, btn);
  },

  async _subscribe(payload, listName, btn) {
    if (this._busy) return;
    this._busy = true;
    if (btn) btn.disabled = true;
    const msgId = listName === "recommend" ? "jcRecommendMsg" : "jcCatalogMsg";
    this._setMsg(msgId, "正在订阅…", null);
    try {
      const data = await API.post("/api/journal-catalog/subscribe", payload);
      if (listName === "catalog") {
        this._catalog.selected.clear();
        this._updateSelectionUI();
      }
      this._catalog.stale = true;
      this._recommend.stale = true;
      if (typeof Journals !== "undefined" && Journals.load) {
        try { await Journals.load(); } catch (e) { /* 列表刷新失败不覆盖订阅结果 */ }
      }
      if (listName === "recommend") await this._loadRecommend(this._recommend.page || 1);
      else await this._loadCatalog(this._catalog.page || 1);
      const added = Number(data && data.added) || 0;
      const skipped = Number(data && data.skipped) || 0;
      this._setMsg(msgId, `订阅完成：新增 ${added} 个，跳过 ${skipped} 个。`, true);
    } catch (err) {
      if (err && err.status === 403) this._setReadonly(true);
      const text = err && err.message ? err.message : "请稍后重试";
      this._setMsg(msgId, "订阅失败：" + text, false);
    } finally {
      this._busy = false;
      if (btn) btn.disabled = false;
      this._updateSelectionUI();
    }
  },

  _readPreviewParams(mode) {
    const params = new URLSearchParams();
    if (mode === "chemistry") {
      params.set("smart", "chemistry");
      const casEl = this._el("jcSmartCas");
      const cas = casEl ? casEl.value.trim() : "";
      if (cas) params.set("cas", cas);
      const ifEl = this._el("jcSmartMinIf");
      const minIf = ifEl ? ifEl.value.trim() : "";
      if (ifEl?.validity?.badInput || (minIf && (!Number.isFinite(Number(minIf)) || Number(minIf)<0))) throw Error("最低 IF 必须为非负数");
      if (minIf !== "" && Number.isFinite(Number(minIf)) && Number(minIf) >= 0) {
        params.set("min_if", minIf);
      }
    } else {
      const minIf = this._el("jcMinIf");
      if (minIf?.validity?.badInput || Number(minIf?.value)<0) throw Error("最低 IF 必须为非负数");
      const filters = this._readFilters(1, 20);
      for (const [key, value] of filters.entries()) {
        if (key === "page" || key === "size" || key === "unsubscribed") continue;
        params.set(key, value);
      }
    }
    params.set("preview", "1");
    return params;
  },

  _setPreviewMessage(text, ok) {
    this._preview.message = text || "";
    this._preview.messageOk = ok === true ? true : (ok === false ? false : null);
    const el = this._el("jcSmartMsg");
    if (!el) return;
    el.textContent = this._preview.message;
    el.className = "jc-msg small " + (
      this._preview.messageOk === true ? "ok" : (this._preview.messageOk === false ? "err" : "muted")
    );
  },

  async _previewBatch(mode) {
    if (this._busy || this._preview.loading) return;
    const target = mode === "chemistry" ? "chemistry" : "filtered";
    const seq = ++this._preview.seq;
    this._preview.loading = true;
    this._preview.mode = target;
    this._preview.failedIds = [];
    this._preview.totals = null;
    this._preview.items = [];
    this._preview.eligibleIds = [];
    this._preview.eligibleCount = 0;
    this._preview.skippedCount = 0;
    this._preview.skippedDisabledCount = 0;
    this._preview.total = 0;
    const panel = this._el("jcSmartPanel");
    if (panel) panel.hidden = false;
    const clearBtn = this._el("jcSmartClear");
    if (clearBtn) clearBtn.hidden = false;
    const summaryEl = this._el("jcSmartSummary");
    if (summaryEl) {
      summaryEl.textContent = target === "chemistry"
        ? "化学高匹配 · 正在预览全部匹配…"
        : "当前筛选 · 正在预览全部匹配…";
    }
    const listEl = this._el("jcSmartList");
    if (listEl) listEl.innerHTML = '<div class="jc-empty">正在加载预览…</div>';
    this._setPreviewMessage("", null);
    this._updatePreviewButtons();
    try {
      const params = this._readPreviewParams(target);
      this._preview.criteria = params.toString();
      const data = await API.get("/api/journal-catalog?" + params.toString());
      if (seq !== this._preview.seq) return;
      this._preview.loading = false;
      this._preview.loaded = true;
      if (!data?.preview || !Array.isArray(data.items) || data.items.length !== data.total) {
        throw Error("服务未返回完整跨页清单，请更新并重启服务后再预览。");
      }
      this._applyPreviewData(data, target);
      this._renderPreview();
    } catch (err) {
      if (seq !== this._preview.seq) return;
      this._preview.loading = false;
      this._preview.loaded = false;
      this._preview.items = [];
      this._preview.eligibleIds = [];
      const text = err && err.message ? err.message : "加载失败";
      if (summaryEl) summaryEl.textContent = "预览失败";
      if (listEl) {
        listEl.innerHTML = `<div class="jc-empty">预览失败：${API.esc(text)}<br><button type="button" class="secondary jc-btn" data-jc-preview-retry="${API.esc(target)}">重试预览</button></div>`;
      }
      this._setPreviewMessage("预览失败：" + text, false);
      this._updatePreviewButtons();
    }
  },

  _applyPreviewData(data, mode) {
    const items = Array.isArray(data && data.items) ? data.items : [];
    const total = Math.max(0, Number(data && data.total) || items.length);
    const eligibleItems = items.filter((item) => {
      if (!item || item.subscribed) return false;
      const id = String(item.id != null ? item.id : "").trim();
      return !!id;
    });
    const skippedItems = items.filter((item) => item && item.subscribed);
    this._preview.mode = mode;
    this._preview.items = items;
    this._preview.total = Math.max(total, items.length);
    this._preview.eligibleIds = eligibleItems.map((item) => String(item.id));
    this._preview.eligibleCount = eligibleItems.length;
    this._preview.skippedCount = Math.max(
      skippedItems.length,
      Math.max(0, Number(data && data.skipped) || 0)
    );
    this._preview.skippedDisabledCount = Math.max(
      skippedItems.filter((item) => item.enabled === false).length,
      Math.max(0, Number(data && data.skipped_disabled) || 0)
    );
    if (data && typeof data.readonly === "boolean") this._setReadonly(data.readonly);
    if (!items.length) {
      this._setPreviewMessage("没有符合条件的期刊，请放宽分区、影响因子或筛选条件后重试。", null);
    } else if (!eligibleItems.length) {
      this._setPreviewMessage(`符合条件的 ${this._preview.total} 刊均已订阅（含停用），无需重复订阅。`, null);
    } else {
      this._setPreviewMessage("", null);
    }
  },

  _renderPreviewRow(item) {
    const id = String(item && item.id != null ? item.id : "");
    const name = String(item && item.name != null ? item.name : "未命名期刊");
    const issns = Array.isArray(item && item.issns)
      ? item.issns.map((x) => String(x)).filter(Boolean)
      : [];
    const primary = id || (issns[0] || "");
    const issnList = issns.slice();
    if (primary && !issnList.includes(primary)) issnList.unshift(primary);
    const subscribed = !!(item && item.subscribed);
    const done = !!(item && item._batchDone);
    const skipped = subscribed || done;
    const subParts = [];
    if (issnList.length) subParts.push(`<span class="mono">ISSN ${API.esc(issnList.join(" · "))}</span>`);
    if (item && item.publisher) subParts.push(`<span>${API.esc(item.publisher)}</span>`);
    const badges = [];
    if (item && item.field) badges.push(`<span class="jc-chip blue">${API.esc(item.field)}</span>`);
    const zone = Number(item && item.cas_zone);
    if (Number.isInteger(zone) && zone >= 1 && zone <= 4) badges.push(`<span class="jc-chip">中科院 ${zone}区</span>`);
    if (/^Q[1-4]$/.test(String(item && item.jcr || ""))) badges.push(`<span class="jc-chip">JCR ${API.esc(item.jcr)}</span>`);
    if (item && item.scu_grade) badges.push(`<span class="jc-chip green">川大 ${API.esc(item.scu_grade)}</span>`);
    const ifv = item ? item.impact_factor : null;
    if (ifv !== null && ifv !== undefined && ifv !== "" && Number.isFinite(Number(ifv))) {
      badges.push(`<span class="jc-chip amber">IF ${API.esc(ifv)}</span>`);
    }
    let stateChip;
    if (subscribed) {
      stateChip = `<span class="jc-chip ${item.enabled === false ? "muted" : "green"}">${item.enabled === false ? "已订阅 · 停用（跳过）" : "已订阅（跳过）"}</span>`;
    } else if (done) {
      stateChip = '<span class="jc-chip green">本次已处理</span>';
    } else {
      stateChip = '<span class="jc-chip blue">待订阅</span>';
    }
    const matchReason = item && item.match_reason ? String(item.match_reason) : "";
    const interestReason = item && item.reason ? String(item.reason) : "";
    return `<div class="jc-smart-row${skipped ? " is-skipped" : ""}">
      <div class="jc-item-main">
        <div class="jc-item-title"><span class="jc-name">${API.esc(name)}</span>${stateChip}</div>
        <div class="jc-item-sub">${subParts.join("")}</div>
        ${badges.length ? `<div class="jc-badges">${badges.join("")}</div>` : ""}
        ${matchReason ? `<div class="jc-reason"><b>化学匹配依据</b>${API.esc(matchReason)}</div>` : ""}
        ${interestReason ? `<div class="jc-reason jc-reason-interest"><b>研究方向</b>${API.esc(interestReason)}</div>` : ""}
      </div>
    </div>`;
  },

  _renderPreview() {
    const panel = this._el("jcSmartPanel");
    if (panel) panel.hidden = false;
    const summaryEl = this._el("jcSmartSummary");
    const items = this._preview.items || [];
    const label = this._preview.mode === "chemistry" ? "化学高匹配" : "当前筛选";
    if (summaryEl) {
      const disabledNote = this._preview.skippedDisabledCount
        ? `（含停用 ${this._preview.skippedDisabledCount} 刊）`
        : "";
      summaryEl.textContent = `${label}：共匹配 ${this._preview.total} 刊 · 可订阅 ${this._preview.eligibleCount} 刊 · 已订阅跳过 ${this._preview.skippedCount} 刊${disabledNote}`;
    }
    const listEl = this._el("jcSmartList");
    if (listEl) {
      if (!items.length) {
        listEl.innerHTML = '<div class="jc-empty">没有符合条件的期刊，试试放宽分区、影响因子或筛选条件。</div>';
      } else {
        let shown = 0;
        listEl.replaceChildren();
        const appendRows = () => {
          listEl.querySelector("[data-preview-more]")?.remove();
          const chunk = items.slice(shown, shown + 100);
          listEl.insertAdjacentHTML("beforeend", chunk.map(item=>this._renderPreviewRow(item)).join(""));
          shown += chunk.length;
          if (shown < items.length) {
            const more = document.createElement("button");
            more.type = "button";
            more.dataset.previewMore = "1";
            more.className = "secondary jc-btn";
            more.textContent = `继续查看（已展示 ${shown} / ${items.length} 本，确认时处理全部匹配）`;
            more.onclick = appendRows;
            listEl.append(more);
          }
        };
        appendRows();
      }
    }
    const msgEl = this._el("jcSmartMsg");
    if (msgEl) {
      msgEl.textContent = this._preview.message || "";
      msgEl.className = "jc-msg small " + (
        this._preview.messageOk === true ? "ok" : (this._preview.messageOk === false ? "err" : "muted")
      );
    }
    this._updatePreviewButtons();
  },

  _updatePreviewButtons() {
    const confirmBtn = this._el("jcSmartConfirm");
    const retryBtn = this._el("jcSmartRetry");
    const clearBtn = this._el("jcSmartClear");
    const running = !!this._busy || !!this._preview.loading || !!this._preview.running;
    const n = (this._preview.eligibleIds || []).length;
    const failed = (this._preview.failedIds || []).length;
    if (confirmBtn) {
      confirmBtn.disabled = running || this._catalog.readonly || n === 0 || !!this._preview.totals;
      confirmBtn.textContent = n ? `确认订阅 ${n} 刊` : "确认订阅";
      confirmBtn.title = this._catalog.readonly ? "只读模式不可订阅" : "";
    }
    if (retryBtn) {
      retryBtn.hidden = failed === 0;
      retryBtn.disabled = running || this._catalog.readonly;
      retryBtn.textContent = failed ? `重试失败项（${failed}）` : "重试失败项";
      retryBtn.title = this._catalog.readonly ? "只读模式不可订阅" : "";
    }
    if (clearBtn) clearBtn.hidden = !(this._preview.loaded || this._preview.loading || this._preview.message);
  },

  _clearPreview() {
    this._preview.seq += 1;
    this._preview.loading = false;
    this._preview.loaded = false;
    this._preview.running = false;
    this._preview.mode = "";
    this._preview.items = [];
    this._preview.eligibleIds = [];
    this._preview.eligibleCount = 0;
    this._preview.skippedCount = 0;
    this._preview.skippedDisabledCount = 0;
    this._preview.total = 0;
    this._preview.failedIds = [];
    this._preview.totals = null;
    this._preview.message = "";
    this._preview.messageOk = null;
    const panel = this._el("jcSmartPanel");
    if (panel) panel.hidden = true;
    const summaryEl = this._el("jcSmartSummary");
    if (summaryEl) summaryEl.textContent = "";
    const listEl = this._el("jcSmartList");
    if (listEl) listEl.innerHTML = "";
    this._setMsg("jcSmartMsg", "", null);
    const clearBtn = this._el("jcSmartClear");
    if (clearBtn) clearBtn.hidden = true;
    this._updatePreviewButtons();
  },

  _markPreviewDone(ids) {
    const wanted = new Set((ids || []).map((id) => String(id)));
    for (const item of this._preview.items || []) {
      if (item && wanted.has(String(item.id))) item._batchDone = true;
    }
  },

  _confirmPreview() {
    if (this._busy || this._preview.loading) return;
    if (this._catalog.readonly) {
      this._setPreviewMessage("只读模式：当前服务禁止写入订阅，无法批量订阅。", false);
      return;
    }
    try {
      if (this._preview.criteria !== this._readPreviewParams(this._preview.mode).toString()) {
        this._setPreviewMessage("筛选条件已变化，请重新预览后再确认。", false);
        return;
      }
    } catch (err) { this._setPreviewMessage(err.message, false); return; }
    const ids = (this._preview.eligibleIds || []).slice();
    if (!ids.length) {
      this._setPreviewMessage("没有可订阅的期刊，请重新预览。", false);
      return;
    }
    if (this._preview.totals) return;
    const channel = this._channel("jcBatchChannel");
    const label = this._preview.mode === "chemistry" ? "化学高匹配" : "当前筛选";
    const chunks = Math.ceil(ids.length / 50);
    if (!confirm(`将按「${label}」通过 ${channel === "openalex" ? "OpenAlex" : "Crossref"} 订阅 ${ids.length} 本期刊（分 ${chunks} 批，每批最多 50 本；已订阅和停用期刊不会改动）。下次采集生效，是否继续？`)) return;
    this._runChunks(ids, channel, false);
  },

  _retryFailed() {
    if (this._busy) return;
    if (this._catalog.readonly) {
      this._setPreviewMessage("只读模式：当前服务禁止写入订阅，无法重试。", false);
      return;
    }
    const ids = (this._preview.failedIds || []).slice();
    if (!ids.length) return;
    this._runChunks(ids, this._preview.lastChannel || this._channel("jcBatchChannel"), true);
  },

  async _runChunks(ids, channel, isRetry) {
    if (this._busy || !ids.length) return;
    this._busy = true;
    this._preview.running = true;
    this._preview.failedIds = [];
    this._preview.lastChannel = channel;
    if (!this._preview.totals) {
      this._preview.totals = { added: 0, skipped: 0, failed: 0 };
    }
    this._updatePreviewButtons();
    this._updateSelectionUI();
    const chunks = [];
    for (let i = 0; i < ids.length; i += 50) chunks.push(ids.slice(i, i + 50));
    const total = ids.length;
    let runAdded = 0;
    let runSkipped = 0;
    const failed = [];
    let completed = 0;
    let lastError = "";
    let fatal = "";
    for (let i = 0; i < chunks.length; i++) {
      const chunk = chunks[i];
      if (fatal) {
        failed.push(...chunk);
        completed += chunk.length;
        continue;
      }
      const baseAdded = this._preview.totals.added;
      const baseSkipped = this._preview.totals.skipped;
      this._setPreviewMessage(
        `正在订阅：第 ${i + 1} / ${chunks.length} 批，已完成 ${completed} / ${total} 本；已新增 ${baseAdded + runAdded}，跳过 ${baseSkipped + runSkipped}。`,
        null
      );
      try {
        const data = await API.post("/api/journal-catalog/subscribe", { channel, ids: chunk });
        runAdded += Number(data && data.added) || 0;
        runSkipped += Number(data && data.skipped) || 0;
        completed += chunk.length;
        this._markPreviewDone(chunk);
      } catch (err) {
        const msg = err && err.message ? err.message : "请求失败";
        lastError = msg;
        failed.push(...chunk);
        completed += chunk.length;
        if (err && err.status === 403) {
          fatal = msg;
          this._setReadonly(true);
        }
      }
      this._setPreviewMessage(
        `正在订阅：第 ${i + 1} / ${chunks.length} 批，已完成 ${completed} / ${total} 本；已新增 ${this._preview.totals.added + runAdded}，跳过 ${this._preview.totals.skipped + runSkipped}，失败 ${failed.length}。`,
        failed.length ? false : null
      );
    }
    this._preview.totals.added += runAdded;
    this._preview.totals.skipped += runSkipped;
    this._preview.totals.failed = failed.length;
    this._preview.failedIds = failed;
    this._preview.running = false;
    this._busy = false;
    if (!failed.length) {
      this._setPreviewMessage(
        `订阅完成：新增 ${this._preview.totals.added} 个，跳过 ${this._preview.totals.skipped} 个（含已订阅/停用/重复）。`,
        true
      );
    } else if (fatal) {
      this._setPreviewMessage(
        `只读模式：${fatal}。已新增 ${this._preview.totals.added} 个，跳过 ${this._preview.totals.skipped} 个，失败 ${failed.length} 个未订阅。`,
        false
      );
    } else {
      this._setPreviewMessage(
        `部分完成：已新增 ${this._preview.totals.added} 个，跳过 ${this._preview.totals.skipped} 个，失败 ${failed.length} 个（${lastError || "请求失败"}）。可点击「重试失败项」仅重试失败的期刊。`,
        false
      );
    }
    this._renderPreview();
    this._updateSelectionUI();
    this._updatePreviewButtons();
    if (runAdded > 0 || runSkipped > 0) {
      this._catalog.stale = true;
      this._recommend.stale = true;
      if (typeof Journals !== "undefined" && Journals.load) {
        try { await Journals.load(); } catch (e) { /* 列表刷新失败不覆盖订阅结果 */ }
      }
      if (this._catalog.loaded) {
        try { await this._loadCatalog(this._catalog.page || 1); } catch (e) { /* 目录刷新失败不覆盖订阅结果 */ }
      }
    }
  },

  async _loadRecommend(page) {
    const seq = ++this._recommend.seq;
    const targetPage = Math.max(1, Number(page) || 1);
    this._recommend.loading = true;
    const listEl = this._el("jcRecommendList");
    if (listEl) listEl.innerHTML = '<div class="jc-empty">正在加载兴趣推荐…</div>';
    const pagerEl = this._el("jcRecommendPager");
    if (pagerEl) pagerEl.innerHTML = "";
    const params = new URLSearchParams();
    params.set("recommended", "1");
    params.set("unsubscribed", "1");
    params.set("page", String(targetPage));
    params.set("size", String(this._recommend.size || 20));
    try {
      const data = await API.get("/api/journal-catalog?" + params.toString());
      if (seq !== this._recommend.seq) return;
      this._recommend.loading = false;
      this._recommend.loaded = true;
      this._recommend.stale = false;
      const items = Array.isArray(data && data.items) ? data.items : [];
      const total = Math.max(0, Number(data && data.total) || 0);
      const pageNum = Math.max(1, Number(data && data.page) || targetPage);
      const size = Math.max(1, Number(data && data.size) || this._recommend.size || 20);
      this._recommend.items = items;
      this._recommend.total = total;
      this._recommend.page = pageNum;
      this._recommend.size = size;
      if (listEl) {
        listEl.innerHTML = items.length
          ? items.map((item) => this._renderItem(item, "recommend", false)).join("")
          : '<div class="jc-empty">暂无兴趣推荐，可先完善研究兴趣，或到「期刊广场」浏览订阅。</div>';
      }
      this._renderPager("jcRecommendPager", "recommend", pageNum, size, total);
    } catch (err) {
      if (seq !== this._recommend.seq) return;
      this._recommend.loading = false;
      const text = err && err.message ? err.message : "加载失败";
      if (listEl) {
        listEl.innerHTML = `<div class="jc-empty">兴趣推荐加载失败：${API.esc(text)}<br><button type="button" class="secondary jc-btn" data-jc-retry="recommend">重试</button></div>`;
      }
      const pagerEl2 = this._el("jcRecommendPager");
      if (pagerEl2) pagerEl2.innerHTML = "";
    }
  },

  async _submitKeyword() {
    if (this._keywordBusy) return;
    const channelEl = this._el("jcKeywordChannel");
    const inputEl = this._el("jcKeyword");
    const channel = channelEl ? channelEl.value : "";
    const allowed = ["openalex_keyword", "europepmc", "pubmed", "biorxiv", "medrxiv", "chemrxiv", "arxiv"];
    const keyword = inputEl ? inputEl.value.trim() : "";
    if (!allowed.includes(channel)) {
      this._setMsg("jcKeywordMsg", "不支持的检索通道。", false);
      return;
    }
    if (!keyword) {
      this._setMsg("jcKeywordMsg", "请填写检索关键词。", false);
      if (inputEl) inputEl.focus();
      return;
    }
    this._keywordBusy = true;
    const btn = this._el("jcKeywordSubmit");
    if (btn) btn.disabled = true;
    this._setMsg("jcKeywordMsg", "正在添加检索源…", null);
    try {
      const data = await API.post("/api/journal-catalog/subscribe", { channel, keyword });
      const added = Number(data && data.added) || 0;
      const skipped = Number(data && data.skipped) || 0;
      if (inputEl) inputEl.value = "";
      this._catalog.stale = true;
      this._recommend.stale = true;
      this._catalog.selected.clear();
      this._updateSelectionUI();
      if (typeof Journals !== "undefined" && Journals.load) {
        try { await Journals.load(); } catch (e) { /* 列表刷新失败不覆盖添加结果 */ }
      }
      this._setMsg("jcKeywordMsg", `已添加 ${added} 个，跳过 ${skipped} 个。`, true);
    } catch (err) {
      const text = err && err.message ? err.message : "请稍后重试";
      this._setMsg("jcKeywordMsg", "添加失败：" + text, false);
    } finally {
      this._keywordBusy = false;
      if (btn) btn.disabled = false;
    }
  },
};
