/* Journal scope controls for new explorations. Reads the public catalog only. */
"use strict";
const ExploreScope = (() => {
  const esc = API.esc;
  const MAX_JOURNALS = 50;
  const CAS = [1, 2, 3, 4];
  const JCR = ["Q1", "Q2", "Q3", "Q4"];
  const SCU = ["A", "A-", "B", "C", "D", "E"];
  const catalogCache = new Map();
  const list = values => Array.isArray(values) ? values : [];

  function normalize(item) {
    const id = String(item?.id ?? list(item?.issns)[0] ?? "").trim();
    return {
      id,
      name: String(item?.name || id),
      issns: list(item?.issns).map(x => String(x || "").trim()).filter(Boolean),
      publisher: String(item?.publisher || ""),
      cas_zone: item?.cas_zone ?? null,
      jcr: String(item?.jcr || ""),
      scu_grade: String(item?.scu_grade || ""),
      impact_factor: Number.isFinite(Number(item?.impact_factor)) && item?.impact_factor !== null && item?.impact_factor !== "" ? Number(item.impact_factor) : null,
    };
  }

  function summary(scope, deep = false, limit = 0) {
    const tags = [];
    if (scope && typeof scope === "object") {
      const ids = [...new Set(list(scope.ids).map(x => String(x || "").trim()).filter(Boolean))];
      if (ids.length) tags.push(`期刊 ${ids.length} 种（${ids.slice(0, 3).join("、")}${ids.length > 3 ? " 等" : ""}）`);
      if (scope.publisher) tags.push(`出版社 ${scope.publisher}`);
      if (list(scope.cas).length) tags.push(`中科院 ${list(scope.cas).join("/")} 区`);
      if (list(scope.jcr).length) tags.push(`JCR ${list(scope.jcr).join("/")}`);
      if (list(scope.scu).length) tags.push(`川大 ${list(scope.scu).join("/")}`);
      if (scope.min_if !== null && scope.min_if !== undefined && scope.min_if !== "") tags.push(`IF ≥ ${scope.min_if}`);
    }
    if (limit === 0) tags.push("不限篇数（自动分页）");
    else if (limit > 0) tags.push(`最多 ${limit} 篇`);
    else if (deep) tags.push("自动分页检索");
    return tags;
  }

  function mount(host) {
    let selected = [];
    let results = [];
    let searchSeq = 0;
    let searchTimer = null;

    host.innerHTML = `<details class="xp-scope" id="xp-scopeBox">
      <summary id="xp-scopeSummary">期刊范围与指标筛选 · 未限定</summary>
      <div class="xp-scope-body">
        <div class="xp-scope-searchrow">
          <input type="search" id="xp-scopeSearch" class="xp-fill" maxlength="120" autocomplete="off" placeholder="搜索公共期刊目录：刊名、ISSN、出版社" aria-label="搜索期刊目录">
          <button type="button" class="secondary small-btn" id="xp-scopeSearchBtn">搜索</button>
          <span class="xp-meta" id="xp-scopeStatus" role="status"></span>
        </div>
        <div id="xp-scopeResults" class="xp-scope-results" aria-label="期刊搜索结果" hidden></div>
        <div id="xp-scopeSelected" class="xp-scope-selected"></div>
        <div class="xp-scope-filters">
          <label>出版社<input type="text" id="xp-scopePublisher" maxlength="120" placeholder="如 Elsevier"></label>
          <fieldset class="xp-scope-checks"><legend>中科院分区</legend>${CAS.map(n =>
            `<label><input type="checkbox" name="xp-scope-cas" value="${n}"> ${n} 区</label>`).join("")}</fieldset>
          <fieldset class="xp-scope-checks"><legend>JCR</legend>${JCR.map(q =>
            `<label><input type="checkbox" name="xp-scope-jcr" value="${q}"> ${q}</label>`).join("")}</fieldset>
          <fieldset class="xp-scope-checks"><legend>川大分级</legend>${SCU.map(g =>
            `<label><input type="checkbox" name="xp-scope-scu" value="${esc(g)}"> ${esc(g)}</label>`).join("")}</fieldset>
          <label>最低 IF<input type="number" id="xp-scopeMinIf" min="0" step="0.1" inputmode="decimal" placeholder="不限"></label>
        </div>
        <p class="xp-meta xp-scope-hint">同一组内任选其一，各组条件须同时满足。缺少所选指标的期刊会被排除。范围较大时仅筛选取回的候选。限定期刊会跳过 arXiv，不改变新刊订阅。</p>
      </div>
    </details>`;

    const $ = id => host.querySelector("#xp-scope" + id);
    const box = $("Box"), summaryEl = $("Summary"), search = $("Search"), status = $("Status");
    const resultsEl = $("Results"), selectedEl = $("Selected"), publisher = $("Publisher"), minIf = $("MinIf");

    function checked(name) {
      return [...host.querySelectorAll(`input[name="xp-scope-${name}"]:checked`)].map(x => x.value);
    }
    function readFilters() {
      const cas = checked("cas").map(Number).filter(n => CAS.includes(n)).sort((a, b) => a - b);
      const jcr = checked("jcr").filter(q => JCR.includes(q));
      const scu = checked("scu").filter(g => SCU.includes(g));
      const rawIf = minIf.value.trim();
      return { publisher: publisher.value.trim(), cas, jcr, scu, rawIf };
    }
    function updateSummary() {
      const f = readFilters();
      const tags = [];
      if (selected.length) tags.push(`已选 ${selected.length}/${MAX_JOURNALS} 种期刊`);
      if (f.publisher) tags.push(`出版社 ${f.publisher}`);
      if (f.cas.length) tags.push(`中科院 ${f.cas.join("/")} 区`);
      if (f.jcr.length) tags.push(`JCR ${f.jcr.join("/")}`);
      if (f.scu.length) tags.push(`川大 ${f.scu.join("/")}`);
      if (f.rawIf !== "" && Number.isFinite(Number(f.rawIf))) tags.push(`IF ≥ ${f.rawIf}`);
      summaryEl.textContent = "期刊范围与指标筛选 · " + (tags.length ? tags.join(" · ") : "未限定");
    }
    function badgeText(item) {
      const parts = [];
      if (item.issns.length) parts.push("ISSN " + item.issns.join(", "));
      else if (item.id) parts.push("ISSN " + item.id);
      if (item.publisher) parts.push(item.publisher);
      if (CAS.includes(Number(item.cas_zone))) parts.push(`中科院 ${Number(item.cas_zone)}区`);
      if (JCR.includes(item.jcr)) parts.push(`JCR ${item.jcr}`);
      if (item.scu_grade) parts.push(`川大 ${item.scu_grade}`);
      if (item.impact_factor !== null) parts.push(`IF ${item.impact_factor}`);
      return parts;
    }
    function renderResults() {
      if (!search.value.trim()) {
        resultsEl.hidden = true;
        resultsEl.innerHTML = "";
        return;
      }
      resultsEl.hidden = false;
      if (!results.length) {
        resultsEl.innerHTML = `<div class="xp-scope-empty">${esc(status.textContent || "没有匹配的期刊")}</div>`;
        return;
      }
      const picked = new Set(selected.map(x => x.id));
      resultsEl.innerHTML = results.map(item => {
        const already = picked.has(item.id);
        const full = !already && selected.length >= MAX_JOURNALS;
        return `<div class="xp-scope-result">
          <div class="xp-fill"><strong>${esc(item.name)}</strong>
            <div class="xp-meta">${esc(badgeText(item).join(" · "))}</div></div>
          <button type="button" class="secondary small-btn" data-scope-add="${esc(item.id)}" ${already || full ? "disabled" : ""}>${already ? "已选" : full ? "已达上限" : "添加"}</button>
        </div>`;
      }).join("");
    }
    function renderSelected() {
      if (!selected.length) {
        selectedEl.innerHTML = `<span class="xp-meta">未限定期刊（检索全部来源）</span>`;
        return;
      }
      selectedEl.innerHTML = `<span class="xp-meta">已选 ${selected.length}/${MAX_JOURNALS} 种期刊</span>
        <button type="button" class="secondary small-btn" data-scope-clear>清空已选</button>
        ${selected.map(item => {
          const info = badgeText(item).join(" · ");
          return `<span class="xp-scope-chip" title="${esc(info)}">${esc(item.name)}
            <small>${esc(item.issns[0] || "")}</small>
            <button type="button" data-scope-remove="${esc(item.id)}" aria-label="移除 ${esc(item.name)}">×</button></span>`;
        }).join("")}`;
    }
    function addItem(item) {
      if (!item.id || selected.some(x => x.id === item.id)) return;
      if (selected.length >= MAX_JOURNALS) {
        status.textContent = `最多选择 ${MAX_JOURNALS} 种期刊，请先移除部分已选期刊。`;
        return;
      }
      selected.push(item);
      catalogCache.set(item.id, item);
      renderSelected();
      renderResults();
      updateSummary();
    }
    function removeItem(id) {
      selected = selected.filter(x => x.id !== id);
      renderSelected();
      renderResults();
      updateSummary();
    }

    async function runSearch(q) {
      const query = String(q ?? search.value).trim();
      const seq = ++searchSeq;
      clearTimeout(searchTimer);
      if (!query) {
        results = [];
        status.textContent = "";
        renderResults();
        return;
      }
      status.textContent = "正在搜索公共期刊目录…";
      resultsEl.hidden = false;
      resultsEl.innerHTML = `<div class="xp-scope-empty">正在搜索公共期刊目录…</div>`;
      try {
        const data = await API.get("/api/journal-catalog?q=" + encodeURIComponent(query) + "&size=15");
        if (seq !== searchSeq || search.value.trim() !== query) return;
        results = list(data?.items).map(normalize).filter(item => item.id);
        const total = Number(data?.total);
        const catalogCount = Number(data?.catalog_count);
        status.textContent = results.length
          ? `找到 ${Number.isFinite(total) ? total : results.length} 种${Number.isFinite(catalogCount) ? `（目录共 ${catalogCount} 种）` : ""}`
          : "没有匹配的期刊";
        renderResults();
      } catch (e) {
        if (seq !== searchSeq || search.value.trim() !== query) return;
        results = [];
        status.textContent = "期刊目录搜索失败：" + (e?.message || "请稍后重试");
        renderResults();
      }
    }

    search.addEventListener("input", () => {
      clearTimeout(searchTimer);
      const query = search.value.trim();
      if (!query) {
        searchSeq++;
        results = [];
        status.textContent = "";
        renderResults();
        return;
      }
      status.textContent = "正在搜索公共期刊目录…";
      resultsEl.hidden = false;
      resultsEl.innerHTML = `<div class="xp-scope-empty">正在搜索公共期刊目录…</div>`;
      searchSeq++;
      searchTimer = setTimeout(() => runSearch(query), 250);
    });
    $("SearchBtn").onclick = () => runSearch();
    resultsEl.addEventListener("click", e => {
      const button = e.target.closest("[data-scope-add]");
      if (!button || button.disabled) return;
      const item = results.find(x => x.id === button.dataset.scopeAdd);
      if (item) addItem(item);
    });
    selectedEl.addEventListener("click", e => {
      const remove = e.target.closest("[data-scope-remove]");
      if (remove) {
        removeItem(remove.dataset.scopeRemove);
        return;
      }
      if (e.target.closest("[data-scope-clear]")) {
        selected = [];
        renderSelected();
        renderResults();
        updateSummary();
      }
    });
    host.addEventListener("keydown", e => {
      if (e.key !== "Enter" || !e.target.matches("input:not([type=checkbox])")) return;
      e.preventDefault();
      if (e.target === search) runSearch();
    });
    publisher.addEventListener("input", updateSummary);
    minIf.addEventListener("input", updateSummary);
    host.addEventListener("change", e => {
      if (e.target.matches('input[type="checkbox"]')) updateSummary();
    });

    function restore(scope) {
      selected = [];
      if (scope && typeof scope === "object") {
        const seen = new Set();
        for (const raw of list(scope.ids)) {
          const id = String(raw || "").trim();
          if (!id || seen.has(id) || selected.length >= MAX_JOURNALS) continue;
          seen.add(id);
          const cached = catalogCache.get(id);
          selected.push(cached || { id, name: id, issns: [], publisher: "", cas_zone: null, jcr: "", scu_grade: "", impact_factor: null });
        }
        publisher.value = String(scope.publisher || "");
        const cas = new Set(list(scope.cas).map(Number));
        const jcr = new Set(list(scope.jcr).map(String));
        const scu = new Set(list(scope.scu).map(String));
        host.querySelectorAll('input[name="xp-scope-cas"]').forEach(el => { el.checked = cas.has(Number(el.value)); });
        host.querySelectorAll('input[name="xp-scope-jcr"]').forEach(el => { el.checked = jcr.has(el.value); });
        host.querySelectorAll('input[name="xp-scope-scu"]').forEach(el => { el.checked = scu.has(el.value); });
        const rawIf = scope.min_if;
        minIf.value = rawIf === null || rawIf === undefined || rawIf === "" ? "" : String(rawIf);
      } else {
        publisher.value = "";
        minIf.value = "";
        host.querySelectorAll('input[type="checkbox"]').forEach(el => { el.checked = false; });
      }
      search.value = "";
      results = [];
      status.textContent = "";
      renderResults();
      renderSelected();
      updateSummary();
    }

    function value(strict = true) {
      const f = readFilters();
      let minIfValue = null;
      if (f.rawIf !== "") {
        const n = Number(f.rawIf);
        if (!Number.isFinite(n) || n < 0) {
          if (strict) throw Error("最低 IF 需为不小于 0 的数字。");
        } else {
          minIfValue = n;
        }
      }
      const ids = selected.map(x => x.id);
      const scope = {
        ids,
        publisher: f.publisher,
        cas: f.cas,
        jcr: f.jcr,
        scu: f.scu,
        min_if: minIfValue,
      };
      const empty = !ids.length && !scope.publisher && !scope.cas.length && !scope.jcr.length && !scope.scu.length && minIfValue === null;
      return empty ? null : scope;
    }

    restore(null);
    return { value, restore, element: box };
  }

  return { mount, summary };
})();
