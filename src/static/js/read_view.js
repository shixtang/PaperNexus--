/* Reading summaries. Ranks refer to the original exploration version. */
"use strict";
const ReadView = (() => {
  function render(el, papers, overview, {journalLine, esc, pick, state = {}}) {
    const rows = papers.filter(p => p.card);
    if (!rows.length) { el.replaceChildren(); return; }
    const topics = new Map(), ranks = new Set();
    for (const p of rows) {
      topics.set(p.card.topic, (topics.get(p.card.topic) || 0) + 1);
      ranks.add(Number(p.rank));
    }
    const groups = [...topics.keys()];
    if (!topics.has(state.topic)) state.topic = "";
    state.open ??= new Set();
    const fields = [["研究问题","problem"],["研究方法","method"],["核心发现","findings"],
      ["指定关注点","focus_answer"],["AI 启发","insight"],["待核实","limits"]];
    const columns = fields.filter(([,key]) => key !== "focus_answer" || rows.some(p => p.card.focus_answer));
    const score = n => Number.isFinite(n) ? n.toFixed(1) : "—";
    function heading(p) {
      const rank = Number(p.rank);
      return `<div class="rv-line"><span class="xp-label">#${rank}</span><span class="xp-mark">${esc(p.card.topic)}</span>
        <span class="xp-meta">${esc(p.year || "年份未知")} · 检索分 ${score(p.score)} · AI 分 ${score(p.ai_score)}</span></div>
        <button type="button" class="xp-text" data-rv-pick="${rank}" title="在文献列表查看">${esc(p.card.title_zh || p.title_zh || p.title)}</button>
        <div class="rv-original">${esc(p.title)}</div>${journalLine(p)}`;
    }
    function abstract(p) {
      const rank = Number(p.rank);
      return `<details data-rv-open="${rank}" ${state.open.has(rank) ? "open" : ""}>
        <summary>原文摘要 · ${esc(p.abstract_source || "检索记录")}</summary>
        <div class="xp-note">${esc(p.abstract || "未取得摘要")}</div></details>`;
    }
    function card(p) {
      return `<article tabindex="-1" class="rv-paper" data-rv-rank="${Number(p.rank)}">
        ${heading(p)}<p class="rv-lead">${esc(p.card.summary)}</p>
        <dl>${columns.filter(([,k]) => p.card[k]).map(([label,k]) =>
          `<dt>${label}</dt><dd>${esc(p.card[k])}</dd>`).join("")}</dl>${abstract(p)}</article>`;
    }
    function table(list) {
      return `<div class="rv-scroll" tabindex="0" aria-label="横向滚动对比文献"><table>
        <thead><tr><th scope="col">文献与方向</th><th scope="col">一句话总结</th>
        ${columns.map(([label]) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
        <tbody>${list.map(p => `<tr><td>${heading(p)}${abstract(p)}</td><td>${esc(p.card.summary)}</td>
          ${columns.map(([,k]) => `<td>${esc(p.card[k] || "—")}</td>`).join("")}</tr>`).join("")}</tbody>
        </table></div>`;
    }
    const synthesis = (overview || []).map(o =>
      `<div class="rv-point"><strong>${esc(o.section)}</strong><div>${esc(o.text)}
        ${o.ranks.map(Number).filter(n=>ranks.has(n)).map(n=>
          `<button type="button" class="rv-cite" data-rv-cite="${n}" aria-label="定位第 ${n} 篇">[${n}]</button>`).join("")}</div></div>`).join("");
    el.innerHTML = `<div class="rv">
      ${synthesis ? `<details class="rv-review" ${state.folded ? "" : "open"}><summary>整体归纳</summary>${synthesis}</details>` : ""}
      <div class="rv-tools"><label>研究方向 <select aria-label="统读研究方向">
      <option value="-1">全部方向（${rows.length}）</option>
      ${groups.map((g,i)=>`<option value="${i}" ${state.topic===g?"selected":""}>${esc(g)}（${topics.get(g)}）</option>`).join("")}</select></label>
      <span class="xp-meta">依据摘要生成 · AI 启发为推断</span>
      <div class="rv-modes"><button type="button" data-rv-mode="cards">逐篇卡片</button><button type="button" data-rv-mode="table">横向对比</button></div>
      </div><div class="rv-content"></div></div>`;
    const root = el.firstElementChild, content = root.querySelector(".rv-content"), select = root.querySelector("select");
    function draw() {
      const list = state.topic ? rows.filter(p => p.card.topic===state.topic) : rows;
      root.querySelectorAll("[data-rv-mode]").forEach(b => b.setAttribute("aria-pressed",String(b.dataset.rvMode===(state.mode || "cards"))));
      content.innerHTML = state.mode==="table" ? table(list) : `<div class="rv-grid">${list.map(card).join("")}</div>`;
      const scroller=content.querySelector(".rv-scroll");
      if(scroller){
        scroller.scrollLeft=state.left || 0;
        scroller.onscroll=()=>{state.left=scroller.scrollLeft;};
      }
    }
    root.addEventListener("toggle", e=>{
      if(!root.contains(e.target)) return;
      if(e.target.matches(".rv-review")) state.folded=!e.target.open;
      if(e.target.matches("[data-rv-open]")){
        const n=Number(e.target.dataset.rvOpen);
        if(e.target.open) state.open.add(n); else state.open.delete(n);
      }
    },true);
    select.onchange=()=>{state.topic=groups[select.value] || "";draw();};
    root.onclick=e=>{
      const b=e.target.closest("button");
      if(!b) return;
      if(b.dataset.rvPick) pick(Number(b.dataset.rvPick));
      if(b.dataset.rvMode){state.mode=b.dataset.rvMode;draw();}
      if(b.dataset.rvCite){
        state.mode="cards";state.topic="";select.value="-1";draw();
        const target=content.querySelector(`[data-rv-rank="${Number(b.dataset.rvCite)}"]`);
        target?.focus({preventScroll:true});
        target?.scrollIntoView({block:"center"});
      }
    };
    draw();
  }
  return {render};
})();
