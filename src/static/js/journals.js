/* journals.js - 订阅管理视图（我的订阅、健康统计、RSS/OPML） */
"use strict";

const Journals = (() => {
  const esc = (s) => API.esc(s);
  const STATUS_META = {
    ok: { key: "ok", label: "正常", cls: "green" },
    rate_limited: { key: "rate_limited", label: "限流", cls: "amber" },
    failed: { key: "failed", label: "失败", cls: "red" },
    never: { key: "never", label: "未采集", cls: "muted" },
    disabled: { key: "disabled", label: "停用", cls: "muted" },
  };
  const state = {
    items: [],
    seq: 0,
    loaded: false,
    loading: false,
    loadFailed: false,
  };

  function str(value) {
    return value === null || value === undefined ? "" : String(value);
  }

  function formatTime(value) {
    const raw = str(value).trim();
    if (!raw) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return raw.slice(0, 16).replace("T", " ");
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const base = `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
    return d.getFullYear() === now.getFullYear() ? base : `${d.getFullYear()}-${base}`;
  }

  function recentRaw(item) {
    return item && (item.last_fetch_at || item.last_attempt_at || item.last_run || item.last_success_at);
  }

  function sourceLabel(item) {
    if (item.source === "config") return "内置迁移";
    const type = str(item.source_type || "rss").toLowerCase();
    if (type === "europepmc") return ({pubmed:"PubMed",biorxiv:"bioRxiv",medrxiv:"medRxiv",chemrxiv:"ChemRxiv"})[str(item.query).split(":")[0]] || "Europe PMC";
    if (type === "openalex") return "OpenAlex";
    if (type === "crossref") return "Crossref";
    if (type === "arxiv") return "arXiv";
    if (type && type !== "rss") return type;
    return "自建";
  }

  function classify(item) {
    if (!item || !item.enabled) return STATUS_META.disabled;
    const rawState = str(item.health_status || item.health || item.status || "").toLowerCase();
    if (rawState === "disabled") return STATUS_META.disabled;
    if (/rate.?limit|429|throttl|限流/.test(rawState)) return STATUS_META.rate_limited;
    if (/fail|error/.test(rawState)) return STATUS_META.failed;
    if (/never|not.?collected|pending|未采集/.test(rawState)) return STATUS_META.never;
    if (/^(ok|normal|healthy|success)$/.test(rawState)) return STATUS_META.ok;
    const err = str(item.last_error);
    const lastStatus = str(item.last_status).toLowerCase();
    if (item.rate_limited === true || /rate.?limit|429|too many|限流|throttl/i.test(err) || /rate.?limit|429/.test(lastStatus)) {
      return STATUS_META.rate_limited;
    }
    if (item.failed === true || Number(item.consecutive_failures || 0) > 0 || err || /fail|error/.test(lastStatus)) {
      return STATUS_META.failed;
    }
    if (!recentRaw(item)) return STATUS_META.never;
    return STATUS_META.ok;
  }

  function fetchInfo(item) {
    const count = Number(item.last_fetch_count);
    if (Number.isFinite(count) && count > 0) {
      const total = Number(item.article_count || 0);
      return `<span class="badge blue" title="最近抓取 ${count} 篇，累计入库 ${total} 篇">${count} 篇</span>`;
    }
    const total = Number(item.article_count || 0);
    if (total > 0) return `<span class="badge muted" title="累计入库 ${total} 篇">${total} 篇(库)</span>`;
    return '<span class="small muted">—</span>';
  }

  function renderRow(item, status) {
    const numericId = Number(item.id);
    const safeId = Number.isFinite(numericId) ? numericId : 0;
    const rss = str(item.rss).replace(/([?&](?:api_key|token|key|access_token)=)[^&#]*/gi, "$1••••");
    const sourceType = str(item.source_type || "rss").toLowerCase();
    const query = str(item.query);
    const issn = query.match(/^(?:filter:locations\.source\.issn:)?(\d{4}-\d{3}[0-9X])$/i)?.[1];
    const alternate = sourceType === "openalex" ? "Crossref" : "OpenAlex";
    const link = alternate === "Crossref" ? `https://api.crossref.org/journals/${issn}/works?rows=5&sort=published&order=desc` : `https://api.openalex.org/works?filter=locations.source.issn:${issn}&per_page=5&sort=publication_date:desc`;
    const backup = issn && ["failed","rate_limited"].includes(status.key) && ["crossref","openalex"].includes(sourceType)
      ? `<div><a href="${esc(link)}" target="_blank" rel="noopener noreferrer">备用 ${alternate} ↗</a></div>` : "";
    const sourceClass = item.source === "config" ? "muted" : "blue";
    const rssCell = `${rss ? `<span class="mono">${esc(rss)}</span>` : '<span class="small muted">—</span>'}${query ? `<div class="small jc-source-query">检索：${esc(sourceType || "rss")} · ${esc(query)}</div>` : ""}`;
    const time = formatTime(recentRaw(item));
    const timeCell = `${fetchInfo(item)}<div class="jc-fetch-time">${time ? esc(time) : "尚未采集"}</div>`;
    return `<tr>
      <td class="mono">${esc(item.id)}</td>
      <td>${esc(item.name || "未命名")}</td>
      <td>${rssCell}</td>
      <td>${esc(item.publisher || "自动")}</td>
      <td><span class="badge ${sourceClass}">${esc(sourceLabel(item))}</span></td>
      <td>${timeCell}</td>
      <td><span class="badge ${status.cls}">${esc(status.label)}</span>${backup}</td>
      <td>
        <button class="secondary" onclick="Journals.toggle(${safeId})">${item.enabled ? "停用" : "启用"}</button>
        <button class="danger" onclick="Journals.remove(${safeId})">删除</button>
      </td>
    </tr>`;
  }

  function msg(text, ok) {
    const el = document.getElementById("journalMsg");
    if (!el) return;
    el.textContent = text || "";
    el.className = "jc-msg small " + (ok === true ? "ok" : (ok === false ? "err" : "muted"));
  }

  function renderMine() {
    const searchEl = document.getElementById("jcMineSearch");
    const statusEl = document.getElementById("jcMineStatus");
    const q = searchEl ? searchEl.value.trim().toLowerCase() : "";
    const statusFilter = statusEl ? statusEl.value : "";
    const countEl = document.getElementById("jcMineCount");
    if (countEl) countEl.textContent = state.items.length ? String(state.items.length) : "";
    const classified = state.items.map((item) => ({ item, status: classify(item) }));
    const stats = { ok: 0, rate_limited: 0, failed: 0, never: 0, disabled: 0 };
    for (const row of classified) stats[row.status.key] += 1;
    const statsEl = document.getElementById("jcHealthStats");
    if (statsEl) {
      const order = ["ok", "rate_limited", "failed", "never", "disabled"];
      statsEl.innerHTML = `<span class="jc-stat"><span class="badge muted">合计</span><b>${state.items.length}</b></span>` +
        order.map((key) => {
          const meta = STATUS_META[key];
          return `<span class="jc-stat"><span class="badge ${meta.cls}">${meta.label}</span><b>${stats[key]}</b></span>`;
        }).join("");
    }
    const filtered = classified.filter(({ item, status }) => {
      if (statusFilter && status.key !== statusFilter) return false;
      if (!q) return true;
      const hay = [
        item.id, item.name, item.rss, item.publisher, item.source_type, item.query,
        sourceLabel(item), status.label,
      ].map(str).join(" ").toLowerCase();
      return hay.includes(q);
    });
    const tbody = document.querySelector("#journalTable tbody");
    if (tbody) {
      if (!filtered.length) {
        let text = "暂无订阅，可在「期刊广场」或「添加来源」中订阅。";
        if (state.items.length) text = "没有匹配的订阅，试试调整搜索或状态筛选。";
        else if (state.loadFailed) text = "订阅列表加载失败，请点击「刷新状态」重试。";
        tbody.innerHTML = `<tr><td colspan="8" class="small">${esc(text)}</td></tr>`;
      } else {
        tbody.innerHTML = filtered.map(({ item, status }) => renderRow(item, status)).join("");
      }
    }
    const shownEl = document.getElementById("jcMineShown");
    if (shownEl) {
      if (state.loadFailed) shownEl.textContent = state.items.length ? "刷新失败，显示上次结果" : "加载失败，请重试";
      else shownEl.textContent = `显示 ${filtered.length} / ${state.items.length} 个`;
    }
  }

  async function load() {
    if (typeof JournalCatalog !== "undefined" && JournalCatalog.init) JournalCatalog.init();
    const mySeq = ++state.seq;
    state.loading = true;
    try {
      const data = await API.get("/api/journals");
      if (mySeq !== state.seq) return;
      state.loading = false;
      state.items = Array.isArray(data && data.items) ? data.items : [];
      state.loaded = true;
      state.loadFailed = false;
      renderMine();
    } catch (e) {
      if (mySeq !== state.seq) return;
      state.loading = false;
      state.loadFailed = true;
      renderMine();
      msg(e && e.needToken ? e.message : "订阅列表获取失败，请稍后重试", false);
    }
  }

  async function test() {
    const rssEl = document.getElementById("jRss");
    const pubEl = document.getElementById("jPublisher");
    const rss = rssEl ? rssEl.value.trim() : "";
    const publisher = pubEl ? pubEl.value : "";
    if (!rss) {
      msg("请先填写 RSS 链接", false);
      return;
    }
    msg("测试中，请稍候…", null);
    try {
      const data = await API.post("/api/journals/test", { rss, publisher });
      if (data && data.ok) {
        const samples = (Array.isArray(data.sample) ? data.sample : []).map((s) => `• ${s}`).join("\n");
        const countDesc = (data.window_count !== undefined && data.window_count !== data.count)
          ? `共 ${data.count} 条（近窗口预计 ${data.window_count} 篇）`
          : `共 ${data.count} 条`;
        msg(`可用：${data.feed_title || "RSS 源"}，${countDesc}${samples ? "\n" + samples : ""}`, true);
      } else {
        msg((data && data.error) || "测试失败", false);
      }
    } catch (e) {
      msg(e && e.needToken ? e.message : "测试失败，请稍后重试", false);
    }
  }

  async function add() {
    const nameEl = document.getElementById("jName");
    const rssEl = document.getElementById("jRss");
    const pubEl = document.getElementById("jPublisher");
    const name = nameEl ? nameEl.value.trim() : "";
    const rss = rssEl ? rssEl.value.trim() : "";
    const publisher = pubEl ? pubEl.value : "";
    if (!rss) {
      msg("请先填写 RSS 链接", false);
      return;
    }
    try {
      const data = await API.post("/api/journals", { name, rss, publisher });
      if (data && data.ok) {
        msg("已保存订阅", true);
        if (nameEl) nameEl.value = "";
        if (rssEl) rssEl.value = "";
        if (pubEl) pubEl.value = "";
        await load();
        if (typeof JournalCatalog !== "undefined" && JournalCatalog.refreshAfterChange) {
          JournalCatalog.refreshAfterChange();
        }
      } else {
        msg((data && data.error) || "保存失败", false);
      }
    } catch (e) {
      msg(e && e.needToken ? e.message : "保存失败，请稍后重试", false);
    }
  }

  async function toggle(id) {
    const safeId = Number(id);
    if (!Number.isFinite(safeId)) return;
    try {
      await API.post(`/api/journals/${safeId}/toggle`, {});
      await load();
      if (typeof JournalCatalog !== "undefined" && JournalCatalog.refreshAfterChange) {
        JournalCatalog.refreshAfterChange();
      }
    } catch (e) {
      msg(e && e.needToken ? e.message : "操作失败，请稍后重试", false);
    }
  }

  async function remove(id) {
    if (!confirm("确定删除该订阅吗？")) return;
    const safeId = Number(id);
    if (!Number.isFinite(safeId)) return;
    try {
      await API.del("/api/journals/" + safeId);
      await load();
      if (typeof JournalCatalog !== "undefined" && JournalCatalog.refreshAfterChange) {
        JournalCatalog.refreshAfterChange();
      }
    } catch (e) {
      msg(e && e.needToken ? e.message : "删除失败，请稍后重试", false);
    }
  }

  function onImportFile(ev) {
    const file = ev && ev.target && ev.target.files ? ev.target.files[0] : null;
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (e) => {
      const target = document.getElementById("importText");
      if (target) target.value = e.target && e.target.result ? String(e.target.result) : "";
    };
    reader.readAsText(file);
  }

  async function importJournals() {
    const textEl = document.getElementById("importText");
    const msgEl = document.getElementById("importMsg");
    const text = textEl ? textEl.value.trim() : "";
    if (!text) {
      if (msgEl) {
        msgEl.textContent = "请粘贴链接内容或选择文件";
        msgEl.className = "jc-msg small muted";
      }
      return;
    }
    if (msgEl) {
      msgEl.textContent = "导入中…";
      msgEl.className = "jc-msg small muted";
    }
    try {
      const data = await API.post("/api/journals/import", { text });
      if (data && data.ok) {
        const skipped = (Array.isArray(data.skipped) ? data.skipped : [])
          .map((s) => `• ${(s && s.url) || "(空)"}（${(s && s.reason) || ""}）`)
          .join("\n");
        let out = `导入成功 ${data.added_count} 个`;
        if (data.skipped_count > 0) out += `\n跳过 ${data.skipped_count} 个：\n${skipped}`;
        if (msgEl) {
          msgEl.textContent = out;
          msgEl.className = "jc-msg small ok";
        }
        if (textEl) textEl.value = "";
        await load();
        if (typeof JournalCatalog !== "undefined" && JournalCatalog.refreshAfterChange) {
          JournalCatalog.refreshAfterChange();
        }
      } else {
        if (msgEl) {
          msgEl.textContent = (data && data.error) || "导入失败";
          msgEl.className = "jc-msg small err";
        }
      }
    } catch (e) {
      if (msgEl) {
        msgEl.textContent = e && e.needToken ? e.message : "导入失败，请稍后重试";
        msgEl.className = "jc-msg small err";
      }
    }
  }

  return {
    get _items() { return state.items; },
    load,
    renderMine,
    msg,
    test,
    add,
    toggle,
    remove,
    onImportFile,
    import: importJournals,
  };
})();
