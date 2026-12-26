/* Public metadata is rendered as text. Only explicit actions call models or Zotero. */
"use strict";
const Explorer = (() => {
  const root = document.getElementById("view-explorer");
  const $ = id => root.querySelector("#xp-" + id);
  const esc = API.esc;
  const endpoint = "/api/explore";
  const modes = {sentence:"一句话找文献", keyword:"关键词检索", similar:"相似论文", research:"综合调研"};
  const examples = {
    sentence:"找近五年用分子模拟研究 MOF 分离乙烷和乙烯的英文论文，只看中科院一区和二区，排除综述",
    keyword:"MOF ethane ethylene separation",
    similar:"10.1038/46248",
    research:"不同力场如何影响 MOF 的高通量筛选排名？"
  };
  const EMBEDDING_MODELS = {
    "Qwen3-Embedding-0.6B": {
      label:"Qwen3-Embedding-0.6B", note:"多语言", bytes:1207470234,
      repo:"Qwen/Qwen3-Embedding-0.6B",
      sourceUrl:"https://huggingface.co/Qwen/Qwen3-Embedding-0.6B",
      directory:"data/models/Qwen3-Embedding-0.6B"
    },
    "all-MiniLM-L6-v2": {
      label:"MiniLM", note:"英文计划 · CPU", bytes:90871461,
      repo:"sentence-transformers/all-MiniLM-L6-v2",
      sourceUrl:"https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2",
      directory:"data/models/all-MiniLM-L6-v2"
    }
  };
  const EMBEDDING_POLL_MS = 1000;
  function formatBytes(value){
    const n=Math.max(0,Number(value)||0);
    if(n>=1e9)return (n/1e9).toFixed(2)+" GB";
    if(n>=1e6)return (n/1e6).toFixed(1)+" MB";
    if(n>=1e3)return (n/1e3).toFixed(1)+" KB";
    return Math.round(n)+" B";
  }
  const tabs = {overview:"探索概览",papers:"文献列表",reading:"AI 统读",ai:"AI 调研",graph:"引文网络",log:"检索记录"};
  const btn = (a,t,v="",cls="secondary small-btn") =>
    `<button type="button" data-action="${a}" data-value="${esc(v)}" class="${cls}">${esc(t)}</button>`;
  const tabbar = (action,names,current) => `<div class="xp-tabs">${Object.entries(names).map(([k,v]) =>
    `<button type="button" data-action="${action}" data-value="${k}" aria-pressed="${current===k}">${v}</button>`).join("")}</div>`;
  // Decorative lattice inside the flexible gap, independent of paper data.
  const lattice = `<svg aria-hidden="true" viewBox="0 0 360 116" fill="none">
    <defs>
      <radialGradient id="xp-pearl" cx=".32" cy=".22" r=".8">
        <stop stop-color="white"/><stop offset=".26" stop-color="white" stop-opacity=".53"/>
        <stop offset=".78" stop-color="white" stop-opacity="0"/><stop offset="1" stop-color="white" stop-opacity=".72"/>
      </radialGradient>
      <g id="xp-atom"><circle r="12" fill="currentColor"/><circle r="12" fill="url(#xp-pearl)" stroke="white" stroke-width=".7"/></g>
      <path id="xp-bonds" d="M12 89 54 61 105 78 148 38 202 56 246 18 296 37 344 13M54 61 46 19M105 78 119 109M148 38 137 8M202 56 218 99 271 106 310 76 296 37M310 76 349 92"/>
    </defs>
    <use href="#xp-bonds" stroke="#91b7b9" stroke-width="5"/>
    <use href="#xp-bonds" stroke="white" stroke-width="2.5" y="-1"/>
    <g color="#42c5aa">
      <use href="#xp-atom" x="54" y="61"/><use href="#xp-atom" transform="translate(148 38) scale(1.32)"/>
      <use href="#xp-atom" x="218" y="99"/><use href="#xp-atom" x="296" y="37"/>
    </g>
    <g color="#a18ae2">
      <use href="#xp-atom" transform="translate(105 78) scale(1.2)"/><use href="#xp-atom" transform="translate(202 56) scale(1.5)"/>
      <use href="#xp-atom" x="310" y="76"/><use href="#xp-atom" transform="translate(46 19) scale(.72)"/>
    </g>
    <g color="#b7cbd9">
      <use href="#xp-atom" x="246" y="18"/><use href="#xp-atom" transform="translate(271 106) scale(.75)"/>
      <use href="#xp-atom" transform="translate(12 89) scale(.7)"/><use href="#xp-atom" transform="translate(119 109) scale(.55)"/>
      <use href="#xp-atom" transform="translate(137 8) scale(.6)"/><use href="#xp-atom" transform="translate(344 13) scale(.8)"/>
      <use href="#xp-atom" transform="translate(349 92) scale(.6)"/>
    </g>
  </svg>`;
  const empty = msg => `<div class="xp-muted">${esc(msg)}</div>`;
  const date = s => esc(String(s||"").replace("T"," ").slice(0,16));
  const meta = p => [p.year,abstractStatus(p,data.abstract_job),p.citations!=null ? `引用 ${p.citations}` : "",p.oa?"开放获取":"",p.saved?"已入库":"",p.zotero?"已关联 Zotero":"",p.new?"新增":""].filter(Boolean).map(esc).join(" · ");
  const model = () => btn("settings","模型 API · "+(data.model||"前往设置"));
  const SORT_FIELDS={original:"原始排名",score:"检索相关性",impact_factor:"影响因子",year:"年份",citations:"被引次数",ai_score:"AI 评分",agent_tier:"智能体分级"};
  const AGENT_TIER_ORDER={high:4,medium:3,uncertain:2,irrelevant:1};
  const JOB_KIND_LABELS={title:"标题翻译",abstract:"摘要翻译"};
  const JOB_STATUS_LABELS={running:"进行中",done:"已完成",partial:"部分完成",failed:"失败",cancelled:"已取消",interrupted:"已中断"};
  const TERMINAL_JOB_STATUS=new Set(["done","partial","failed","cancelled","interrupted"]);
  const TRANSLATION_POLL_MS=1500;
  function sortValue(p,field){
    if(!p)return null;
    if(field==="impact_factor"){
      if(p.impact_factor==null||p.impact_factor==="")return null;
      const v=Number(p.impact_factor);
      return Number.isFinite(v)?v:null;
    }
    if(field==="year"){
      const v=Number(p.year);
      return Number.isFinite(v)&&v>0?v:null;
    }
    if(field==="citations"){
      if(p.citations==null||p.citations==="")return null;
      const v=Number(p.citations);
      return Number.isFinite(v)?v:null;
    }
    if(field==="ai_score"){
      if(p.ai_score==null||p.ai_score==="")return null;
      const v=Number(p.ai_score);
      return Number.isFinite(v)?v:null;
    }
    if(field==="agent_tier"){
      const v=AGENT_TIER_ORDER[p.agent_tier];
      return v!=null?v:null;
    }
    const v=Number(p.score);
    return Number.isFinite(v)?v:null;
  }
  function comparePapers(a,b,field,dir){
    const av=sortValue(a.p,field), bv=sortValue(b.p,field);
    if(av==null && bv==null)return a.i-b.i;
    if(av==null)return 1;
    if(bv==null)return -1;
    if(av===bv)return a.i-b.i;
    const diff=av-bv;
    return (dir==="asc"?diff:-diff)||a.i-b.i;
  }
  function normalizeSortRules(rules){
    if(typeof rules==="string"){
      try{rules=JSON.parse(rules);}catch{rules=[];}
    }
    if(!Array.isArray(rules))rules=[];
    const out=[],seen=new Set();
    for(const raw of rules){
      const field=typeof raw==="string"?raw:raw?.field;
      if(!field||!Object.prototype.hasOwnProperty.call(SORT_FIELDS,field)||seen.has(field))continue;
      seen.add(field);
      const rawDir=typeof raw==="object"?raw.dir:"";
      out.push({field,dir:field==="original"?(rawDir==="desc"?"desc":"asc"):(rawDir==="asc"?"asc":"desc")});
    }
    const fields=out.filter(rule=>rule.field!=="original");
    if(fields.length)return fields;
    return [out.find(rule=>rule.field==="original")||{field:"original",dir:"asc"}];
  }
  function comparePapersMulti(a,b,rules){
    for(const {field,dir} of normalizeSortRules(rules)){
      if(field==="original"){
        const base=a.i-b.i;
        return dir==="desc"?-base:base;
      }
      const av=sortValue(a.p,field), bv=sortValue(b.p,field);
      if(av==null&&bv==null)continue;
      if(av==null)return 1;
      if(bv==null)return -1;
      if(av===bv)continue;
      const diff=dir==="asc"?av-bv:bv-av;
      if(diff)return diff;
    }
    return a.i-b.i;
  }
  function stepDisplayIndex(list,active,delta){
    if(!list?.length)return null;
    const pos=list.findIndex(x=>x.i===active);
    const nextPos=pos===-1?(delta>0?0:list.length-1):Math.min(list.length-1,Math.max(0,pos+delta));
    return list[nextPos].i;
  }
  function identityWarning(p){
    return typeof p?.identity_warning==="string"?p.identity_warning.trim():"";
  }
  function isOpenAireDescription(p){
    return typeof p?.abstract_source==="string"&&p.abstract_source.startsWith("OpenAIRE");
  }
  function abstractErrorList(p){
    return Array.isArray(p?.abstract_errors)?p.abstract_errors.map(x=>String(x??"").trim()).filter(Boolean):[];
  }
  function abstractErrorKind(errors){
    const list=(Array.isArray(errors)?errors:[errors]).map(x=>String(x??"").trim()).filter(Boolean);
    const text=list.join(" ");
    if(/缺少\s*(?:有效\s*)?DOI/i.test(text))return "no_doi";
    if(/撤稿/.test(text))return "retracted";
    if(/HTTP\s*(?:401|403)\b/i.test(text))return "denied";
    if(/限流|429|too many requests/i.test(text))return "rate_limit";
    if(/未找到|未提供|没有可核实|not found|HTTP\s*404/i.test(text))return "not_found";
    if(/请求失败|连接失败|响应无效|暂不可用|超时|网络|连接|HTTP\s*(?:4\d\d|5\d\d)/i.test(text))return "network";
    return "failed";
  }
  function abstractStatus(p, job){
    if(hasAbstract(p)){
      if(p.abstract_zh)return isOpenAireDescription(p)?"已译文献描述":"已译摘要";
      return isOpenAireDescription(p)?"仅有文献描述":"有摘要";
    }
    if(identityWarning(p))return "身份待核验";
    const hasDoi=Boolean(String(p?.doi||"").trim());
    if(job?.running&&hasDoi&&(!job.keys||job.keys.includes(p.key)))return "补查中";
    if(!hasDoi)return "无 DOI，无法补查";
    const errors=abstractErrorList(p);
    if(errors.length){
      const kind=abstractErrorKind(errors);
      if(kind==="denied")return "来源拒绝访问";
      if(kind==="rate_limit")return "补查受限流";
      if(kind==="network")return "补查网络失败";
      if(kind==="not_found")return "未获取到摘要";
      if(kind==="retracted")return "已撤稿，未补查";
      if(kind==="no_doi")return "无 DOI，无法补查";
      return "补查失败";
    }
    if(p?.abstract_date)return "已补查，未获取";
    return "未补查";
  }
  function abstractStatusDetail(p, job){
    if(hasAbstract(p)){
      return isOpenAireDescription(p)?"来源为 OpenAIRE 文献描述，未经出版社页面核验。":"";
    }
    const status=abstractStatus(p,job);
    if(status==="身份待核验")return "该候选身份待核验，暂不建议补查摘要；请更新检索后重试。";
    if(status==="补查中")return "本版正在按 DOI 补查摘要，完成后会自动刷新。";
    if(status==="来源拒绝访问")return "来源拒绝了自动请求，可点击 DOI 查看出版社页面。";
    if(status==="无 DOI，无法补查")return "缺少有效 DOI，无法按 DOI 精确补查。";
    if(status==="补查受限流")return "补查被来源限流，未获取到摘要，可稍后重试。";
    if(status==="补查网络失败")return "网络或来源服务暂不可用，未获取到摘要，可稍后重试。";
    if(status==="未获取到摘要")return "已查询可用来源，但未找到可核实的摘要。";
    if(status==="已撤稿，未补查")return "来源标记该文献已撤稿，未补查摘要。";
    if(status==="已补查，未获取")return "已尝试补查，但尚未获取到可核实摘要。";
    if(status==="补查失败")return "补查未成功，可稍后重试。";
    if(status==="未补查")return "尚未按 DOI 补查摘要，可点击补查按钮尝试获取。";
    return "";
  }
  function isTitleOnlyAgentBasis(p){
    const basis=String(p?.agent_basis||"").trim().toLowerCase();
    return basis==="仅标题"||basis==="title"||basis==="title_only"||basis==="title-only";
  }
  function needsAgentRejudge(p){
    return isTitleOnlyAgentBasis(p)&&hasAbstract(p);
  }
  function staleAgentCount(papers){
    return (Array.isArray(papers)?papers:[]).filter(needsAgentRejudge).length;
  }
  function abstractStatusCounts(papers, job){
    const out={checking:0,untried:0,failed:0,notFound:0,noDoi:0,retracted:0,identity:0,staleAgent:0};
    for(const p of Array.isArray(papers)?papers:[]){
      const status=abstractStatus(p,job);
      if(hasAbstract(p)){/* available */}
      else if(status==="补查中")out.checking++;
      else if(status==="未补查")out.untried++;
      else if(status==="补查失败"||status==="补查受限流"||status==="补查网络失败"||status==="来源拒绝访问")out.failed++;
      else if(status==="未获取到摘要"||status==="已补查，未获取")out.notFound++;
      else if(status==="无 DOI，无法补查")out.noDoi++;
      else if(status==="已撤稿，未补查")out.retracted++;
      else if(status==="身份待核验")out.identity++;
      if(needsAgentRejudge(p))out.staleAgent++;
    }
    return out;
  }
  function paperYear(p){
    const v=Number(p?.year);
    return Number.isFinite(v)&&v>0?v:0;
  }
  function isConferencePaper(p){
    const type=String(p?.type||"").toLowerCase();
    if(/(proceedings|conference|congress|symposium|workshop|meeting)/.test(type))return true;
    const journal=String(p?.journal||"").toLowerCase();
    return /(conference|congress|symposium|workshop|proceedings of (?:the )?\d)/.test(journal);
  }
  let data={}, id=0, version=0, mode="keyword", tab="overview", active=0, filter="", busy=false, timer;
  const selected=new Set();
  const listFields=["term","journal","rank","scu","flags","sort","sortDir","min","abstractFilter","minIF","yearFrom","yearTo","excludeConf","authorFilter"];
  const paperViews=new Map();
  let detailClosed=false, route=null, historyItems=[], historyRequest=0, refreshSeq=0, lastOpened=null;
  let listPage=1, listPageSize=50;
  let translationJobs=new Map(), translationOrder=[], translationPollTimer=null, translationPolling=false;
  let translationGeneration=0, translationPollFailures=0, translationDetailSig=new Map(), translationPending=new Set();
  const translationStarting=new Set();
  let incrementalSeq=0, incrementalLoading=false;
  const compactMedia=matchMedia("(max-width:1100px)");
  const sidePreference="daily.explorer.historyCollapsed";
  function setSide(visible, persist=false){
    $("rail").hidden=!visible;
    const backdrop=$("railBackdrop");
    if(backdrop)backdrop.hidden=!visible||!compactMedia.matches;
    const count=historyItems.filter(x=>!x.archived).length;
    const suffix=count?` (${count})`:"";
    $("toggle").textContent=(visible?"收起历史":"探索历史")+suffix;
    $("toggle").setAttribute("aria-expanded",String(visible));
    if(persist&&!compactMedia.matches){
      try{localStorage.setItem(sidePreference,visible?"0":"1");}catch{}
    }
  }
  function updateToolbarNav(){
    const back=$("back"), crumb=$("crumb");
    if(!back||!crumb)return;
    if(id&&data.item){
      back.hidden=false;
      back.dataset.action="showHistory";
      back.dataset.value="";
      back.textContent="← 历史与新建";
      const title=data.item.name||data.item.query||"当前探索";
      crumb.innerHTML=`<b>${esc(title)}</b>${data.version?` · v${Number(data.version)}`:""}`;
      crumb.hidden=false;
      lastOpened={id:Number(data.item.id),name:title,version:Number(data.version)||0,tab};
    }else if(lastOpened&&historyItems.some(x=>x.id===lastOpened.id&&!x.archived)){
      back.hidden=false;
      back.dataset.action="resumeLast";
      back.dataset.value=String(lastOpened.id);
      back.textContent="← 返回上次探索";
      crumb.innerHTML=`<span>上次：<b>${esc(lastOpened.name)}</b></span>`;
      crumb.hidden=false;
    }else{
      back.hidden=true;
      crumb.hidden=true;
      crumb.textContent="";
    }
  }
  function defaultSide(){
    let collapsed=false;
    try{collapsed=localStorage.getItem(sidePreference)==="1";}catch{}
    setSide(!compactMedia.matches&&!collapsed);
  }
  function shell(){
    root.innerHTML=`<div class="xp-toolbar" id="xp-toolbar">
      <button type="button" class="secondary" id="xp-toggle" aria-controls="xp-rail">探索历史</button>
      <button type="button" class="secondary xp-back-btn" id="xp-back" data-action="showHistory" hidden>← 返回</button>
      <button type="button" id="xp-new" data-action="home" class="xp-new-btn" title="新建探索（Ctrl+Alt+N）" aria-keyshortcuts="Control+Alt+N">＋ 新建探索</button>
      <span class="xp-shortcut xp-meta">Ctrl+Alt+N</span>
      <span class="xp-crumb" id="xp-crumb" hidden></span>
      <span class="xp-fill"></span><button type="button" class="secondary" id="xp-jobsToggle" aria-controls="xp-translationDock" hidden>翻译任务</button><span id="xp-model"></span></div>
      <div id="xp-notice" role="status"></div>
      <div id="xp-railBackdrop" class="xp-rail-backdrop" hidden></div>
      <div class="xp-workspace">
        <aside id="xp-rail" aria-label="探索历史">
          <div class="xp-rail-head"><strong>探索历史</strong><span class="xp-meta" id="xp-historyCount"></span><button type="button" class="xp-rail-close" id="xp-railClose" aria-label="关闭历史列表">×</button></div>
          <input id="xp-find" type="search" aria-label="搜索探索记录" placeholder="名称或检索内容">
          <select id="xp-filter" aria-label="筛选历史"><option value="">全部活动记录</option><option value="starred">已置顶</option><option value="interval">持续追踪</option>
            ${Object.entries(modes).map(([k,v])=>`<option value="${k}">${v}</option>`).join("")}
            <option value="archived">已归档</option></select>
          <div id="xp-history"></div>
        </aside>
        <div id="xp-content"></div>
      </div>
      <div id="xp-translationDock" class="xp-taskdock" role="region" aria-label="翻译任务进度" aria-live="polite" tabindex="-1" hidden></div>
      <dialog class="xp-dialog" id="xp-modal"></dialog>`;
    $("jobsToggle").onclick=()=>{dockOpen=!dockOpen;renderTaskDock();};
    $("toggle").onclick=()=>setSide($("rail").hidden,true);
    $("railClose").onclick=()=>setSide(false);
    $("railBackdrop").onclick=()=>setSide(false);
    $("filter").onchange=e=>{filter=e.target.value;historyList();};
    $("find").oninput=historyList;
    defaultSide();
    compactMedia.addEventListener("change",defaultSide);
  }
  async function refreshHistory(items){
    const seq=++historyRequest;
    const gen=translationGeneration;
    try{
      const payload=items?{items}:await API.get(endpoint);
      if(seq!==historyRequest)return;
      historyItems=payload.items;
      historyList();
      renderTaskDock();
      if(!items&&gen===translationGeneration&&Array.isArray(payload.translation_jobs)){
        mergeJobsFromResponse(payload.translation_jobs,{history:true,gen});
      }
    }catch{
      if(seq===historyRequest)$("history").innerHTML="历史记录加载失败 "+btn("retryHistory","重试");
    }
  }
  const viewKey=()=>data.item && data.item.id+":"+data.version;
  function fieldValue(el){
    if(!el)return "";
    return el.type==="checkbox"?(el.checked?"1":""):el.value;
  }
  function setFieldValue(el,value){
    if(!el)return;
    if(el.type==="checkbox"){el.checked=value==="1"||value===true;return;}
    el.value=value??"";
    if(el.tagName==="SELECT"&&el.selectedIndex===-1)el.selectedIndex=0;
  }
  function rememberPapers(){
    if(!$("list")||!data.item)return;
    const fields=Object.fromEntries(listFields.map(k=>[k,fieldValue($(k))]));
    const prev=paperViews.get(viewKey())||{};
    // open() already points to the destination tab while the previous list is still mounted.
    paperViews.set(viewKey(),{...prev,fields,sortRules:sortRulesFromDom(),active,top:$("list").scrollTop,panel:$("panel").scrollTop,
      selected:new Set(selected),detailClosed,pageY:window.scrollY});
  }
  function announce(page){
    updateToolbarNav();
    root.dispatchEvent(new CustomEvent("explorer:tab",{bubbles:true,detail:{page,id:Number(id)||0,version:Number(data.version)||0}}));
  }
  let question="",draft=null,scopeCtrl=null;
  let adaptive=emptyAdaptive();
  let adaptivePlanSeq=0,authorSeq=0;
  let syncState=null, syncTimer=null, syncSeq=0;
  const SYNC_POLL_MS=1500, SYNC_TIMEOUT_MS=15000;
  let embeddingSeq=0, embeddingTimer=null, embeddingStatus=null;
  const post=(action,body={})=>API.post(endpoint,{action,...body});
  function stopEmbeddingPoll(){
    clearTimeout(embeddingTimer);
    embeddingTimer=null;
  }
  function embeddingActive(){
    return ["running","cancelling"].includes(embeddingStatus?.download?.status);
  }
  function renderEmbeddingMeta(){
    const model=$("embeddingModel").value, info=EMBEDDING_MODELS[model];
    if(!info)return;
    $("embeddingMeta").innerHTML=`<div class="xp-embedding-facts">
        <span>下载大小 <b>${esc(formatBytes(info.bytes))}</b></span>
        <span>服务端保存位置 <code>${esc(info.directory)}</code></span></div>
      <div class="xp-meta">来源 <a href="${esc(info.sourceUrl)}" target="_blank" rel="noopener noreferrer">Hugging Face · ${esc(info.repo)} ↗</a></div>`;
  }
  function renderEmbeddingState(){
    const panel=$("embeddingPanel");
    if(!panel)return;
    const model=$("embeddingModel").value;
    const state=embeddingStatus?.model===model?embeddingStatus:null;
    const d=state?.download, legacy=state&&!d;
    const status=d?.status||"idle", active=embeddingActive();
    const ready=Boolean(state?.files_ready), personal=ready&&state.files_verified===false;
    const deps=Boolean(state?.dependencies_ready);
    Object.assign(panel.dataset,{model,status,filesReady:String(ready),dependenciesReady:String(deps),
      hasContract:state?String(!legacy):""});
    const files=$("embeddingFilesState"), libraries=$("embeddingDepsState");
    const fileStates={running:"下载中",cancelling:"正在取消",failed:"下载失败",cancelled:"已取消"};
    files.textContent="模型文件 · "+(!d?"未检查":fileStates[status]||
      (personal?"已找到本地版本":ready?"已校验就绪":"尚未就绪"));
    libraries.textContent="运行依赖 · "+(!d?"未检查":deps?"已安装":"未安装");
    files.dataset.ready=String(ready);
    libraries.dataset.ready=String(deps);
    $("embeddingInstallBox").hidden=!d||deps||!state.install_command;
    $("embeddingInstall").textContent=state?.install_command||"";
    const download=$("embeddingDownload"), cancel=$("embeddingCancel");
    const conflict=status==="failed"&&d?.retryable===false;
    download.disabled=Boolean(legacy||active||ready||conflict);
    download.textContent=conflict?"请先处理文件冲突":legacy?"当前服务不支持模型下载":ready?"已有模型文件":
      ({running:"正在下载…",cancelling:"正在取消…",failed:"重试下载",cancelled:"重新下载"}[status]||"下载模型文件");
    cancel.hidden=!active;
    cancel.disabled=status==="cancelling";
    const progress=$("embeddingProgress"), text=$("embeddingProgressText");
    progress.hidden=!(active||status==="completed");
    text.textContent="";
    if(!progress.hidden){
      const total=Number(state.total_bytes)||EMBEDDING_MODELS[model].bytes;
      const done=status==="completed"?total:Math.min(total,Math.max(0,Number(d.downloaded_bytes)||0));
      progress.max=total;
      progress.value=done;
      text.textContent=`${formatBytes(done)} / ${formatBytes(total)} · ${(100*done/total).toFixed(1)}%`+
        (d.file?" · "+d.file:"");
    }
    const error=$("embeddingDownloadError");
    error.hidden=status!=="failed";
    error.textContent=d?.error||"";
    let note="选择模型后可直接下载，已有模型可点「检查本地模型」。下载不会安装依赖或开启探索语义排序。";
    if(legacy)note="当前服务版本较旧，请重启服务后再下载。";
    else if(active)note=status==="cancelling"?"正在取消下载…":"模型下载到运行 PaperNexus 的电脑，可稍后点「检查本地模型」查看进度。";
    else if(conflict)note="本地文件已保留。处理后点「检查本地模型」，也可继续使用基础排序。";
    else if(status==="failed")note="下载未完成，可重试或继续使用基础排序。";
    else if(status==="cancelled")note="已取消下载，可重新下载。";
    else if(state?.available)note=personal?"已找到手动配置的模型，将保留现有文件。":"模型和运行依赖已就绪。";
    else if(state)note=(state.reason||"模型尚未就绪")+"，可使用基础排序。";
    if(model==="all-MiniLM-L6-v2")note+=" MiniLM 就绪后，新刊速览会自动用于本地预选。";
    $("embeddingStatus").textContent=note;
  }
  function scheduleEmbeddingPoll(seq){
    if(seq!==embeddingSeq||embeddingTimer)return;
    embeddingTimer=setTimeout(()=>{
      embeddingTimer=null;
      if(seq===embeddingSeq&&!root.hidden&&$("embeddingPanel")&&!$("screenOptions").hidden)
        updateEmbedding("poll");
    },EMBEDDING_POLL_MS);
  }
  async function updateEmbedding(action="check"){
    const model=$("embeddingModel")?.value;
    if(!model)return;
    const seq=++embeddingSeq;
    stopEmbeddingPoll();
    const valid=()=>seq===embeddingSeq&&$("embeddingModel")?.value===model&&$("embeddingPanel");
    const write=action==="downloadEmbedding"||action==="cancelEmbedding";
    if(action!=="poll"){
      $("embeddingDownload").disabled=true;
      $("embeddingCancel").disabled=true;
      $("embeddingStatus").textContent=write?"正在提交请求…":"正在检查本地模型…";
    }
    try{
      const result=write?await post(action,{model}):
        await API.get(endpoint+"?embedding_status=1&model="+encodeURIComponent(model));
      if(!valid())return;
      if(result.model!==model)throw Error("模型状态不匹配，请刷新后重试");
      embeddingStatus=result;
      renderEmbeddingState();
      if(embeddingActive())scheduleEmbeddingPoll(seq);
    }catch(e){
      if(!valid())return;
      renderEmbeddingState();
      const msg=e.message||"无法获取模型状态";
      $("embeddingStatus").textContent=msg+"。点击「检查本地模型」重新获取进度。";
      if(action==="downloadEmbedding"&&!embeddingActive())$("embeddingDownload").textContent="重试下载";
      if(action!=="poll")notice(msg,true);
    }
  }
  async function copyEmbeddingInstall(){
    const code=$("embeddingInstall"); if(!code)return;
    const text=code.textContent||"";
    try{
      await navigator.clipboard.writeText(text);
      const b=$("embeddingCopyInstall"); if(b)b.textContent="已复制";
    }catch{
      try{
        const range=document.createRange(); range.selectNodeContents(code);
        const selection=window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
      }catch{}
      notice("已选中安装命令，请按 Ctrl+C 复制");
    }
  }
  function normalizeJob(raw){
    if(!raw||typeof raw!=="object"||!raw.job_id)return null;
    return {job_id:String(raw.job_id),id:Number(raw.id),version:Number(raw.version),
      kind:raw.kind==="abstract"?"abstract":"title",status:String(raw.status||"running"),
      total:Number(raw.total)||0,completed:Number(raw.completed)||0,failed:Number(raw.failed)||0,
      skipped:Number(raw.skipped)||0,error:String(raw.error||"")};
  }
  function jobSignature(job){
    return [job.status,job.total,job.completed,job.failed,job.skipped,job.error].join("|");
  }
  function upsertJob(raw){
    const job=normalizeJob(raw);
    if(!job)return null;
    translationJobs.set(job.job_id,job);
    if(!translationOrder.includes(job.job_id))translationOrder.unshift(job.job_id);
    return job;
  }
  function mergeJobList(list,{replaceOrder=false}={}){
    if(!Array.isArray(list))return [];
    const jobs=list.map(normalizeJob).filter(Boolean);
    for(const job of jobs){
      translationJobs.set(job.job_id,job);
      if(!translationOrder.includes(job.job_id))translationOrder.unshift(job.job_id);
    }
    if(replaceOrder){
      const listed=new Set(jobs.map(job=>job.job_id));
      translationOrder=[...listed];
      for(const [jid,job] of [...translationJobs]){
        if(!listed.has(jid)){translationJobs.delete(jid);translationDetailSig.delete(jid);}
      }
    }
    return jobs;
  }
  function activeTranslationJobs(){
    return [...translationJobs.values()].filter(job=>job.id===id&&job.version===data.version);
  }
  function syncDetailJobSignatures(jobs){
    if(!id||!data.item)return;
    for(const job of jobs||[]){
      if(job.id===data.item.id&&job.version===data.version){
        translationDetailSig.set(job.job_id,jobSignature(job));
      }
    }
  }
  function needsActiveDetailRefresh(){
    if(!id||!data.item)return false;
    return activeTranslationJobs().some(job=>translationDetailSig.get(job.job_id)!==jobSignature(job));
  }
  function mergeJobsFromResponse(list,{history=false,gen}={}){
    if(gen!=null&&gen!==translationGeneration)return;
    const jobs=mergeJobList(list,{replaceOrder:history});
    if(!history)syncDetailJobSignatures(jobs);
    if(jobs.some(job=>job.status==="running"))scheduleTranslationPoll(0);
    renderTaskDock();
    if(id&&data.item)checkActiveTranslationJobs();
  }
  function applyJob(raw){
    const job=upsertJob(raw);
    if(!job)return null;
    renderTaskDock();
    if(job.status==="running")scheduleTranslationPoll(0);
    if(job.id===id&&job.version===data.version&&job.status!=="running")checkActiveTranslationJobs();
    return job;
  }
  function scheduleTranslationPoll(ms=TRANSLATION_POLL_MS){
    if(translationPollTimer||translationPolling)return;
    translationPollTimer=setTimeout(()=>{
      translationPollTimer=null;
      pollTranslationJobs();
    },Math.max(0,ms));
  }
  async function pollTranslationJobs(){
    if(translationPolling)return;
    translationPolling=true;
    const gen=translationGeneration;
    try{
      const next=await API.get(endpoint+"?translation_jobs=1");
      if(gen!==translationGeneration)return;
      translationPollFailures=0;
      mergeJobsFromResponse(next?.translation_jobs,{history:true,gen});
    }catch(e){
      if(gen===translationGeneration)translationPollFailures++;
    }finally{
      translationPolling=false;
      const running=[...translationJobs.values()].some(job=>job.status==="running");
      if(!root.hidden&&(running||needsActiveDetailRefresh())){
        const delay=translationPollFailures
          ?Math.min(5000,TRANSLATION_POLL_MS*(translationPollFailures+1))
          :TRANSLATION_POLL_MS;
        scheduleTranslationPoll(delay);
      }
    }
  }
  function checkActiveTranslationJobs(){
    if(!id||!data.item)return;
    for(const job of activeTranslationJobs()){
      if(translationDetailSig.get(job.job_id)!==jobSignature(job)){
        refreshActiveTranslation();
        break;
      }
    }
  }
  async function refreshActiveTranslation(){
    if(!id||!data.item||busy||incrementalLoading||root.hidden)return;
    const targetId=id, targetVersion=data.version;
    const seq=++incrementalSeq;
    const gen=translationGeneration;
    const sigs=new Map(activeTranslationJobs().map(job=>[job.job_id,jobSignature(job)]));
    incrementalLoading=true;
    try{
      const next=await API.get(endpoint+`?id=${targetId}${targetVersion?"&version="+targetVersion:""}`);
      if(seq!==incrementalSeq||id!==targetId||data.version!==targetVersion)return;
      if(!next||next.version!==targetVersion||next.item?.id!==data.item?.id)return;
      applyIncrementalDetail(next,gen,sigs);
    }catch(e){
      // Keep the job signature stale so the next poll retries without blocking navigation.
    }finally{
      incrementalLoading=false;
    }
  }
  function applyIncrementalDetail(next,gen,sigs){
    const oldPapers=data.papers||[];
    const newPapers=Array.isArray(next.papers)?next.papers:[];
    const sameOrder=oldPapers.length===newPapers.length&&oldPapers.every((p,i)=>newPapers[i]?.key===p.key);
    if(!sameOrder)return;
    const changedKeys=new Set();
    const fields=["title","title_zh","title_model","title_time","abstract","abstract_zh","abstract_model","abstract_zh_date",
      "abstract_source","abstract_url","abstract_date","abstract_errors","saved","zotero","zotero_key","article_id",
      "ai_score","ai_reason","summary_zh","difference","model","basis","evaluated_at","agent_tier","agent_basis",
      "agent_reason","agent_evidence","agent_error","agent_verified","score","reason","type","journal","year","citations",
      "impact_factor","cas_zone","cas_top","jcr","scu_grade","identity_warning"];
    for(let i=0;i<newPapers.length;i++){
      const old=oldPapers[i], fresh=newPapers[i];
      for(const field of fields){
        if(JSON.stringify(old[field])!==JSON.stringify(fresh[field])){changedKeys.add(fresh.key);break;}
      }
    }
    const prevKeys=tab==="papers"&&$("list")?matches().map(x=>x.p.key).join("|"):"";
    data.papers=newPapers;
    if(gen===translationGeneration&&Array.isArray(next.translation_jobs)){
      mergeJobsFromResponse(next.translation_jobs,{gen});
    }else{
      for(const [jid,sig] of sigs){
        const job=translationJobs.get(jid);
        if(job&&jobSignature(job)===sig)translationDetailSig.set(jid,sig);
      }
    }
    if(!changedKeys.size){renderTaskDock();return;}
    renderAbstractStatus();
    if(tab==="papers"&&$("list")){
      const afterKeys=matches().map(x=>x.p.key).join("|");
      if(afterKeys!==prevKeys){
        const top=$("list").scrollTop, panelTop=$("panel").scrollTop;
        renderList({preserveFocus:true});
        $("list").scrollTop=top;
        if(!detailClosed&&$("panel"))$("panel").scrollTop=panelTop;
      }else{
        patchVisiblePapers(changedKeys);
      }
    }else if(tab==="overview"&&$("body")){
      patchVisiblePapers(changedKeys);
    }
    renderTaskDock();
  }
  function patchVisiblePapers(changedKeys){
    if(!changedKeys.size)return;
    root.querySelectorAll(".xp-item[data-index]").forEach(el=>{
      const idx=Number(el.dataset.index);
      const p=data.papers[idx];
      if(!p||!changedKeys.has(p.key))return;
      const zh=el.querySelector(".xp-zh-slot");
      if(zh)zh.innerHTML=translatedTitle(p);
      const journal=el.querySelector(".xp-rowJournal");
      if(journal)journal.innerHTML=journalLine(p);
      const metaSlot=el.querySelector(".xp-rowMeta");
      if(metaSlot)metaSlot.innerHTML=rowMeta(p);
      const summary=el.querySelector(".xp-rowSummary");
      if(summary)summary.innerHTML=rowSummaryHtml(p);
    });
    const p=data.papers[active];
    const panelEl=$("panel");
    if(detailClosed||!p||!changedKeys.has(p.key)||!panelEl||panelEl.hidden)return;
    const focusInside=panelEl.contains(document.activeElement)?document.activeElement:null;
    const focusButton=focusInside?.closest?.("[data-action]");
    const focusAction=focusButton?.dataset?.action||"";
    const focusValue=focusButton?.dataset?.value||"";
    const titleSlot=$("panelTitleZh");
    if(titleSlot)titleSlot.innerHTML=translatedTitle(p);
    const metaSlot=$("panelMeta");
    if(metaSlot)metaSlot.innerHTML=`${esc(p.authors)}<br>${meta(p)}`;
    const identitySlot=$("panelIdentity");
    if(identitySlot)identitySlot.innerHTML=identityWarningHtml(p);
    const actions=$("panelActions");
    if(actions)actions.innerHTML=panelActionsHtml(p);
    const summary=$("panelSummary");
    if(summary)summary.innerHTML=panelSummaryHtml(p);
    const abstract=$("panelAbstract");
    if(abstract)abstract.innerHTML=abstractView(p);
    if(focusInside&&!document.contains(focusInside)){
      const again=focusAction
        ?Array.from(panelEl.querySelectorAll("[data-action]")).find(b=>b.dataset.action===focusAction&&b.dataset.value===focusValue)
        :null;
      (again||panelEl).focus?.({preventScroll:true});
    }
  }
  async function startTranslationAction(a){
    const kind=a==="translateAbstract"||a==="translateAbstractOne"?"abstract":"title";
    const single=a==="translateOne"||a==="translateAbstractOne";
    const key=`${id}:${data.version}:${kind}`;
    if(translationStarting.has(key)){notice("正在启动翻译任务…");return;}
    translationStarting.add(key);
    try{
      const feedback=await startTranslation(kind,single);
      if(feedback && !feedback.startsWith("已开始"))notice(feedback);
    }catch(e){
      notice(e.message,true);
    }finally{
      translationStarting.delete(key);
    }
  }
  async function controlTranslation(a,v){
    const job=translationJobs.get(String(v));
    if(!job||translationPending.has(job.job_id))return;
    translationPending.add(job.job_id);
    renderTaskDock();
    translationGeneration++;
    try{
      const res=await post(a,{id:job.id,version:job.version,job_id:job.job_id});
      translationGeneration++;
      if(!res?.ok||!res.job)throw Error(res?.error||"任务操作失败");
      const next=applyJob(res.job);
      if(a==="retryTranslation"&&next&&next.job_id!==job.job_id){
        translationJobs.delete(job.job_id);
        translationOrder=translationOrder.filter(id=>id!==job.job_id);
        translationDetailSig.delete(job.job_id);
        renderTaskDock();
      }
      notice("");
    }catch(e){
      notice(e.message,true);
    }finally{
      translationPending.delete(job.job_id);
      renderTaskDock();
      if([...translationJobs.values()].some(j=>j.status==="running")||needsActiveDetailRefresh()){
        scheduleTranslationPoll(TRANSLATION_POLL_MS);
      }
    }
  }
  function taskJobLabel(job){
    const item=historyItems.find(x=>Number(x.id)===job.id);
    const name=item?.name||item?.query||`探索 #${job.id}`;
    return `${name} · 版本 ${job.version}`;
  }
  function taskJobProgress(job){
    const parts=[`成功 ${job.completed}/${job.total}`];
    if(job.failed)parts.push(`失败 ${job.failed}`);
    if(job.skipped)parts.push(`跳过 ${job.skipped}`);
    if(job.status==="running")parts.push(`已处理 ${Math.min(job.total,job.completed+job.failed+job.skipped)}/${job.total}`);
    return parts.join(" · ");
  }
  function visibleTaskJobs(){
    const seenScopes=new Set();
    const jobs=[];
    for(const job of translationOrder.map(id=>translationJobs.get(id)).filter(Boolean)){
      const scope=`${job.id}:${job.version}:${job.kind}`;
      if(seenScopes.has(scope))continue;
      seenScopes.add(scope);
      jobs.push(job);
    }
    if(!jobs.length)return [];
    const activeIds=new Set(activeTranslationJobs().map(job=>job.job_id));
    const shown=[];
    for(const job of jobs){
      if(job.status==="running"&&shown.length<4&&!shown.includes(job))shown.push(job);
    }
    let terminals=0;
    for(const job of jobs){
      if(job.status==="running")continue;
      if(shown.includes(job))continue;
      if(activeIds.has(job.job_id)||terminals<2){
        shown.push(job);
        if(!activeIds.has(job.job_id))terminals++;
      }
      if(shown.length>=6)break;
    }
    return shown.slice(0,6);
  }
  let taskDockSig="", dockOpen=false;
  function renderTaskDock(){
    const dock=$("translationDock");
    if(!dock)return;
    const jobs=visibleTaskJobs();
    const live=new Map([...translationJobs.values()].filter(j=>j.status==="running").map(j=>[j.id,j]));
    for(const node of root.querySelectorAll("[data-history-job]")){
      const job=live.get(Number(node.dataset.historyJob));
      node.hidden=!job;
      node.textContent=job?`${JOB_KIND_LABELS[job.kind]} ${job.completed+job.failed+job.skipped}/${job.total}`:"";
    }
    const toggle=$("jobsToggle");
    const running=[...translationJobs.values()].filter(j=>j.status==="running");
    toggle.hidden=!jobs.length;
    toggle.textContent=running.length
      ? "翻译中 · "+running.reduce((n,j)=>n+j.completed+j.skipped+j.failed,0)+" / "+running.reduce((n,j)=>n+j.total,0)
      : "翻译任务"+(jobs.some(j=>j.failed||j.status==="interrupted")?" · 待处理":"");
    toggle.setAttribute("aria-expanded",String(dockOpen&&!!jobs.length));
    if(!jobs.length||!dockOpen){
      if(!dock.hidden){dock.hidden=true;dock.innerHTML="";}
      taskDockSig="";
      return;
    }
    const sig=jobs.map(job=>[job.job_id,job.status,job.total,job.completed,job.failed,job.skipped,job.error,
      job.id,job.version,job.kind,translationPending.has(job.job_id)?1:0,taskJobLabel(job)].join(":")).join("||");
    dock.hidden=false;
    if(sig===taskDockSig)return;
    const active=document.activeElement;
    const inside=dock.contains(active)?active:null;
    const focusAction=inside?.dataset?.action||"";
    const focusJob=inside?.dataset?.value||"";
    taskDockSig=sig;
    dock.innerHTML=`<div class="xp-taskdock-inner">
      <div class="xp-taskdock-head"><strong>翻译任务</strong><span class="xp-fill xp-meta">切换探索后仍会继续</span><button type="button" class="secondary small-btn" data-action="hideJobs">收起</button></div>
      <div class="xp-tasklist">${jobs.map(job=>{
        const pending=translationPending.has(job.job_id);
        const processed=Math.min(job.total,job.completed+job.failed+job.skipped);
        const running=job.status==="running";
        return `<div class="xp-task ${esc(job.status)}" data-job-id="${esc(job.job_id)}">
          <div class="xp-task-main">
            <div class="xp-task-line"><b class="xp-task-kind">${esc(JOB_KIND_LABELS[job.kind]||job.kind)}</b>
              <span class="xp-task-name">${esc(taskJobLabel(job))}</span>
              <span class="xp-task-status">${esc(JOB_STATUS_LABELS[job.status]||job.status)}</span></div>
            <div class="xp-task-progress"><progress value="${processed}" max="${Math.max(1,job.total)}" aria-label="${esc(JOB_KIND_LABELS[job.kind]||job.kind)}进度"></progress>
              <span class="xp-meta">${esc(taskJobProgress(job))}</span></div>
            ${job.error?`<div class="xp-task-error" title="${esc(job.error)}">${esc(job.error)}</div>`:""}
          </div>
          <div class="xp-task-actions">
            <button type="button" class="secondary small-btn" data-action="openJob" data-value="${esc(job.job_id)}" ${pending?"disabled":""}>查看</button>
            ${running
              ?`<button type="button" class="secondary small-btn" data-action="cancelTranslation" data-value="${esc(job.job_id)}" ${pending?"disabled":""}>${pending?"处理中…":"取消"}</button>`
              :job.status==="done"?"":`<button type="button" class="secondary small-btn" data-action="retryTranslation" data-value="${esc(job.job_id)}" ${pending?"disabled":""}>${pending?"处理中…":"重试"}</button>`}
          </div></div>`;
      }).join("")}</div></div>`;
    if(inside&&!document.contains(inside)){
      const again=Array.from(dock.querySelectorAll("[data-action]"))
        .find(b=>b.dataset.action===focusAction&&b.dataset.value===focusJob);
      if(again)again.focus({preventScroll:true});
      else dock.focus?.({preventScroll:true});
    }
  }
  function modalOpen(){
    return Boolean(document.querySelector("dialog[open]"))||Boolean($("modal")?.open)
      ||Boolean(document.querySelector("#articleDrawer:not([hidden]), #drawerOverlay:not([hidden])"));
  }
  function isTypingTarget(target){
    return Boolean(target?.closest?.("input,textarea,select,[contenteditable='true'],[contenteditable='']"));
  }
  function isInteractiveTarget(target){
    return Boolean(target?.closest?.("input,textarea,select,button,a,summary,[contenteditable],[role=button]"));
  }
  function toggleSelection(key,force){
    if(!key)return;
    const on=force===undefined?!selected.has(key):Boolean(force);
    if(on)selected.add(key);else selected.delete(key);
    const idx=data.papers.findIndex(p=>p.key===key);
    if(idx!==-1&&$("list")){
      const box=$("list").querySelector(`[data-check="${idx}"]`);
      if(box)box.checked=on;
      const rowEl=$("list").querySelector(`.xp-item[data-index="${idx}"]`);
      if(rowEl)rowEl.setAttribute("aria-selected",on?"true":"false");
    }
    updateCount();
  }
  function updateCount(){
    if($("count"))$("count").textContent=`匹配 ${matches().length} 篇 · 共选 ${selected.size} 篇`;
  }
  function closeDetail(){
    detailClosed=true;
    const panelEl=$("panel");
    const hadFocus=Boolean(panelEl&&panelEl.contains(document.activeElement));
    if(panelEl){panelEl.hidden=true;panelEl.innerHTML="";}
    if(hadFocus)$("list")?.focus?.({preventScroll:true});
  }
  function activatePaper(idx,{open=true,focusList=false,scrollPanel=false}={}){
    if(!data.papers[idx])return;
    active=idx;
    if(open)detailClosed=false;
    const listEl=$("list");
    if(listEl){
      listEl.querySelectorAll(".xp-item[data-index]").forEach(el=>{
        const on=Number(el.dataset.index)===active;
        el.classList.toggle("active",on);
        el.setAttribute("aria-current",on?"true":"false");
      });
      listEl.querySelector(`.xp-item[data-index="${active}"]`)?.scrollIntoView({block:"nearest"});
    }
    const panelEl=$("panel");
    if(panelEl){
      if(open){panelEl.hidden=false;panel();}
      else if(!detailClosed){panel();}
    }
    if(focusList)listEl?.focus?.({preventScroll:true});
    if(scrollPanel&&listEl&&panelEl&&listEl.offsetTop!==panelEl.offsetTop)panelEl.scrollIntoView({block:"start"});
  }
  function openPaperDetail(idx){
    if(!data.papers[idx])return;
    if(tab!=="papers"){
      active=idx;detailClosed=false;tab="papers";
      renderTab();
      reveal(idx);
      $("list")?.focus?.({preventScroll:true});
      return;
    }
    activatePaper(idx,{open:true,focusList:true,scrollPanel:true});
  }
  function moveActive(delta){
    if(tab!=="papers"||!$("list"))return;
    const list=matches();
    const next=stepDisplayIndex(list,active,delta);
    if(next==null)return;
    active=next;
    const listEl=$("list");
    if(!listEl.querySelector(`.xp-item[data-index="${active}"]`)){
      renderList({followActive:true});
    }else{
      listEl.querySelectorAll(".xp-item[data-index]").forEach(el=>{
        const on=Number(el.dataset.index)===active;
        el.classList.toggle("active",on);
        el.setAttribute("aria-current",on?"true":"false");
      });
      if(!detailClosed&&$("panel")){ $("panel").hidden=false; panel(); }
    }
    listEl.querySelector(`.xp-item[data-index="${active}"]`)?.scrollIntoView({block:"nearest"});
  }
  function stopSyncPoll(){
    clearTimeout(syncTimer);
    syncTimer=null;
    if(syncState)syncState.polling=false;
  }
  function notice(text,err=false) {
    $("notice").className=text?(err?"xp-warning":"xp-busy"):"";
    $("notice").textContent=text;
  }
  async function task(fn,msg="正在加载…") {
    if (busy) return;
    busy=true;
    clearTimeout(timer);
    if(msg)notice(msg);
    try {
      const feedback=await fn();
      if(msg||feedback) notice(feedback||"");
    } catch(e) { notice(e.message,true); }
    finally {
      busy=false;
      if(route)queueMicrotask(load);
      if (data.reading?.running || data.abstract_job?.running || (id?[data.item]:data.items||[]).some(x=>x?.status==="running")) {
        timer=setTimeout(()=>{if(!root.hidden) task(()=>refresh(true),"");},3000);
      }
    }
  }
  async function refresh(poll=false) {
    const seq=++refreshSeq;
    const reqId=id, reqVersion=version;
    const gen=translationGeneration;
    incrementalSeq++;
    const next=await API.get(endpoint+(reqId?`?id=${reqId}${reqVersion?"&version="+reqVersion:""}`:""));
    if(seq!==refreshSeq||reqId!==id)return;
    if(reqId&&version&&reqVersion&&reqVersion!==version)return;
    if(poll && id && next.version===data.version && next.item.id===data.item?.id &&
       next.item.status===data.item.status && (next.item.status==="running" || next.reading?.running || data.reading?.running || next.abstract_job?.running || data.abstract_job?.running)){
      data=next;
      if(gen===translationGeneration&&Array.isArray(next.translation_jobs)){
        mergeJobsFromResponse(next.translation_jobs,{gen});
      }
      renderRunStatus();
      renderAbstractStatus();
      if(tab==="reading"&&$("readProgress"))updateReading();
      if(tab==="papers" && $("list")) redrawPapers();
      return;
    }
    rememberPapers();
    const changed=next.version!==data.version || next.item?.id!==data.item?.id;
    const nextKey=next.item&&next.version?next.item.id+":"+next.version:"";
    const prevState=nextKey?paperViews.get(nextKey):null;
    if(changed){
      question="";
      selected.clear();
      listPage=1;
      if(prevState?.selected)for(const key of prevState.selected)selected.add(key);
      active=Number.isInteger(prevState?.active)?prevState.active:0;
      detailClosed=Boolean(prevState?.detailClosed);
      readScope=null;readFocus=null;minAI="";readState={};
    }
    data=next;
    if(changed && id && tab==="reading" && paperViews.has(viewKey()))setReadScope();
    $("model").innerHTML=model();
    if(id){
      detail();
      refreshHistory();
    }else{
      refreshHistory(data.items);
      if(!poll||!$("search"))home();
    }
    if(gen===translationGeneration&&Array.isArray(next.translation_jobs)){
      mergeJobsFromResponse(next.translation_jobs,{history:!reqId,gen});
    }else{
      renderTaskDock();
    }
  }
  function load() {
    if (!$("content")) shell();
    if(busy)return;
    const requested=route;
    route=null;
    task(async()=>{
      if(!requested)return refresh();
      const {page,target,hit,returning,targetVersion,seedQuery}=requested;
      if(seedQuery){
        mode="similar";
        await open(0);
        if($("query")){$("query").value=seedQuery;$("query").focus();}
        return;
      }
      if(page==="home")return open(0);
      if(hit){
        await open(hit.id,hit.version,"papers");
        reveal(hit.rank-1);
        return;
      }
      if(target&&targetVersion!==undefined){
        await open(target,targetVersion,page||"papers");
        return;
      }
      if(id && (!target||target===id) && data.papers?.length){
        if(returning)await refresh();
        await action("tab",page);
        root.scrollIntoView({block:"start"});
        return;
      }
      let next=target;
      if(!next){
        const history=await API.get(endpoint);
        const recent=history.items.filter(x=>!x.archived&&x.count>0)
          .sort((a,b)=>String(b.updated).localeCompare(String(a.updated))||b.id-a.id);
        next=recent[0]?.id;
      }
      if(!next){
        await open(0);
        return "还没有可用的探索结果，请先创建探索。";
      }
      await open(next,0,page);
    });
  }
  function navigate(page,target,hit,extra={}){
    route={page,target:Number(target)||0,hit,returning:root.hidden,...extra};
    showView("explorer");
  }
  function openRoute(raw){
    const m=/^explorer\/(\d+)(?:\/v(\d+))?(?:\/(overview|papers|reading|ai))?$/.exec(String(raw||""));
    if(!m)return navigate("home");
    return navigate(m[3]||"papers",Number(m[1]),null,{targetVersion:Number(m[2]||0)});
  }
  function openSimilar(seedQuery){
    return navigate("home",0,null,{seedQuery:String(seedQuery||"").trim()});
  }
  async function open(n,v=0,page="overview") {
    const prev=[id,version,tab];
    const nextId=Number(n);
    stopEmbeddingPoll();
    embeddingSeq++;
    if(nextId!==id){stopSyncPoll();syncState=null;}
    id=nextId; version=Number(v); tab=page;
    try { await refresh(); }
    catch(e) { [id,version,tab]=prev; throw e; }

    if(compactMedia.matches)setSide(false);
    const saved=paperViews.get(viewKey());
    if(saved&&Number.isFinite(saved.pageY))window.scrollTo({top:saved.pageY,left:0});
    else root.scrollIntoView({block:"start"});
  }
  function home() {
    stopEmbeddingPoll();
    embeddingSeq++;
    embeddingStatus=null;
    $("content").innerHTML=`<header class="view-head row"><div class="xp-fill"><h2>你想研究什么？</h2>
      <p class="lede">从研究问题或一篇论文出发。每次探索单独保存，选中的文献才加入文献库。</p></div></header>
      <form class="xp-box" id="xp-search">
        <div id="xp-modes"></div>
        <div class="xp-query-wrap">
          <textarea aria-label="检索内容" aria-describedby="xp-exampleHelp" id="xp-query" rows="3" maxlength="3000" placeholder=" " required></textarea>
          <button type="button" id="xp-example" class="xp-example" tabindex="-1" title="点击填入示例"></button>
        </div>
        <div class="xp-example-tools">
          <span id="xp-exampleHelp" class="xp-meta"></span>
          <button type="button" class="link-btn" id="xp-copyExample">复制示例</button>
          <span id="xp-exampleStatus" role="status" class="xp-meta"></span>
        </div>
        <p class="xp-meta" id="xp-sentence" hidden>用中文描述需求。可直接按作者检索（免模型），或勾选智能体模式后先生成可编辑计划、核对后再确认。普通提交会调用 ${esc(data.model||"当前模型")} 生成英文检索式和筛选条件，可能产生费用。默认不设篇数硬上限，按暂停点分批拉取，可随时继续或停止。</p>
        <div class="xp-group" id="xp-seed"><input class="xp-fill" id="xp-focus" maxlength="1000" placeholder="想重点比较什么？可填英文关键词">
          <label>从 PDF 提取 DOI<input style="width:180px" type="file" accept=".pdf" id="xp-pdf"></label></div>
        <label id="xp-use"><input type="checkbox" id="xp-auto"> 使用当前模型提取英文检索词，会将问题发送至所选 API</label>
        <div id="xp-scope"></div>
        <div class="xp-group"><label>年份 <input id="xp-start" type="number" min="1000" max="2100" placeholder="起始"></label>
          至 <input aria-label="截止年份" id="xp-end" type="number" min="1000" max="2100" placeholder="截止">
          <span class="xp-year-presets" role="group" aria-label="年份快捷预设">
            <button type="button" class="secondary small-btn" data-year-preset="3">近3年</button>
            <button type="button" class="secondary small-btn" data-year-preset="5">近5年</button>
            <button type="button" class="secondary small-btn" data-year-preset="">不限</button>
          </span>
          <label title="不限年份时优先拉取近 5 年高相关文献并在排序中提高近期权重，同时保留经典文献">排序偏好
            <select id="xp-preferRecent" aria-label="检索排序偏好">
              <option value="recent" selected>优先新文献（兼顾经典）</option>
              <option value="relevance">综合相关</option>
            </select>
          </label>
          <select id="xp-type" aria-label="文献类型"><option value="">所有类型</option><option value="article">研究论文</option><option value="review">综述</option></select>
          <label>检索篇数
            <select id="xp-limitMode" aria-label="检索篇数">
              <option value="0" selected>不限（自动分页续拉）</option>
              <option value="200">最多 200 篇</option>
              <option value="500">最多 500 篇</option>
              <option value="1000">最多 1000 篇</option>
              <option value="custom">自定义</option>
            </select>
          </label>
          <input id="xp-limit" type="number" min="1" value="500" aria-label="自定义篇数" hidden>
          <label id="xp-pauseWrap" title="达到自动暂停点后保留结果并提示继续拉取下一批，避免大词无休止刷请求">暂停点
            <select id="xp-pauseEvery" aria-label="自动暂停点">
              <option value="500" selected>每 500 篇 / 2 分钟</option>
              <option value="200">每 200 篇 / 2 分钟</option>
              <option value="1000">每 1000 篇 / 3 分钟</option>
              <option value="0">不自动暂停（手动停止）</option>
            </select>
          </label>
          <input type="checkbox" id="xp-deep" hidden>
          <label id="xp-agentWrap" hidden title="可选，仅一句话找文献模式；最多 3 轮检索并额外调用模型"><input type="checkbox" id="xp-agent"> 智能体模式（额外调用模型，可能收费）</label>
          <span class="xp-fill"></span><button type="submit" id="xp-submit">开始探索 →</button></div>
        <p class="xp-meta" id="xp-deepHint"></p>
        <p class="xp-meta" id="xp-agentHint" hidden>智能体在共享调用预算内自动进行多轮检索、摘要补查、小批判读与引文扩展；预算用尽或达到上限即停止并保留已判读结果，未判读文献单独统计。会向当前模型发送研究需求、候选论文题名和可用摘要，可能产生额外费用；不读取全文，不自动保存到文献库，也不支持自动追踪更新。</p>
        <p id="xp-screenUpgrade" class="xp-warning" hidden>当前服务仍在使用旧版初筛。重启网页服务并刷新页面后，才能使用完整候选列表和本地向量排序。</p>
        <div id="xp-screenOptions" class="xp-screen-options" hidden>
          <strong>初筛增强</strong> <span class="xp-meta">两项均可关闭，基础排序始终可用。</span>
          <div class="xp-group"><label><input type="checkbox" id="xp-localEmbedding"> 本地 Embedding 排序</label>
          <select id="xp-embeddingModel" aria-label="本地向量模型">
            ${Object.entries(EMBEDDING_MODELS).map(([value,info])=>`<option value="${esc(value)}">${esc(info.label)} · ${esc(info.note)} · 约 ${esc(formatBytes(info.bytes))}</option>`).join("")}
          </select>
          <button type="button" class="secondary small-btn" id="xp-embeddingCheck">检查本地模型</button>
          <button type="button" class="secondary small-btn" id="xp-embeddingClear">清理向量缓存</button></div>
          <div id="xp-embeddingStatus" role="status" class="xp-meta"></div>
          <div id="xp-embeddingPanel" class="xp-embedding-panel" data-model="">
            <div id="xp-embeddingMeta" class="xp-embedding-meta"></div>
            <div class="xp-embedding-states">
              <span id="xp-embeddingFilesState" class="xp-embedding-state">模型文件：未检查</span>
              <span id="xp-embeddingDepsState" class="xp-embedding-state">运行依赖：未检查</span>
            </div>
            <div id="xp-embeddingInstallBox" class="xp-embedding-install" hidden>
              <div class="xp-meta">请在运行 PaperNexus 的 Python 环境中安装依赖，完成后重新检查。</div>
              <div class="xp-group"><code id="xp-embeddingInstall" class="xp-embedding-command"></code><button type="button" class="secondary small-btn" id="xp-embeddingCopyInstall">复制命令</button></div>
            </div>
            <div class="xp-group xp-embedding-actions">
              <button type="button" class="secondary small-btn" id="xp-embeddingDownload">下载模型文件</button>
              <button type="button" class="secondary small-btn" id="xp-embeddingCancel" hidden>取消下载</button>
              <span id="xp-embeddingProgressText" class="xp-meta" role="status"></span>
            </div>
            <progress id="xp-embeddingProgress" aria-label="模型下载进度" class="xp-embedding-progress" value="0" max="1" hidden></progress>
            <div id="xp-embeddingDownloadError" class="xp-warning" role="alert" hidden></div>
          </div>
          <div class="xp-group"><label><input type="checkbox" id="xp-semantic"> OpenAlex 语义检索</label>
          <span id="xp-semanticHint" class="xp-meta"></span></div>
        </div>
        <div id="xp-adaptivePanels" class="xp-adaptive-panels"></div>
        <details><summary>数据来源与命名</summary><div class="xp-group">
        <label><input name="source" type="checkbox" value="openalex" checked> OpenAlex</label>
        <label><input name="source" type="checkbox" value="crossref" checked> Crossref</label>
        <label title="${data.scopus_available?"已检测到 Elsevier Key，Scopus 服务端对论文摘要建索引，检索直接返回完整摘要":"配置 Elsevier API Key 后可用（全局设置 → Elsevier 摘要 API）"}"><input name="source" type="checkbox" value="scopus" ${data.scopus_available?"checked":""}> Scopus${data.scopus_available?"（含摘要索引）":"（需 Elsevier Key）"}</label>
        <label><input name="source" type="checkbox" value="s2"> Semantic Scholar</label>
        <label><input name="source" type="checkbox" value="pubmed"> PubMed</label>
        <label><input name="source" type="checkbox" value="europepmc"> Europe PMC</label>
        <label><input name="source" type="checkbox" value="arxiv"> arXiv</label>
        <input class="xp-fill" id="xp-name" maxlength="180" placeholder="探索名称（可选）"></div></details>
        <p class="xp-meta" id="xp-similarHint" hidden></p>
      </form>
      <section id="xp-resume" aria-label="继续探索"></section>`;
    scopeCtrl=ExploreScope.mount($("scope"));
    $("limitMode").onchange=syncDeep;
    $("pauseEvery").onchange=syncDeep;
    $("deep").onchange=syncDeep;
    $("agent").onchange=()=>{
      if(mode==="sentence"&&!$("agent").checked&&adaptive.plan){
        adaptive.plan=null;adaptive.planForQuery="";adaptive.staleNote=false;
      }
      syncAgent();renderAdaptive();
    };
    root.querySelectorAll("[data-year-preset]").forEach(btn=>{
      btn.onclick=()=>{
        const span=Number(btn.dataset.yearPreset||0);
        const nowY=new Date().getFullYear();
        $("start").value=span>0?String(nowY-span+1):"";
        $("end").value="";
      };
    });
    root.querySelectorAll("input[name=source]").forEach(el=>{el.onchange=updateSourceHint;});
    $("embeddingModel").onchange=()=>{
      embeddingSeq++;
      stopEmbeddingPoll();
      embeddingStatus=null;
      renderEmbeddingMeta();
      renderEmbeddingState();
      $("embeddingCopyInstall").textContent="复制命令";
      if($("localEmbedding").checked)updateEmbedding();
    };
    $("embeddingCheck").onclick=()=>updateEmbedding();
    $("embeddingDownload").onclick=()=>updateEmbedding("downloadEmbedding");
    $("embeddingCancel").onclick=()=>updateEmbedding("cancelEmbedding");
    $("embeddingCopyInstall").onclick=()=>copyEmbeddingInstall();
    $("localEmbedding").onchange=()=>{
      if($("localEmbedding").checked)updateEmbedding();
    };
    $("embeddingClear").onclick=()=>task(async()=>{
      if(confirm("清理本机全部探索向量缓存？不会删除论文、模型或探索历史。")){
        const res=await post("clearEmbeddingCache");
        if($("embeddingStatus"))$("embeddingStatus").textContent=res.message;
      }
    });
    if(draft){
      $("localEmbedding").checked=Boolean(draft.local_embedding);
      if(draft.embedding_model)$("embeddingModel").value=draft.embedding_model;
      $("semantic").checked=Boolean(draft.openalex_semantic);
      for(const [name,value] of Object.entries(draft.fields)) $(name).value=value;
      root.querySelectorAll("input[name=source]").forEach(el=>{el.checked=draft.sources.includes(el.value);});
      if(draft.deep!==undefined)$("deep").checked=Boolean(draft.deep);
      if(draft.agent!==undefined)$("agent").checked=Boolean(draft.agent);
      scopeCtrl.restore(draft.scope);
      draft=null;
    }
    if(adaptive.plan&&adaptive.planForQuery!==($("query")?.value.trim()||""))adaptive=emptyAdaptive();
    renderEmbeddingMeta();
    renderEmbeddingState();
    syncDeep();
    switchMode(mode);

    const query=$("query");
    query.oninput=()=>{if(mode==="sentence")resetAdaptiveForQueryChange();};
    function fillExample(){
      if(query.value)return;
      query.value=examples[mode];
      query.focus();
      query.setSelectionRange(query.value.length,query.value.length);
      query.dispatchEvent(new Event("input",{bubbles:true}));
    }
    $("example").onclick=fillExample;
    query.onkeydown=e=>{
      if(e.key!=="Tab"||e.shiftKey||e.ctrlKey||e.metaKey||e.altKey||e.isComposing||query.value)return;
      e.preventDefault();
      fillExample();
    };
    $("copyExample").onclick=async()=>{
      const status=$("exampleStatus"), text=examples[mode];
      try{
        await navigator.clipboard.writeText(text);
        if(text===examples[mode])status.textContent="已复制";
      }catch{
        if(text!==examples[mode])return;
        status.textContent="请手动复制："+text;
        const range=document.createRange();
        range.setStart(status.firstChild,status.textContent.length-text.length);
        range.setEnd(status.firstChild,status.textContent.length);
        const selection=window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
      }
    };
    $("search").onsubmit=e=>{
      e.preventDefault();
      task(async()=>{
        const val=k=>$(k).value.trim();
        const sources=[...root.querySelectorAll("input[name=source]:checked")].map(x=>x.value);
        const authorSelected=mode==="sentence"&&Boolean(adaptive.author);
        if((!sources.length&&!authorSelected) || (!val("query")&&!authorSelected)) throw Error("请输入检索内容并至少选择一个来源。");
        const oldSources=["openalex","crossref","s2"];
        if(!authorSelected&&mode==="similar"&&!sources.some(x=>oldSources.includes(x))) throw Error("请至少选择 OpenAlex、Crossref 或 Semantic Scholar 中的一项来识别种子论文。");
        const modeVal=val("limitMode");
        let limit=0;
        if(modeVal==="custom"){
          limit=Number(val("limit"));
          if(!Number.isInteger(limit)||limit<1) throw Error("自定义篇数需为大于 0 的整数。");
        }else{
          limit=Number(modeVal)||0;
        }
        const pause_every=Number(val("pauseEvery")||0);
        const pause_seconds=pause_every===0?0:(pause_every>=1000?180:120);
        const deep=limit===0||limit>200;
        const journal_scope=scopeCtrl.value();
        if(!authorSelected && journal_scope && sources.every(x=>x==="arxiv")) throw Error("仅检索 arXiv 时请清除期刊范围，或选择其他来源。");
        const prefer_recent=val("preferRecent")==="recent";
        const queryText=val("query");
        const base={mode,sources,name:val("name"),query:queryText,focus:mode==="similar"?val("focus"):"",
          year_from:Number(val("start")),year_to:Number(val("end")),type:val("type"),limit,pause_every,pause_seconds,deep,prefer_recent,
          use_ai:mode==="research"&&$("auto").checked,...(journal_scope?{journal_scope}:{})};
        if(mode==="sentence"&&adaptive.author){
          const author=adaptive.author;
          let plan=null;
          if(adaptive.plan){collectPlanFromDom();plan=normalizePlan(adaptive.plan);}
          const rawRole=plan?.role||adaptive.authorRole||"any";
          const role=["any","first","corresponding"].includes(rawRole)?rawRole:"any";
          const body={...base,sources:["openalex"],agent:false,author_id:String(author.id||""),author_name:author.name||adaptive.authorQuery.trim(),author_role:role};
          if(Array.isArray(author.author_ids)&&author.author_ids.length>1)body.author_ids=author.author_ids;
          if(plan){
            body.year_from=plan.year_from;
            body.year_to=plan.year_to;
            body.type=plan.type;
            body.limit=plan.limit;
            body.deep=body.limit===0||body.limit>200;
          }
          const institution=adaptive.authorInstitution.trim();
          if(institution)body.author_institution=institution;
          const result=await post("create",body);
          adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
          await open(result.id,0,"papers");
          return;
        }
        const agent=mode==="sentence"&&$("agent").checked;
        if(mode==="sentence"&&agent){
          if(!adaptive.plan||adaptive.planForQuery!==queryText){
            const preview=await generatePlanPreview(queryText);
            if(!preview)return "";
            return "已生成可编辑计划，请核对修改后点击「确认并开始探索」。";
          }
          collectPlanFromDom();
          const plan=normalizePlan(adaptive.plan);
          if(!plan.queries.length&&!plan.author_name)throw Error("请至少保留一条英文检索式。");
          if(!isPureAuthorPlan(plan)&&!hasMeaningfulCriteria(plan))throw Error("主题探索至少需要一条有效的研究判据（如研究设计、主要结果或主要贡献）；仅按作者检索时可留空判据。请添加判据或重新生成计划。");
          if(plan.year_from&&plan.year_to&&plan.year_from>plan.year_to)throw Error("起始年份不能晚于截止年份。");
          if(plan.author_name&&!adaptive.author)throw Error("计划中提到作者，请先在上方选择候选作者，或清空计划中的作者姓名后按主题检索。");
          const result=await post("create",{...base,agent:true,adaptive_plan:plan,local_embedding:Boolean(data.prescreen_available&&$("localEmbedding").checked),embedding_model:$("embeddingModel").value,openalex_semantic:Boolean(data.prescreen_available&&$("semantic").checked&&sources.includes("openalex"))});
          adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
          await open(result.id,0,"papers");
          return;
        }
        const result=await post("create",{...base,agent});
        adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
        await open(result.id,0,mode==="sentence"?"papers":"overview");
      },"正在创建探索…");
    };
    $("pdf").onchange=e=>{
      const file=e.target.files[0];
      if(file) task(async()=>{
        if(file.size>15*1024*1024)throw Error("请选择 15 MiB 以内的 PDF。");
        const raw=await new Promise((resolve,reject)=>{
          const reader=new FileReader();
          reader.onload=()=>resolve(reader.result.split(",")[1]);
          reader.onerror=()=>reject(Error("读取 PDF 失败"));
          reader.readAsDataURL(file);
        });
        $("query").value=(await post("pdf",{data:raw})).doi;
        return "请核对提取出的 DOI 再开始探索。";
      },"正在提取 DOI…");
    };
    historyList();
    announce("home");
  }
  function syncDeep(){
    const modeEl=$("limitMode"), limitEl=$("limit"), pauseEl=$("pauseEvery"), hintEl=$("deepHint");
    if(!modeEl||!limitEl)return;
    const isCustom=modeEl.value==="custom";
    limitEl.hidden=!isCustom;
    limitEl.required=isCustom;
    const pause=Number(pauseEl?.value||0);
    if(hintEl){
      hintEl.textContent=modeEl.value==="0"
        ?(pause>0
          ?`不设篇数硬上限：自动游标分页拉取，每满 ${pause} 篇或到达时长后暂停，可一键继续拉取下一批或随时停止。仅拉取元数据，不自动消耗 AI 费用。`
          :"不设篇数硬上限且不自动暂停：持续游标分页直到来源耗尽，过程中可随时点击「停止并保留结果」。仅拉取元数据，不自动消耗 AI 费用。")
        :"多源自动分页拉满所选篇数，达到后如来源仍有更多文献，仍可一键继续拉取。";
    }
  }
  function updateSubmitLabel(){
    if(!$("submit"))return;
    if(mode==="sentence"){
      if(adaptive.author){$("submit").textContent="确认并开始作者检索 →";return;}
      if($("agent")?.checked){
        const queryText=$("query")?.value.trim()||"";
        const ready=Boolean(adaptive.plan&&adaptive.planForQuery===queryText);
        $("submit").textContent=ready?"确认并开始智能检索 →":"生成计划并预览 →";
        return;
      }
      $("submit").textContent="生成英文检索式并筛选 →";
      return;
    }
    $("submit").textContent="开始探索 →";
  }
  function syncAgent(){
    const enabled=mode==="sentence" && $("agent").checked;
    $("agentHint").hidden=!enabled;
    syncScreenOptions();
    $("sentence").hidden=mode!=="sentence" || enabled;
    $("deepHint").hidden=enabled;
    updateSubmitLabel();
  }
  function updateSourceHint(){
    syncScreenOptions();
    const hint=$("similarHint");
    if(!hint)return;
    const checked=[...root.querySelectorAll("input[name=source]:checked")].map(x=>x.value);
    const oldSources=["openalex","crossref","s2"];
    const missing=mode==="similar"&&!checked.some(x=>oldSources.includes(x));
    hint.hidden=mode!=="similar";
    hint.className=missing?"xp-warning":"xp-meta";
    hint.textContent=missing
      ?"请勾选 OpenAlex、Crossref 或 Semantic Scholar 中的至少一项来识别种子论文。"
      :"种子论文由 OpenAlex、Crossref 或 Semantic Scholar 识别。其他来源可补充检索。";
  }
  function switchMode(value) {
    mode=value;
    if(mode!=="sentence"){adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;}
    $("modes").innerHTML=tabbar("mode",modes,mode);
    $("example").textContent="例如："+examples[mode];
    $("exampleHelp").textContent=(mode==="similar"?"可输入 DOI、链接或完整论文标题。":"")+"输入框为空时，按 Tab 或点击示例填入";
    $("exampleStatus").textContent="";
    $("sentence").hidden=mode!=="sentence";
    $("seed").hidden=mode!=="similar";
    $("use").hidden=mode!=="research";
    if(mode!=="sentence" && $("agent"))$("agent").checked=false;
    if($("agentWrap"))$("agentWrap").hidden=mode!=="sentence";
    syncAgent();
    updateSourceHint();
    renderAdaptive();
  }
  function emptyAdaptive(){
    return {plan:null,planForQuery:"",staleNote:false,author:null,authorRole:"any",authorInstitution:"",
      authorQuery:"",authorResults:[],authorSearched:false,authorLoading:false,authorError:"",authorQueryFilled:false};
  }
  function splitTerms(value){
    if(Array.isArray(value))return value.map(x=>String(x??"").trim()).filter(Boolean);
    return String(value??"").split(/[,，、;；\n]+/).map(x=>x.trim()).filter(Boolean);
  }
  function normalizeCriteria(list){
    if(!Array.isArray(list))return [];
    return list.map(c=>{
      const kind=["must","prefer","exclude"].includes(c?.kind)?c.kind:"must";
      return {label:String(c?.label??"").trim(),kind,terms:splitTerms(c?.terms)};
    }).filter(c=>c.label||c.terms.length);
  }
  function hasMeaningfulCriteria(plan){
    const list=Array.isArray(plan?.criteria)?plan.criteria:[];
    return list.some(c=>String(c?.label??"").trim()||splitTerms(c?.terms).length>0);
  }
  function isPureAuthorPlan(plan){
    return Boolean(String(plan?.author_name??"").trim())&&!(Array.isArray(plan?.queries)?plan.queries.length:0)&&!(Array.isArray(plan?.concepts)?plan.concepts.length:0);
  }
  function institutionMatches(affiliations,wanted){
    const target=String(wanted??"").trim().toLowerCase();
    if(!target)return false;
    const tokens=target.split(/\s+/).filter(Boolean);
    return (Array.isArray(affiliations)?affiliations:[]).some(a=>{
      const text=String(a??"").toLowerCase();
      return text.includes(target)||(tokens.length>0&&tokens.every(t=>text.includes(t)));
    });
  }
  function prioritizeAffiliations(affiliations,wanted){
    const score=a=>Number(institutionMatches([a],wanted));
    return [...affiliations].sort((a,b)=>score(b)-score(a));
  }
  function normalizePlan(raw){
    const src=raw&&typeof raw==="object"?raw:{};
    const out={...src};
    out.queries=Array.isArray(src.queries)?src.queries.map(q=>String(q??"").trim()).filter(Boolean):[];
    out.criteria=normalizeCriteria(src.criteria);
    out.exclude=splitTerms(src.exclude);
    out.hard_exclude=splitTerms(src.hard_exclude);
    out.concepts=Array.isArray(src.concepts)?src.concepts.map(g=>({label:String(g?.label??""),terms:splitTerms(g?.terms)})):[];
    out.year_from=Number(src.year_from)||0;
    out.year_to=Number(src.year_to)||0;
    out.type=["article","review"].includes(src.type)?src.type:"";
    out.cas=Array.isArray(src.cas)?src.cas.map(x=>String(x).trim()).filter(x=>["1","2","3","4"].includes(x)):[];
    out.jcr=Array.isArray(src.jcr)?src.jcr.map(x=>String(x).trim().toUpperCase()).filter(x=>["Q1","Q2","Q3","Q4"].includes(x)):[];
    out.scu=Array.isArray(src.scu)?src.scu.map(x=>String(x).trim().toUpperCase()).filter(x=>["A","A-","B","C","D","E"].includes(x)):[];
    out.top=Boolean(src.top);
    out.limit=Number(src.limit)||0;
    out.note=String(src.note??"");
    out.author_name=String(src.author_name??"").trim();
    out.institution=String(src.institution??"").trim();
    out.role=["any","first","corresponding"].includes(src.role)?src.role:"any";
    return out;
  }
  function resetAdaptiveForQueryChange(){
    adaptivePlanSeq++;authorSeq++;
    const had=Boolean(adaptive.plan||adaptive.author||adaptive.authorResults.length||adaptive.authorQuery||adaptive.authorSearched||adaptive.authorLoading||adaptive.authorQueryFilled);
    adaptive=emptyAdaptive();
    if(had){adaptive.staleNote=true;renderAdaptive();}
    else updateSubmitLabel();
  }
  function collectPlanFromDom(){
    const host=$("adaptivePanels");
    if(!host||!adaptive.plan)return;
    const plan=normalizePlan(adaptive.plan);
    const field=k=>host.querySelector(`[data-plan-field="${k}"]`);
    const read=k=>{const el=field(k);if(!el)return undefined;return el.type==="checkbox"?el.checked:el.value;};
    const yearFrom=read("year_from");if(yearFrom!==undefined)plan.year_from=Number(yearFrom)||0;
    const yearTo=read("year_to");if(yearTo!==undefined)plan.year_to=Number(yearTo)||0;
    const type=read("type");if(type!==undefined)plan.type=["article","review"].includes(type)?type:"";
    const limit=read("limit");if(limit!==undefined)plan.limit=Math.max(0,Math.min(1000,Number(limit)||0));
    const top=read("top");if(top!==undefined)plan.top=Boolean(top);
    const cas=read("cas");if(cas!==undefined)plan.cas=splitTerms(cas).filter(x=>["1","2","3","4"].includes(x));
    const jcr=read("jcr");if(jcr!==undefined)plan.jcr=splitTerms(jcr).map(x=>x.toUpperCase()).filter(x=>["Q1","Q2","Q3","Q4"].includes(x));
    const scu=read("scu");if(scu!==undefined)plan.scu=splitTerms(scu).map(x=>x.toUpperCase()).filter(x=>["A","A-","B","C","D","E"].includes(x));
    const exclude=read("hard_exclude");if(exclude!==undefined)plan.hard_exclude=splitTerms(exclude);
    const note=read("note");if(note!==undefined)plan.note=String(note);
    const authorName=read("author_name");if(authorName!==undefined)plan.author_name=String(authorName).trim();
    const institution=read("institution");if(institution!==undefined)plan.institution=String(institution).trim();
    const role=read("role");if(role!==undefined)plan.role=["any","first","corresponding"].includes(role)?role:"any";
    const queryRows=[...host.querySelectorAll("[data-query-row]")];
    if(queryRows.length||host.querySelector("[data-query-empty]")){
      plan.queries=queryRows.map(row=>row.querySelector("[data-query-input]")?.value.trim()||"").filter(Boolean);
    }
    const critRows=[...host.querySelectorAll("[data-crit-row]")];
    if(critRows.length||host.querySelector("[data-crit-empty]")){
      plan.criteria=critRows.map(row=>({
        label:row.querySelector("[data-crit-label]")?.value.trim()||"",
        kind:row.querySelector("[data-crit-kind]")?.value||"must",
        terms:splitTerms(row.querySelector("[data-crit-terms]")?.value||"")
      })).filter(c=>c.label||c.terms.length);
    }
    adaptive.plan=plan;
  }
  function adaptiveUiAction(a,v){
    if(a==="authorSelect"){
      const candidate=adaptive.authorResults[Number(v)];
      if(candidate){
        const ids=Array.isArray(candidate.author_ids)?candidate.author_ids.map(x=>String(x??"").trim()).filter(Boolean):[];
        const primaryId=String(candidate.id??"").trim();
        const affs=Array.isArray(candidate.affiliations)?candidate.affiliations.map(x=>String(x??"").trim()).filter(Boolean):[];
        const primaryAff=String(candidate.affiliation??"").trim();
        adaptive.author={id:primaryId,name:String(candidate.name??""),orcid:String(candidate.orcid??""),
          affiliation:primaryAff||affs[0]||"",affiliations:[...new Set([...(primaryAff?[primaryAff]:[]),...affs])],
          author_ids:[...new Set([...(primaryId?[primaryId]:[]),...ids])],works_count:Number(candidate.works_count)||0};
        const planRole=adaptive.plan?normalizePlan(adaptive.plan).role:"";
        const role=planRole||adaptive.authorRole||"any";
        adaptive.authorRole=["any","first","corresponding"].includes(role)?role:"any";
        if(adaptive.plan){
          const plan=normalizePlan(adaptive.plan);
          if(!plan.author_name)plan.author_name=adaptive.author.name;
          if(!plan.institution&&adaptive.author.affiliation)plan.institution=adaptive.author.affiliation;
          plan.role=adaptive.authorRole;
          adaptive.plan=plan;
        }
        adaptive.authorQuery=adaptive.author.name||adaptive.authorQuery;
        adaptive.staleNote=false;
        const queryEl=$("query");
        if(queryEl&&!queryEl.value.trim()&&adaptive.author.name){
          queryEl.value=adaptive.author.name;
          adaptive.authorQueryFilled=true;
        }
      }
      renderAdaptive();
      return;
    }
    if(a==="authorClear"){
      authorSeq++;
      const filled=adaptive.authorQueryFilled;
      const oldName=adaptive.author?.name||"";
      adaptive.author=null;adaptive.authorLoading=false;adaptive.authorQueryFilled=false;
      const queryEl=$("query");
      if(filled&&queryEl&&queryEl.value.trim()===oldName.trim())queryEl.value="";
      renderAdaptive();return;
    }
    if(!adaptive.plan)return;
    collectPlanFromDom();
    const plan=adaptive.plan;
    if(a==="planAddQuery"){plan.queries.push("");}
    else if(a==="planRemoveQuery"){
      const i=Number(v);
      if(plan.queries.length>1&&i>=0&&i<plan.queries.length)plan.queries.splice(i,1);
    }else if(a==="planAddCriterion"){plan.criteria.push({label:"",kind:"must",terms:[]});}
    else if(a==="planRemoveCriterion"){
      const i=Number(v);
      if(i>=0&&i<plan.criteria.length)plan.criteria.splice(i,1);
    }
    renderAdaptive();
    if(a==="planAddCriterion"){
      const rows=$("adaptivePanels")?.querySelectorAll("[data-crit-row]");
      rows?.[rows.length-1]?.querySelector("[data-crit-label]")?.focus();
    }else if(a==="planAddQuery"){
      const rows=$("adaptivePanels")?.querySelectorAll("[data-query-row]");
      rows?.[rows.length-1]?.querySelector("[data-query-input]")?.focus();
    }
  }
  async function fetchAuthors(name){
    const query=String(name??"").trim();
    const institution=String(adaptive.plan?normalizePlan(adaptive.plan).institution:"").trim();
    const seq=++authorSeq;
    adaptive.authorLoading=true;adaptive.authorError="";adaptive.authorResults=[];adaptive.authorSearched=false;
    renderAdaptive();
    try{
      const res=await post("author_lookup",{query,...(institution?{institution}:{})});
      if(seq!==authorSeq)return false;
      adaptive.authorResults=(Array.isArray(res?.authors)?res.authors:[]).map(a=>{
        const id=String(a?.id??"").trim();
        const ids=Array.isArray(a?.author_ids)?a.author_ids.map(x=>String(x??"").trim()).filter(Boolean):[];
        const primary=String(a?.affiliation??"").trim();
        const affs=Array.isArray(a?.affiliations)?a.affiliations.map(x=>String(x??"").trim()).filter(Boolean):[];
        const affiliations=[...new Set([...(primary?[primary]:[]),...affs])];
        return {
          id:String(a?.id??""),name:String(a?.name??""),orcid:String(a?.orcid??""),
          affiliation:primary||affiliations[0]||"",affiliations,
          author_ids:[...new Set([...(id?[id]:[]),...ids])],works_count:Number(a?.works_count)||0
        };
      }).filter(a=>a.id||a.name);
    }catch(e){
      if(seq!==authorSeq)return false;
      adaptive.authorError=e?.message?String(e.message):"请求失败";
    }
    adaptive.authorLoading=false;adaptive.authorSearched=true;
    renderAdaptive();
    return true;
  }
  async function generatePlanPreview(queryText){
    const seq=++adaptivePlanSeq;
    const expected=String(queryText??"").trim();
    let res;
    try{
      res=await post("adaptive_plan",{query:expected});
    }catch(e){
      if(seq!==adaptivePlanSeq)return null;
      throw e;
    }
    if(seq!==adaptivePlanSeq)return null;
    if(mode!=="sentence"||($("query")?.value.trim()||"")!==expected)return null;
    const plan=normalizePlan(res?.plan);
    if(!plan.queries.length&&!plan.author_name)throw Error("规划结果缺少检索式，请调整需求后重试。");
    if(!isPureAuthorPlan(plan)&&!hasMeaningfulCriteria(plan))throw Error("规划结果缺少有效的研究判据（需覆盖研究设计、关键结果或主要贡献等）。请调整需求后点击「重新生成计划」手动重试，系统不会自动重复调用模型。");
    authorSeq++;
    adaptive.plan=plan;adaptive.planForQuery=expected;adaptive.staleNote=false;
    adaptive.author=null;adaptive.authorRole=plan.role||"any";adaptive.authorInstitution="";
    adaptive.authorQuery=plan.author_name||"";adaptive.authorResults=[];adaptive.authorSearched=false;adaptive.authorLoading=false;adaptive.authorError="";
    adaptive.authorQueryFilled=false;
    if(mode==="sentence"&&$("agent"))$("agent").checked=true;
    syncAgent();renderAdaptive();
    if(plan.author_name)await fetchAuthors(plan.author_name);
    if(seq!==adaptivePlanSeq||mode!=="sentence"||($("query")?.value.trim()||"")!==expected)return null;
    renderAdaptive();
    return plan;
  }
  function planPanelHtml(){
    if(!adaptive.plan){
      const note=adaptive.staleNote?'<p class="xp-meta xp-adaptive-stale">检索内容已修改，原计划与作者选择已清除，请重新生成计划或查找作者。</p>':"";
      const agentOn=Boolean($("agent")?.checked);
      return `<section class="xp-box xp-adaptive xp-plan-empty" aria-label="自适应计划">
        <div class="xp-adaptive-head"><b>自适应计划</b><span class="xp-meta">先预览可编辑的研究条件与检索式，确认后才创建探索</span></div>
        ${note}
        ${adaptive.author?'<p class="xp-meta xp-author-only-note">已选择作者：确认后将按作者直接检索，仅使用作者、角色、逐篇署名机构以及年份/文献类型/篇数限制，不应用检索式、主题判据、排除词或期刊分区，也不调用模型。</p>':""}
        <div class="xp-group"><button type="button" data-action="adaptivePlan">生成可编辑计划</button>
          <span class="xp-meta">${agentOn?"调用当前模型规划判据与检索式，可能产生费用。":"点击后将开启智能体模式（额外调用模型，可能收费）。"}</span></div>
      </section>`;
    }
    const plan=normalizePlan(adaptive.plan);
    const kinds=[["must","必须满足"],["prefer","优先满足"],["exclude","排除判据（模型核验）"]];
    return `<section class="xp-box xp-adaptive xp-plan" aria-label="可编辑研究计划">
      <div class="xp-adaptive-head"><b>可编辑研究计划</b><span class="xp-meta">确认前不会创建探索；可修改判据、检索式与筛选条件</span></div>
      ${adaptive.author?'<p class="xp-meta xp-author-only-note">当前已选择作者：确认后将按作者直接检索，仅使用作者身份、作者角色、逐篇署名机构及年份/文献类型/篇数限制，不应用检索式、主题判据、排除词或期刊分区条件。</p>':""}
      <div class="xp-plan-grid">
        <label>起始年<input data-plan-field="year_from" type="number" min="1000" max="2100" value="${plan.year_from||""}"></label>
        <label>截止年<input data-plan-field="year_to" type="number" min="1000" max="2100" value="${plan.year_to||""}"></label>
        <label>文献类型<select data-plan-field="type"><option value="">所有类型</option><option value="article" ${plan.type==="article"?"selected":""}>研究论文</option><option value="review" ${plan.type==="review"?"selected":""}>综述</option></select></label>
        <label>最多篇数<input data-plan-field="limit" type="number" min="1" max="1000" value="${plan.limit||""}" placeholder="不限"></label>
        <label class="xp-plan-check"><input data-plan-field="top" type="checkbox" ${plan.top?"checked":""}> 中科院 TOP</label>
      </div>
      <div class="xp-plan-grid">
        <label>中科院分区<input data-plan-field="cas" value="${esc(plan.cas.join(","))}" placeholder="如 1,2"></label>
        <label>JCR 分区<input data-plan-field="jcr" value="${esc(plan.jcr.join(","))}" placeholder="如 Q1,Q2"></label>
        <label>川大分级<input data-plan-field="scu" value="${esc(plan.scu.join(","))}" placeholder="如 A,A-"></label>
        <label>硬排除词（仅字面匹配）<input data-plan-field="hard_exclude" value="${esc(plan.hard_exclude.join(", "))}" placeholder="仅填用户明确要求的英文术语"></label>
      </div>
      <p class="xp-meta xp-plan-hint">硬排除词只按字面匹配题名与摘要，仅由你在本界面明确填写；模型生成的排除条件只在判据区按语境核验，不会成为关键词黑名单。</p>
      <div class="xp-plan-block">
        <div class="xp-plan-head"><b>检索式</b><span class="xp-meta">按这些英文检索式召回</span><span class="xp-fill"></span><button type="button" class="secondary small-btn" data-action="planAddQuery">＋ 添加检索式</button></div>
        <div class="xp-plan-rows">${plan.queries.map((q,i)=>`<div class="xp-plan-row" data-query-row><span class="xp-plan-idx">${i+1}</span><input class="xp-fill" data-query-input value="${esc(q)}" aria-label="检索式 ${i+1}" maxlength="500"><button type="button" class="secondary small-btn" data-action="planRemoveQuery" data-value="${i}" ${plan.queries.length<=1?"disabled":""} aria-label="删除检索式 ${i+1}">删除</button></div>`).join("")||'<div class="xp-meta" data-query-empty>暂无检索式，可添加；仅按作者检索时可留空。</div>'}</div>
      </div>
      <div class="xp-plan-block">
        <div class="xp-plan-head"><b>研究条件（判据）</b><span class="xp-meta">由模型逐条核验证据；必须未满足或命中排除判据才排除，资料不足单列待核验，不按关键词硬过滤</span><span class="xp-fill"></span><button type="button" class="secondary small-btn" data-action="planAddCriterion">＋ 添加判据</button></div>
        <div class="xp-plan-rows">${plan.criteria.map((c,i)=>`<div class="xp-crit-row" data-crit-row>
          <input data-crit-label value="${esc(c.label)}" placeholder="判据名称，如 主要贡献为计算筛选" aria-label="判据 ${i+1} 名称" maxlength="80">
          <select data-crit-kind aria-label="判据 ${i+1} 类型">${kinds.map(([k,l])=>`<option value="${k}" ${c.kind===k?"selected":""}>${l}</option>`).join("")}</select>
          <input data-crit-terms value="${esc(c.terms.join(", "))}" placeholder="英文匹配词组（仅作核验提示），逗号分隔" aria-label="判据 ${i+1} 词组" maxlength="500">
          <button type="button" class="secondary small-btn" data-action="planRemoveCriterion" data-value="${i}" aria-label="删除判据 ${i+1}">删除</button>
        </div>`).join("")||'<div class="xp-meta" data-crit-empty>暂无判据；主题探索至少需要一条判据，仅按作者检索时可留空。</div>'}</div>
      </div>
      <div class="xp-plan-block">
        <div class="xp-plan-grid">
          <label>作者姓名（可选）<input data-plan-field="author_name" value="${esc(plan.author_name)}" placeholder="留空表示主题检索"></label>
          <label>识别机构（可选）<input data-plan-field="institution" value="${esc(plan.institution)}" placeholder="用于区分重名"></label>
          <label>作者角色<select data-plan-field="role">${[["any","不限角色"],["first","第一作者"],["corresponding","通讯作者"]].map(([k,l])=>`<option value="${k}" ${plan.role===k?"selected":""}>${l}</option>`).join("")}</select></label>
        </div>
        <p class="xp-meta">作者姓名会触发上方免模型查名；请选择候选作者。机构用于识别作者，逐篇署名机构限制在候选作者处另行填写。</p>
      </div>
      <div class="xp-plan-block">
        <label>补充说明<textarea data-plan-field="note" rows="2" maxlength="500" placeholder="可选：研究范围或备注">${esc(plan.note)}</textarea></label>
      </div>
      <div class="xp-plan-foot"><span class="xp-meta">核对后点击「确认并开始智能检索」。每批 3 篇，最多检索 3 轮。规划、判读、复核和补搜决策共用 24 次模型调用。</span><span class="xp-fill"></span><button type="button" class="secondary small-btn" data-action="adaptivePlan">重新生成计划</button></div>
    </section>`;
  }
  function authorPanelHtml(){
    const q=adaptive.authorQuery||"";
    const selected=adaptive.author;
    const results=Array.isArray(adaptive.authorResults)?adaptive.authorResults:[];
    const plan=adaptive.plan?normalizePlan(adaptive.plan):null;
    const planInstitution=plan?.institution||"";
    let resultsHtml="";
    if(adaptive.authorLoading)resultsHtml='<p class="xp-meta xp-adaptive-loading">正在查询作者候选…</p>';
    else if(adaptive.authorError)resultsHtml=`<p class="xp-warning">作者查询失败：${esc(adaptive.authorError)}</p>`;
    else if(adaptive.authorSearched&&!results.length)resultsHtml='<p class="xp-meta">未找到匹配作者。请尝试英文姓名或补充机构后重新查找。</p>';
    else if(results.length){
      resultsHtml=`<div class="xp-author-results" role="list">${results.map((a,i)=>{
        const isSelected=selected&&String(selected.id)===String(a.id);
        const affs=Array.isArray(a.affiliations)&&a.affiliations.length?a.affiliations:(a.affiliation?[a.affiliation]:[]);
        const affShown=prioritizeAffiliations(affs,planInstitution).slice(0,6);
        const match=institutionMatches(affs.length?affs:[a.affiliation],planInstitution);
        const ids=Array.isArray(a.author_ids)&&a.author_ids.length?a.author_ids:(a.id?[a.id]:[]);
        const idShown=ids.slice(0,8);
        const orcid=a.orcid?`ORCID ${esc(a.orcid)} · <a href="https://orcid.org/${encodeURIComponent(a.orcid)}" target="_blank" rel="noopener noreferrer">查看 ORCID ↗</a>`:"ORCID 未提供";
        return `<div class="xp-author-card ${isSelected?"selected":""}" role="listitem">
          <div class="xp-author-main"><b>${esc(a.name||"未命名作者")}</b><span class="xp-meta">OpenAlex ${esc(a.id)} · ${Number(a.works_count)||0} 篇作品</span>${match?'<span class="xp-mark xp-affil-match">匹配计划机构</span>':""}</div>
          ${ids.length>1?`<div class="xp-meta xp-author-ids">合并作者 ID：${idShown.map(id=>`<span class="xp-author-id">${esc(id)}</span>`).join("、")}${ids.length>idShown.length?` 等 ${ids.length} 个`:""}</div>`:""}
          <div class="xp-meta xp-author-affils" title="${esc(a.affiliation)}">历史机构：${affShown.length?affShown.map(aff=>`<span class="${institutionMatches([aff],planInstitution)?"xp-affil-match":""}">${esc(aff)}</span>`).join("；"):"未提供"}${affs.length>affShown.length?` 等 ${affs.length} 个`:""}</div>
          <div class="xp-meta">${orcid}</div>
          <div class="xp-group"><button type="button" class="${isSelected?"":"secondary "}small-btn" data-action="authorSelect" data-value="${i}">${isSelected?"已选择":"选择此作者"}</button></div>
        </div>`;
      }).join("")}</div>
      <p class="xp-meta">请选择与目标作者相符的记录。相同 ORCID 的记录会一起检索并去重，作品数取自主记录。</p>`;
    }
    const selectedAffs=Array.isArray(selected?.affiliations)&&selected.affiliations.length?selected.affiliations:(selected?.affiliation?[selected.affiliation]:[]);
    const selectedAffShown=prioritizeAffiliations(selectedAffs,planInstitution).slice(0,8);
    const selectedIds=Array.isArray(selected?.author_ids)&&selected.author_ids.length?selected.author_ids:(selected?.id?[selected.id]:[]);
    const selectedIdShown=selectedIds.slice(0,8);
    const selectedHtml=selected?`<div class="xp-author-selected">
      <div class="xp-adaptive-head"><b>已选作者：${esc(selected.name)}</b><span class="xp-meta">OpenAlex ${esc(selected.id)}${selected.orcid?" · ORCID "+esc(selected.orcid):""}</span><span class="xp-fill"></span><button type="button" class="secondary small-btn" data-action="authorClear">取消选择</button></div>
      ${selectedIds.length>1?`<p class="xp-meta xp-author-ids">合并作者 ID：${selectedIdShown.map(id=>`<span class="xp-author-id">${esc(id)}</span>`).join("、")}${selectedIds.length>selectedIdShown.length?` 等 ${selectedIds.length} 个`:""}</p>`:""}
      <p class="xp-meta xp-author-affils" title="${esc(selected.affiliation)}">机构：${selectedAffShown.length?selectedAffShown.map(aff=>`<span class="${institutionMatches([aff],planInstitution)?"xp-affil-match":""}">${esc(aff)}</span>`).join("；"):"未提供"}${selectedAffs.length>selectedAffShown.length?` 等 ${selectedAffs.length} 个`:""}</p>
      <div class="xp-plan-grid">
        <label>作者角色<select id="xp-authorRole" aria-label="作者角色">${[["any","不限角色"],["first","第一作者"],["corresponding","通讯作者"]].map(([k,l])=>`<option value="${k}" ${adaptive.authorRole===k?"selected":""}>${l}</option>`).join("")}</select></label>
        <label>逐篇署名机构限制（可选）<input id="xp-authorInstitution" value="${esc(adaptive.authorInstitution)}" placeholder="留空不限制；如 Sichuan University" maxlength="180"></label>
      </div>
      <p class="xp-meta">已选择作者：直接作者检索仅使用作者、作者角色、逐篇署名机构以及年份/文献类型/篇数限制，不应用检索式、主题判据、排除词或期刊分区，也不调用模型。角色只认目标作者本人记录，缺失留待核验；机构限制只作用于逐篇署名，不用于同名消歧。</p>
    </div>`:"";
    return `<section class="xp-box xp-adaptive xp-author" aria-label="直接查作者">
      <div class="xp-adaptive-head"><b>直接查作者 · 免模型</b><span class="xp-meta">按姓名查找 OpenAlex 作者，可按计划机构辅助排序；展示合并 ID、历史机构、ORCID 与作品数供消歧</span></div>
      <div class="xp-group"><input class="xp-fill" id="xp-authorSearch" type="search" maxlength="120" value="${esc(q)}" placeholder="输入作者英文姓名，如 Dingguo Xu" aria-label="作者姓名"><button type="button" data-action="authorLookup">查找作者</button></div>
      ${resultsHtml}
      ${selectedHtml}
    </section>`;
  }
  function bindAdaptive(){
    const host=$("adaptivePanels");
    if(!host)return;
    const authorSearch=host.querySelector("#xp-authorSearch");
    if(authorSearch){
      authorSearch.oninput=e=>{
        adaptive.authorQuery=e.target.value;
        const current=e.target.value.trim();
        authorSeq++;
        if(adaptive.authorLoading){
          adaptive.authorLoading=false;
          host.querySelector(".xp-adaptive-loading")?.remove();
        }
        adaptive.authorResults=[];adaptive.authorSearched=false;adaptive.authorError="";
        host.querySelector(".xp-author-results")?.remove();
        if(adaptive.author&&current!==adaptive.author.name){
          const prev=adaptive.author;
          if(adaptive.authorQueryFilled){
            const queryEl=$("query");
            if(queryEl&&queryEl.value.trim()===prev.name.trim())queryEl.value="";
          }
          adaptive.authorQueryFilled=false;
          adaptive.author=null;adaptive.authorLoading=false;
          host.querySelector(".xp-author-selected")?.remove();
          updateSubmitLabel();
        }
      };
      authorSearch.onkeydown=e=>{
        if(e.key==="Enter"){e.preventDefault();task(()=>action("authorLookup",""));}
      };
    }
    const role=host.querySelector("#xp-authorRole");
    if(role)role.onchange=e=>{
      const next=["any","first","corresponding"].includes(e.target.value)?e.target.value:"any";
      adaptive.authorRole=next;
      if(adaptive.plan){
        collectPlanFromDom();
        adaptive.plan.role=next;
        const planRole=host.querySelector('[data-plan-field="role"]');
        if(planRole)planRole.value=next;
      }
    };
    const institution=host.querySelector("#xp-authorInstitution");
    if(institution)institution.oninput=e=>{adaptive.authorInstitution=e.target.value;};
    host.querySelectorAll("[data-plan-field]").forEach(el=>{
      el.oninput=el.onchange=()=>{
        collectPlanFromDom();
        if(el.dataset.planField==="role"&&adaptive.plan){
          const next=["any","first","corresponding"].includes(adaptive.plan.role)?adaptive.plan.role:"any";
          adaptive.authorRole=next;
          const authorRole=host.querySelector("#xp-authorRole");
          if(authorRole)authorRole.value=next;
        }
      };
      if(el.tagName!=="TEXTAREA")el.addEventListener("keydown",e=>{if(e.key==="Enter")e.preventDefault();});
    });
    host.querySelectorAll("[data-query-input],[data-crit-label],[data-crit-terms]").forEach(el=>{
      el.oninput=()=>{collectPlanFromDom();};
      el.addEventListener("keydown",e=>{if(e.key==="Enter")e.preventDefault();});
    });
    host.querySelectorAll("[data-crit-kind]").forEach(el=>{el.onchange=()=>{collectPlanFromDom();};});
  }
  function renderAdaptive(){
    const host=$("adaptivePanels");
    if(!host)return;
    if(mode!=="sentence"){
      host.hidden=true;host.innerHTML="";updateSubmitLabel();return;
    }
    host.hidden=false;
    host.innerHTML=authorPanelHtml()+planPanelHtml();
    bindAdaptive();
    updateSubmitLabel();
  }
  function historyList(){
    const rail=$("rail"), railTop=rail?rail.scrollTop:0;
    const activeEl=document.activeElement;
    const historyFocus=activeEl?.closest?.("#xp-history [data-action]");
    const historyFocusAction=historyFocus?.dataset?.action||"";
    const historyFocusValue=historyFocus?.dataset?.value||"";
    const query=$("find").value.trim().toLowerCase();
    const list=historyItems.filter(x=>(filter==="archived"?x.archived:!x.archived && (!filter||x.mode===filter||x[filter])) &&
      (x.name+" "+x.query).toLowerCase().includes(query));
    $("historyCount").textContent=list.length+" 条";
    $("history").innerHTML=list.map(x=>`<article class="xp-history-item ${x.id===id?"current":""}">
      <button class="xp-history-link" data-action="open" data-value="${Number(x.id)}" title="${esc(x.name||x.query)}" ${x.id===id?'aria-current="page"':""}>
      <strong>${esc(x.name||x.query)}</strong><span data-history-job="${Number(x.id)}" hidden></span><span>${esc(modes[x.mode])} · ${Number(x.count)} 篇</span>
      <span>${x.status==="running"?"检索中…":x.status==="error"?"检索失败":date(x.updated).slice(0,10)}${x.interval?" · 每 "+Number(x.interval)+" 天":""}</span></button>
      <div class="xp-history-actions">${btn("star",x.starred?"★ 已置顶":"☆ 置顶",x.id,"xp-rail-btn")}${btn("archive",x.archived?"恢复":"归档",x.id,"xp-rail-btn")}</div></article>`).join("")||
      '<p class="xp-meta">'+(historyItems.length?"没有匹配记录":"暂无探索记录")+'</p>';
    if($("resume")){
      const recent=historyItems.filter(x=>!x.archived).slice(0,8);
      $("resume").innerHTML=recent.length?`<div class="xp-resume-head"><h3>最近探索历史</h3><button type="button" class="link-btn" data-action="openRail">展开全部历史 (${historyItems.filter(x=>!x.archived).length})</button></div>
        <div class="xp-resume-grid">${recent.map(x=>`<button type="button" class="xp-resume-card" data-action="open" data-value="${Number(x.id)}">
        <strong>${esc(x.name||x.query)}</strong><span>${esc(modes[x.mode])} · ${Number(x.count)} 篇 · 版本 ${Number(x.version)} · ${date(x.updated).slice(0,10)}</span>
        <span>${Number(x.saved_count)} 已入库 · ${Number(x.zotero_count)} 已关联 Zotero</span></button>`).join("")}</div>`:"";
    }
    const activeCount=historyItems.filter(x=>!x.archived).length;
    if($("toggle")&&$("rail")){
      $("toggle").textContent=($("rail").hidden?"探索历史":"收起历史")+(activeCount?` (${activeCount})`:"");
    }
    updateToolbarNav();
    if(rail)rail.scrollTop=railTop;
    if(historyFocusAction&&$("history")){
      const again=Array.from($("history").querySelectorAll("[data-action]"))
        .find(b=>b.dataset.action===historyFocusAction&&b.dataset.value===historyFocusValue);
      if(again)again.focus({preventScroll:true});
    }
  }
  function syncScreenOptions(){
    const agent=mode==="sentence" && $("agent")?.checked;
    if(!$("screenOptions"))return;
    $("screenOptions").hidden=!agent||!data.prescreen_available;
    if($("screenOptions").hidden)stopEmbeddingPoll();
    else if(embeddingStatus && ["running","cancelling"].includes(embeddingStatus.download?.status))scheduleEmbeddingPoll(embeddingSeq);
    $("screenUpgrade").hidden=!agent||Boolean(data.prescreen_available);
    const oa=Boolean(root.querySelector("input[name=source][value=openalex]:checked"));
    $("semantic").disabled=!agent||!oa;
    if(!oa)$("semantic").checked=false;
    $("semanticHint").textContent=oa?"将研究需求发送给 OpenAlex，额外消耗数据库额度。":"请先在数据来源中选中 OpenAlex。";
  }

  const laneNames={relevance:"主题",recent:"近年",semantic:"语义",impact:"高被引",citation:"引文"};
  const branchName=b=>b==="cites"?"后续引用":b==="references"?"参考文献":b;
  function screenSummary(){
    const s=data.prescreen,a=data.agent;
    if(!s){
      if(!a)return "";
      const total=Number(a.pool_total??data.total), queued=Number(a.judged||0)+Number(a.unjudged||0);
      return `<section class="xp-box xp-screen"><strong>历史初筛</strong>
        <span>候选 ${total} 篇 · 进入判读 ${queued} 篇 · 未进入 ${Math.max(0,total-queued)} 篇</span>
        <p class="xp-meta">此版本未保存完整快照，只能查看已保留的 ${data.papers.length} 篇。重新检索会生成新版本。</p></section>`;
    }
    const last=s.rounds.at(-1)||{}, paths=s.paths||[];
    const pending=paths.filter(p=>p.has_more).length;
    const partial=paths.some(p=>p.stop_reason!=="来源已取完");
    const cont=s.has_more&&data.item.status!=="running"&&Number(data.version)===Number(data.item.version);
    const options=(key,label)=>`<option value="">${label}</option>`+[...new Set(paths.map(p=>p[key]).filter(Boolean))].map(v=>
      `<option value="${esc(v)}">${esc(key==="branch"?branchName(v):v)}</option>`).join("");
    return `<section class="xp-box xp-screen" aria-label="初筛候选">
      <div class="xp-group"><strong>文献初筛</strong><span class="xp-mark">${last.mode==="local"?"本地向量增强":"基础排序"}</span>
        <span class="xp-meta">${partial?"部分路径未取完":"已完成本次检索路径"} · ${pending} 条可续查</span>
        <span class="xp-fill"></span>${cont?btn("continueScreen","继续取数 · 不调用 AI 判读"):""}</div>
      <div class="xp-screen-counts">${[[s.fetched_unique,"已取回去重"],[s.eligible,"符合硬条件"],[s.selected,"进入判读"],[s.outside_queue,"未进入判读"],[data.papers.length,"最终保留"]].map(([n,t])=>`<span><b>${Number(n)}</b>${t}</span>`).join("")}</div>
      ${s.added_candidates!=null?`<p class="xp-meta">续查新增 ${Number(s.added_candidates)} 篇候选。保留原有判读结果，下方智能体记录来自原检索。</p>`:""}
      ${s.rounds.filter(r=>r.fallback_reason).map(r=>`<p class="xp-warning">第 ${Number(r.round)} 轮 · ${esc(r.fallback_reason)}，已整轮使用基础排序。</p>`).join("")}
      ${(s.warnings||[]).map(w=>`<p class="xp-warning">${esc(w)}</p>`).join("")}
      <details><summary>检索路径与停止原因 · ${paths.length} 条</summary>
        <p class="xp-meta">各路径可能重复命中同一篇文献。原始返回量与去重后篇数分别统计。来源请求共 ${Number(s.requests)} 次，其中语义检索 ${paths.filter(p=>p.lane==="semantic").reduce((n,p)=>n+(p.attempts??p.pages),0)} 次。</p>
        ${s.rounds.map(r=>`<div class="xp-meta">第 ${Number(r.round)} 轮 · ${r.mode==="local"?esc(r.model)+" · "+esc(r.device)+" · 缓存命中 "+Number(r.cache_hits)+" 篇":"基础排序"}</div>`).join("")}
        ${paths.map(p=>`<div class="xp-screen-path"><b>${esc(p.source)} · ${esc(laneNames[p.lane]||p.lane)} · ${esc(p.stop_reason)}</b>
          <span>${Number(p.pages)} 页 · 返回 ${Number(p.raw_count)} · 去重 ${Number(p.unique_count)} · 本轮首次取回 ${Number(p.added||0)}${p.source_total!=null?" · 来源估计 "+Number(p.source_total):""}</span>
          <div class="xp-meta">第 ${Number(p.round)} 轮 · ${p.year_from||p.year_to?Number(p.year_from||0)+" 至 "+(Number(p.year_to)||"至今"):"不限年份"} · ${p.lane==="citation"?esc(branchName(p.branch))+" · ":""}${esc(p.expression||p.query)}</div></div>`).join("")}
      </details>
      <details id="xp-candidateBox"><summary>查看全部候选（${Number(s.eligible)}）</summary>
        <div class="xp-group xp-screen-filters">
          <input id="xp-candidateText" type="search" placeholder="题名或 DOI" maxlength="300" aria-label="搜索初筛候选">
          <select id="xp-candidateSource" aria-label="候选来源">${options("source","全部来源")}</select>
          <select id="xp-candidateBranch" aria-label="检索分支">${options("branch","全部分支")}</select>
          <select id="xp-candidateSelection" aria-label="入选状态"><option value="">全部状态</option><option value="selected">进入判读</option><option value="outside">未进入判读</option></select>
          ${btn("filterCandidates","筛选")}</div>
        <div id="xp-candidatePage" aria-live="polite"></div>
      </details></section>`;
  }

  let candidateSeq=0;
  async function candidatePage(page=1){
    const host=$("candidatePage"), seq=++candidateSeq;
    if(!host)return;
    const val=k=>$(k).value.trim();
    const params=new URLSearchParams({candidates:1,id,version:data.version,page,
      source:val("candidateSource"),branch:val("candidateBranch"),selection:val("candidateSelection"),
      search:val("candidateText")});
    host.textContent="正在读取本版候选…";
    try{
      const r=await API.get(endpoint+"?"+params);
      if(seq!==candidateSeq||host!==$("candidatePage"))return;
      const pages=Math.max(1,Math.ceil(r.total/r.page_size));
      const pager=`<div class="xp-group xp-meta">共 ${r.total} 篇 · 第 ${r.page} / ${pages} 页
        ${r.page>1?btn("candidatePage","上一页",r.page-1):""}${r.page<pages?btn("candidatePage","下一页",r.page+1):""}</div>`;
      host.innerHTML=pager+(r.candidates.length?r.candidates.map(p=>{
        const sig=p.prescreen_signals||{}, fmt=x=>x==null?"未使用":Number(x).toFixed(4);
        const metrics=p.screen_metrics||{};
        const badges=[metrics.cas_zone?"中科院 "+metrics.cas_zone+" 区":"",metrics.jcr,
          metrics.impact_factor!=null?"IF "+metrics.impact_factor:"",metrics.scu_grade,
          metrics.metric_source,metrics.metric_date].filter(Boolean).join(" · ");
        return `<details class="xp-screen-row"><summary>
          <span class="xp-mark">${p.selected?"进入判读":"未进入判读"}</span>
          ${p.selected?"第 "+Number(p.selected_round)+" 轮入选 · ":""}${data.prescreen.added_candidates==null?"第 "+Number(p.round)+" 轮 ":"续查 "}#${Number(p.prescreen_rank)} · ${esc(p.title)}
          </summary><div class="xp-meta">${esc(p.journal||"")} · ${esc(p.year||"年份未知")} · ${esc(p.doi||"无 DOI")}</div>
          <div class="xp-meta">${esc(badges||"期刊指标未知")} · ${p.citation_source?"被引 "+Number(p.citations)+"（"+esc(p.citation_source)+"）":"被引未知"}</div>
          ${p.outcome?`<div class="xp-meta">${esc(p.outcome)} · ${p.retained?"已保留在结果列表":"未保留在结果列表"}</div>`:""}
          <p>${esc(p.abstract||"初筛时仅有标题")} </p>
          ${p.enriched_abstract?`<details><summary>初筛后补查的摘要 ${esc(p.enriched_source||"")}</summary><p>${esc(p.enriched_abstract)}</p></details>`:""}
          <p class="xp-meta">融合 ${fmt(p.prescreen_score)} · 基础名次 ${Number(p.basic_rank)} · RRF ${fmt(sig.rrf)} · BM25 ${fmt(sig.bm25)} · 概念 ${fmt(sig.concept)} · 向量 ${fmt(sig.embedding)}</p>
          <p class="xp-meta">匹配词 · ${esc((sig.matched_terms||[]).join("、")||"无")}${sig.best_query?" · 最匹配检索式 "+esc(sig.best_query):""}</p>
          ${(p.origins||[]).map(o=>`<div class="xp-meta">${esc(o.source)} · ${esc(laneNames[o.lane]||o.lane)} 第 ${Number(o.rank)} 名 · ${esc(o.query)}</div>`).join("")}
          ${(p.history||[]).map(h=>`<div class="xp-meta">第 ${Number(h.round)} 轮 · 初筛第 ${Number(h.rank)} 名 · ${h.selected?"本轮进入判读":"本轮未新增判读"}${h.selection_reason?" · "+esc(h.selection_reason):""}</div>`).join("")}
          </details>`;
      }).join(""):"<p>当前筛选条件没有匹配候选。</p>");
    }catch(e){
      if(seq===candidateSeq)host.textContent="读取候选失败，请重试。"+e.message;
    }
  }

  function detail(){
    const x=data.item;
    const detailsOpen=$("criteria")?.open && $("criteria").dataset.id===String(id);
    $("content").innerHTML=`<header class="view-head">
        <div class="xp-group"><h2 class="xp-fill">${esc(x.name||x.query)}</h2>
          ${x.status==="running"?'<span class="xp-mark">检索中…</span>':btn("update","更新检索","","")}
        </div>
        <details id="xp-criteria" data-id="${Number(id)}" ${detailsOpen?"open":""}>
          <summary>${esc(modes[x.mode])} · 查看检索条件与管理${data.warnings?.length?" · "+data.warnings.length+" 条提示":""}</summary>
          <p class="lede">${esc(x.query)} ${esc(x.focus)}</p>
          ${conditionText(x)?`<p class="xp-meta">${esc(conditionText(x))}</p>`:""}
          <div class="xp-group">${btn("rename","重命名")}${btn("refine","调整条件并新建")}</div>
          ${data.intent?intentSummary(data.intent):""}
          ${(data.warnings||[]).filter(Boolean).map(w=>`<p class="xp-meta">${esc(w)}</p>`).join("")}
        </details>
        <details class="xp-box xp-refine" id="xp-refineBox">
          <summary>追问并新建探索</summary>
          <p class="xp-meta">在原需求后补充条件，重新生成可编辑计划；确认后创建独立探索，保留当前结果。</p>
          <textarea id="xp-refineText" rows="2" maxlength="1000" placeholder="例如：只看水分子扩散，不限制期刊分区"></textarea>
          <div class="xp-group"><button type="button" data-action="refineAdaptive">生成追问计划并新建</button></div>
        </details></header>
      ${screenSummary()}
      ${data.agent?agentSummary(data.agent):""}
      ${x.error?`<div class="xp-warning">${esc(x.error)}</div>`:""}
      <div class="xp-run-banner" id="xp-runBanner" role="status" hidden></div>
      <div class="xp-more-bar" id="xp-moreBar" role="status" hidden></div>
      <div class="xp-group"><select aria-label="版本" id="xp-version">
        ${data.versions.map(v=>`<option value="${Number(v.version)}" ${v.version==data.version?"selected":""}>版本 ${Number(v.version)} · ${date(v.created)} · ${Number(v.count)} 篇</option>`).join("")}
      </select><span class="xp-fill xp-lattice">${lattice}</span>${x.agent?"":'<span class="xp-meta">服务运行时追踪</span>'}
      ${x.agent?'<span class="xp-meta">智能体探索每次更新会重新调用模型，不支持自动追踪</span>':`<select id="xp-interval" aria-label="更新频率">${[0,1,7,30].map(i=>`<option value="${i}" ${i==x.interval?"selected":""}>${i?"每 "+i+" 天":"不自动更新"}</option>`).join("")}</select>
      ${x.interval?'<label>追踪新增展示于今日精选 <select id="xp-highlight"><option value="">不展示</option>'+[0,5,6,7,8,9].map(n=>'<option value="'+n+'" '+(x.highlight===n?'selected':'')+'>检索分 ≥ '+n+'</option>').join("")+'</select></label>':""}`}</div>
      <div class="xp-abstract-bar" id="xp-abstractBar" role="status"></div>
      <div class="xp-sync-bar" id="xp-syncBar" role="status" hidden></div>
      <div id="xp-tabs"></div><div id="xp-body"></div>`;
    if($("candidateBox")){
      $("candidateBox").ontoggle=()=>{if($("candidateBox")?.open&&!$("candidatePage").childNodes.length)candidatePage();};
      for(const field of ["candidateSource","candidateBranch","candidateSelection"])$(field).onchange=()=>candidatePage();
      $("candidateText").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();candidatePage();}};
    }
    $("version").onchange=e=>task(()=>open(id,e.target.value,tab));
    if($("highlight")) $("highlight").onchange=e=>task(async()=>{
      try {await post("edit",{id,highlight:e.target.value===""?null:Number(e.target.value)});await refresh();}
      catch(err){e.target.value=x.highlight??"";throw err;}
    });
    $("interval")?.addEventListener("change",e=>task(async()=>{
      try {await post("edit",{id,interval:Number(e.target.value)}); await refresh();}
      catch(err){e.target.value=x.interval;throw err;}
    }));
    renderRunStatus();
    renderAbstractStatus();
    renderSyncStatus();
    renderTab();
  }
  function renderRunStatus(){
    const runBar=$("runBanner"), moreBar=$("moreBar");
    if(!runBar||!moreBar||!data.item)return;
    const x=data.item;
    if(x.status==="running"){
      const prog=data.run_progress;
      const detail=prog
        ?(prog.stopping
          ?"正在停止并保存已判读/已获取的文献…"
          :(prog.stage
            ?prog.stage
            :`${prog.mode==="continue"?"正在继续拉取下一批":"正在检索"}${prog.source?"（当前来源："+prog.source+"）":""} · 已去重 ${Number(prog.unique)} 篇`))
        :"正在检索并去重…";
      runBar.hidden=false;
      runBar.innerHTML=`<span>${esc(detail)}</span>${prog?.stopping?"":btn("stop",x.agent?"停止并保留已判结果":"停止并保留已抓结果","","secondary small-btn")}`;
      moreBar.hidden=true;
      return;
    }
    runBar.hidden=true;
    runBar.innerHTML="";
    if(data.has_more){
      const reasonText={
        checkpoint_count:"达到本批自动暂停点，数据源仍有更多文献",
        checkpoint_time:"达到本批时长暂停点，数据源仍有更多文献",
        stopped:"已按你的操作停止并保留已抓结果，数据源仍有剩余文献",
        limit_reached:"已达到本次设定篇数，数据源仍有更多文献",
      }[data.paused_reason]||"数据源仍有更多文献可继续拉取";
      const batch=Number(x.pause_every)||500;
      moreBar.hidden=false;
      moreBar.innerHTML=`<span>当前共 <b>${data.papers.length}</b> 篇 · ${esc(reasonText)}</span>
        <span class="xp-more-actions">${btn("continue",`继续拉取下一批（+${batch} 篇）`,"","small-btn")}${btn("finishMore","就此结束","","secondary small-btn")}</span>`;
    }else{
      moreBar.hidden=true;
      moreBar.innerHTML="";
    }
  }
  function conditionText(x){
    const parts=ExploreScope.summary(x?.journal_scope,Boolean(x?.deep),x?.limit);
    if(x?.prefer_recent)parts.push("优先新文献");
    if(x?.agent)parts.push("智能体检索（共享调用预算）",x.local_embedding?"本地向量 · "+(x.embedding_model||"Qwen3-Embedding-0.6B"):"基础排序",x.openalex_semantic?"OpenAlex 语义检索已开启":"在线语义检索已关闭");
    return parts.length?"检索条件："+parts.join(" · "):"";
  }
  function agentTierLabel(t){
    return {high:"高相关",medium:"部分相关",uncertain:"待核实",irrelevant:"不相关"}[t]||String(t||"");
  }
  function agentSummary(a){
    if(!a||typeof a!=="object")return "";
    const num=v=>Number(v)||0;
    const b=a.budget||{}, lim=a.limits||{}, rounds=Array.isArray(a.rounds)?a.rounds:[];
    const unjudged=a.unjudged??a.unprocessed??a.not_judged;
    const conflicts=a.conflicts??a.conflict_count;
    const listLine=(items,max)=>{
      const arr=Array.isArray(items)?items.map(String).filter(Boolean):[];
      if(!arr.length)return "";
      return arr.slice(0,max).join("；")+(arr.length>max?` 等 ${arr.length} 项`:"");
    };
    const topGaps=listLine(a.coverage_gaps,8);
    return `<details class="xp-box" open><summary><b>智能体检索记录</b> · 推荐 ${num(a.recommended)} 篇 · 待核实 ${num(a.uncertain)} 篇${unjudged!=null?` · 队列内未判读 ${num(unjudged)} 篇`:""}${conflicts!=null?` · 判据冲突 ${num(conflicts)} 篇`:""}</summary>
      <p class="xp-meta">${esc(a.stop_reason||"")}</p>
      <p class="xp-meta">模型 ${esc(a.model||"")} · 检索 ${num(b.searches)}/${num(lim.searches)} · 摘要补查 ${num(b.abstract_lookups)}/${num(lim.abstract_lookups)} · 模型调用 ${num(b.model_calls)}/${num(lim.model_calls)}${b.citations!=null?` · 引文扩展 ${num(b.citations)}/${num(lim.citations)}`:""} · 判断 ${num(a.judged)} 篇${unjudged!=null?` · 队列内未判读 ${num(unjudged)} 篇`:""} · 失败 ${num(a.failed)} 篇</p>
      <p class="xp-meta">每批最多 ${num(lim.batch_size||6)} 篇。规划、判读、复核和补搜决策共用模型调用预算。请单独核对失败、未判读和判据冲突的条目。</p>
      ${topGaps?`<div class="xp-warning xp-coverage-gaps"><b>覆盖缺口</b> ${esc(topGaps)}</div>`:""}
      ${rounds.map(r=>{const roundUnjudged=r.unjudged??r.unprocessed??r.not_judged;const gaps=listLine(r.coverage_gaps,8);const queries=listLine(r.queries,6);const nextQueries=listLine(r.next?.queries,6);return `<div class="xp-note"><b>第 ${num(r.round)} 轮 · ${esc(r.action||"")}</b> · 候选 ${num(r.pool)} · 判断 ${num(r.judged)}${roundUnjudged!=null?` · 未判读 ${num(roundUnjudged)}`:""} · 高相关 ${num(r.high)} · 部分相关 ${num(r.medium)} · 待核实 ${num(r.uncertain)} · 不相关 ${num(r.irrelevant)} · 失败 ${num(r.failed)}
        ${queries?`<div class="xp-meta">检索式：${esc(queries)}</div>`:""}
        ${r.seed_title?`<div class="xp-meta">扩展种子：${esc(r.seed_title)}${r.direction?" · "+esc(r.direction):""}</div>`:""}
        ${r.error?`<div class="xp-warning">${esc(r.error)}</div>`:""}
        ${gaps?`<div class="xp-warning xp-coverage-gaps"><b>覆盖缺口</b> ${esc(gaps)}</div>`:""}
        ${r.next?`<div class="xp-meta">下一步：${esc(r.next.action||"")}${r.next.reason?" · "+esc(r.next.reason):""}${nextQueries?" · "+esc(nextQueries):""}${r.next.seed_title?" · 种子 "+esc(r.next.seed_title):""}</div>`:""}</div>`;}).join("")}
      ${Array.isArray(a.warnings)&&a.warnings.length?`<details><summary>提示 ${a.warnings.length} 条</summary>${a.warnings.slice(0,20).map(w=>`<p class="xp-meta">${esc(w)}</p>`).join("")}${a.warnings.length>20?`<p class="xp-meta">另有 ${a.warnings.length-20} 条提示未展开</p>`:""}</details>`:""}
    </details>`;
  }
  function intentSummary(r){
    const criteria=Array.isArray(r.criteria)?r.criteria:[];
    const hardExclude=Array.isArray(r.hard_exclude)?r.hard_exclude:[];
    const exclude=Array.isArray(r.exclude)?r.exclude:[];
    const adaptive=Array.isArray(r.criteria)||Object.prototype.hasOwnProperty.call(r,"hard_exclude");
    const listText=(items,max)=>items.slice(0,max).join("、")+(items.length>max?` 等 ${items.length} 项`:"");
    const tags=[r.year_from&&r.year_from+" 年起",r.year_to&&"截至 "+r.year_to+" 年",
      {article:"研究论文",review:"综述"}[r.type],r.top&&"中科院 TOP",
      r.cas.length&&"中科院 "+r.cas.join("/")+" 区",r.jcr.length&&"JCR "+r.jcr.join("/"),
      r.scu.length&&"川大 "+r.scu.join("/"),
      adaptive?(hardExclude.length&&"硬排除（字面）"+listText(hardExclude,8)):(exclude.length&&"排除 "+listText(exclude,8)),
      "最多 "+r.limit+" 篇"];
    const kindLabels={must:"必须满足",prefer:"优先满足",exclude:"排除判据（模型核验）"};
    return `<details class="xp-box"><summary><b>英文检索与筛选依据</b> · ${esc(r.concepts.map(g=>g.label).join(" + "))} · ${Number(data.total)} 篇候选中命中 ${Number(data.matched)} 篇</summary>
      <p>${esc(tags.filter(Boolean).join(" · "))}</p>
      ${r.queries.map(q=>`<div class="xp-note">${esc(q)}</div>`).join("")}
      ${r.concepts.map(g=>`<p><b>${esc(g.label)}</b> · ${esc(g.terms.join(" / "))}</p>`).join("")}
      ${criteria.length?`<div class="xp-plan-block"><b>研究判据（模型核验）</b>${criteria.slice(0,12).map(c=>`<p><b>${esc(kindLabels[c.kind]||"必须满足")} · ${esc(c.label||"未命名判据")}</b>${Array.isArray(c.terms)&&c.terms.length?` <span class="xp-meta">提示词：${esc(listText(c.terms,8))}</span>`:""}</p>`).join("")}${criteria.length>12?`<p class="xp-meta">另有 ${criteria.length-12} 条判据未展开</p>`:""}</div>`:""}
      <p class="xp-meta">${esc(r.model)} 生成检索条件。每组至少命中一个词，按检索时可用的题名和摘要判断。后续补查不会改变本版筛选结果。</p></details>`;
  }
  let readState={}, readScope=null, readFocus=null, minAI="";
  function setReadScope(){
    readScope=selected.size?new Set(selected):new Set(matches().map(x=>x.p.key));
    if(readScope.size===data.papers.length)readScope=null;
  }
  function readPapers(){
    return data.papers.filter(p=>(!readScope||readScope.has(p.key)) && hasAbstract(p)
      && !p.abstract_source?.startsWith("OpenAIRE") && (!minAI || p.ai_score>=Number(minAI)));
  }
  function readingPage(){
    const job=data.reading;
    if(readFocus===null)readFocus=job?.focus||"";
    $("body").innerHTML=`<section class="xp-box xp-read-controls">
      <div class="xp-group"><strong>AI 统读</strong>
        <span class="xp-fill xp-meta" id="xp-readCount"></span>
        <select id="xp-readAI" aria-label="统读最低 AI 评分"><option value="">不限 AI 分</option>
          ${[5,6,7,8,9].map(n=>`<option value="${n}">AI 分 ≥ ${n}</option>`).join("")}</select>
        <button type="button" class="secondary small-btn" data-action="readAll" id="xp-readAll" hidden>切换到全部</button>
        <button type="button" data-action="readStart" id="xp-readStart">开始统读</button>
      </div>
      <details ${job?"":"open"}><summary>自定义统读要求${readFocus?" · 已设置":""}</summary>
      <textarea rows="2" id="xp-readFocus" maxlength="1000" aria-label="统读要求" placeholder="可选 · 例如：每篇用了哪些大模型和模拟软件？是否开源？请区分计算预测和实验验证。">${esc(readFocus)}</textarea></details>
      <div class="xp-meta">开始后将主题、要求、题名及原文摘要发送至 ${esc(data.model||"当前模型")}，可能产生费用。相同条件复用结果。</div>
      <div id="xp-readProgress" aria-live="polite"></div>
    </section><div id="xp-readOutput"></div>`;
    $("readAI").value=minAI;
    $("readAI").onchange=e=>{minAI=e.target.value;updateReading();};
    $("readFocus").oninput=e=>{readFocus=e.target.value;};
    updateReading();
  }
  function readCount(){
    const n=readPapers().length, size=readScope?.size??data.papers.length;
    $("readCount").textContent=`${readScope?"当前范围":"本版"} ${size} 篇 · 可统读 ${n} 篇 · 跳过 ${size-n} 篇`;
    $("readAll").hidden=!readScope&&!minAI;
    $("readStart").disabled=!n||!!data.reading?.running;
    $("readStart").textContent=data.reading?.running?"统读中…":"开始统读";
  }
  function readResults(){
    return data.papers.filter(p=>data.reading.cards[p.key]).map(p=>({...p,card:data.reading.cards[p.key]}));
  }
  function updateReading(){
    readCount();
    const j=data.reading;
    if(!j)return;
    const ps=readResults(), total=Object.keys(j.hashes).length;
    if(readState.token!==j.token)readState={token:j.token};
    const eligible=new Set(readPapers().map(p=>p.key));
    const scope=ps.filter(p=>eligible.has(p.key));
    const limited=scope.length!==ps.length;
    $("readProgress").innerHTML=`<div class="xp-group">
      <b>${j.running?esc(j.phase):j.error||j.failed.length?"部分完成":"统读完成"} · ${ps.length} / ${total} 篇</b>
      <span class="xp-fill xp-meta">复用 ${j.reused} 篇 · ${esc(j.model)}</span>
      ${!j.running&&(j.error||j.failed.length)?btn("readRetry","继续上次统读"):""}
      ${ps.length?btn("readMD","导出全部 Markdown")+btn("readExcel","导出全部 Excel"):""}
      </div>
      ${j.running?`<progress style="width:100%;accent-color:#12635d" value="${ps.length}" max="${total}"></progress>`:""}
      ${j.error||j.failed.length?`<p class="xp-warning">${esc(j.error)} ${j.failed.length?"未完成的文献编号 "+esc(j.failed.join("、")):""}</p>`:""}
      <div class="xp-meta">${limited?`当前范围已生成 ${scope.length} 篇 · 清除筛选后查看全部已生成结果与整体归纳`:"本次已生成结果"} · ${esc(j.focus||"通用统读")} · 仅基于摘要，推断需核对原文</div>`;
    ReadView.render($("readOutput"),scope,limited?[]:j.overview,{journalLine,esc,state:readState,
      pick:rank=>action("pick",data.papers.findIndex(p=>p.rank===rank))});
  }
  function readDownload(content,ext){
    const url=URL.createObjectURL(new Blob([content],{type:"application/octet-stream"}));
    const a=document.createElement("a");
    a.download=`AI统读-${id}-v${data.version}.${ext}`;a.href=url;a.click();
    setTimeout(()=>URL.revokeObjectURL(url),5000);
  }
  async function readingAction(a){
    const j=data.reading;
    if(a==="readAll"){readScope=null;minAI="";readingPage();return;}
    if(a==="readExcel"){
      const res=await post("readExcel",{id,version:data.version});
      readDownload(Uint8Array.from(atob(res.file),c=>c.charCodeAt(0)),"xlsx");return;
    }
    if(a==="readMD"){
      const lines=["# "+data.item.name,data.item.query,j.model+" · 仅基于摘要",j.focus,"## 整体归纳",
        ...j.overview.map(r=>r.section+" · "+r.text+" ["+r.ranks.join(", ")+"]")];
      for(const p of readResults()){
        const c=p.card;
        lines.push("## "+p.rank+". "+c.title_zh,p.title,[p.journal,p.year,p.doi].filter(Boolean).join(" · "),
          c.summary,"研究问题 · "+c.problem,"研究方法 · "+c.method,"核心发现 · "+c.findings,
          c.focus_answer,"AI 启发 · "+c.insight,"待核实 · "+c.limits);
      }
      readDownload(lines.filter(Boolean).join("\n\n"),"md");return;
    }
    const retry=a==="readRetry";
    const keys=retry?Object.keys(j.hashes):readPapers().map(p=>p.key);
    await post("readBatch",{id,version:data.version,keys,focus:retry?j.focus:readFocus});
    await refresh();
  }
  function chart(key,title){
    const counts=new Map();
    for(const x of data.papers) {
      let values=[x[key]];
      if(key==="authors")values=(x.authors||"").split(/[,;] */);
      if(key==="terms")values=(x.title.toLowerCase().match(/[a-z0-9]{3,}/g)||[])
        .filter(w=>!["and","the","via","for","from","into","with","using","through","based","over","their","toward","towards"].includes(w));
      for(const value of new Set(values)) if(value)counts.set(value,(counts.get(value)||0)+1);
    }
    const entries=[...counts].sort((a,b)=>b[1]-a[1]).slice(0,6);
    return `<section class="xp-box"><strong>${title}</strong>${entries.map(([k,n])=>`<div class="row xp-meta"><span class="xp-fill">${esc(k)}</span>${n}</div>
      <div class="xp-bar" style="width:${n*100/entries[0][1]}%"></div>`).join("")||" · 暂无数据"}</section>`;
  }
  function renderTab(){
    const ps=data.papers;
    announce(tab);
    $("tabs").innerHTML=tabbar("tab",tabs,tab);
    const body=$("body");
    if(tab==="log"){
      body.innerHTML=`<div class="xp-box"><b>原始请求</b><div class="xp-note">${esc(data.item.query)} ${esc(data.item.focus)}</div>
        ${conditionText(data.item)?`<p class="xp-meta">${esc(conditionText(data.item))}</p>`:""}
        <p>实际检索 · 版本 ${Number(data.version)}</p><div class="xp-note">${esc((data.queries||[]).join("\\n"))}</div>
        <p class="xp-meta">创建于 ${date(data.item.created)} · 上次更新 ${date(data.item.updated)}</p>
        ${btn("delete","删除探索","","danger")}</div>`;
      return;
    }
    if(!ps.length) {body.innerHTML=empty(data.item.status==="running"?"正在汇总候选文献…":"暂无结果。请查看检索记录或调整检索条件。");return;}
    if(tab==="reading"){readingPage();return;}
    if(tab==="overview"){
      body.innerHTML=`<div class="xp-strip">${[[data.total??ps.length,"去重后候选"],[ps.length,"本版保留"],[ps.filter(p=>p.new).length,"新增"],[ps.filter(p=>p.saved).length,"已入库"],[ps.filter(p=>p.zotero).length,"已关联 Zotero"]].map(([n,t])=>`<div class="xp-box xp-meta"><strong>${Number(n)}</strong>${t}</div>`).join("")}</div>
        <div class="row"><b class="xp-fill">优先阅读 · 按检索相关性</b>${btn("tab","全部文献 →","papers")}</div>
        ${ps.slice(0,5).map((p,i)=>row(p,i,false)).join("")}
        <div class="xp-layout">${chart("journal","主要期刊")}${chart("year","发表年份 · 按数量")}</div>
        <div class="xp-layout">${chart("terms","标题高频词 · 篇数")}${chart("authors","常见作者 · 按署名统计")}</div>`;
    }else if(tab==="papers") papers();
    else if(tab==="ai") ai();
    else if(tab==="graph") graph();
  }
  const journalLine=API.journalLine;
  function rankMatch(p,filter){
    if(!filter)return true;
    if(filter==="top")return p.cas_top;
    if(filter==="cas12")return [1,2].includes(Number(p.cas_zone));
    if(filter==="none")return !p.cas_zone&&!p.jcr;
    return filter===p.jcr||filter===String(p.cas_zone);
  }
  function translatedTitle(p){
    if(!p.title_zh || p.title_zh===p.title)return "";
    const source=[p.title_model||p.model,p.title_time].filter(Boolean).join(" · ");
    return `<div class="xp-zh" title="${esc(source)}" lang="zh-CN">${esc(p.title_zh)}</div>`;
  }
  function summaryLine(p){
    const summary=data.reading?.cards?.[p.key]?.summary;
    return summary?`<div class="xp-summary"><b>AI 统读</b> ${esc(summary)}</div>`:"";
  }
  function checkKindLabel(k){return {must:"必须",prefer:"优先",exclude:"排除"}[k]||String(k||"");}
  function checkStatusLabel(s,kind){
    if(kind==="exclude")return {met:"命中排除",unmet:"未命中排除"}[s]||"待核验";
    return {met:"满足",partial:"部分满足",unmet:"未满足",unknown:"待核验"}[s]||"待核验";
  }
  function agentChecksBadge(p){
    const checks=Array.isArray(p.agent_checks)?p.agent_checks:[];
    const conflict=String(p.agent_conflict??"").trim();
    const failed=String(p.agent_error??"").trim();
    const unjudged=Boolean(p.agent_unjudged);
    const parts=[];
    if(failed)parts.push(`<span class="xp-mark xp-check-error" title="${esc(failed)}">判读失败</span>`);
    if(unjudged)parts.push('<span class="xp-mark xp-check-unjudged" title="预算用尽或尚未处理，未完成判读，不代表主题不符">未判读</span>');
    if(conflict)parts.push(`<span class="xp-mark xp-check-conflict" title="${esc(conflict)}">判据冲突</span>`);
    if(!checks.length){
      if(!parts.length&&data.agent)parts.push('<span class="xp-mark xp-check-unknown" title="该文献尚未完成判据核验">未判读</span>');
      return parts.length?parts.join(" ")+" ":"";
    }
    const unmet=checks.filter(c=>c?.status==="unmet"&&c.kind!=="exclude");
    const partial=checks.filter(c=>c?.status==="partial");
    const unknown=checks.filter(c=>c?.status==="unknown"||!["met","partial","unmet"].includes(c?.status));
    const excluded=checks.some(c=>c?.kind==="exclude"&&c.status==="met");
    if(excluded&&!conflict)parts.push('<span class="xp-mark xp-check-unmet" title="命中排除判据">命中排除</span>');
    else if(unmet.some(c=>c?.kind==="must"))parts.push('<span class="xp-mark xp-check-unmet" title="必选判据未满足">必选未满足</span>');
    else if(unmet.length)parts.push(`<span class="xp-mark xp-check-unmet">未满足 ${unmet.length}</span>`);
    if(partial.length)parts.push(`<span class="xp-mark xp-check-partial">部分满足 ${partial.length}</span>`);
    if(unknown.length)parts.push(`<span class="xp-mark xp-check-unknown">待核验 ${unknown.length}</span>`);
    if(!excluded&&!unmet.length&&!partial.length&&!unknown.length&&!conflict&&!failed&&!unjudged)parts.push('<span class="xp-mark xp-check-met">判据均满足</span>');
    return parts.length?parts.join(" ")+" ":"";
  }
  function authorStatusBadge(p){
    if(p.author_status==="confirmed")return '<span class="xp-mark xp-author-confirmed" title="目标作者身份已确认">作者已确认</span> ';
    if(p.author_status==="unknown")return '<span class="xp-mark xp-author-unknown" title="目标作者身份信息缺失或待核验">作者待核验</span> ';
    return "";
  }
  function rowMeta(p){
    const warning=identityWarning(p);
    const suppressAgentTier=Boolean(String(p.agent_error??"").trim())||Boolean(p.agent_unjudged)||Boolean(String(p.agent_conflict??"").trim());
    return `${warning?`<span class="xp-mark xp-identity-warn" title="${esc(warning)}">身份待核验</span> `:""}${authorStatusBadge(p)}${agentChecksBadge(p)}${p.ai_score!=null?`<span class="xp-mark">AI ${esc(p.ai_score)}</span> `:""}${p.agent_tier&&!suppressAgentTier?`<span class="xp-mark">智能体 · ${esc(agentTierLabel(p.agent_tier))}</span> `:""}${meta(p)}`;
  }
  function rowSummaryHtml(p){
    const warning=identityWarning(p);
    const warningHtml=warning?`<div class="xp-warning xp-identity-warning"><b>身份待核验</b> ${esc(warning)}</div>`:"";
    const summary=summaryLine(p);
    return warningHtml+(summary||`<div class="xp-meta xp-reason">${esc(p.ai_reason||p.reason)}</div>`);
  }
  function row(p,i,selectable){
    const isSelected=selectable&&selected.has(p.key);
    return `<div class="xp-item ${selectable&&i===active?"active":""}" data-index="${i}" ${selectable?`role="option" aria-selected="${isSelected?"true":"false"}"`:""}>
      ${selectable?`<input type="checkbox" aria-label="选择第 ${i+1} 篇" data-check="${i}" ${isSelected?"checked":""}>`:""}
      <div class="xp-fill">
        <div class="xp-rowJournal">${journalLine(p)}</div>
        <div class="xp-meta"><span class="xp-label">#${i+1} · ${Number(p.score).toFixed(1)}</span> <span class="xp-rowMeta">${rowMeta(p)}</span></div>
        ${btn("pick",p.title,i,"xp-text")}
        <div class="xp-zh-slot">${translatedTitle(p)}</div>
        <div class="xp-rowSummary">${rowSummaryHtml(p)}</div>
      </div></div>`;
  }
  function sortRulesFromDom(){
    const rules=[];
    root.querySelectorAll("#xp-sortRules .xp-sort-rule").forEach(row=>{
      const field=row.querySelector(".xp-sort-field")?.value;
      const dir=row.querySelector(".xp-sort-dir")?.value==="desc"?"desc":"asc";
      if(field)rules.push({field,dir});
    });
    return normalizeSortRules(rules);
  }
  function currentSortRules(){
    if(tab==="papers"&&$("sortRules")&&$("sort"))return sortRulesFromDom();
    const stored=paperViews.get(viewKey());
    if(stored?.sortRules)return normalizeSortRules(stored.sortRules);
    if(stored?.fields?.sort)return normalizeSortRules([{field:stored.fields.sort,dir:stored.fields.sortDir}]);
    return normalizeSortRules([]);
  }
  function renderSortControls(input){
    const bar=$("sortRules");
    if(!bar)return;
    const rules=normalizeSortRules(input===undefined?currentSortRules():input);
    const usedAll=new Set(rules.map(rule=>rule.field));
    bar.innerHTML=rules.map((rule,index)=>{
      const primary=index===0;
      const otherUsed=new Set(rules.filter((_,j)=>j!==index).map(r=>r.field));
      const fieldOptions=Object.entries(SORT_FIELDS).filter(([key])=>
        primary||(key!=="original"&&(key===rule.field||!otherUsed.has(key)))
      ).map(([key,label])=>`<option value="${key}" ${key===rule.field?"selected":""}>${esc(label)}</option>`).join("");
      return `<div class="xp-sort-rule ${primary?"primary":""}" data-sort-rule="${index}">
        <span class="xp-sort-priority">${primary?"主排序":"次级 "+index}</span>
        <label class="xp-field"><span>字段</span><select ${primary?'id="xp-sort"':""} class="xp-sort-field" aria-label="${primary?"排序字段":"次级排序字段 "+index}">${fieldOptions}</select></label>
        <label class="xp-field"><span>方向</span><select ${primary?'id="xp-sortDir"':""} class="xp-sort-dir" aria-label="${primary?"排序方向":"次级排序方向 "+index}"><option value="asc" ${rule.dir==="asc"?"selected":""}>升序 ↑</option><option value="desc" ${rule.dir==="desc"?"selected":""}>降序 ↓</option></select></label>
        ${primary?"":`<button type="button" class="secondary small-btn xp-sort-remove" data-action="removeSortRule" data-value="${index}" aria-label="删除次级排序规则 ${index}">删除</button>`}
      </div>`;
    }).join("");
    bar.querySelectorAll(".xp-sort-field").forEach(sel=>{
      sel.onchange=()=>{
        const idx=Number(sel.closest(".xp-sort-rule")?.dataset.sortRule);
        if(!Number.isInteger(idx))return;
        const next=rules.map(rule=>({...rule}));
        if(!next[idx])return;
        const prev=next[idx].field;
        if(idx===0&&sel.value==="original"){
          renderSortControls([{field:"original",dir:"asc"}]);
          renderList();
          return;
        }
        next[idx].field=sel.value;
        if(sel.value==="original")next[idx].dir="asc";
        else if(prev==="original"||!next[idx].dir)next[idx].dir="desc";
        renderSortControls(next);
        renderList();
      };
    });
    bar.querySelectorAll(".xp-sort-dir").forEach(sel=>{
      sel.onchange=()=>{
        const idx=Number(sel.closest(".xp-sort-rule")?.dataset.sortRule);
        if(!Number.isInteger(idx))return;
        const next=rules.map(rule=>({...rule}));
        if(!next[idx])return;
        next[idx].dir=sel.value==="asc"?"asc":"desc";
        renderSortControls(next);
        renderList();
      };
    });
    const add=$("addSort");
    if(add){
      const canAdd=Object.keys(SORT_FIELDS).some(key=>key!=="original"&&!usedAll.has(key));
      add.disabled=!canAdd;
      add.title=canAdd?"":"已使用全部排序字段";
    }
  }
  function addSortRule(){
    const rules=currentSortRules();
    const used=new Set(rules.map(rule=>rule.field));
    const preferred=["year","impact_factor","citations","ai_score","agent_tier","score"];
    const field=preferred.find(key=>!used.has(key))
      ||Object.keys(SORT_FIELDS).find(key=>key!=="original"&&!used.has(key));
    if(!field)return;
    const next=rules.length===1&&rules[0].field==="original"
      ?[{field,dir:"desc"}]
      :[...rules,{field,dir:"desc"}];
    renderSortControls(next);
    renderList();
  }
  function removeSortRule(index){
    const rules=currentSortRules();
    if(!Number.isInteger(index)||index<=0||index>=rules.length)return;
    renderSortControls(rules.filter((_,i)=>i!==index));
    renderList();
  }
  function resetSortRules(){
    renderSortControls([{field:"original",dir:"asc"}]);
    renderList();
  }
  function resetFilterFields(keepSort=true){
    for(const key of listFields){
      if(keepSort&&(key==="sort"||key==="sortDir"))continue;
      const field=$(key);
      if(!field)continue;
      if(field.type==="checkbox")field.checked=false;
      else if(field.tagName==="SELECT")field.selectedIndex=0;
      else field.value="";
    }
    if(!keepSort)renderSortControls([{field:"original",dir:"asc"}]);
  }
  function papers(){
    const journals=[...new Set(data.papers.map(p=>p.journal).filter(Boolean))].sort();
    $("body").innerHTML=`<div class="xp-filterbar" role="search" aria-label="筛选文献">
      <label class="xp-field xp-field-wide"><span>搜索</span><input id="xp-term" type="search" placeholder="中英文标题、作者、DOI、摘要"></label>
      <label class="xp-field"><span>期刊</span><select id="xp-journal" aria-label="期刊"><option value="">全部期刊</option>${journals.map(j=>`<option>${esc(j)}</option>`).join("")}</select></label>
      <label class="xp-field"><span>期刊等级</span><select id="xp-rank" aria-label="期刊等级"><option value="">全部等级</option>
        <option value="top">中科院 TOP</option><option value="cas12">中科院 1–2 区</option>${[1,2,3,4].map(z=>`<option value="${z}">中科院 ${z}区</option>`).join("")}
        ${[1,2,3,4].map(q=>`<option value="Q${q}">JCR Q${q}</option>`).join("")}
        <option value="none">分区未匹配</option></select></label>
      <label class="xp-field"><span>川大分级</span><select id="xp-scu" aria-label="川大分级" ${data.scu_available?"":"disabled"}>
        <option value="">${data.scu_available?"川大全部等级":"川大目录未加载"}</option>
        ${["A","A-","B","C","D","E"].map(g=>`<option value="${g}">川大 ${g}</option>`).join("")}
        <option value="none">川大未匹配</option></select></label>
      <label class="xp-field"><span>摘要状态</span><select id="xp-abstractFilter" aria-label="摘要状态"><option value="">全部摘要状态</option><option value="available">有摘要或描述</option><option value="missing">无摘要或描述</option><option value="translated">已译摘要</option><option value="pending">有摘要或描述待翻译</option></select></label>
      <label class="xp-field"><span>范围</span><select id="xp-flags" aria-label="范围"><option value="">全部候选</option><option value="new">本版新增</option><option value="oa">开放获取</option><option value="saved">已入库</option><option value="zotero">已关联 Zotero</option></select></label>
      ${data.papers.some(p=>p.author_status)?'<label class="xp-field"><span>作者核验</span><select id="xp-authorFilter" aria-label="作者核验"><option value="">全部</option><option value="confirmed">已确认本人</option><option value="unknown">待核验</option></select></label>':""}
      <label class="xp-field"><span>最低检索分</span><select id="xp-min" aria-label="最低检索相关性"><option value="0">全部分数</option><option value="5">≥ 5 分</option><option value="7">≥ 7 分</option><option value="8">≥ 8 分</option><option value="9">≥ 9 分</option></select></label>
      <label class="xp-field xp-field-num"><span>最低 IF</span><input id="xp-minIF" type="number" min="0" step="0.1" placeholder="不限"></label>
      <label class="xp-field xp-field-num"><span>年份从</span><input id="xp-yearFrom" type="number" min="1000" max="2100" placeholder="起始"></label>
      <label class="xp-field xp-field-num"><span>年份至</span><input id="xp-yearTo" type="number" min="1000" max="2100" placeholder="截止"></label>
      <label class="xp-field xp-check"><input type="checkbox" id="xp-excludeConf"> <span>排除会议论文</span></label>
      </div>
      <div class="xp-sortbar" id="xp-sortbar" role="group" aria-label="排序方式">
        <span class="xp-sort-title">排序</span>
        <div class="xp-sort-rules" id="xp-sortRules"></div>
        <div class="xp-sort-actions">
          <button type="button" class="secondary small-btn" id="xp-addSort" data-action="addSortRule">＋ 添加次级规则</button>
          <button type="button" class="secondary small-btn" id="xp-resetSort" data-action="resetSort">恢复默认排序</button>
        </div>
        <span class="xp-meta xp-sort-hint">按优先级逐级比较，各字段方向独立；缺失值排在最后，同值回退原始排名，编号不变</span>
      </div>
      <div class="row xp-actions-row">${btn("all","全选筛选结果")}${btn("clear","清空选择")}${btn("resetFilters","清除筛选")}<span class="xp-fill xp-meta" id="xp-count"></span>
      ${btn("tab","AI 统读","reading")}${btn("translate","翻译标题")}${btn("translateAbstract","翻译摘要")}${btn("save","加入文献库")}${btn("zotero","导入 Zotero")}${btn("copyDoi","复制 DOI")}${btn("export","导出 / Zotero 文件")}${btn("tab","AI 调研","ai","")}</div>
      <div class="xp-layout"><div class="xp-list-col"><div class="xp-list" id="xp-list" tabindex="0" aria-label="文献列表"></div><div class="xp-list-pages" id="xp-listPages" hidden></div></div><aside class="xp-panel xp-box" id="xp-panel" aria-label="论文详情" tabindex="-1"></aside></div>`;
    const previous=paperViews.get(viewKey());
    for(const key of listFields){
      if(key==="sort"||key==="sortDir")continue;
      const field=$(key);
      if(!field)continue;
      if(previous&&!field.disabled)setFieldValue(field,previous.fields?.[key]);
      if(field.tagName==="SELECT"||field.type==="checkbox")field.onchange=()=>{listPage=1;renderList();};
      else field.oninput=()=>{listPage=1;renderList();};
    }
    const previousRules=previous?.sortRules?.length
      ?previous.sortRules
      :(previous?.fields?.sort?[{field:previous.fields.sort,dir:previous.fields.sortDir}]:[]);
    renderSortControls(previousRules);
    if(previous&&Number.isInteger(previous.active)&&data.papers[previous.active])active=previous.active;
    else if(!data.papers[active])active=0;
    renderList();
    if(previous){
      $("list").scrollTop=previous.top||0;
      if(active===previous.active)$("panel").scrollTop=previous.panel||0;
    }
  }
  function reveal(index){
    if(!data.papers[index])return;
    if(!matches().some(x=>x.i===index)){
      // A link from the graph or overview may point outside the current filters.
      resetFilterFields(true);
    }
    active=index;
    detailClosed=false;
    renderList({followActive:true});
    $("list").querySelector(".active")?.scrollIntoView({block:"nearest"});
  }
  function matches(){
    const fields=paperViews.get(viewKey())?.fields;
    const val=k=>{
      const el=tab==="papers"&&$("list")?$(k):null;
      if(el)return el.type==="checkbox"?(el.checked?"1":""):el.value;
      return fields?.[k]??"";
    };
    const num=k=>{
      const raw=String(val(k)).trim();
      if(raw==="")return null;
      const n=Number(raw);
      return Number.isFinite(n)?n:null;
    };
    const term=String(val("term")).trim().toLowerCase(), journal=val("journal"), rank=val("rank"), flag=val("flags");
    const rules=currentSortRules();
    const state=val("abstractFilter"), scu=val("scu"), authorFilter=val("authorFilter");
    const minScore=Number(val("min"))||0;
    const minIF=num("minIF"), yearFrom=num("yearFrom"), yearTo=num("yearTo");
    const excludeConf=val("excludeConf")==="1";
    const accepts=p=>!state || ({available:hasAbstract(p),missing:!hasAbstract(p),translated:p.abstract_zh,pending:hasAbstract(p)&&!p.abstract_zh})[state];
    const list=data.papers.map((p,i)=>({p,i})).filter(({p})=>{
      if(excludeConf&&isConferencePaper(p))return false;
      if(minIF!=null){
        const value=sortValue(p,"impact_factor");
        if(value==null||value<minIF)return false;
      }
      if(yearFrom!=null||yearTo!=null){
        const year=paperYear(p);
        if(year<=0)return false;
        if(yearFrom!=null&&year<yearFrom)return false;
        if(yearTo!=null&&year>yearTo)return false;
      }
      return accepts(p)&&(!scu||(p.scu_grade||"none")===scu)&&(!authorFilter||(p.author_status||"unknown")===authorFilter)&&rankMatch(p,rank)&&(!journal||p.journal===journal)&&(!flag||p[flag])&&
        Number(p.score)>=minScore&&
        [p.title,p.title_zh,p.abstract,p.abstract_zh,p.doi,p.authors].join(" ").toLowerCase().includes(term);
    });
    list.sort((a,b)=>comparePapersMulti(a,b,rules));
    return list;
  }
  function captureFocusInfo(){
    const el=document.activeElement;
    if(!el)return null;
    if($("list")?.contains(el)){
      if(el.matches("[data-check]"))return {scope:"list",type:"check",index:el.dataset.check};
      const button=el.closest("[data-action]");
      if(button)return {scope:"list",action:button.dataset.action,value:button.dataset.value};
    }
    if($("panel")?.contains(el)){
      const button=el.closest("[data-action]");
      if(button)return {scope:"panel",action:button.dataset.action,value:button.dataset.value};
    }
    return null;
  }
  function restoreFocusInfo(info){
    if(!info)return;
    const scope=info.scope==="list"?$("list"):$("panel");
    if(!scope)return;
    let el=null;
    if(info.type==="check")el=scope.querySelector(`[data-check="${info.index}"]`);
    else if(info.action){
      el=Array.from(scope.querySelectorAll("[data-action]"))
        .find(b=>b.dataset.action===info.action&&b.dataset.value===info.value);
    }
    if(el)el.focus({preventScroll:true});
  }
  function renderList(opts={}){
    const focusInfo=opts.preserveFocus?captureFocusInfo():null;
    const list=matches();
    if(!list.some(x=>x.i===active)) active=list[0]?.i??0;
    const size=listPageSize>0?listPageSize:Math.max(1,list.length);
    const totalPages=Math.max(1,Math.ceil(list.length/size));
    if(opts.followActive){
      const pos=list.findIndex(x=>x.i===active);
      if(pos>=0)listPage=Math.floor(pos/size)+1;
    }
    listPage=Math.max(1,Math.min(totalPages,listPage));
    const start=(listPage-1)*size;
    const pageItems=listPageSize>0?list.slice(start,start+size):list;
    $("list").innerHTML=pageItems.map(({p,i})=>row(p,i,true)).join("")||empty("没有匹配的论文");
    const pager=$("listPages");
    if(pager){
      if(list.length>50){
        pager.hidden=false;
        pager.innerHTML=`<button type="button" class="secondary small-btn" data-action="listPage" data-value="${listPage-1}" ${listPage<=1?"disabled":""}>上一页</button>
          <span class="xp-meta">第 ${listPage} / ${totalPages} 页 · 本页 ${start+1}–${start+pageItems.length} / 共 ${list.length} 篇</span>
          <button type="button" class="secondary small-btn" data-action="listPage" data-value="${listPage+1}" ${listPage>=totalPages?"disabled":""}>下一页</button>
          <label class="xp-meta">每页 <select id="xp-pageSize" aria-label="每页篇数">${[50,100,200,0].map(n=>`<option value="${n}" ${n===listPageSize?"selected":""}>${n?n+" 篇":"全部"}</option>`).join("")}</select></label>`;
        $("pageSize").onchange=e=>{listPageSize=Number(e.target.value)||0;listPage=1;renderList();$("list").scrollTop=0;};
      }else{
        pager.hidden=true;
        pager.innerHTML="";
      }
    }
    $("count").textContent=`匹配 ${list.length} 篇 · 共选 ${selected.size} 篇`;
    const showPanel=list.length&&!detailClosed;
    $("panel").hidden=!showPanel;
    if(showPanel) panel();
    else $("panel").innerHTML="";
    if(focusInfo)restoreFocusInfo(focusInfo);
  }
  function hasAbstract(p){
    return Boolean(p.abstract?.trim());
  }
  function renderAbstractStatus(){
    const bar=$("abstractBar");
    const job=data.abstract_job||{};
    const count=data.papers.filter(hasAbstract).length;
    const descriptions=data.papers.filter(p=>hasAbstract(p)&&isOpenAireDescription(p)).length;
    const missing=data.papers.filter(canFillAbstract).length;
    const counts=abstractStatusCounts(data.papers,job);
    const breakdown=[
      counts.checking&&`补查中 ${counts.checking}`,
      counts.untried&&`未补查 ${counts.untried}`,
      counts.failed&&`补查失败 ${counts.failed}`,
      counts.notFound&&`未获取 ${counts.notFound}`,
      counts.noDoi&&`无 DOI ${counts.noDoi}`,
      counts.retracted&&`已撤稿 ${counts.retracted}`,
      counts.identity&&`身份待核验 ${counts.identity}`
    ].filter(Boolean).join(" · ");
    bar.hidden=!data.papers.length;
    bar.innerHTML=`<b>原文摘要 ${count-descriptions} / ${data.papers.length}${descriptions?` · 文献描述 ${descriptions} 篇`:""}</b>
      <span class="xp-meta">已译 ${data.papers.filter(p=>p.abstract_zh).length} 篇 · 川大分级 ${data.papers.filter(p=>p.scu_grade).length} 篇 · 已入库 ${data.papers.filter(p=>p.saved).length} 篇 · Zotero ${data.papers.filter(p=>p.zotero).length} 篇</span>
      ${breakdown?`<span class="xp-meta">${esc(breakdown)}</span>`:""}
      <span class="xp-meta xp-fill">${job.running?`正在补全 ${Number(job.done)}/${Number(job.total)} · 已补 ${Number(job.found)} 篇`:esc(job.message||"")}</span>
      ${counts.staleAgent?`<span class="xp-mark xp-identity-warn" title="这些文献已有摘要或文献描述，但智能体判断仍基于仅标题">补查后尚未重新判读 ${counts.staleAgent} 篇</span>${btn("update","按原条件重新检索并判读","staleAgent")}`:""}
      ${missing&&!job.running?btn("abstracts",`补查本版摘要（${missing}）`):""}`;
  }
  function abstractView(p){
    const job=data.abstract_job||{};
    const errors=abstractErrorList(p);
    const errorDetails=errors.length?`<details class="xp-meta"><summary>查看补查记录</summary>${esc(errors.join("；"))}</details>`:"";
    if(!hasAbstract(p)){
      const status=abstractStatus(p,job);
      const hint=abstractStatusDetail(p,job);
      return `<div class="xp-group"><b>${esc(status)}</b>${job.running||!canFillAbstract(p)?"":btn("abstractOne","补全此篇摘要")}</div>
        ${hint?`<p class="xp-meta">${esc(hint)}</p>`:""}
        ${errorDetails}`;
    }
    const source=esc(p.abstract_source||"检索结果");
    const ref=/^https?:\/\//i.test(p.abstract_url)?`<a href="${esc(p.abstract_url)}" target="_blank" rel="noopener noreferrer">${source} ↗</a>`:source;
    const hint=abstractStatusDetail(p,job);
    return `${p.abstract_zh?`<b>${isOpenAireDescription(p)?"文献描述译文":"中文摘要译文"}</b><span class="xp-meta"> · ${esc(p.abstract_model||"AI 翻译")}</span>
        <div lang="zh-CN" class="xp-note xp-abstract-zh">${esc(p.abstract_zh)}</div>`:""}
      <div class="xp-group"><b>${isOpenAireDescription(p)?"文献描述（未经出版社核验）":"原文摘要"}</b>${p.abstract_zh?"":btn("translateAbstractOne","翻译此篇摘要")}</div>
      <div class="xp-meta">来源 · ${ref} ${date(p.abstract_date)}${isOpenAireDescription(p)?" · 仅有文献描述":""}</div>
      ${hint?`<p class="xp-meta">${esc(hint)}</p>`:""}
      <div class="xp-note">${esc(p.abstract)}</div>
      ${errorDetails}`;
  }
  function redrawPapers(){
    const listTop=$("list").scrollTop, panelTop=$("panel").scrollTop, previous=active;
    renderList({preserveFocus:true});
    $("list").scrollTop=listTop;
    if(active===previous)$("panel").scrollTop=panelTop;
  }
  function canFillAbstract(p){
    return !hasAbstract(p)&&p.doi&&!identityWarning(p)&&abstractErrorKind(abstractErrorList(p))!=="retracted";
  }
  async function fillAbstracts(single){
    if(data.abstract_job?.running)return "本版摘要正在补全";
    const keys=(single?[data.papers[active]]:data.papers).filter(canFillAbstract).map(p=>p.key);
    if(!keys.length)return "本版摘要已齐全";
    await post("abstracts",{id,version:data.version,keys});
    data.abstract_job={running:true,total:keys.length,done:0,found:0};
    await refresh(true);
  }
  async function startTranslation(kind,single){
    if(!Array.isArray(data.translation_jobs))throw Error("当前服务尚未加载后台翻译，请重启 PaperNexus 服务并刷新页面。");
    const scope=single?[data.papers[active]]:selected.size
      ?data.papers.filter(p=>selected.has(p.key)):matches().map(x=>x.p);
    if(!scope.length)return "当前没有匹配的文献";
    const pending=kind==="title"
      ?scope.filter(p=>p&&!p.title_zh)
      :scope.filter(p=>p&&hasAbstract(p)&&!p.abstract_zh);
    if(!pending.length)return kind==="title"
      ?"已有中文译名，无需重复翻译"
      :"没有可翻译的摘要。已跳过缺少原文或已有译文的论文。";
    if(kind==="abstract"&&!single&&!confirm(`将向 ${data.model||"当前模型"} 发送 ${pending.length} 篇原文摘要进行后台翻译，可能产生费用。继续吗？`))return;
    if(kind==="title"){
      const label=single?"当前论文":selected.size?"已勾选的文献":"当前筛选结果";
      if(!confirm(`${label}中有 ${pending.length} 篇待翻译。仅向 ${data.model||"当前模型"} 发送标题和编号，可能产生费用。继续吗？`))return;
    }
    const running=[...translationJobs.values()].find(job=>
      job.id===id&&job.version===data.version&&job.kind===kind&&job.status==="running");
    if(running)return `本版已有正在进行的${JOB_KIND_LABELS[kind]}任务，请在顶部查看进度。`;
    const keys=pending.map(p=>p.key);
    translationGeneration++;
    const res=await post("startTranslation",{id,version:data.version,kind,keys});
    translationGeneration++;
    if(!res?.ok||!res.job)throw Error(res?.error||"启动翻译任务失败");
    const job=applyJob(res.job);
    scheduleTranslationPoll(0);
    const label=JOB_KIND_LABELS[kind]||kind;
    if(job&&job.status==="running"){
      return `已开始${label}：${Number(job.total)} 篇${Number(job.skipped)?`，跳过 ${Number(job.skipped)} 篇`:""}，可继续浏览。`;
    }
    return `${label}已完成：成功 ${Number(job?.completed||0)} 篇${Number(job?.failed)?`，失败 ${Number(job.failed)} 篇`:""}${Number(job?.skipped)?`，跳过 ${Number(job.skipped)} 篇`:""}。`;
  }
  async function translateAbstracts(single){
    return startTranslation("abstract",single);
  }
  function identityWarningHtml(p){
    const warning=identityWarning(p);
    if(!warning)return "";
    return `<div class="xp-warning xp-identity-warning" role="note"><b>历史候选身份待核验</b><p>${esc(warning)}</p><p>该记录来自历史候选，尚未按当前检索重新核验。请通过「更新检索」重新核验后再保存或继续探索。</p></div>`;
  }
  function panelActionsHtml(p){
    const warning=identityWarning(p);
    return `${p.article_id?`<a href="/article/${Number(p.article_id)}" target="_blank" rel="noopener">文献库详情</a>`:(warning?"":btn("single","加入文献库"))}
      ${p.zotero_key&&/^[A-Z0-9]{8}$/.test(p.zotero_key)?`<a href="zotero://select/library/items/${esc(p.zotero_key)}">打开 Zotero</a>`:""}
      ${!p.title_zh?btn("translateOne","翻译此标题"):""}${warning?btn("update","更新检索","",""):p.doi?btn("expand","以此篇继续探索"):""}`;
  }
  function agentChecksHtml(p){
    const checks=Array.isArray(p.agent_checks)?p.agent_checks:[];
    const conflict=String(p.agent_conflict??"").trim();
    const failed=String(p.agent_error??"").trim();
    const unjudged=Boolean(p.agent_unjudged);
    const notices=[
      conflict?`<div class="xp-warning xp-agent-conflict"><b>判据冲突</b> ${esc(conflict)}</div>`:"",
      failed?`<div class="xp-warning xp-agent-failed"><b>判读失败</b> ${esc(failed)}</div>`:"",
      unjudged?'<div class="xp-warning xp-agent-unjudged"><b>未判读</b> 预算用尽、尚未处理或未完成判读；不代表主题不符。</div>':""
    ].join("");
    if(!checks.length){
      if(conflict||failed||unjudged){
        const heading=conflict?"判据核验 · 判据冲突":failed?"判据核验 · 判读失败":"判据核验 · 未判读";
        return `<div class="xp-box xp-checks"><b>${heading}</b>${notices}<p class="xp-meta">判读失败、未判读与判据冲突均不等同于主题不符或待核实；可核对原文或更新检索重试。</p></div>`;
      }
      return data.agent&&!p.agent_tier?'<div class="xp-box xp-checks"><b>判据核验 · 未判读</b><p class="xp-meta">该文献尚未完成判据核验，可能因预算用尽或技术失败；未处理不计为主题不符。</p></div>':"";
    }
    return `<div class="xp-box xp-checks"><b>判据核验</b>${notices}<ul class="xp-check-list">${checks.map(c=>{
      const status=["met","partial","unmet","unknown"].includes(c?.status)?c.status:"unknown";
      const kind=["must","prefer","exclude"].includes(c?.kind)?c.kind:"must";
      const evidence=String(c?.evidence??"").trim();
      const tone=kind==="exclude"?({met:"unmet",unmet:"met"}[status]||"unknown"):status;
      return `<li class="xp-check-item xp-check-${tone}"><div class="xp-check-head"><span class="xp-check-kind xp-kind-${kind}">${esc(checkKindLabel(kind))}</span><b>${esc(String(c?.label??"")||"未命名判据")}</b><span class="xp-check-status">${esc(checkStatusLabel(status,kind))}</span></div><div class="xp-meta xp-check-evidence">${evidence?esc(evidence):"暂无原文证据（资料不足，不代表主题不符）"}</div></li>`;
    }).join("")}</ul><p class="xp-meta">判据依据题名与可用摘要；资料不足单列为待核验，判读失败、未判读或判据冲突不计为不符。</p></div>`;
  }
  function authorStatusHtml(p){
    if(!p.author_status)return "";
    const confirmed=p.author_status==="confirmed";
    const items=Array.isArray(p.author_items)?p.author_items:[];
    const itemLines=items.map(it=>{
      if(typeof it==="string")return `<li>${esc(it)}</li>`;
      if(it&&typeof it==="object"){
        const parts=[it.name||it.author_name||it.display_name,it.role||it.position||it.author_role,it.affiliation||it.institution,it.status,it.reason||it.evidence||it.message].filter(v=>v!==undefined&&v!==null&&String(v).trim()!=="").map(v=>esc(String(v)));
        return `<li>${parts.length?parts.join(" · "):esc(JSON.stringify(it))}</li>`;
      }
      return "";
    }).filter(Boolean).join("");
    return `<div class="xp-box xp-author-status ${confirmed?"confirmed":"unknown"}"><b>作者身份 · ${confirmed?"已确认本人":"待核验"}</b>
      ${confirmed?"":'<p class="xp-meta">来源未明确记录目标作者的一作/通讯身份，或缺少作者角色信息；需核对原文作者信息。</p>'}
      ${itemLines?`<ul class="xp-author-items">${itemLines}</ul>`:""}</div>`;
  }
  function panelSummaryHtml(p){
    const conflict=String(p.agent_conflict??"").trim();
    const failed=String(p.agent_error??"").trim();
    const unjudged=Boolean(p.agent_unjudged);
    const stateLabel=conflict?"判据冲突":failed?"判读失败":unjudged?"未判读":agentTierLabel(p.agent_tier);
    return `${summaryLine(p)}${authorStatusHtml(p)}${agentChecksHtml(p)}<b>匹配依据</b><p>${esc(p.reason)}</p>
      ${(p.agent_tier||conflict||failed||unjudged)?`<div class="xp-box"><b>智能体判断 · ${esc(stateLabel)}${p.agent_basis&&!failed&&!unjudged&&!conflict?" · "+esc(p.agent_basis):""}${p.agent_verified?" · 摘录已匹配原文":""}</b>
        <p>${esc(p.agent_reason||"")}</p>
        ${p.agent_evidence?`<p class="xp-meta">原文证据：${esc(p.agent_evidence)}</p>`:""}
        ${conflict?`<p class="xp-warning xp-agent-conflict"><b>判据冲突</b> ${esc(conflict)}</p>`:""}
        ${failed?`<p class="xp-warning xp-agent-failed"><b>判读失败</b> ${esc(failed)}</p>`:""}
        ${unjudged?'<p class="xp-warning xp-agent-unjudged"><b>未判读</b> 预算用尽或尚未处理，不代表主题不符。</p>':""}</div>`:""}
      ${p.ai_reason||p.summary_zh?`<b>AI 解读 · ${esc(p.model)} · ${esc(p.basis)} · ${date(p.evaluated_at)} UTC</b><p>${esc(p.ai_reason)}</p><p>${esc(p.difference)}</p><p>${esc(p.summary_zh)}</p>`:""}`;
  }
  function panel(){
    const p=data.papers[active];
    if(!p)return;
    const link=p.doi?"https://doi.org/"+p.doi:p.url;
    $("panel").innerHTML=`<div class="xp-panel-head"><div class="xp-label">#${active+1} · ${esc((p.sources||[]).join(" / "))}</div>
      <button type="button" class="xp-panel-close" data-action="closeDetail" aria-label="关闭详情" title="关闭详情（Esc）">×</button></div>
      <div class="xp-rowJournal">${journalLine(p)}</div><h3>${esc(p.title)}</h3>
      <div class="xp-zh-slot" id="xp-panelTitleZh">${translatedTitle(p)}</div>
      <div class="xp-meta" id="xp-panelMeta">${esc(p.authors)}<br>${meta(p)}</div>
      <div id="xp-panelIdentity">${identityWarningHtml(p)}</div>
      ${data.scu_available?`<div class="xp-meta">${p.scu_grade?`川大 ${esc(p.scu_grade)} · ${esc(p.scu_field||"学科未注明")} · 目录第 ${Number(p.scu_page)} 页`:"川大分级未匹配"} · <a href="https://chromewebstore.google.com/detail/aikhhfekpgfmdcoloneojoijaaoomnen" target="_blank" rel="noopener noreferrer">分级助手${p.scu_version?" v"+esc(p.scu_version):""} ↗</a> · <a href="https://lib.scu.edu.cn/" target="_blank" rel="noopener noreferrer">校图书馆核对 ↗</a></div>`:""}
      ${p.metric_source==="cas2025"?'<div class="xp-meta">2025 版 · 中科院大类 / JCR 最佳分区 · <a href="https://github.com/yeahzelin/journal-rank-data" target="_blank" rel="noopener noreferrer">指标来源 ↗</a></div>':""}
      <div>${/^https?:\/\//i.test(link)?`<a href="${esc(link)}" target="_blank" rel="noopener noreferrer">${esc(p.doi||"访问原文")} ↗</a>`:""}</div>
      <div class="xp-group" id="xp-panelActions">${panelActionsHtml(p)}</div>
      <div id="xp-panelSummary">${panelSummaryHtml(p)}</div>
      <div id="xp-panelAbstract">${abstractView(p)}</div>
      ${p.others?.length?`<div class="xp-meta">也出现于 ${esc(p.others.join("、"))}</div>`:""}`;
    $("panel").scrollTop=0;
  }
  function ai(){
    const prompts=["总结研究现状与主要证据","用表格比较研究对象、方法、数据与局限","分析研究空白并说明证据范围","根据所选文献撰写有引用的综述草稿"];
    $("body").innerHTML=`<div class="xp-box"><b>${selected.size?"已选 "+selected.size+" 篇":"默认前 "+Math.min(10,data.papers.length)+" 篇"}</b>
      <div class="xp-group">${btn("tab","调整选文","papers")}${btn("score","评分、翻译与推荐理由")}</div>
      <p class="xp-meta">每次最多 20 篇。点击评分或提问，会将检索内容、选文题录和可用摘要发送至 ${esc(data.model||"当前模型")}，可能产生费用。结果需对照原文。</p>
      <div class="xp-group">${prompts.map(t=>btn("prompt",t,t)).join("")}</div>
      <textarea id="xp-question" maxlength="3000" rows="3" placeholder="围绕所选论文提问…">${esc(question)}</textarea>
      <div class="xp-group">${btn("ask","提交问题","","")}</div></div>
      ${data.answers.map(a=>`<div class="xp-box"><div class="xp-meta">${date(a.created)} · ${esc(a.model)} · 版本 ${Number(a.version)}</div>
      <h3>${esc(a.question)}</h3><div class="xp-note">${esc(a.answer)}</div>
      <div class="xp-group">${data.papers.map((p,i)=>a.keys?.includes(p.key)?btn("pick","#"+(i+1),i):"").join("")}</div></div>`).join("")}`;
    $("question").oninput=e=>question=e.target.value;
  }
  function network(ps){
    const nodes=ps.map((p,i)=>({p,i})).filter(({p})=>p.in_seed_refs||p.cites_seed||p.shared_refs).slice(0,20);
    if(!nodes.length)return empty("暂未取得当前结果与种子的引用关系。");
    const marks=nodes.map(({p,i},j)=>{
      const a=2*Math.PI*j/nodes.length;
      const x=Math.round(310+244*Math.sin(a)), y=Math.round(180-143*Math.cos(a));
      const color=p.cites_seed?"#346538":p.in_seed_refs?"#b4553a":"#746996";
      return {line:`<line x1="310" y1="180" x2="${x}" y2="${y}" stroke="${color}" opacity=".5" stroke-width="${Math.min(4,1+p.shared_refs/4)}"/>`,
        node:`<g class="xp-node" role="button" tabindex="0" aria-label="${esc(p.title)}" data-action="pick" data-value="${i}">
          <title>${esc(p.title)}</title><circle cx="${x}" cy="${y}" r="18" fill="${color}"/>
          <text x="${x}" y="${y+5}" text-anchor="middle" fill="white">${i+1}</text></g>`};
    });
    return `<div class="xp-map"><svg viewBox="0 0 620 360" aria-label="引用关系图">${marks.map(m=>m.line).join("")}
      <circle cx="310" cy="180" r="32" fill="var(--ink)"/><text x="310" y="185" fill="white" text-anchor="middle">种子</text>
      ${marks.map(m=>m.node).join("")}</svg>
      <div class="xp-meta">前 20 个关联节点 · 编号对应原排名 · <span style="color:#346538">● 引用种子</span> · <span style="color:#b4553a">● 种子引用</span> · <span style="color:#746996">● 仅共同参考</span></div></div>`;
  }
  function graph(){
    const ps=data.papers;
    if(!data.seed?.title) {
      $("body").innerHTML=empty("需要种子论文。请在文献列表选择一篇，点击「以此篇继续探索」。");
      return;
    }
    const branch=(t,fn)=>`<section class="xp-box"><b>${t} · ${ps.filter(fn).length}</b>
      ${ps.map((p,i)=>fn(p)?`<div class="xp-item">${btn("pick",`#${i+1}  ${p.title}${p.shared_refs?" · 共同参考 "+p.shared_refs:""}`,i,"xp-text")}</div>`:"").join("")}</section>`;
    $("body").innerHTML=`<div class="xp-meta">以本版候选中的已知关系展示。点击论文查看详情，同一篇可出现在多组。</div>
      <div class="xp-box"><div class="xp-label">种子论文</div><strong>${esc(data.seed.title)}</strong>${network(ps)}</div>
      <div class="xp-layout">${branch("↗ 种子引用",p=>p.in_seed_refs)}${branch("↙ 引用种子",p=>p.cites_seed)}</div>
      ${branch("共同参考文献",p=>p.shared_refs>0)}`;
  }
  function collectionPicker(){
    const root=$("modal");
    const picker=ZoteroPicker.create({
      els:{
        picker:$("picker"), tree:$("tree"), search:$("collectionSearch"), child:$("child"),
        addChild:$("addChild"), chosen:$("chosen"), destination:$("destination"),
        desktopNote:$("desktopNote"), confirm:root.querySelector('[data-action="confirm"]'),
      },
      rootLabel:"使用默认分类",
      newParentLabel:"我的文库",
      emptyTarget:"default",
      loadCollections:()=>post("zoteroCollections"),
    });
    picker.load();
    return ()=>{
      if(!$("child").hidden&&!$("child").value.trim())throw Error("请输入新分类名称");
      return picker.read();
    };
  }
  function syncLink(target){
    if(!target)return "";
    const coll=/^[A-Z0-9]{8}$/.test(target.collection_key||"")?target.collection_key:"";
    const items=(target.item_keys||[]).filter(k=>/^[A-Z0-9]{8}$/.test(k));
    if(coll&&items.length===1){
      return `<a href="zotero://select/library/collections/${esc(coll)}/items/${esc(items[0])}">在 Zotero 中定位</a>`;
    }
    if(coll){
      return `<a href="zotero://select/library/collections/${esc(coll)}">在 Zotero 中查看分类</a>`;
    }
    if(items.length===1){
      return `<a href="zotero://select/library/items/${esc(items[0])}">在 Zotero 中查看</a>`;
    }
    return "";
  }
  function renderSyncStatus(){
    const bar=$("syncBar");
    if(!bar)return;
    if(!syncState||syncState.eid!==id||syncState.version!==data.version){
      bar.hidden=true;
      bar.innerHTML="";
      return;
    }
    const s=syncState.sync||{};
    const st=s.status||"unavailable";
    const labels={
      synced:["xp-sync-ok","桌面已同步"],
      pending:["xp-sync-pending","等待同步"],
      unavailable:["xp-sync-warn","桌面端不可用"],
      timeout:["xp-sync-warn","同步超时"]
    };
    const [cls,label]=labels[st]||["xp-sync-warn","待核验"];
    const elapsed=Math.max(0,Math.floor((Date.now()-syncState.startedAt)/1000));
    const waitText=st==="pending"&&syncState.polling?`（已等待 ${elapsed}s / ${Math.round(SYNC_TIMEOUT_MS/1000)}s）`:"";
    const targetName=syncState.target?.collection_name?` · 分类「${syncState.target.collection_name}」`:"";
    const link=st==="synced"?syncLink(syncState.target):"";
    const recheck=st==="synced"?"":btn("recheckSync",st==="pending"?"立即检测":"重新检测");
    bar.hidden=false;
    bar.dataset.status=st;
    bar.innerHTML=`<div class="xp-sync-head">
        <span class="xp-badge xp-sync-cloud">云端已保存</span>
        <span class="xp-badge ${cls}">${esc(label)}</span>
        <span class="xp-meta xp-fill">${esc(syncState.cloudSummary)}${esc(targetName)}${esc(waitText)}</span>
        ${link}${recheck}${btn("dismissSync","关闭")}
      </div>
      <div class="xp-meta">${esc(s.message||"")}${s.hint?" "+esc(s.hint):""}</div>`;
  }
  async function runSyncCheck(seq,manual=false){
    if(!syncState||seq!==syncSeq||!syncState.target)return;
    try{
      const res=await post("zoteroSyncStatus",{target:syncState.target});
      if(!syncState||seq!==syncSeq)return;
      if(res.status==="synced"||res.status==="unavailable"){
        syncState.sync=res;
        stopSyncPoll();
        renderSyncStatus();
        return;
      }
      if(Date.now()>=syncState.deadline){
        syncState.sync={
          ...res,
          status:"timeout",
          reason:"timeout",
          message:"云端已保存，但桌面端在限定时间内尚未同步完成。",
          hint:"Zotero 本地 API 暂不支持外部直接触发同步，请在 Zotero 桌面端右上角点击同步按钮（无需重启），再点击「重新检测」。正常同步延迟无需重复导入。若刚在桌面端删除，请先完成同步，再重新导入。"
        };
        stopSyncPoll();
        renderSyncStatus();
        return;
      }
      syncState.sync=res;
      syncState.polling=true;
      renderSyncStatus();
      clearTimeout(syncTimer);
      syncTimer=setTimeout(()=>{
        if(!root.hidden&&syncState&&seq===syncSeq)runSyncCheck(seq,false);
      },SYNC_POLL_MS);
    }catch(e){
      if(!syncState||seq!==syncSeq)return;
      syncState.sync={
        ...(syncState.sync||{}),
        cloud_saved:true,
        status:"unavailable",
        desktop_reachable:false,
        message:manual?"暂无法核验桌面同步状态（云端记录已保存）。":"轮询桌面同步状态中断（云端记录已保存）。",
        hint:"可稍后点击「重新检测」，无需重复导入。"
      };
      stopSyncPoll();
      renderSyncStatus();
    }
  }
  function beginSyncTracking(result){
    stopSyncPoll();
    if(!result?.zotero_target||!result?.zotero_sync)return;
    syncSeq++;
    const seq=syncSeq;
    syncState={
      eid:id,
      version:data.version,
      cloudSummary:result.message||"Zotero 云端已保存",
      target:result.zotero_target,
      sync:result.zotero_sync,
      startedAt:Date.now(),
      deadline:Date.now()+SYNC_TIMEOUT_MS,
      polling:result.zotero_sync.status==="pending"
    };
    renderSyncStatus();
    if(syncState.sync.status==="pending"){
      syncTimer=setTimeout(()=>{
        if(!root.hidden&&syncState&&seq===syncSeq)runSyncCheck(seq,false);
      },SYNC_POLL_MS);
    }
  }
  function recheckSync(){
    if(!syncState?.target)return;
    stopSyncPoll();
    syncSeq++;
    const seq=syncSeq;
    syncState.startedAt=Date.now();
    syncState.deadline=Date.now()+SYNC_TIMEOUT_MS;
    syncState.polling=true;
    syncState.sync={
      ...(syncState.sync||{}),
      status:"pending",
      message:"正在重新检测 Zotero 桌面端同步状态…"
    };
    renderSyncStatus();
    return runSyncCheck(seq,true);
  }
  let readDestination;
  function zotero(){
    if(!selected.size||selected.size>50) throw Error("请选择 1 至 50 篇论文。");
    const d=$("modal");
    d.innerHTML=`<h3>导入 Zotero · ${selected.size} 篇</h3>
      <p>确认后将同时保存至本地文献库。已关联 Zotero 的文献共 ${data.papers.filter(p=>selected.has(p.key)&&p.zotero).length} 篇。导入时核验云端条目并按 DOI 查重。回收站中的原件会保留。若刚在桌面端删除，请先同步。</p>
      <div class="xp-meta" id="xp-desktopNote" aria-live="polite"></div>
      <div class="xp-group"><b class="xp-fill">目标分类</b><button type="button" class="secondary small-btn" id="xp-addChild"></button></div>
      <details id="xp-picker"><summary id="xp-chosen"></summary>
        <input type="search" id="xp-collectionSearch" placeholder="搜索分类名称或路径" aria-label="搜索分类">
        <div id="xp-tree"></div>
      </details>
      <input hidden id="xp-child" maxlength="180" placeholder="新分类名称" aria-label="新分类名称">
      <div class="xp-meta" id="xp-destination" aria-live="polite"></div>
      <div class="xp-group">附加标签<input id="xp-tag" class="xp-fill" placeholder="可选"></div>
      <p class="xp-meta">以下选项只适用于新条目。</p>
      <div class="xp-group"><label><input type="checkbox" id="xp-note">附加 AI 笔记</label><label><input type="checkbox" id="xp-attach">尝试获取开放 PDF</label></div>
      <div class="xp-group">${btn("cancel","取消")}${btn("confirm","确认导入","","")}</div>`;
    readDestination=collectionPicker();
    d.showModal();
  }
  async function translateTitles(single){
    return startTranslation("title",single);
  }
  async function action(a,v){
    switch(a){
      case "settings":
        if(!id){
          const fields=Object.fromEntries(["query","focus","start","end","preferRecent","type","limit","limitMode","pauseEvery","name"].map(k=>[k,$(k)?.value??""]));
          draft={fields,sources:[...root.querySelectorAll("input[name=source]:checked")].map(x=>x.value),deep:$("deep").checked,agent:$("agent").checked,local_embedding:$("localEmbedding").checked,embedding_model:$("embeddingModel").value,openalex_semantic:$("semantic").checked,scope:scopeCtrl?scopeCtrl.value(false):null};
        }
        showView("settings");return;
      case "mode":switchMode(v);return;
      case "home":adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;return open(0);
      case "showHistory":adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;return open(0);
      case "adaptivePlan":{
        const queryText=$("query")?.value.trim()||"";
        if(!queryText)throw Error("请先输入检索内容。");
        if($("agent"))$("agent").checked=true;
        const plan=await generatePlanPreview(queryText);
        if(!plan)return "";
        return plan.author_name?"已生成可编辑计划并查找作者候选，请核对后确认。":"已生成可编辑计划，请核对修改后确认。";
      }
      case "authorLookup":{
        const input=$("authorSearch");
        const name=(input?input.value:adaptive.authorQuery||"").trim();
        if(!name)throw Error("请输入作者姓名。");
        adaptive.authorQuery=name;
        if(adaptive.author&&adaptive.author.name!==name){
          const prev=adaptive.author;
          if(adaptive.authorQueryFilled){
            const queryEl=$("query");
            if(queryEl&&queryEl.value.trim()===prev.name.trim())queryEl.value="";
          }
          adaptive.authorQueryFilled=false;
          adaptive.author=null;
        }
        const ok=await fetchAuthors(name);
        if(!ok)return "";
        if(adaptive.authorError)throw Error("作者查询失败："+adaptive.authorError);
        if(!adaptive.authorResults.length)return "未找到匹配作者，请检查姓名拼写或尝试英文姓名。";
        return `找到 ${adaptive.authorResults.length} 位候选作者，请结合机构与 ORCID 选择。`;
      }
      case "refineAdaptive":{
        const extra=$("refineText")?.value.trim();
        if(!extra)throw Error("请输入追问或补充条件。");
        const base=String(data.item?.query||"").trim();
        const combined=`${base}\n补充要求：${extra}`.trim();
        const seq=++adaptivePlanSeq;
        let res;
        try{
          res=await post("adaptive_plan",{query:combined});
        }catch(e){
          if(seq!==adaptivePlanSeq)return "";
          throw e;
        }
        if(seq!==adaptivePlanSeq)return "";
        const plan=normalizePlan(res?.plan);
        if(!plan.queries.length&&!plan.author_name)throw Error("规划结果缺少检索式，请调整补充条件后重试。");
        if(!isPureAuthorPlan(plan)&&!hasMeaningfulCriteria(plan))throw Error("规划结果缺少有效的研究判据（需覆盖研究设计、关键结果或主要贡献等）。请调整补充条件后点击「生成追问计划并新建」手动重试，系统不会自动重复调用模型。");
        mode="sentence";
        adaptive=emptyAdaptive();authorSeq++;
        await open(0);
        if($("query"))$("query").value=combined;
        if($("agent"))$("agent").checked=true;
        adaptive.plan=plan;adaptive.planForQuery=combined;adaptive.staleNote=false;
        adaptive.authorRole=plan.role||"any";adaptive.authorQuery=plan.author_name||"";
        syncDeep();switchMode("sentence");
        if(plan.author_name)await fetchAuthors(plan.author_name);
        renderAdaptive();
        return "已生成追问计划，请核对修改后点击「确认并开始探索」。";
      }
      case "openRail":setSide(true,true);$("find")?.focus();return;
      case "resumeLast":return lastOpened?open(lastOpened.id,lastOpened.version,lastOpened.tab||"papers"):open(0);
      case "open":return open(v,0,"papers");
      case "retryHistory":return refreshHistory();
      case "readAll":case "readStart":case "readRetry":case "readMD":case "readExcel":return readingAction(a);
      case "tab":
        rememberPapers();
        if(v==="reading"&&tab!=="reading")setReadScope();
        tab=v;renderTab();return;
      case "star":case "archive":{
        const key=a==="star"?"starred":"archived";
        const target=historyItems.find(x=>x.id===Number(v));
        if(!target)return refreshHistory();
        await post("edit",{id:Number(v),[key]:!target[key]});
        if(!id)return refresh(true);
        if(id===target.id && key==="archived")return refresh();
        return refreshHistory();
      }
      case "refine":{
        const x=data.item;
        adaptive=emptyAdaptive();
        mode=x.mode; await open(0);
        const lim=Number(x.limit||0);
        if(["0","200","500","1000"].includes(String(lim))){
          $("limitMode").value=String(lim);
        }else{
          $("limitMode").value="custom";
          $("limit").value=String(lim);
        }
        const pe=String(x.pause_every??(lim===0?500:0));
        if(["0","200","500","1000"].includes(pe))$("pauseEvery").value=pe;
        $("deep").checked=Boolean(x.deep);
        syncDeep();
        $("agent").checked=Boolean(x.agent);
        syncAgent();
        for(const [field,value] of Object.entries({query:x.query,focus:x.focus,start:x.year_from,end:x.year_to,type:x.type})){
          $(field).value=value||"";
        }
        if($("preferRecent"))$("preferRecent").value=x.prefer_recent?"recent":"relevance";
        root.querySelectorAll("input[name=source]").forEach(el=>{el.checked=(x.sources||[]).includes(el.value);});
        $("localEmbedding").checked=Boolean(x.local_embedding);
        if(x.embedding_model)$("embeddingModel").value=x.embedding_model;
        renderEmbeddingMeta();
        renderEmbeddingState();
        $("semantic").checked=Boolean(x.openalex_semantic);
        scopeCtrl.restore(x.journal_scope);
        updateSourceHint();
        $("query").focus(); return;
      }
      case "rename":{
        const name=prompt("探索名称",data.item.name);
        if(name?.trim()){await post("edit",{id,name:name.trim()});await refresh();}
        return;
      }
      case "update":
        if((data.item?.agent||v==="staleAgent")&&!confirm("将按原条件重新检索并生成新版本，结果可能变化。系统会调用当前模型重新判读，可能产生费用。确认继续？"))return;
        await post("update",{id});
        return open(id);
      case "stop":{
        const res=await post("stop",{id});
        await refresh(true);
        return res.message||"正在停止…";
      }
      case "candidatePage":return candidatePage(Number(v));
      case "filterCandidates":return candidatePage();
      case "continueScreen":{
        await post("continue",{id,version:data.version});
        return open(id,0,tab);
      }
      case "continue":{
        const res=await post("continue",{id,version:data.version});
        await refresh(true);
        return res.message||"正在继续拉取下一批文献…";
      }
      case "finishMore":{
        const res=await post("finishMore",{id,version:data.version});
        await refresh();
        return res.message||"已结束本版续拉";
      }
      case "delete":
        if(confirm("永久删除该探索、各版本、统读结果和 AI 问答？已保存的文献库与 Zotero 条目保留。")){
          await post("delete",{id});await open(0);
        }
        return;
      case "pick":{
        const idx=Number(v);
        if(!data.papers[idx])return;
        if(tab!=="papers"){
          active=idx;detailClosed=false;tab="papers";renderTab();reveal(idx);
        }else{
          activatePaper(idx,{open:true,scrollPanel:true});
        }
        return;
      }
      case "resetFilters":resetFilterFields(true);renderList();return;
      case "addSortRule":addSortRule();return;
      case "removeSortRule":removeSortRule(Number(v));return;
      case "resetSort":resetSortRules();return;
      case "closeDetail":closeDetail();return;
      case "openJob":{
        const job=translationJobs.get(String(v));
        if(job)return open(job.id,job.version,"papers");
        return;
      }
      case "cancelTranslation":case "retryTranslation":return controlTranslation(a,v);
      case "expand":{
        const doi=data.papers[active].doi;
        mode="similar"; await open(0); $("query").value=doi; $("query").focus();return;
      }
      case "all":matches().forEach(({p})=>selected.add(p.key));renderList();return;
      case "clear":selected.clear();renderList();return;
      case "prompt":$("question").value=question=v;return;
      case "abstracts":case "abstractOne":return fillAbstracts(a==="abstractOne");
      case "translateAbstract":case "translateAbstractOne":return translateAbstracts(a==="translateAbstractOne");
      case "translate":case "translateOne":return translateTitles(a==="translateOne");
      case "copyDoi":{
        if(typeof ExportDialog==="undefined")throw Error("导出模块未加载，请刷新页面");
        const matchedKeys=matches().map(x=>x.p.key);
        const keys=selected.size?matchedKeys.filter(k=>selected.has(k)).concat([...selected].filter(k=>!matchedKeys.includes(k))):matchedKeys;
        const label=selected.size?`已勾选的 ${keys.length} 篇`:"当前筛选结果";
        return ExportDialog.quickCopyDoi({
          label,
          fetchExport:opts=>post("export",{id,version:data.version,keys,...opts}),
        });
      }
      case "export":{
        if(typeof ExportDialog==="undefined")throw Error("导出模块未加载，请刷新页面");
        const matchedKeys=matches().map(x=>x.p.key);
        const selKeys=matchedKeys.filter(k=>selected.has(k)).concat([...selected].filter(k=>!matchedKeys.includes(k)));
        const allKeys=data.papers.map(p=>p.key);
        ExportDialog.open({
          title:`导出探索文献 · ${data.item?.name||data.item?.query||""}`,
          defaultScope:selKeys.length?"selected":"filtered",
          scopes:[
            {id:"selected",label:"已勾选文献",count:selKeys.length,fetchExport:opts=>post("export",{id,version:data.version,keys:selKeys,...opts})},
            {id:"filtered",label:"当前筛选结果（含排序）",count:matchedKeys.length,fetchExport:opts=>post("export",{id,version:data.version,keys:matchedKeys,...opts})},
            {id:"all",label:"本版全部文献",count:allKeys.length,fetchExport:opts=>post("export",{id,version:data.version,keys:allKeys,...opts})},
          ],
        });
        return "";
      }
      case "zotero":return zotero();
      case "recheckSync":return recheckSync();
      case "dismissSync":stopSyncPoll();syncState=null;renderSyncStatus();return;
      case "cancel":$("modal").close();return;
    }
    const payload={id,version:data.version,keys:[...selected]};
    if(a==="single"){a="save";payload.keys=[data.papers[active].key];}
    if(a==="confirm"){
      a="zotero";
      stopSyncPoll();
      Object.assign(payload,{...readDestination(),tag:$("tag").value.trim(),pdf:$("attach").checked,note:$("note").checked});
      $("modal").close();
    }
    if(a==="ask"||a==="score"){
      if(!selected.size) payload.keys=data.papers.slice(0,10).map(p=>p.key);
      if(payload.keys.length>20) throw Error("每次最多选择 20 篇。");
      if(a==="ask"){
        if(!question.trim()) throw Error("请输入问题。");
        payload.question=question.trim();
      }
    }
    if(!payload.keys.length)throw Error("请先勾选文献。");
    const result=await post(a,payload);
    if(a==="ask")question="";
    if(a==="score")tab="papers";
    await refresh();
    if(a==="zotero")beginSyncTracking(result);
    return result.message||"已完成";
  }
  root.addEventListener("click",e=>{
    const b=e.target.closest("[data-action]");
    if(b){
      const a=b.dataset.action;
      const v=b.dataset.value;
      if(a==="listPage"){e.preventDefault();listPage=Math.max(1,Number(v)||1);renderList();if($("list"))$("list").scrollTop=0;return;}
      if(a==="planAddQuery"||a==="planRemoveQuery"||a==="planAddCriterion"||a==="planRemoveCriterion"||a==="authorSelect"||a==="authorClear"){
        e.preventDefault();adaptiveUiAction(a,v);return;
      }
      if(a==="hideJobs"){dockOpen=false;renderTaskDock();$("jobsToggle").focus({preventScroll:true});return;}
      if(a==="closeDetail"){e.preventDefault();closeDetail();return;}
      if(a==="addSortRule"){e.preventDefault();addSortRule();return;}
      if(a==="removeSortRule"){e.preventDefault();removeSortRule(Number(v));return;}
      if(a==="resetSort"){e.preventDefault();resetSortRules();return;}
      if(a==="cancelTranslation"||a==="retryTranslation"){e.preventDefault();controlTranslation(a,v);return;}
      if(a==="translate"||a==="translateOne"||a==="translateAbstract"||a==="translateAbstractOne"){
        e.preventDefault();startTranslationAction(a);return;
      }
      if(a==="openJob"){e.preventDefault();dockOpen=false;renderTaskDock();task(()=>action(a,v),"正在打开…");return;}
      const msg=({ask:"正在生成回答…",score:"正在分析文献…",confirm:"正在导入 Zotero…",recheckSync:"",dismissSync:""})[a];
      task(()=>action(a,v),msg===undefined?"正在处理…":msg);
      return;
    }
    if(e.target.closest("input,button,a,label,select,textarea,summary,details,[contenteditable],[data-no-detail]"))return;
    if(window.getSelection&&window.getSelection().toString())return;
    const item=e.target.closest(".xp-item[data-index]");
    if(!item||!id)return;
    const idx=Number(item.dataset.index);
    if(!Number.isInteger(idx)||!data.papers[idx])return;
    openPaperDetail(idx);
  });
  root.addEventListener("keydown",e=>{
    if((e.key==="Enter"||e.key===" ")&&e.target.matches(".xp-node")){
      e.preventDefault();
      task(()=>action("pick",e.target.dataset.value));
    }
  });
  root.addEventListener("change",e=>{
    if(!e.target.matches("[data-check]"))return;
    const idx=Number(e.target.dataset.check);
    const paper=data.papers[idx];
    if(paper)toggleSelection(paper.key,e.target.checked);
  });
  document.addEventListener("keydown",e=>{
    if(root.hidden||!$("content")||e.isComposing)return;
    if(e.ctrlKey&&e.altKey&&!e.shiftKey&&!e.metaKey&&String(e.key).toLowerCase()==="n"){
      if(modalOpen()||isTypingTarget(e.target))return;
      e.preventDefault();
      navigate("home");
      return;
    }
    if(modalOpen())return;
    if(e.ctrlKey||e.metaKey||e.altKey)return;
    if(isTypingTarget(e.target))return;
    if(e.key==="ArrowDown"||e.key==="ArrowUp"){
      if(tab!=="papers"||!$("list")||!id)return;
      e.preventDefault();
      moveActive(e.key==="ArrowDown"?1:-1);
      return;
    }
    if(e.key===" "||e.key==="Spacebar"){
      if(tab!=="papers"||!$("list")||!id||isInteractiveTarget(e.target))return;
      const paper=data.papers[active];
      if(!paper||!$("list").querySelector(".xp-item.active"))return;
      e.preventDefault();
      toggleSelection(paper.key);
      return;
    }
    if(e.key==="Escape"){
      if(tab==="papers"&&$("list")&&!detailClosed){
        e.preventDefault();
        closeDetail();
      }
      return;
    }
    if(e.key==="Enter"){
      if(tab==="papers"&&$("list")&&!isInteractiveTarget(e.target)){
        const paper=data.papers[active];
        if(paper){e.preventDefault();activatePaper(active,{open:true,scrollPanel:true});}
      }
    }
  });
  return {load,showHit:hit=>navigate("papers",hit.id,hit),
    openHome:()=>navigate("home"),openReading:id=>navigate("reading",id),openPapers:id=>navigate("papers",id),
    openRoute,openSimilar};
})();
