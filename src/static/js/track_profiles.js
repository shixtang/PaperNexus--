"use strict";
const TrackProfiles = (() => {
  const el = id => document.getElementById(id);
  const esc = API.esc;
  const sources = {rss:"RSS", openalex_query:"OpenAlex", citation_watch:"引文追踪", author_watch:"作者追踪", arxiv:"arXiv", crossref_journal:"Crossref", europepmc:"Europe PMC"};
  let profiles=[], reports=[], budget=10, ready=false, serial=0;
  const selected=()=>profiles.find(p=>p.id===Monitor.profileId);
  const lines=id=>el(id).value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  const message=text=>{el("tpStatus").textContent=text};
  function render(){
    const p=selected();
    el("tpChoice").replaceChildren(new Option("默认研究兴趣 · 全部订阅","0"),
      ...profiles.map(t=>new Option(t.name,String(t.id))));
    el("tpChoice").value=String(p?.id||0);
    const summary=document.querySelector("#trackProfilesWrap > summary");
    if(summary)summary.textContent="研究方向 · "+(p?.name||"默认研究兴趣")+"　切换与定制";
    el("tpActions").hidden=!p;
    el("tpAbout").textContent=p ?
      `方向版本 ${p.revision} · ${p.publication_days?"只评近 "+p.publication_days+" 天发表的论文":"不限发表日期"} · ${p.enabled?"跟随采集自动评分":"仅手动评分"} · ${p.sources.map(s=>sources[s]).join("、")||"全部来源"} · ${p.journals.length?p.journals.length+" 本期刊":"全部期刊"} · ${p.topics.join(" / ")}` :
      "默认研究兴趣使用全局研究兴趣，已评分论文保留原分。换研究方向时，请新建主题，以便独立评分和生成报告。";
    el("tpLimit").max=budget;
    el("tpLimit").value=Math.min(Number(el("tpLimit").value)||10,budget);
  }
  async function refresh(pid=Monitor.profileId){
    const seq=++serial;
    const data=await API.get("/api/track-profiles?profile_id="+pid);
    if(seq!==serial)return;
    el("tpArchive").checked=!!data.archive;
    profiles=data.profiles; reports=data.reports; budget=data.budget;
    if(pid!==Monitor.profileId)await Monitor.setProfile(pid);
    if(seq!==serial)return;
    render();
  }
  function edit(p){
    el("tpEditor").reset();
    el("tpSuggestions").replaceChildren();
    el("tpEditor").dataset.id=p?.id||"";
    el("tpHeading").textContent=p?"编辑速览主题":"新建速览主题";
    el("tpName").value=p?.name||"";
    el("tpTopics").value=p?.topics.join("\n")||"";
    el("tpThreshold").value=p?.threshold??5;
    el("tpWindow").value=String(p?.publication_days??7);
    el("tpJournals").value=p?.journals.join("\n")||"";
    el("tpEnabled").checked=!!p?.enabled;
    el("tpSources").innerHTML=Object.entries(sources).map(([key,label])=>
      `<label><input type="checkbox" value="${key}" ${p?.sources.includes(key)?"checked":""}> ${label}</label>`).join("");
    el("tpEditor").hidden=false;
    el("tpReport").hidden=true;
    el("tpName").focus();
  }
  function showReports(id){
    const box=el("tpReport");
    box.hidden=false;
    const report=reports.find(r=>r.id===id)||reports[0];
    if(!report){box.textContent="还没有主题报告。选定截止日期后生成日报或近七天周报。";return}
    box.innerHTML=`<select id="tpHistory" aria-label="报告历史"></select>
      <p class="small">${esc(report.name)} · 方向版本 ${report.revision} · ${report.start} 至 ${report.day} · 入选 ${report.items.length} 篇</p>
      ${report.items.map(a=>`<article><b>${a.score} 分</b> <a href="/article/${a.id}" target="_blank" rel="noopener">${esc(a.title_zh||a.title)}</a>
      <p>${esc(a.journal||"")} · ${esc(a.reason||"")}</p></article>`).join("")||"这段时间没有达标论文，请检查采集日期和评分进度。"}`;
    const history=el("tpHistory");
    for(const r of reports) history.add(new Option(`${r.day} · ${r.period==="daily"?"日报":"周报"} · 方向版本 ${r.revision}`,r.id,false,r.id===report.id));
    history.onchange=()=>showReports(Number(history.value));
  }
  async function execute(action){
    const pid=Monitor.profileId, root=el("trackProfiles");
    if(root.inert)return;
    message("");
    if(action==="new"||action==="edit")return edit(action==="edit"?selected():null);
    if(action==="cancel"){el("tpEditor").hidden=true;return}
    root.inert=true;
    try{
      if(action==="copy"){
        const settings=await API.get("/api/settings");
        if(el("tpTopics").value.trim()&&!confirm("用全局研究兴趣替换当前方向草稿？"))return;
        el("tpTopics").value=(settings.research_topics||[]).join("\n");
        el("tpThreshold").value=settings.relevance_threshold??5;
      }else if(action==="draft"){
        const request=el("tpRequest").value.trim();
        if(!request){message("请先描述关注的问题。");return}
        message("正在生成英文研究方向…");
        const draft=await API.post("/api/interest-draft",{request,current:lines("tpTopics")});
        message(draft.reply);
        const results=el("tpSuggestions");
        results.replaceChildren();
        if(draft.topics.length){
          const choices=draft.topics.map(t=>{
            const label=document.createElement("label"), input=document.createElement("input");
            input.type="checkbox"; input.checked=true; input.value=t.en;
            label.append(input," "+t.zh+" · "+t.en);results.append(label);return input;
          });
          const use=document.createElement("button");
          use.type="button";use.className="secondary";use.textContent="用所选方向替换下方草稿";
          use.onclick=()=>{
            const picked=choices.filter(c=>c.checked).map(c=>c.value);
            if(picked.length)el("tpTopics").value=picked.join("\n");
          };
          results.append(use);
        }
      }else if(action==="archive-rule"){
        await API.post("/api/track-profiles",{action,profile_id:pid,enabled:el("tpArchive").checked});
        message(el("tpArchive").checked?"已开启自动归档，可在已忽略中恢复。":"已关闭自动归档。");
      }else if(action==="switch"){
        const next=Number(el("tpChoice").value);
        el("tpEditor").hidden=el("tpReport").hidden=true;
        await refresh(next);
      }else if(action==="save"){
        const profile={name:el("tpName").value.trim(),topics:lines("tpTopics"),threshold:Number(el("tpThreshold").value),
          sources:[...el("tpSources").querySelectorAll(":checked")].map(i=>i.value),
          journals:lines("tpJournals"),publication_days:Number(el("tpWindow").value),enabled:el("tpEnabled").checked};
        if(el("tpEditor").dataset.id)profile.id=Number(el("tpEditor").dataset.id);
        const data=await API.post("/api/track-profiles",{action,profile});
        el("tpEditor").hidden=true;
        await refresh(data.profile.id);
        if(pid===data.profile.id)await Monitor.setProfile(pid);
        message("已保存主题。可以先运行小批量评分，再查看 AI 精选。");
      }else if(action==="score"){
        if(!el("tpLimit").reportValidity())return;
        const limit=Number(el("tpLimit").value);
        message("正在按当前主题评分，结果会逐篇保存…");
        const r=await API.post("/api/track-profiles",{action,profile_id:pid,limit});
        await Monitor.load();
        message(`本轮完成 ${r.scored} 篇，失败 ${r.failed} 篇，剩余待评 ${r.pending} 篇。${r.errors.join(" ")}`);
      }else if(action==="history"){
        if(!el("tpReport").hidden){el("tpReport").hidden=true;return}
        await refresh();showReports();
      }else if(action==="daily"||action==="weekly"){
        const {report}=await API.post("/api/track-profiles",{action:"report",period:action,profile_id:pid,day:el("tpDay").value||null});
        await refresh();
        if(!reports.some(r=>r.id===report.id))reports.unshift(report);
        showReports(report.id);
      }
    }catch(e){if(action==="archive-rule")el("tpArchive").checked=!el("tpArchive").checked;message(API.errorMessage(e));el("tpChoice").value=String(Monitor.profileId)}
    finally{root.inert=false}
  }
  function init(){
    if(ready)return;
    ready=true;
    const root=el("trackProfiles");
    root.innerHTML=`<div class="tp-row"><label for="tpChoice"><strong>速览主题</strong></label>
      <select id="tpChoice"><option value="0">默认研究兴趣 · 全部订阅</option></select>
      <button class="secondary" data-tp="new">＋ 新建主题</button></div>
      <p id="tpAbout" class="small"></p>
      <label class="tp-archive"><input type="checkbox" id="tpArchive"> 正式采集时，每周归档本主题超过 90 天且未入库的候选</label>
      <div id="tpActions" hidden><div class="tp-row">
        <button class="secondary" data-tp="edit">编辑主题</button>
        <label>本轮上限 <input id="tpLimit" type="number" min="1" required value="10"></label>
        <button data-tp="score">按主题评分</button>
        <input type="date" aria-label="报告截止日期" id="tpDay">
        <button class="secondary" data-tp="daily">生成日报</button>
        <button class="secondary" data-tp="weekly">生成周报</button>
        <button class="secondary" data-tp="history">报告历史</button>
      </div><p class="small">评分会将候选题名和摘要发给已配置的模型，可能产生费用。报告按采集日期汇总达标文献，周报涵盖截止日及前六天，仅保存到本地。</p></div>
      <form id="tpEditor" hidden>
        <h3 id="tpHeading"></h3>
        <div class="tp-row"><label>主题名称 <input id="tpName" required maxlength="100" placeholder="例如 MOF 吸附分离"></label>
          <label>精选阈值 <input type="number" id="tpThreshold" min="0" max="10" step="0.1" required></label></div>
        <div class="tp-row"><button type="button" class="secondary" data-tp="copy">沿用全局研究方向和阈值</button></div>
        <details><summary>用 AI 生成英文研究方向</summary>
          <textarea id="tpRequest" aria-label="描述新主题" rows="2" maxlength="1500" placeholder="用中文说说你想长期追踪的问题"></textarea>
          <button class="secondary" type="button" data-tp="draft">生成候选方向</button>
          <small>发送描述和下方方向至已配置模型，可能产生费用。</small><div id="tpSuggestions"></div>
        </details>
        <label>研究方向（每行一个，支持中文或英文）<textarea id="tpTopics" rows="3" required maxlength="12000" placeholder="例如，比较 MOF 中乙烷和乙烯的竞争吸附与分离性能"></textarea></label>
        <div class="small">修改方向会分开保存新旧评分，历史报告仍可查阅。</div>
        <fieldset><legend>从共享订阅中筛选来源，不选则不限</legend><div class="tp-row" id="tpSources"></div></fieldset>
        <label>评分范围 <select id="tpWindow">
          <option value="3">近 3 天发表</option><option value="7">近 7 天发表</option>
          <option value="14">近 14 天发表</option><option value="30">近 30 天发表</option>
          <option value="0">不限发表日期</option></select></label>
        <p class="small">此范围用于本主题的自动和手动评分。列表中的日期和出版社筛选只影响浏览。</p>
        <label>限定期刊（可选，每行一个完整刊名）<textarea id="tpJournals" rows="2"></textarea></label>
        <label><input id="tpEnabled" type="checkbox"> 跟随正式采集自动评分和生成主题日报，运行周报时同步汇总</label>
        <p class="small">与默认研究兴趣共用每轮评分上限。自动评分可能产生模型费用，定时运行需在「定制速览」中开启。</p>
        <div class="tp-row"><button type="submit">保存主题</button><button type="button" class="secondary" data-tp="cancel">取消</button></div>
      </form>
      <div id="tpStatus" role="status"></div><div id="tpReport" hidden></div>`;
    const today=new Date();
    el("tpDay").value=new Date(today.getTime()-today.getTimezoneOffset()*60000).toISOString().slice(0,10);
    el("tpEditor").onsubmit=e=>{e.preventDefault();execute("save")};
    el("tpArchive").onchange=()=>execute("archive-rule");
    el("tpChoice").onchange=()=>execute("switch");
    root.onclick=e=>{const b=e.target.closest("[data-tp]");if(b)execute(b.dataset.tp)};
    refresh().catch(e=>{ready=false;message(API.errorMessage(e))});
  }
  return {init};
})();
