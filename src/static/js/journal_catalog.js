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
    loaded: false, stale: false, loading: false,
  },
  _recommend: {
    seq: 0, page: 1, size: 20, total: 0, items: [],
    loaded: false, stale: false, loading: false,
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

  _updateSelectionUI() {
    const n = this._catalog.selected.size;
    const countEl = this._el("jcSelectedCount");
    if (countEl) countEl.textContent = `已选 ${n} / 50`;
    const btn = this._el("jcBatchSubscribe");
    if (btn) btn.disabled = n === 0 || n > 50 || this._busy;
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
      const text = err && err.message ? err.message : "请稍后重试";
      this._setMsg(msgId, "订阅失败：" + text, false);
    } finally {
      this._busy = false;
      if (btn) btn.disabled = false;
      this._updateSelectionUI();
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
