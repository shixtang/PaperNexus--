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
      label:"MiniLM", note:"英文计划", bytes:90871461,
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
  let data={}, id=0, version=0, mode="sentence", tab="overview", active=0, filter="", busy=false, timer;
  let forceHomeRender=false;
  const selected=new Set();
  const archivedSelection=new Set();
  const listFields=["term","journal","rank","scu","flags","sort","sortDir","min","abstractFilter","minIF","yearFrom","yearTo","excludeConf","authorFilter","identityFilter"];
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
          <div id="xp-archivedTools" class="xp-archive-tools" aria-label="已归档批量操作" hidden></div>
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
    $("filter").onchange=e=>{filter=e.target.value;archivedSelection.clear();historyList();};
    $("find").oninput=()=>{archivedSelection.clear();historyList();};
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
  let adaptivePlanSeq=0,authorSeq=0,intentSeq=0,authorIntentPending=false;
  let manualAuthorOpen=false;
  let authorFlow=emptyAuthorFlow();
  const discoverSeq={primary:0,secondary:0};
  const profileSeq={primary:0};
  const authorDecisionBusy=new Set();
  const authorReviewBusy=new Set();
  const authorReviewAdvice=new Map();
  let scholars=[], scholarsLoaded=false, scholarsLoading=false, scholarsError="", scholarSeq=0;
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
        <span>模型下载大小 <b>${esc(formatBytes(info.bytes))}</b></span>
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
    const managed=typeof state?.runtime_verified==="boolean";
    const device=$("embeddingDevice");
    device.disabled=active||Boolean(state&&!managed);
    const verified=Boolean(state?.runtime_verified);
    const installing=active&&Boolean(d?.stage);
    const choice=device.value, auto=state?.gpu_name?"cuda":"cpu";
    const target=choice==="auto"?auto:choice;
    const changed=verified&&(state.preference!==choice||state.device!==target);
    $("embeddingHardware").textContent=managed?
      (state.gpu_name?"检测到 "+state.gpu_name:"未检测到 NVIDIA 显卡")+
      " · 自动选择 "+(auto==="cuda"?"GPU":"CPU"):"";
    $("embeddingVerification").textContent=verified?
      "推理已验证 · "+(state.device==="cuda"?"GPU / CUDA":"CPU"):"推理尚未验证";
    $("embeddingVerification").dataset.ready=String(verified);
    const ready=Boolean(state?.files_ready), personal=ready&&state.files_verified===false;
    const deps=Boolean(state?.dependencies_ready);
    Object.assign(panel.dataset,{model,status,filesReady:String(ready),dependenciesReady:String(deps),
      hasContract:state?String(!legacy):""});
    const files=$("embeddingFilesState"), libraries=$("embeddingDepsState");
    const fileStates={running:"下载中",cancelling:"正在取消",failed:"下载失败",cancelled:"已取消"};
    files.textContent="模型文件 · "+(!d?"未检查":ready?(personal?"已找到本地版本":"已校验就绪"):
      fileStates[status]||"尚未就绪");
    libraries.textContent="运行依赖 · "+(!d?"未检查":installing?"准备中":verified?"独立环境已安装":deps?"已安装":"未安装");
    files.dataset.ready=String(ready);
    libraries.dataset.ready=String(deps);
    $("embeddingInstallBox").hidden=!d||managed||deps||!state.install_command;
    $("embeddingInstall").textContent=state?.install_command||"";
    const download=$("embeddingDownload"), cancel=$("embeddingCancel");
    const conflict=status==="failed"&&d?.retryable===false;
    download.disabled=Boolean(legacy||active||(!managed&&ready)||conflict);
    download.textContent=conflict?"请先处理文件冲突":legacy?"当前服务不支持模型下载":
      managed?(active?(status==="cancelling"?"正在取消…":installing?"正在配置…":"正在下载…"):
        status==="failed"||status==="cancelled"?"重试安装":!ready?"下载模型并安装环境":
        changed?"切换设备并验证":verified?"重新验证推理":"安装运行环境并验证"):
      !state?"下载模型并安装环境":ready?"已有模型文件":
      ({running:"正在下载…",cancelling:"正在取消…",failed:"重试下载",cancelled:"重新下载"}[status]||"下载模型文件");
    cancel.hidden=!active;
    cancel.disabled=status==="cancelling";
    const progress=$("embeddingProgress"), text=$("embeddingProgressText");
    progress.hidden=!(active||status==="completed"&&(!managed||verified));
    text.textContent="";
    if(installing){
      progress.removeAttribute("value");
      text.textContent=d.stage;
    }else if(!progress.hidden){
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
    let note="点击安装后会自动配置独立环境并验证推理。已有模型文件会保留。";
    if(legacy)note="当前服务版本较旧，请重启服务后再下载。";
    else if(active)note=status==="cancelling"?"正在取消…":"任务在服务端运行，可稍后点「检查本地模型」查看进度。";
    else if(conflict)note="本地文件已保留。处理后点「检查本地模型」，也可继续使用基础排序。";
    else if(status==="failed")note=verified?"安装未完成，原有环境仍可用。":"安装未完成，可重试或继续使用基础排序。";
    else if(status==="cancelled")note="已取消，可重新安装。";
    else if(changed)note="点击「切换设备并验证」后生效。目前仍使用已验证的设备。";
    else if(verified)note="本地推理已通过，勾选「本地 Embedding 排序」即可使用。";
    else if(managed&&ready)note="已找到模型文件，可直接安装独立运行环境，无需重复下载模型。";
    else if(state?.available)note=personal?"已找到手动配置的模型，将保留现有文件。":"模型和运行依赖已就绪。";
    else if(state)note=(state.reason||"模型尚未就绪")+"，可使用基础排序。";
    if(model==="all-MiniLM-L6-v2")note+=" 新刊预选仍使用主环境中的 CPU 依赖。";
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
      const result=write?await post(action,{model,device:$("embeddingDevice").value}):
        await API.get(endpoint+"?embedding_status=1&model="+encodeURIComponent(model));
      if(!valid())return;
      if(result.model!==model)throw Error("模型状态不匹配，请刷新后重试");
      if(result.download?.status==="running"&&result.download.device)
        $("embeddingDevice").value=result.download.device;
      else if(!embeddingStatus&&result.preference&&!$("embeddingDevice").dataset.edited)
        $("embeddingDevice").value=result.preference;
      embeddingStatus=result;
      renderEmbeddingState();
      if(embeddingActive())scheduleEmbeddingPoll(seq);
    }catch(e){
      if(!valid())return;
      renderEmbeddingState();
      const msg=e.message||"无法获取模型状态";
      $("embeddingStatus").textContent=msg+"。点击「检查本地模型」重新获取进度。";
      if(action==="downloadEmbedding"&&!embeddingActive())$("embeddingDownload").textContent="重试安装";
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
      "impact_factor","cas_zone","cas_top","jcr","scu_grade","journal_match","journal_metadata_source","identity_warning"];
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
      if(forceHomeRender||!$("search")){forceHomeRender=false;home();}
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
      if(!requested){if(draft)forceHomeRender=true;return refresh();}
      const {page,target,hit,returning,targetVersion,seedQuery}=requested;
      if(seedQuery){
        adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;resetAuthorFlowState();
        mode="similar";forceHomeRender=true;
        await open(0);
        if($("query")){$("query").value=seedQuery;$("query").focus();}
        return;
      }
      if(page==="home"){resetHomeDefaults();forceHomeRender=true;return open(0);}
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
    intentSeq++;
    route={page,target:Number(target)||0,hit,returning:root.hidden,...extra};
    showView("explorer");
  }
  function resetHomeDefaults(){
    mode="sentence";
    adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;intentSeq++;
    manualAuthorOpen=false;
    resetAuthorFlowState();
    draft=null;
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
        <div id="xp-authorEntry" class="xp-author-entry">
          <button type="button" class="xp-author-entry-btn" data-action="authorMode">作者检索</button>
          <span class="xp-meta">按姓名、ORCID 或 OpenAlex ID 查作者，免模型；无需先填主输入框，核对候选身份后确认。</span>
        </div>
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
          <label title="排序偏好不限制年份。只看近五年请用左侧年份快捷键。">排序偏好
            <select id="xp-preferRecent" aria-label="检索排序偏好">
              <option value="latest">最新研究优先</option>
              <option value="recent" selected>近年优先（兼顾经典）</option>
              <option value="classic">经典与高影响力优先</option>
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
          <strong>初筛增强</strong> <span class="xp-meta">可按需开启，关闭时使用基础排序。</span>
          <div class="xp-group"><label><input type="checkbox" id="xp-localEmbedding"> 本地 Embedding 排序</label>
          <select id="xp-embeddingModel" aria-label="本地向量模型">
            ${Object.entries(EMBEDDING_MODELS).map(([value,info])=>`<option value="${esc(value)}">${esc(info.label)} · ${esc(info.note)} · 约 ${esc(formatBytes(info.bytes))}</option>`).join("")}
          </select>
          <button type="button" class="secondary small-btn" id="xp-embeddingCheck">检查本地模型</button>
          <button type="button" class="secondary small-btn" id="xp-embeddingClear">清理向量缓存</button></div>
          <div id="xp-embeddingStatus" role="status" class="xp-meta"></div>
          <div id="xp-embeddingPanel" class="xp-embedding-panel" data-model="">
            <div id="xp-embeddingMeta" class="xp-embedding-meta"></div>
            <div class="xp-group"><label>安装设备
              <select id="xp-embeddingDevice" aria-label="安装设备">
                <option value="auto">自动选择（优先 GPU）</option>
                <option value="cuda">NVIDIA GPU / CUDA</option>
                <option value="cpu">仅 CPU</option>
              </select></label><span class="xp-meta" id="xp-embeddingHardware"></span></div>
            <div class="xp-meta">首次安装会从 PyPI 或 PyTorch 下载运行依赖，GPU 版可能额外下载数 GB。设备设置对本机该模型生效。</div>
            <div class="xp-embedding-states">
              <span id="xp-embeddingFilesState" class="xp-embedding-state">模型文件：未检查</span>
              <span id="xp-embeddingDepsState" class="xp-embedding-state">运行依赖：未检查</span>
              <span id="xp-embeddingVerification" class="xp-embedding-state">推理尚未验证</span>
            </div>
            <div id="xp-embeddingInstallBox" class="xp-embedding-install" hidden>
              <div class="xp-meta">请在运行 PaperNexus 的 Python 环境中安装依赖，完成后重新检查。</div>
              <div class="xp-group"><code id="xp-embeddingInstall" class="xp-embedding-command"></code><button type="button" class="secondary small-btn" id="xp-embeddingCopyInstall">复制命令</button></div>
            </div>
            <div class="xp-group xp-embedding-actions">
              <button type="button" class="secondary small-btn" id="xp-embeddingDownload">下载模型并安装环境</button>
              <button type="button" class="secondary small-btn" id="xp-embeddingCancel" hidden>取消任务</button>
              <span id="xp-embeddingProgressText" class="xp-meta" role="status"></span>
            </div>
            <progress id="xp-embeddingProgress" aria-label="模型下载进度" class="xp-embedding-progress" value="0" max="1" hidden></progress>
            <div id="xp-embeddingDownloadError" class="xp-warning" role="alert" hidden></div>
          </div>
          <div class="xp-group" id="xp-semanticWrap"><label><input type="checkbox" id="xp-semantic"> OpenAlex 语义检索</label>
          <span id="xp-semanticHint" class="xp-meta"></span></div>
        </div>
        <div id="xp-authorFlow"></div>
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
      <section id="xp-resume" aria-label="继续探索"></section>
      <section class="xp-box xp-adaptive xp-scholars" aria-label="我的学者">
        <div class="xp-adaptive-head"><b>我的学者</b><span class="xp-meta">显式保存的作者档案，可快速复用；收藏与追踪独立</span></div>
        <div id="xp-scholars"></div>
      </section>`;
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
      $("embeddingDevice").value="auto";
      delete $("embeddingDevice").dataset.edited;
      renderEmbeddingMeta();
      renderEmbeddingState();
      $("embeddingCopyInstall").textContent="复制命令";
      if($("localEmbedding").checked)updateEmbedding();
    };
    $("embeddingDevice").onchange=()=>{
      $("embeddingDevice").dataset.edited="1";
      renderEmbeddingState();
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
      for(const [name,value] of Object.entries(draft.fields)) $(name).value=value;
      root.querySelectorAll("input[name=source]").forEach(el=>{el.checked=draft.sources.includes(el.value);});
      if(draft.deep!==undefined)$("deep").checked=Boolean(draft.deep);
      if(draft.agent!==undefined)$("agent").checked=Boolean(draft.agent);
      const ctx=screenContext();
      $("localEmbedding").checked=Boolean(ctx.topic&&data.prescreen_available&&draft.local_embedding);
      if(draft.embedding_model&&EMBEDDING_MODELS[draft.embedding_model])$("embeddingModel").value=draft.embedding_model;
      $("semantic").checked=Boolean(ctx.agent&&draft.openalex_semantic);
      scopeCtrl.restore(draft.scope);
      draft=null;
    }
    if(adaptive.plan&&adaptive.planForQuery!==($("query")?.value.trim()||""))adaptive=emptyAdaptive();
    renderEmbeddingMeta();
    renderEmbeddingState();
    syncDeep();
    switchMode(mode);

    const query=$("query");
    query.oninput=()=>{
      intentSeq++;
      if(mode!=="sentence")return;
      resetAdaptiveForQueryChange();
      if(authorFlow.active){resetAuthorFlowState();renderAdaptive();}
    };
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
        const home=mode==="sentence"&&!authorFlow.active&&!$("agent")?.checked&&!adaptive.author&&homepageRequest(val("query"));
        if(home){
          const original=val("query");
          let intent={authors:[]};
          if(home.rest){
            const res=await post("author_intent",{query:home.rest});
            if(mode!=="sentence"||val("query")!==original||authorFlow.active)return "";
            intent=normalizeAuthorIntent(res.intent);
          }
          applyAuthorIntent(intent,original);
          if(!intent.authors?.length||/^(?:这个|该|这位|此人|这名|这位老师)$/.test(authorFlow.primary.query))authorFlow.primary.query="";
          authorFlow.primary.homepage=home.url;
          authorFlow.primarySiteOpen=true;
          renderAdaptive();
        }
        if(mode==="sentence"&&authorFlow.active){
          syncAuthorInputsFromDom();
          if(e.submitter?.hasAttribute("data-author-quick")&&!authorFlow.primary.homepage.trim())throw Error("请填写教师官网链接。");
          if(!authorFlow.primarySelected&&authorFlow.primary.homepage.trim()&&!profileValid()&&
              (!authorFlow.searchedPrimary||e.submitter?.hasAttribute("data-author-quick"))){
            if(!await resolveAndSelect())return "";
          }
          syncAuthorInputsFromDom();
          if(!authorFlow.primarySelected){
            if(!String(authorFlow.primary.query||"").trim())throw Error("请输入作者姓名、ORCID 或 OpenAlex ID。");
            const ok=await runAuthorDiscover("primary");
            if(!ok)return "";
            if(authorFlow.errorPrimary)throw Error("作者查询失败："+authorFlow.errorPrimary);
            if(!authorFlow.primaryCandidates.length)throw Error("未找到匹配作者，请调整姓名、机构或补充资料后重试。");
            return "已查找候选作者，请核对身份并选择候选作者后再确认。";
          }
          if(authorFlow.secondaryEnabled&&!authorFlow.secondarySelected){
            if(!String(authorFlow.secondary.query||"").trim())throw Error("请填写第二位作者的姓名、ORCID 或 OpenAlex ID，或移除第二位作者。");
            const ok=await runAuthorDiscover("secondary");
            if(!ok)return "";
            if(authorFlow.errorSecondary)throw Error("第二位作者查询失败："+authorFlow.errorSecondary);
            if(!authorFlow.secondaryCandidates.length)throw Error("未找到第二位作者候选，请调整条件或移除第二位作者。");
            return "已查找第二位作者候选，请分别核对并选择后再确认。";
          }
          const modeVal=val("limitMode");
          let limit=0;
          if(modeVal==="custom"){
            limit=Number(val("limit"));
            if(!Number.isInteger(limit)||limit<1)throw Error("自定义篇数需为大于 0 的整数。");
          }else{
            limit=Number(modeVal)||0;
          }
          const pause_every=Number(val("pauseEvery")||0);
          const pause_seconds=pause_every===0?0:(pause_every>=1000?180:120);
          const deep=limit===0||limit>200;
          const journal_scope=scopeCtrl.value();
          const sort_preference=val("preferRecent")||"relevance";
          const prefer_recent=["latest","recent"].includes(sort_preference);
          const primary=authorFlow.primarySelected;
          const primaryIds=authorIdsOf(primary);
          const primaryId=String(primary.id||primaryIds[0]||"").trim();
          if(!primaryId)throw Error("已选作者缺少 OpenAlex ID，请重新查找并选择。");
          const authorName=String(primary.name||primary.alias||authorFlow.primary.query||"").trim();
          const body={mode:"sentence",sources:["openalex"],name:val("name"),query:authorName||primaryId,focus:"",
            year_from:Number(val("start")),year_to:Number(val("end")),type:val("type"),limit,pause_every,pause_seconds,deep,
            prefer_recent,sort_preference,use_ai:false,agent:false,
            author_id:primaryId,author_name:authorName,
            author_role:["any","first","corresponding"].includes(authorFlow.role)?authorFlow.role:"any"};
          if(primaryIds.length>1)body.author_ids=primaryIds;
          if(primary.picks||(profileValid()&&authorFlow.primaryCandidates.length>1))body.author_selection_only=true;
          body.author_evidence=true;
          body.identity_institution=String(authorFlow.primary.institution||primary.institution||"").trim();
          body.identity_department=String(authorFlow.primary.department||primary.department||"").trim();
          body.identity_coauthor=String(authorFlow.primary.coauthor||"").trim();
          if(profileValid())body.profile_token=authorFlow.primaryProfile.token;
          const reuse=authorFlow.primaryReuse||{};
          if(reuse.profile_eid)body.profile_eid=String(reuse.profile_eid);
          if(reuse.profile_scholar_id)body.profile_scholar_id=String(reuse.profile_scholar_id);
          if(authorFlow.useScopus)body.use_scopus=true;
          const authorOrcid=String(authorFlow.primary.orcid||primary.orcid||"").trim();
          if(authorOrcid)body.author_orcid=authorOrcid;
          if(journal_scope)body.journal_scope=journal_scope;
          const restrict=String(authorFlow.authorInstitution||"").trim();
          if(restrict)body.author_institution=restrict;
          if(authorFlow.secondaryEnabled&&authorFlow.secondarySelected){
            const second=authorFlow.secondarySelected;
            const coIds=authorIdsOf(second);
            if(!coIds.length)throw Error("已选第二位作者缺少 OpenAlex ID，请重新查找并选择。");
            body.coauthor_ids=coIds;
            body.coauthor_name=String(second.name||second.alias||authorFlow.secondary.query||"").trim();
          }
          const topic=String(authorFlow.topic||"").trim();
          if(topic){
            body.author_topic=topic;
            body.local_embedding=Boolean(authorFlow.localEmbedding);
            if(body.local_embedding)body.embedding_model=authorFlow.embeddingModel||$("embeddingModel").value;
          }
          if(Array.isArray(authorFlow.cas)&&authorFlow.cas.length)body.author_cas=[...authorFlow.cas];
          if(Array.isArray(authorFlow.jcr)&&authorFlow.jcr.length)body.author_jcr=[...authorFlow.jcr];
          let result;
          try{
            result=await post("create",body);
          }catch(e){
            if(isProfileTokenError(e?.message)){invalidatePrimaryProfile("edit");renderAdaptive();}
            throw e;
          }
          resetAuthorFlowState();adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
          await open(result.id,0,"papers");
          return "";
        }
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
        const sort_preference=val("preferRecent")||"relevance";
        const prefer_recent=["latest","recent"].includes(sort_preference);
        const queryText=val("query");
        const base={mode,sources,name:val("name"),query:queryText,focus:mode==="similar"?val("focus"):"",
          year_from:Number(val("start")),year_to:Number(val("end")),type:val("type"),limit,pause_every,pause_seconds,deep,prefer_recent,sort_preference,
          use_ai:mode==="research"&&$("auto").checked,...(journal_scope?{journal_scope}:{})};
        if(mode==="sentence"&&adaptive.author){
          const author=adaptive.author;
          let plan=null;
          if(adaptive.plan){collectPlanFromDom();plan=normalizePlan(adaptive.plan);}
          const rawRole=plan?.role||adaptive.authorRole||"any";
          const role=["any","first","corresponding"].includes(rawRole)?rawRole:"any";
          const authorName=String(author.name||adaptive.authorQuery.trim()||queryText).trim();
          const body={...base,query:authorName||queryText,sources:["openalex"],agent:false,author_id:String(author.id||""),author_name:author.name||adaptive.authorQuery.trim(),author_role:role};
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
          if((base.year_from&&plan.year_from&&base.year_from!==plan.year_from)||
             (base.year_to&&plan.year_to&&base.year_to!==plan.year_to))
            throw Error("年份设置与预览计划不一致，请统一两处年份或清空外层年份。");
          const result=await post("create",{...base,agent:true,adaptive_plan:plan,local_embedding:Boolean(data.prescreen_available&&$("localEmbedding").checked),embedding_model:$("embeddingModel").value,openalex_semantic:Boolean(data.prescreen_available&&$("semantic").checked&&sources.includes("openalex"))});
          adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
          await open(result.id,0,"papers");
          return;
        }
        if(mode==="sentence"){
          let intent=null;
          const expectedQuery=queryText;
          const intentAtStart=++intentSeq;
          const stillCurrent=()=>intentAtStart===intentSeq&&mode==="sentence"&&
            ($("query")?.value.trim()||"")===expectedQuery&&!$("agent")?.checked&&!authorFlow.active;
          let res;
          try{
            authorIntentPending=true;
            res=await post("author_intent",{query:queryText});
          }catch(e){
            if(!stillCurrent())return "";
            throw Error("作者意图检测失败："+(e?.message||"请求失败"));
          }finally{
            authorIntentPending=false;
          }
          if(!stillCurrent())return "";
          intent=normalizeAuthorIntent(res?.intent);
          if(intent&&intent.is_author){
            if(!stillCurrent())return "";
            applyAuthorIntent(intent,expectedQuery);
            if(String(authorFlow.primary.query||"").trim()){
              const ok=await runAuthorDiscover("primary");
              if(!ok)return "";
              if(authorFlow.errorPrimary)throw Error("作者查询失败："+authorFlow.errorPrimary);
            }
            if(authorFlow.secondaryEnabled&&String(authorFlow.secondary.query||"").trim()){
              const ok2=await runAuthorDiscover("secondary");
              if(!ok2)return "";
            }
            return "识别为作者检索，请核对作者身份与候选作者后再确认。";
          }
          if(!stillCurrent())return "";
          const body={...base,agent:false};
          if(data.prescreen_available){
            body.local_embedding=Boolean($("localEmbedding").checked);
            body.embedding_model=$("embeddingModel").value;
          }
          const result=await post("create",body);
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
    if(!scholarsLoaded&&!scholarsLoading)loadScholars();
    else renderScholars();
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
      if(authorFlow.active){
        if(!authorFlow.primarySelected&&!authorFlow.searchedPrimary&&authorFlow.primary.homepage.trim()&&!profileValid())$("submit").textContent="识别官网并检索 →";
        else if(!authorFlow.primarySelected)$("submit").textContent="查找候选作者";
        else if(authorFlow.secondaryEnabled&&!authorFlow.secondarySelected)$("submit").textContent="查找第二位候选作者";
        else $("submit").textContent="确认并开始作者检索 →";
        return;
      }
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
    const authorMode=mode==="sentence"&&(authorFlow.active||(Boolean(adaptive.author)&&!adaptive.plan));
    if(authorMode&&$("agent")?.checked)$("agent").checked=false;
    const enabled=mode==="sentence" && !authorMode && Boolean($("agent")?.checked);
    $("agentHint").hidden=!enabled;
    if($("agentWrap"))$("agentWrap").hidden=mode!=="sentence"||authorMode;
    syncScreenOptions();
    $("sentence").hidden=mode!=="sentence" || enabled || authorMode;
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
    intentSeq++;
    mode=value;
    if(mode!=="sentence"){
      adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
      resetAuthorFlowState();
    }
    $("modes").innerHTML=tabbar("mode",modes,mode);
    $("example").textContent="例如："+examples[mode];
    $("exampleHelp").textContent=(mode==="similar"?"可输入 DOI、链接或完整论文标题。":"")+"输入框为空时，按 Tab 或点击示例填入";
    if(mode==="sentence")$("exampleHelp").textContent+="。也可以输入教师 HTTPS 主页，提交后将读取该网页并核验代表作。";
    $("exampleStatus").textContent="";
    $("sentence").hidden=mode!=="sentence";
    $("seed").hidden=mode!=="similar";
    $("use").hidden=mode!=="research";
    if($("authorEntry"))$("authorEntry").hidden=mode!=="sentence";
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
      return {label:String(c?.label??"").trim(),kind,any_of:String(c?.any_of||"").trim(),terms:splitTerms(c?.terms)};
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
        any_of:row.querySelector("[data-crit-group]")?.value.trim()||"",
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
    if(Number($("start")?.value))plan.year_from=Number($("start").value);
    if(Number($("end")?.value))plan.year_to=Number($("end").value);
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
        <p class="xp-meta">首条为主检索式，首轮最多使用 4 条。排序偏好不限制年份，起止年份会严格筛选。确认后会调用模型判读，每次任务最多 24 次模型调用。</p>
        <div class="xp-plan-rows">${plan.queries.map((q,i)=>`<div class="xp-plan-row" data-query-row><span class="xp-plan-idx">${i+1}</span><input class="xp-fill" data-query-input value="${esc(q)}" aria-label="检索式 ${i+1}" maxlength="500"><button type="button" class="secondary small-btn" data-action="planRemoveQuery" data-value="${i}" ${plan.queries.length<=1?"disabled":""} aria-label="删除检索式 ${i+1}">删除</button></div>`).join("")||'<div class="xp-meta" data-query-empty>暂无检索式，可添加；仅按作者检索时可留空。</div>'}</div>
      </div>
      <div class="xp-plan-block">
        <div class="xp-plan-head"><b>研究条件（判据）</b><span class="xp-meta">由模型逐条核验证据；必须未满足或命中排除判据才排除，资料不足单列待核验，不按关键词硬过滤</span><span class="xp-fill"></span><button type="button" class="secondary small-btn" data-action="planAddCriterion">＋ 添加判据</button></div>
        <p class="xp-meta">必选条件须由同一篇论文满足。若几项任选其一，在这些必选项上填相同组名。偏好和排除项不分组。</p>
        <div class="xp-plan-rows">${plan.criteria.map((c,i)=>`<div class="xp-crit-row" data-crit-row>
          <input data-crit-label value="${esc(c.label)}" placeholder="判据名称，如 主要贡献为计算筛选" aria-label="判据 ${i+1} 名称" maxlength="80">
          <select data-crit-kind aria-label="判据 ${i+1} 类型">${kinds.map(([k,l])=>`<option value="${k}" ${c.kind===k?"selected":""}>${l}</option>`).join("")}</select>
          <input data-crit-group value="${esc(c.any_of||"")}" aria-label="判据 ${i+1} 任选组" maxlength="32" placeholder="任选组（可空）" title="同名组的必选条件满足一项即可。留空须同时满足。">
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
          <div class="xp-author-main"><b>${esc(a.name||"未命名作者")}</b><span class="xp-meta">记录 ${esc(a.id)} · ${Number(a.works_count)||0} 篇作品</span>${match?'<span class="xp-mark xp-affil-match">匹配计划机构</span>':""}</div>
          ${ids.length>1?`<div class="xp-meta xp-author-ids">同名记录编号：${idShown.map(id=>`<span class="xp-author-id">${esc(id)}</span>`).join("、")}${ids.length>idShown.length?` 等 ${ids.length} 个`:""}</div>`:""}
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
      <div class="xp-adaptive-head"><b>已选作者：${esc(selected.name)}</b><span class="xp-meta">记录 ${esc(selected.id)}${selected.orcid?" · ORCID "+esc(selected.orcid):""}</span><span class="xp-fill"></span><button type="button" class="secondary small-btn" data-action="authorClear">取消选择</button></div>
      ${selectedIds.length>1?`<p class="xp-meta xp-author-ids">同名记录编号：${selectedIdShown.map(id=>`<span class="xp-author-id">${esc(id)}</span>`).join("、")}${selectedIds.length>selectedIdShown.length?` 等 ${selectedIds.length} 个`:""}</p>`:""}
      <p class="xp-meta xp-author-affils" title="${esc(selected.affiliation)}">机构：${selectedAffShown.length?selectedAffShown.map(aff=>`<span class="${institutionMatches([aff],planInstitution)?"xp-affil-match":""}">${esc(aff)}</span>`).join("；"):"未提供"}${selectedAffs.length>selectedAffShown.length?` 等 ${selectedAffs.length} 个`:""}</p>
      <div class="xp-plan-grid">
        <label>作者角色<select id="xp-authorRole" aria-label="作者角色">${[["any","不限角色"],["first","第一作者"],["corresponding","通讯作者"]].map(([k,l])=>`<option value="${k}" ${adaptive.authorRole===k?"selected":""}>${l}</option>`).join("")}</select></label>
        <label>逐篇署名机构限制（可选）<input id="xp-authorInstitution" value="${esc(adaptive.authorInstitution)}" placeholder="留空不限制；如 Sichuan University" maxlength="180"></label>
      </div>
      <p class="xp-meta">已选择作者：直接作者检索仅使用作者、作者角色、逐篇署名机构以及年份/文献类型/篇数限制，不应用检索式、主题判据、排除词或期刊分区，也不调用模型。角色只认目标作者本人记录，缺失留待核验；机构限制只作用于逐篇署名，不用于同名消歧。</p>
    </div>`:"";
    return `<section class="xp-box xp-adaptive xp-author" aria-label="按姓名或编号快速查找">
      <div class="xp-adaptive-head"><b>按姓名或编号查找作者 · 免模型</b><span class="xp-meta">按姓名查找作者，可按机构辅助排序；展示机构、历史机构、ORCID 与作品数供核对</span></div>
      <div class="xp-group"><input class="xp-fill" id="xp-authorSearch" type="search" maxlength="120" value="${esc(q)}" placeholder="输入作者英文姓名，如 Dingguo Xu" aria-label="作者姓名"><button type="button" data-action="authorLookup">查找作者</button></div>
      ${resultsHtml}
      ${selectedHtml}
    </section>`;
  }
  function bindAdaptive(){
    const host=$("adaptivePanels");
    if(!host)return;
    const manual=host.querySelector("#xp-manualAuthor");
    if(manual){
      manual.open=manualAuthorOpen;
      manual.addEventListener("toggle",()=>{manualAuthorOpen=manual.open;});
    }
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
          syncScreenOptions();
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
    host.querySelectorAll("[data-query-input],[data-crit-label],[data-crit-terms],[data-crit-group]").forEach(el=>{
      el.oninput=()=>{collectPlanFromDom();};
      el.addEventListener("keydown",e=>{if(e.key==="Enter")e.preventDefault();});
    });
    host.querySelectorAll("[data-crit-kind]").forEach(el=>{el.onchange=()=>{collectPlanFromDom();};});
  }
  function authorManualHtml(){
    return `<details class="xp-manual-author" id="xp-manualAuthor"><summary>按姓名或编号快速查找</summary>${authorPanelHtml()}</details>`;
  }
  function renderAdaptive(){
    const host=$("adaptivePanels"), flowHost=$("authorFlow");
    if(flowHost){
      flowHost.innerHTML=(mode==="sentence"&&authorFlow.active)?authorFlowHtml():"";
      const site=flowHost.querySelector("#xp-authorSite");
      if(site)site.addEventListener("toggle",()=>{authorFlow.primarySiteOpen=site.open;});
    }
    if($("search"))$("search").noValidate=Boolean(mode==="sentence"&&authorFlow.active);
    if(mode!=="sentence"){
      host.hidden=true;host.innerHTML="";syncAgent();return;
    }
    if(authorFlow.active){
      host.hidden=true;host.innerHTML="";syncAgent();return;
    }
    host.hidden=false;
    const showPlan=Boolean($("agent")?.checked)||Boolean(adaptive.plan);
    host.innerHTML=authorManualHtml()+(showPlan?planPanelHtml():"");
    bindAdaptive();
    syncAgent();
  }
  function emptyAuthorSlot(){
    return {query:"",institution:"",department:"",doi:"",coauthor:"",profile_text:"",homepage:"",orcid:"",profileAi:false,refresh:false};
  }
  function emptyAuthorProfileState(){
    return {token:"",data:null,loading:false,error:"",rateLimited:false,stale:false,refEdit:"",reused:false};
  }
  function emptyAuthorFlow(){
    return {active:false,origin:"",query:"",primary:emptyAuthorSlot(),secondary:emptyAuthorSlot(),
      secondaryEnabled:false,primaryCandidates:[],secondaryCandidates:[],primarySelected:null,secondarySelected:null,
      loadingPrimary:false,loadingSecondary:false,errorPrimary:"",errorSecondary:"",
      searchedPrimary:false,searchedSecondary:false,primaryWarnings:[],secondaryWarnings:[],
      primaryExpanded:false,secondaryExpanded:false,primarySiteOpen:false,primaryProfile:emptyAuthorProfileState(),
      primaryReuse:null,useScopus:false,
      role:"any",year_from:0,year_to:0,type:"",topic:"",cas:[],jcr:[],
      authorInstitution:"",localEmbedding:false,embeddingModel:""};
  }
  function resetAuthorFlowState(){
    cancelResolution();
    discoverSeq.primary++;discoverSeq.secondary++;profileSeq.primary++;intentSeq++;
    authorFlow=emptyAuthorFlow();
    const host=$("authorFlow");
    if(host)host.innerHTML="";
    updateSubmitLabel();
  }
  function authorSlotHasInput(slot){
    const st=authorSlot(slot);
    return ["query","institution","department","doi","coauthor","profile_text","homepage"].some(key=>String(st?.[key]||"").trim());
  }
  function scrollAuthorFlowIntoView(){
    const panel=$("authorFlowPanel");
    if(panel)panel.scrollIntoView({block:"start"});
  }
  function authorIdsOf(candidate){
    const raw=Array.isArray(candidate?.author_ids)?candidate.author_ids:[];
    const out=[];
    for(const value of [...(candidate?.id?[candidate.id]:[]),...raw]){
      const id=String(value??"").trim();
      if(id&&!out.includes(id))out.push(id);
    }
    return out;
  }
  function normalizeAuthorIntent(raw){
    const src=raw&&typeof raw==="object"?raw:{};
    const authors=(Array.isArray(src.authors)?src.authors:[]).map(a=>({
      name:String(a?.name??"").trim(),
      institution:String(a?.institution??"").trim(),
      department:String(a?.department??"").trim()
    })).filter(a=>a.name).slice(0,2);
    const cas=(Array.isArray(src.cas)?src.cas:[]).map(x=>Number(x)).filter(x=>[1,2,3,4].includes(x));
    const jcr=(Array.isArray(src.jcr)?src.jcr:[]).map(x=>String(x??"").trim().toUpperCase()).filter(x=>["Q1","Q2","Q3","Q4"].includes(x));
    return {
      is_author:Boolean(src.is_author),
      authors,
      role:["any","first","corresponding"].includes(src.role)?src.role:"any",
      year_from:Number(src.year_from)||0,
      year_to:Number(src.year_to)||0,
      topic:String(src.topic??"").trim(),
      cas:[...new Set(cas)],
      jcr:[...new Set(jcr)],
      type:["article","review"].includes(src.type)?src.type:""
    };
  }
  function normalizeAuthorCandidate(a){
    const raw=a&&typeof a==="object"?a:{};
    const id=String(raw.id??"").trim();
    const rawIds=Array.isArray(raw.author_ids)?raw.author_ids.map(x=>String(x??"").trim()).filter(Boolean):[];
    const affiliation=String(raw.affiliation??"").trim();
    const affiliations=Array.isArray(raw.affiliations)?raw.affiliations.map(x=>String(x??"").trim()).filter(Boolean):[];
    const author_ids=[...new Set([...(id?[id]:[]),...rawIds])];
    const confidence=["high","medium","low","conflict"].includes(raw.confidence)?raw.confidence:"";
    const evidence=[...new Set((Array.isArray(raw.evidence)?raw.evidence:[]).map(x=>String(x??"").trim()).filter(Boolean))];
    const conflicts=[...new Set((Array.isArray(raw.conflicts)?raw.conflicts:[]).map(x=>String(x??"").trim()).filter(Boolean))];
    const seenPapers=new Set();
    const papers=(Array.isArray(raw.papers)?raw.papers:[]).map(p=>({
      title:String(p?.title??"").trim(),doi:String(p?.doi??"").trim(),year:Number(p?.year)||0
    })).filter(p=>p.title||p.doi).filter(p=>{
      const key=(p.doi||p.title).toLowerCase();
      if(!key||seenPapers.has(key))return false;
      seenPapers.add(key);return true;
    });
    const coauthors=[...new Set((Array.isArray(raw.coauthors)?raw.coauthors:[]).map(x=>String(x??"").trim()).filter(Boolean))];
    const saved=Boolean(raw.saved||raw.from_saved)||evidence.some(x=>x.includes("来自保存"));
    return {...raw,id,name:String(raw.name??"").trim(),orcid:String(raw.orcid??"").trim(),
      affiliation:affiliation||affiliations[0]||"",affiliations:[...new Set([...(affiliation?[affiliation]:[]),...affiliations])],
      author_ids,works_count:Number(raw.works_count)||0,confidence,evidence,conflicts,papers,coauthors,
      alias:String(raw.alias??"").trim(),institution:String(raw.institution??"").trim(),
      department:String(raw.department??"").trim(),homepage:String(raw.homepage??"").trim(),saved};
  }
  function dedupeAuthorCandidates(list){
    const out=[],seen=new Set();
    for(const candidate of list){
      const ids=authorIdsOf(candidate);
      const orcid=String(candidate.orcid||"").trim().toLowerCase();
      const key=ids.length?`id:${ids[0].toLowerCase()}`:orcid?`orcid:${orcid}`:
        `name:${String(candidate.name||"").trim().toLowerCase()}|${String(candidate.institution||candidate.affiliation||candidate.affiliations?.[0]||"").trim().toLowerCase()}`;
      if(seen.has(key))continue;
      seen.add(key);out.push(candidate);
    }
    return out;
  }
  function authorSlot(slot){
    return slot==="secondary"?authorFlow.secondary:authorFlow.primary;
  }
  function authorSelected(slot){
    return slot==="secondary"?authorFlow.secondarySelected:authorFlow.primarySelected;
  }
  function setAuthorSelected(slot,candidate){
    if(slot==="secondary")authorFlow.secondarySelected=candidate;
    else authorFlow.primarySelected=candidate;
  }
  function authorCandidates(slot){
    return slot==="secondary"?authorFlow.secondaryCandidates:authorFlow.primaryCandidates;
  }
  // Each slot is one person. Its records are alternatives, not coauthors.
  function authorPicks(slot){
    const selected=authorSelected(slot);
    return selected?selected.picks||[selected]:[];
  }
  function combineAuthorPicks(slot,picks){
    if(!picks.length)return null;
    const ids=[...new Set(picks.flatMap(authorIdsOf))];
    if(ids.length>20)throw Error("每位作者最多选择 20 个不同的 OpenAlex 编号，请减少勾选。");
    if(picks.length===1)return picks[0];
    const first=picks.find(c=>c.saved)||picks[0];
    const orcids=[...new Set(picks.map(c=>c.orcid).filter(Boolean))];
    const merge=key=>[...new Set(picks.flatMap(c=>c[key]||[]))];
    const profileName=slot==="primary"&&profileValid()?authorFlow.primaryProfile.data.name:"";
    const name=picks.find(c=>c.name===profileName)?.name||first.name;
    const merged=normalizeAuthorCandidate({...first,author_ids:ids,name,
      alias:picks.find(c=>c.name!==name)?.name||first.alias||"",
      orcid:orcids.length===1?orcids[0]:"",works_count:0,papers:merge("papers"),
      affiliations:merge("affiliations"),coauthors:merge("coauthors"),
      evidence:merge("evidence"),conflicts:merge("conflicts")});
    return {...merged,picks,saved:false};
  }
  function verifiedAuthorPicks(slot){
    if(slot!=="primary"||!profileValid())return [];
    const ids=new Set(authorFlow.primaryProfile.data.references.filter(r=>r.status==="verified").flatMap(r=>r.author_ids));
    return authorCandidates(slot).filter(c=>c.id&&!c.conflicts.length&&c.confidence!=="conflict"&&
      authorIdsOf(c).every(id=>ids.has(id)));
  }
  function changeAuthorPicks(slot,operation,index){
    const candidates=authorCandidates(slot);
    const picks=new Set(authorPicks(slot));
    if(operation==="clear")picks.clear();
    else if(operation==="verified")verifiedAuthorPicks(slot).forEach(c=>picks.add(c));
    else{
      const c=candidates[index];
      if(!c?.id)throw Error("该候选缺少 OpenAlex 编号，请重新查找。");
      if(picks.has(c))picks.delete(c);else picks.add(c);
    }
    const selected=combineAuthorPicks(slot,[...picks]);
    const otherIds=new Set(authorIdsOf(authorSelected(slot==="primary"?"secondary":"primary")));
    if(authorIdsOf(selected).some(id=>otherIds.has(id)))throw Error("同一档案不能同时作为主作者和第二位共同作者。");
    setAuthorSelected(slot,selected);
    if(slot==="primary"&&!candidates.length&&!selected)invalidatePrimaryProfile("clear");
    // Keep the cards and their open details in place while checking several records.
    const host=$("authorFlow").querySelector('[data-author-slot="'+slot+'"]');
    const results=host.querySelector("[data-author-results]");
    const top=results.getBoundingClientRect().top;
    host.querySelector("[data-author-selected]").innerHTML=authorSelectedHtml(slot);
    if(operation==="verified"){
      const grid=results.querySelector(".xp-author-results");
      candidates.forEach((c,i)=>{
        if(picks.has(c)&&!grid.querySelector('[data-candidate-index="'+i+'"]')){
          grid.insertAdjacentHTML("beforeend",authorCandidateCardHtml(c,slot,i,true));
        }
      });
    }
    const bar=results.querySelector(".xp-author-picks");
    if(bar)bar.innerHTML=authorPickBarHtml(slot);
    for(const card of results.querySelectorAll("[data-candidate-index]")){
      const on=picks.has(candidates[Number(card.dataset.candidateIndex)]);
      card.classList.toggle("selected",on);
      card.querySelector("[data-author-pick]").checked=on;
      card.querySelector('[data-action="scholarSave"]').hidden=on&&picks.size>1;
      const btn=card.querySelector('[data-action="authorCandidateSelect"]');
      btn.classList.toggle("secondary",!on);
      btn.setAttribute("aria-pressed",String(on));
      btn.textContent=on?"取消勾选":"选择此档案";
    }
    if(top<window.innerHeight&&results.childElementCount)window.scrollBy(0,results.getBoundingClientRect().top-top);
    updateSubmitLabel();
  }
  function applyAuthorIntent(intent,queryText){
    resetAuthorFlowState();
    adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
    authorFlow.active=true;authorFlow.origin="intent";authorFlow.query=String(queryText??"").trim();
    authorFlow.role=intent.role||"any";
    const authors=Array.isArray(intent.authors)?intent.authors:[];
    const first=authors[0]||{};
    const rawQuery=authorFlow.query;
    const pureId=/^(?:\d{4}-\d{4}-\d{4}-\d{3}[\dX]|A\d+)$/i.test(rawQuery);
    const orcidMatch=rawQuery.match(/\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b/i);
    const primaryName=String(first.name||"").trim();
    authorFlow.primary.query=pureId?rawQuery:(orcidMatch?orcidMatch[0]:(primaryName||rawQuery));
    authorFlow.primary.institution=String(first.institution||"").trim();
    authorFlow.primary.department=String(first.department||"").trim();
    if(authors[1]){
      authorFlow.secondaryEnabled=true;
      authorFlow.secondary.query=String(authors[1].name||"").trim();
      authorFlow.secondary.institution=String(authors[1].institution||"").trim();
      authorFlow.secondary.department=String(authors[1].department||"").trim();
    }
    if(intent.topic)authorFlow.topic=intent.topic;
    authorFlow.cas=[...(intent.cas||[])];
    authorFlow.jcr=[...(intent.jcr||[])];
    authorFlow.year_from=Number(intent.year_from)||0;
    authorFlow.year_to=Number(intent.year_to)||0;
    authorFlow.type=intent.type||"";
    if($("start")&&authorFlow.year_from)$("start").value=String(authorFlow.year_from);
    if($("end")&&authorFlow.year_to)$("end").value=String(authorFlow.year_to);
    if($("type")&&authorFlow.type)$("type").value=authorFlow.type;
    if($("agent"))$("agent").checked=false;
    authorFlow.localEmbedding=false;
    authorFlow.embeddingModel=$("embeddingModel")?.value||"Qwen3-Embedding-0.6B";
    syncDeep();syncAgent();renderAdaptive();scrollAuthorFlowIntoView();
  }
  function clearAuthorSlotIdentity(slot){
    discoverSeq[slot]++;
    if(slot==="secondary"){
      authorFlow.secondarySelected=null;authorFlow.secondaryCandidates=[];authorFlow.loadingSecondary=false;
      authorFlow.errorSecondary="";authorFlow.searchedSecondary=false;authorFlow.secondaryWarnings=[];
      authorFlow.secondaryExpanded=false;
    }else{
      authorFlow.primarySelected=null;authorFlow.primaryCandidates=[];authorFlow.loadingPrimary=false;
      authorFlow.errorPrimary="";authorFlow.searchedPrimary=false;authorFlow.primaryWarnings=[];
      authorFlow.primaryExpanded=false;
    }
    const host=$("authorFlow");
    if(host){
      const results=host.querySelector(`[data-author-results="${slot}"]`);if(results)results.innerHTML="";
      const selected=host.querySelector(`[data-author-selected="${slot}"]`);if(selected)selected.innerHTML="";
    }
  }
  function invalidatePrimaryProfile(reason="edit"){
    cancelResolution();
    const p=authorFlow.primaryProfile;
    if(!p)return;
    const had=Boolean(p.token||p.data||p.error||p.loading||p.reused);
    if(!had&&reason==="edit")return;
    profileSeq.primary++;
    p.token="";p.data=null;p.loading=false;p.error="";p.rateLimited=false;p.refEdit="";p.reused=false;
    authorFlow.primaryReuse=null;
    if(reason==="clear"){p.stale=false;}
    else p.stale=true;
    const host=$("authorFlow");
    const status=host?.querySelector("[data-author-profile-status]");
    if(status)status.innerHTML=profileStatusInnerHtml();
    const result=host?.querySelector("[data-author-profile-result]");
    if(result)result.innerHTML=profileResultHtml();
  }
  function profileIsEnhanced(){
    const p=authorFlow.primaryProfile;
    if(!p)return false;
    if(p.token&&p.data&&!p.stale)return true;
    return Boolean(p.reused||authorFlow.primaryReuse);
  }
  function isProfileTokenError(message){
    const text=String(message||"");
    return /作者档案.*令牌|档案令牌|profile_token|作者档案与所选作者身份不一致|作者档案与当前作者不匹配/i.test(text);
  }
  function profileValid(){
    const p=authorFlow.primaryProfile;
    return Boolean(p&&p.token&&p.data&&!p.stale);
  }
  function profileStringList(list,limit=40){
    return (Array.isArray(list)?list:[]).map(x=>String(x??"").trim()).filter(Boolean).slice(0,limit);
  }
  function normalizeAuthorReference(raw){
    const src=raw&&typeof raw==="object"?raw:{};
    const status=["verified","unresolved","ambiguous","conflict"].includes(src.status)?src.status:"unresolved";
    const year=Number(src.year);
    const ids=(Array.isArray(src.author_ids)?src.author_ids:[]).map(x=>String(x??"").trim()).filter(x=>/^A\d+$/i.test(x)).slice(0,40);
    return {
      title:String(src.title??"").trim().slice(0,500),
      doi:String(src.doi??"").trim().slice(0,200),
      year:Number.isFinite(year)&&year>0?Math.trunc(year):0,
      journal:String(src.journal??"").trim().slice(0,300),
      journal_issns:profileStringList(src.journal_issns,16).filter(x=>/^\d{4}-?\d{3}[\dX]$/i.test(x)),
      author_ids:ids,
      status,
      reason:String(src.reason??"").trim().slice(0,500),
      source:String(src.source??"").trim().slice(0,200),
      authors:profileStringList(src.authors,60).map(x=>x.slice(0,200))
    };
  }
  function normalizeAuthorProfile(raw){
    const src=raw&&typeof raw==="object"?raw:{};
    return {
      name:String(src.name??"").trim().slice(0,300),
      institution:String(src.institution??"").trim().slice(0,300),
      department:String(src.department??"").trim().slice(0,300),
      homepage:String(src.homepage??"").trim().slice(0,500),
      emails:profileStringList(src.emails,20).map(x=>x.slice(0,200)),
      orcids:profileStringList(src.orcids,20).map(x=>x.slice(0,60)),
      aliases:profileStringList(src.aliases,30).map(x=>x.slice(0,200)),
      coauthors:profileStringList(src.coauthors,60).map(x=>x.slice(0,200)),
      topics:profileStringList(src.topics,40).map(x=>x.slice(0,200)),
      history:profileStringList(src.history,40).map(x=>x.slice(0,300)),
      grants:profileStringList(src.grants,40).map(x=>x.slice(0,300)),
      references:(Array.isArray(src.references)?src.references:[]).slice(0,200).map(normalizeAuthorReference),
      warnings:profileStringList(src.warnings,30).map(x=>x.slice(0,500)),
      checked_at:String(src.checked_at??"").trim().slice(0,80)
    };
  }
  function authorProfileCounts(profile){
    const refs=Array.isArray(profile?.references)?profile.references:[];
    const counts={verified:0,pending:0,unresolved:0,ambiguous:0,conflict:0};
    for(const r of refs){
      if(r?.status==="verified")counts.verified++;
      else{counts.pending++;if(r?.status in counts)counts[r.status]++;}
    }
    return counts;
  }
  function unresolvedRefText(profile){
    const refs=(Array.isArray(profile?.references)?profile.references:[]).filter(r=>r?.status!=="verified");
    return refs.map(r=>[r.title,r.journal,r.year,r.doi].filter(Boolean).join(". "))
      .filter(Boolean).map((line,i)=>String(i+1)+". "+line).join("\n");
  }
  function authorQueryWithOrcid(st){
    let query=String(st?.query||"").trim();
    const orcid=String(st?.orcid||"").trim();
    if(orcid&&!query.toLowerCase().includes(orcid.toLowerCase()))query=(query?query+" ":"")+orcid;
    return query;
  }
  function homepageRequest(text){
    const links=text.match(/https:\/\/[^\s<>"'，。；、）】]+/gi)||[];
    if(links.length!==1)return null;
    const url=links[0], rest=text.replace(url,"").trim();
    if(/https:\/\/(?:(?:www|dx)\.)?(?:doi\.org|orcid\.org|openalex\.org|arxiv\.org|pubmed\.ncbi\.nlm\.nih\.gov)\/|\.pdf(?:$|[?#])/i.test(url))return null;
    if(rest&&!/(?:老师|学者|教授|导师|作者|教师|研究员|个人主页|teacher|faculty|professor|researcher|author)/i.test(rest))return null;
    return {url,rest};
  }
  let activeResolution=null;
  function cancelResolution(){
    const state=activeResolution;
    if(!state)return;
    activeResolution=null;
    if(state.job)post("author_resolve_cancel",{job_id:state.job}).catch(()=>{});
    if(state.profile===authorFlow.primaryProfile){
      state.profile.loading=false;
      const result=$("authorFlow")?.querySelector("[data-author-profile-result]");
      if(result)result.innerHTML=profileResultHtml();
      const panel=$("authorFlow")?.querySelector("[data-resolution]");
      if(panel)panel.textContent="已停止官网检索，未新建探索。";
    }
  }
  function renderResolution(result){
    const panel=$("authorFlow")?.querySelector("[data-resolution]");
    if(!panel)return;
    const stage=({fetch:"正在读取官网",extract:"正在提取教师资料",ai:"正在核对 AI 提取的资料",compare:"正在比较同名作者的代表作",verify:"正在核验代表作",complete:"官网核验完成"})[result.stage]||"正在准备";
    const total=Number(result.total)||0, done=Number(result.done)||0;
    const preview=(result.preview||[]).slice(0,8).map(r=>{
      const title=esc(r.title||r.doi||"");
      return '<li>'+(r.doi?'<a target="_blank" rel="noopener noreferrer" href="https://doi.org/'+esc(encodeURI(r.doi))+'">'+title+'</a>':title)+'</li>';
    }).join("");
    panel.innerHTML='<div class="xp-group"><b>'+esc([result.name,result.institution,stage].filter(Boolean).join(" · "))+'</b>'+
      (total?' <span>'+done+' / '+total+' 篇，已核实 '+(Number(result.verified)||0)+' 篇</span>':'')+
      '<button type="button" class="secondary small-btn" data-action="cancelResolution">取消</button></div>'+
      (total?'<progress aria-label="代表作核验进度" max="'+total+'" value="'+done+'"></progress>':'')+
      (preview?'<div class="xp-meta">已核实的官网代表作预览，尚未应用本次筛选条件</div><ol>'+preview+'</ol>':'');
  }
  async function resolveAndSelect(){
    const payload=authorProfilePayload(true);
    if(!payload.homepage)throw Error("请先填写 HTTPS 教师主页。");
    if(!/^https:\/\//i.test(payload.homepage))throw Error("请输入公开的 HTTPS 教师主页。");
    const limitMode=$("limitMode").value;
    const limit=Number(limitMode==="custom"?$("limit").value:limitMode)||0;
    if(limitMode==="custom"&&(!Number.isInteger(limit)||limit<=0))throw Error("请先填写有效的检索篇数。");
    const p=authorFlow.primaryProfile, st=authorFlow.primary;
    const state={job:"",profile:p,hash:location.hash};
    activeResolution=state;
    const valid=()=>activeResolution===state&&authorFlow.primaryProfile===p&&mode==="sentence"&&authorFlow.active&&state.hash===location.hash;
    ++profileSeq.primary;++discoverSeq.primary;
    p.loading=true;p.error="";p.stale=false;p.token="";p.data=null;p.reused=false;
    authorFlow.primaryReuse=null;
    clearAuthorSlotIdentity("primary");
    authorFlow.primarySiteOpen=true;
    renderAdaptive();renderResolution({stage:"fetch"});scrollAuthorFlowIntoView();
    try{
      const res=await post("author_resolve_start",{...payload,refresh:Boolean(st.refresh),
        year_from:Number($("start").value),year_to:Number($("end").value),limit});
      state.job=res.job_id;
      if(!state.job)throw Error("官网任务创建失败，请重试。");
      if(!valid()){await post("author_resolve_cancel",{job_id:state.job}).catch(()=>{});return false;}
      let result;
      while(valid()){
        result=await post("author_resolve_poll",{job_id:state.job});
        if(!valid())return false;
        if(result.status==="ready")break;
        if(result.status!=="running")throw Error(result.error||"官网检索已停止。");
        renderResolution(result);
        await new Promise(resolve=>setTimeout(resolve,550));
      }
      if(!valid()||!result?.profile_token)return false;
      const choice=result.resolution||{};
      p.token=result.profile_token;p.data=normalizeAuthorProfile(result.profile);
      p.refEdit=unresolvedRefText(p.data);p.loading=false;st.refresh=false;
      for(const [key,value] of [["query",p.data.name],["institution",p.data.institution],["department",p.data.department]]){
        if(!st[key].trim()&&value)st[key]=value;
      }
      activeResolution=null;
      const auto=Boolean(choice.automatic&&choice.candidate?.id);
      if(auto){
        const candidate=normalizeAuthorCandidate(choice.candidate);
        authorFlow.primaryCandidates=[candidate];authorFlow.primarySelected=candidate;
        authorFlow.searchedPrimary=true;
        renderAdaptive();
        notice("已识别 "+candidate.name+"，正在检索论文。");
        return true;
      }
      renderAdaptive();
      notice(choice.reason||"需要核对身份，正在查找候选作者。");
      const ok=await runAuthorDiscover("primary");
      if(ok&&authorFlow.primaryProfile===p){
        if(choice.advice)authorFlow.primaryWarnings.unshift("AI 提示（请核实） · "+choice.advice);
        authorFlow.primaryWarnings.unshift(choice.reason||"请核对作者身份。");
        renderAdaptive();
        $("authorFlow")?.querySelector(".xp-author-warnings")?.scrollIntoView({block:"center"});
        if(authorFlow.errorPrimary)throw Error(authorFlow.errorPrimary);
      }
      return false;
    }catch(error){
      if(!valid()&&activeResolution!==state&&!p.token)return false;
      if(activeResolution===state)cancelResolution();
      if(!p.token){p.loading=false;p.error=String(error.message||"官网解析失败");renderAdaptive();}
      throw error;
    }finally{
      if(activeResolution===state)cancelResolution();
    }
  }
  function authorProfilePayload(fetchHomepage,overrides={}){
    syncAuthorInputsFromDom();
    const st=authorFlow.primary;
    const query=authorQueryWithOrcid(st);
    const pick=key=>Object.prototype.hasOwnProperty.call(overrides,key)?String(overrides[key]??"").trim():String(st[key]||"").trim();
    return {
      query,
      institution:pick("institution"),
      department:pick("department"),
      coauthor:pick("coauthor"),
      doi:pick("doi"),
      profile_text:pick("profile_text"),
      homepage:pick("homepage"),
      ...(overrides.previous_profile_token?{previous_profile_token:overrides.previous_profile_token}:{}),
      fetch_homepage:Boolean(fetchHomepage),
      refresh:Boolean(st.refresh),profile_ai:Boolean(st.profileAi)
    };
  }
  function syncAuthorFieldFromEl(el){
    if(!authorFlow.active)return;
    const slot=el.dataset.slot==="secondary"?"secondary":"primary";
    const field=el.dataset.authorField;
    const st=authorSlot(slot);
    if(!field||!st||!Object.prototype.hasOwnProperty.call(st,field))return;
    if(st[field]===el.value)return;
    st[field]=el.value;
    if(slot==="primary")invalidatePrimaryProfile("edit");
    clearAuthorSlotIdentity(slot);
    updateSubmitLabel();
  }
  function syncAuthorSiteFromEl(el){
    if(!authorFlow.active)return;
    const field=el.dataset.authorSite;
    if(!field)return;
    const st=authorFlow.primary;
    if(field==="profileAi"||field==="refresh"){
      if(st[field]!==el.checked){
        st[field]=el.checked;invalidatePrimaryProfile("edit");clearAuthorSlotIdentity("primary");updateSubmitLabel();
      }
      return;
    }
    if(!Object.prototype.hasOwnProperty.call(st,field))return;
    const value=el.value;
    if(st[field]===value)return;
    st[field]=value;
    invalidatePrimaryProfile("edit");
    clearAuthorSlotIdentity("primary");
    updateSubmitLabel();
  }
  function updateAuthorTopicControls(){
    const host=$("authorFlow");
    if(!host)return;
    const hasTopic=Boolean(String(authorFlow.topic||"").trim());
    const local=host.querySelector('[data-author-constraint="local_embedding"]');
    const model=host.querySelector('[data-author-constraint="embedding_model"]');
    if(local){local.disabled=!hasTopic;if(!hasTopic)local.checked=false;}
    if(model)model.disabled=!hasTopic;
    if(!hasTopic)authorFlow.localEmbedding=false;
  }
  function syncAuthorConstraintFromEl(el){
    if(!authorFlow.active)return;
    const key=el.dataset.authorConstraint;
    if(key==="role")authorFlow.role=["any","first","corresponding"].includes(el.value)?el.value:"any";
    else if(key==="author_institution")authorFlow.authorInstitution=el.value;
    else if(key==="topic"){
      authorFlow.topic=el.value;
      updateAuthorTopicControls();
    }else if(key==="local_embedding"){
      const hasTopic=Boolean(String(authorFlow.topic||"").trim());
      authorFlow.localEmbedding=Boolean(el.checked)&&hasTopic;
      if(!hasTopic)el.checked=false;
    }else if(key==="embedding_model"){
      authorFlow.embeddingModel=el.value;
    }else if(key==="use_scopus"){
      authorFlow.useScopus=Boolean(el.checked);
    }
  }
  function syncAuthorMetricsFromEl(el){
    if(!authorFlow.active)return;
    const host=$("authorFlow");
    if(!host)return;
    if(el.matches("[data-author-cas]")){
      authorFlow.cas=[...host.querySelectorAll("[data-author-cas]:checked")].map(x=>Number(x.value)).filter(n=>[1,2,3,4].includes(n)).sort((a,b)=>a-b);
    }
    if(el.matches("[data-author-jcr]")){
      authorFlow.jcr=[...host.querySelectorAll("[data-author-jcr]:checked")].map(x=>String(x.value).toUpperCase()).filter(q=>["Q1","Q2","Q3","Q4"].includes(q));
    }
  }
  function syncAuthorInputsFromDom(){
    const host=$("authorFlow");
    if(!host)return;
    host.querySelectorAll("[data-author-site]").forEach(el=>{
      const field=el.dataset.authorSite;
      const st=authorFlow.primary;
      if(field==="profileAi"||field==="refresh"){st[field]=Boolean(el.checked);return;}
      if(field&&Object.prototype.hasOwnProperty.call(st,field))st[field]=el.value;
    });
    host.querySelectorAll("[data-author-field]").forEach(el=>{
      const slot=el.dataset.slot==="secondary"?"secondary":"primary";
      const field=el.dataset.authorField;
      if(field&&Object.prototype.hasOwnProperty.call(authorSlot(slot),field))authorSlot(slot)[field]=el.value;
    });
    host.querySelectorAll("[data-author-constraint]").forEach(el=>{
      const key=el.dataset.authorConstraint;
      if(key==="role")authorFlow.role=["any","first","corresponding"].includes(el.value)?el.value:"any";
      else if(key==="author_institution")authorFlow.authorInstitution=el.value;
      else if(key==="topic")authorFlow.topic=el.value;
      else if(key==="local_embedding")authorFlow.localEmbedding=Boolean(el.checked)&&Boolean(String(authorFlow.topic||"").trim());
      else if(key==="embedding_model")authorFlow.embeddingModel=el.value;
      else if(key==="use_scopus")authorFlow.useScopus=Boolean(el.checked);
    });
    authorFlow.cas=[...host.querySelectorAll("[data-author-cas]:checked")].map(x=>Number(x.value)).filter(n=>[1,2,3,4].includes(n)).sort((a,b)=>a-b);
    authorFlow.jcr=[...host.querySelectorAll("[data-author-jcr]:checked")].map(x=>String(x.value).toUpperCase()).filter(q=>["Q1","Q2","Q3","Q4"].includes(q));
  }
  function authorDiscoverPayload(slot){
    const st=authorSlot(slot);
    const query=slot==="primary"?authorQueryWithOrcid(st):String(st.query||"").trim();
    const payload={query:query.slice(0,300)};
    const limits={institution:180,department:180,coauthor:180,homepage:500,doi:200};
    for(const key of ["institution","department","doi","coauthor","homepage"]){
      let value=String(st[key]||"").trim();
      if(key==="doi")value=value.split(/\r?\n/).map(x=>x.trim()).find(Boolean)||"";
      if(value)payload[key]=value.slice(0,limits[key]);
    }
    const profileText=String(st.profile_text||"").trim();
    if(slot==="primary"&&profileValid()){
      payload.profile_token=authorFlow.primaryProfile.token;
      delete payload.doi;
    }else if(profileText){
      payload.profile_text=profileText.length>4000?profileText.slice(0,4000):profileText;
    }
    return payload;
  }
  async function runAuthorDiscover(slot){
    if(mode!=="sentence"||!authorFlow.active)return false;
    syncAuthorInputsFromDom();
    const st=authorSlot(slot);
    const query=String(st.query||"").trim();
    if(!query){
      if(slot==="secondary"&&!authorFlow.secondaryEnabled)return false;
      throw Error(slot==="primary"?"请输入作者姓名、ORCID 或 OpenAlex ID。":"请输入第二位作者姓名、ORCID 或 OpenAlex ID。");
    }
    const seq=++discoverSeq[slot];
    const payload=authorDiscoverPayload(slot);
    const snapshot=JSON.stringify(payload);
    if(slot==="secondary"){
      authorFlow.loadingSecondary=true;authorFlow.errorSecondary="";authorFlow.searchedSecondary=false;
      authorFlow.secondaryCandidates=[];authorFlow.secondarySelected=null;authorFlow.secondaryWarnings=[];
      authorFlow.secondaryExpanded=false;
    }else{
      authorFlow.loadingPrimary=true;authorFlow.errorPrimary="";authorFlow.searchedPrimary=false;
      authorFlow.primaryCandidates=[];authorFlow.primarySelected=null;authorFlow.primaryWarnings=[];
      authorFlow.primaryExpanded=false;
    }
    renderAdaptive();
    scrollAuthorFlowIntoView();
    try{
      const res=await post("author_discover",payload);
      if(seq!==discoverSeq[slot]||mode!=="sentence"||!authorFlow.active)return false;
      if(JSON.stringify(authorDiscoverPayload(slot))!==snapshot)return false;
      const candidates=dedupeAuthorCandidates((Array.isArray(res?.authors)?res.authors:[]).map(normalizeAuthorCandidate).filter(c=>c.id||c.name));
      const warnings=Array.isArray(res?.warnings)?res.warnings.map(x=>String(x??"").trim()).filter(Boolean):[];
      if(slot==="secondary"){
        authorFlow.secondaryCandidates=candidates;authorFlow.secondaryWarnings=warnings;
        authorFlow.loadingSecondary=false;authorFlow.searchedSecondary=true;
      }else{
        authorFlow.primaryCandidates=candidates;authorFlow.primaryWarnings=warnings;
        authorFlow.loadingPrimary=false;authorFlow.searchedPrimary=true;
      }
    }catch(e){
      if(seq!==discoverSeq[slot]||mode!=="sentence"||!authorFlow.active)return false;
      const message=e?.message?String(e.message):"请求失败";
      if(slot==="primary"&&isProfileTokenError(message))invalidatePrimaryProfile("edit");
      if(slot==="secondary"){
        authorFlow.loadingSecondary=false;authorFlow.searchedSecondary=true;authorFlow.errorSecondary=message;
      }else{
        authorFlow.loadingPrimary=false;authorFlow.searchedPrimary=true;authorFlow.errorPrimary=message;
      }
    }
    if(mode!=="sentence"||!authorFlow.active)return false;
    renderAdaptive();
    return true;
  }
  async function runAuthorProfile(fetchHomepage,overrides={}){
    if(mode!=="sentence"||!authorFlow.active)return false;
    syncAuthorInputsFromDom();
    const payload=authorProfilePayload(fetchHomepage,overrides);
    if(fetchHomepage){
      let url=null;
      try{url=new URL(String(payload.homepage||"").trim());}catch{}
      if(!url||url.protocol!=="https:")throw Error("解析官网仅支持 HTTPS 主页链接，请检查主页链接后重试。");
    }else if(![payload.query,payload.institution,payload.department,payload.coauthor,payload.doi,payload.profile_text].some(x=>String(x||"").trim())){
      throw Error("请先填写作者姓名、简介、履历或代表作 DOI 后再解析粘贴内容。");
    }
    const seq=++profileSeq.primary;
    discoverSeq.primary++;
    const p=authorFlow.primaryProfile;
    p.loading=true;p.error="";p.rateLimited=false;p.stale=false;
    renderAdaptive();
    scrollAuthorFlowIntoView();
    try{
      const res=await post("author_profile",payload);
      if(seq!==profileSeq.primary||mode!=="sentence"||!authorFlow.active)return false;
      const raw=res?.profile&&typeof res.profile==="object"?res.profile:null;
      if(!raw)throw Error("解析结果缺少作者档案");
      p.data=normalizeAuthorProfile(raw);
      p.token=String(res?.profile_token||"").trim();
      p.loading=false;p.error="";p.stale=false;p.reused=false;
      p.refEdit=unresolvedRefText(p.data);
      authorFlow.primaryReuse=null;
      if(!String(authorFlow.primary.query||"").trim()&&p.data.name)authorFlow.primary.query=p.data.name;
      authorFlow.primarySiteOpen=true;
      renderAdaptive();
      if(String(authorFlow.primary.query||"").trim()){
        runAuthorDiscover("primary").catch(()=>{});
      }
      return true;
    }catch(e){
      if(seq!==profileSeq.primary||mode!=="sentence"||!authorFlow.active)return false;
      const message=e?.message?String(e.message):"请求失败";
      p.loading=false;p.error=message;
      p.rateLimited=/429|限流|too many|rate.?limit|频繁/i.test(message);
      renderAdaptive();
      return false;
    }
  }
  function safeHttpUrl(raw){
    const value=String(raw??"").trim();
    if(!value)return "";
    try{
      const url=new URL(value,location.origin);
      if(url.protocol==="http:"||url.protocol==="https:")return url.href;
    }catch{}
    return "";
  }
  function confidenceLabel(value){
    return {high:"高置信",medium:"中置信",low:"低置信",conflict:"身份冲突"}[value]||"";
  }
  function candidateSavedMark(candidate){
    return candidate?.saved?'<span class="xp-mark xp-saved-mark">来自已保存学者</span>':"";
  }
  function authorCandidateCardHtml(candidate,slot,index,selected){
    const name=candidate.name||"未命名作者";
    const affs=Array.isArray(candidate.affiliations)&&candidate.affiliations.length?candidate.affiliations:(candidate.affiliation?[candidate.affiliation]:[]);
    const ids=authorIdsOf(candidate);
    const conf=candidate.confidence||"";
    const orcid=candidate.orcid?`ORCID ${esc(candidate.orcid)} · <a href="https://orcid.org/${encodeURIComponent(candidate.orcid)}" target="_blank" rel="noopener noreferrer">查看 ORCID ↗</a>`:"ORCID 未提供";
    const homepage=safeHttpUrl(candidate.homepage);
    const inst=[candidate.institution||candidate.affiliation||affs[0]||"",candidate.department||""].filter(Boolean).join(" · ");
    const evidence=candidate.evidence||[];
    const conflicts=candidate.conflicts||[];
    const papers=candidate.papers||[];
    const representative=papers[0]||null;
    const otherPapers=papers.slice(1);
    const coauthors=candidate.coauthors||[];
    const coauthorShown=coauthors.slice(0,12);
    const affShown=affs.slice(0,12);
    const repHtml=representative?`<div class="xp-author-rep"><span class="xp-meta">代表作</span> ${esc(representative.title||"未命名代表作")}${representative.year?` · ${esc(String(representative.year))}`:""}${representative.doi?` · DOI ${esc(representative.doi)}`:""}</div>`:"";
    const otherPaperHtml=otherPapers.length?`<div class="xp-meta">其他代表作：<ul>${otherPapers.map(p=>{
      const doi=p.doi?` · DOI ${esc(p.doi)}`:"";
      const year=p.year?` · ${esc(String(p.year))}`:"";
      return `<li>${esc(p.title||"未命名代表作")}${doi}${year}</li>`;
    }).join("")}</ul></div>`:"";
    const evidenceRest=evidence.slice(1).map(x=>`<li>${esc(x)}</li>`).join("");
    const evidenceHtml=evidenceRest?`<div class="xp-meta">其他身份线索：<ul>${evidenceRest}</ul></div>`:"";
    const conflictsHtml=conflicts.length?`<div class="xp-warning xp-author-conflicts"><b>需核对：</b>${esc(conflicts[0])}${conflicts.length>1?` 等 ${conflicts.length} 项`:""}</div>`:"";
    const allConflictsHtml=conflicts.length>1?`<div class="xp-warning"><b>全部冲突提示</b><ul>${(candidate.conflicts||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ul></div>`:"";
    const affHtml=affShown.length?affShown.map(x=>`<li>${esc(x)}</li>`).join(""):"<li>未提供</li>";
    const coauthorHtml=coauthorShown.length?`<div class="xp-meta">常见合作者：${esc(coauthorShown.join("、"))}${coauthors.length>coauthorShown.length?` 等 ${coauthors.length} 位`:""}</div>`:"";
    const idHtml=ids.length?ids.map(x=>`<span class="xp-author-id">${esc(x)}</span>`).join("、"):"未提供";
    return `<div class="xp-author-card xp-author-candidate ${selected?"selected":""}" role="listitem" data-candidate-slot="${esc(slot)}" data-candidate-index="${Number(index)}">
      <div class="xp-author-main"><label class="xp-author-pick"><input type="checkbox" data-author-pick="${esc(slot)}:${Number(index)}" aria-label="选择档案 ${esc(name)} ${esc(ids.join('、'))}" ${selected?"checked":""} ${candidate.id?"":"disabled"}><b>${esc(name)}</b></label>
        ${candidate.alias&&candidate.alias!==candidate.name?`<span class="xp-meta">检索名：${esc(candidate.alias)}</span>`:""}
        ${conf?`<span class="xp-mark xp-conf-${esc(conf)}">${esc(confidenceLabel(conf))}</span>`:""}
        ${candidateSavedMark(candidate)}</div>
      <div class="xp-author-summary">
        ${inst?`<div class="xp-author-affil"><span class="xp-meta">机构与院系</span> <b>${esc(inst)}</b></div>`:'<div class="xp-author-affil xp-meta">机构与院系：未提供</div>'}
        ${evidence[0]?`<div class="xp-meta xp-author-evidence"><span>身份线索</span> ${esc(evidence[0])}</div>`:""}
        ${repHtml}
      </div>
      ${conflictsHtml}
      <details class="xp-author-more"><summary>查看完整资料、历史机构与全部代表作</summary>
        <div class="xp-meta">${orcid}${homepage?` · <a href="${esc(homepage)}" target="_blank" rel="noopener noreferrer">公开主页 ↗</a>`:""}</div>
        <p class="xp-meta">公开主页仅作身份核对参考，系统不会自动抓取主页内容。</p>
        ${evidenceHtml}
        ${allConflictsHtml}
        <div class="xp-meta">历史机构（共 ${affs.length} 条）：<ul>${affHtml}</ul>${affs.length>affShown.length?`<div class="xp-meta">等 ${affs.length} 条</div>`:""}</div>
        ${otherPaperHtml}
        ${coauthorHtml}
        <div class="xp-meta">记录编号：${idHtml} · ${Number(candidate.works_count)||0} 篇作品</div>
      </details>
      <div class="xp-group">
        <button type="button" class="${selected?"":"secondary "}small-btn" data-action="authorCandidateSelect" data-value="${esc(slot)}:${Number(index)}" data-slot="${esc(slot)}" aria-pressed="${Boolean(selected)}" ${candidate.id?"":"disabled"}>${selected?"取消勾选":"选择此档案"}</button>
        <button type="button" class="secondary small-btn" data-action="scholarSave" data-value="${esc(slot)}:${Number(index)}" ${selected&&authorPicks(slot).length>1?"hidden":""} ${candidate.saved||!candidate.id?"disabled":""}>${candidate.saved?"已保存":"单独保存"}</button>
      </div>
    </div>`;
  }
  function profileStatusInnerHtml(){
    const p=authorFlow.primaryProfile;
    if(p.loading)return '<span class="xp-mark xp-profile-loading">解析中…</span>';
    if(p.stale)return '<span class="xp-mark xp-profile-stale-mark">档案已失效</span> <span class="xp-meta">已修改输入，旧档案与令牌已失效，请重新解析。</span>';
    if(p.error)return '<span class="xp-mark xp-profile-error-mark">解析失败</span>';
    if(p.data&&(p.token||p.reused)){
      const c=authorProfileCounts(p.data);
      return `<span class="xp-mark xp-profile-enhanced">增强档案</span> <span class="xp-meta">已核验 ${c.verified} 篇 · 待核验 ${c.pending} 篇${p.reused?" · 复用":""}</span>`;
    }
    if(p.reused||authorFlow.primaryReuse)return '<span class="xp-mark xp-profile-enhanced">增强档案</span> <span class="xp-meta">复用已保存档案</span>';
    return '<span class="xp-mark xp-profile-base">基础身份</span> <span class="xp-meta">未解析官网/代表作档案，同名保护较弱</span>';
  }
  function profileResultHtml(){
    const p=authorFlow.primaryProfile;
    if(p.loading)return '<p class="xp-meta xp-adaptive-loading">正在解析作者档案…</p>';
    const error=p.error?`<div class="xp-warning xp-profile-error" role="alert"><b>${p.rateLimited?"请求受限 / 触发限流":"解析失败"}</b> ${esc(p.error)}<br><span class="xp-meta">${p.rateLimited?"请稍后重试。":"如官网无法读取，可复制公开简介和代表作，点击「解析粘贴内容」。"}</span></div>`:"";
    if(error&&!profileValid())return error;
    if(p.stale)return '<p class="xp-warning xp-profile-stale" role="status">已修改输入，旧档案与令牌已失效，请重新解析后再查找候选或提交。</p>';
    const d=p.data;
    if(!d)return "";
    const c=authorProfileCounts(d);
    const listLine=(label,items,limit=8)=>{
      const arr=Array.isArray(items)?items.filter(Boolean):[];
      if(!arr.length)return "";
      const shown=arr.slice(0,limit).map(esc).join("、");
      return `<div class="xp-meta xp-profile-line"><b>${esc(label)}</b> ${shown}${arr.length>limit?` 等 ${arr.length} 项`:""}</div>`;
    };
    const homepage=safeHttpUrl(d.homepage);
    const homepageHtml=homepage?` · <a href="${esc(homepage)}" target="_blank" rel="noopener noreferrer">公开主页 ↗</a>`:"";
    const statusLabel={verified:"已核验",unresolved:"待核验",ambiguous:"同名待核",conflict:"冲突"};
    const refs=d.references.map(r=>{
      const st=["verified","unresolved","ambiguous","conflict"].includes(r.status)?r.status:"unresolved";
      const doi=r.doi?` · DOI ${esc(r.doi)}`:"";
      const year=r.year?` · ${esc(String(r.year))}`:"";
      const journal=r.journal?` · ${esc(r.journal)}`:"";
      const basis=[r.reason,r.source].filter(Boolean).map(esc).join(" · ");
      const authors=(r.authors||[]).slice(0,8).map(esc).join("、");
      const ids=(r.author_ids||[]).slice(0,6).map(esc).join("、");
      return `<li class="xp-profile-ref xp-ref-${st}">
        <span class="xp-mark xp-ref-badge xp-ref-${st}">${esc(statusLabel[st])}</span>
        <b>${esc(r.title||"未命名文献")}</b>${doi}${year}${journal}
        ${basis?`<div class="xp-meta">核验依据：${basis}</div>`:""}
        ${authors?`<div class="xp-meta">作者：${esc(authors)}${r.authors.length>8?` 等 ${r.authors.length} 位`:""}</div>`:""}
        ${ids?`<div class="xp-meta">匹配记录：${esc(ids)}</div>`:""}
      </li>`;
    }).join("");
    const refsHtml=refs?`<div class="xp-profile-refs-head"><b>代表作核验</b><span class="xp-meta">已核验 ${c.verified} 篇 · 待核验 ${c.pending} 篇</span></div><ul class="xp-profile-refs">${refs}</ul>`:"";
    const warnings=d.warnings.length?`<div class="xp-warning xp-profile-warnings">${d.warnings.map(w=>`<div>${esc(w)}</div>`).join("")}</div>`:"";
    const retryEdit=c.pending&&p.token?`<label class="xp-author-profile">未识别 / 待核实文献文本（可修改后重试）<textarea data-author-ref-edit rows="2" maxlength="100000">${esc(p.refEdit)}</textarea></label>
      <div class="xp-group"><button type="button" class="secondary small-btn" data-action="authorProfileRetryRefs">用修订文本重新解析</button><span class="xp-meta">保留已核验的代表作，用上面的完整列表替换待核实条目。无需再次访问官网。</span></div>`:"";
    return `${error}<div class="xp-author-profile-result" data-profile-verified="${c.verified}" data-profile-pending="${c.pending}">
      <div class="xp-adaptive-head"><b>${esc(d.name||authorFlow.primary.query||"未命名作者")}</b>
        <span class="xp-mark xp-profile-enhanced">增强档案</span>
        <span class="xp-meta">已核验 ${c.verified} 篇 · 待核验 ${c.pending} 篇</span>
        <span class="xp-fill"></span>
        ${p.token?`<button type="button" class="small-btn" data-action="authorProfileDiscover">用档案重新查找候选</button>`:""}</div>
      <div class="xp-meta xp-profile-line">${esc([d.institution,d.department].filter(Boolean).join(" · ")||"机构未提供")}${homepageHtml}</div>
      ${listLine("邮箱",d.emails)}${listLine("ORCID",d.orcids)}${listLine("别名",d.aliases)}${listLine("合作者",d.coauthors)}
      ${listLine("主题",d.topics)}${listLine("履历",d.history)}${listLine("项目/资助",d.grants)}
      ${refsHtml}${warnings}${retryEdit}
      ${d.checked_at?`<div class="xp-meta">核验时间 ${esc(d.checked_at)}</div>`:""}
    </div>`;
  }
  function authorSiteHtml(){
    const st=authorFlow.primary;
    const open=Boolean(authorFlow.primarySiteOpen);
    return `<details class="xp-author-site" id="xp-authorSite" ${open?"open":""}>
      <summary>官网与代表作 <span data-author-profile-status>${profileStatusInnerHtml()}</span></summary>
      <p class="xp-meta">提交官网后读取公开资料，向 OpenAlex 和 Crossref 核对代表作。检索可能使用机构、合作者及公开邮箱。遇到身份冲突会停下请你核对。</p>
      <div class="xp-plan-grid xp-author-grid">
        <label>HTTPS 主页链接<input data-author-site="homepage" type="url" value="${esc(st.homepage)}" maxlength="500" placeholder="https://..."></label>
        <label>ORCID（可选）<input data-author-site="orcid" value="${esc(st.orcid)}" maxlength="60" placeholder="0000-0002-..."></label>
      </div>
      <div class="xp-group xp-author-metrics">
        <label><input type="checkbox" data-author-site="profileAi" ${st.profileAi?"checked":""}> AI 辅助识别（向所选模型发送公开资料，遇到多档案冲突可再比较一次，最多 2 次，可能收费）</label>
        <label><input type="checkbox" data-author-site="refresh" ${st.refresh?"checked":""}> 强制刷新官网及题录</label>
      </div>
      <div class="xp-group">
        <button type="submit" data-author-quick>识别官网并检索</button>
        <button type="button" class="secondary" data-action="authorProfileFetch">仅解析官网</button>
      </div>
      <div data-resolution role="status" aria-live="polite"></div>
      <div class="xp-group">
        <span class="xp-meta">仅在点击后读取主页。代理返回虚拟 IP 且本机没有可用的公网连接时，会向公共 DNS 核对域名，不发送页面路径或表单内容。</span></div>
      <label class="xp-author-profile">粘贴简介 / 履历 / 代表作列表（不抓网页）<textarea data-author-site="profile_text" rows="3" maxlength="100000" placeholder="可粘贴教授主页简介、履历、代表作题名/DOI 列表">${esc(st.profile_text)}</textarea></label>
      <label class="xp-author-profile">代表性论文 DOI（每行一个，可选）<textarea data-author-site="doi" rows="2" maxlength="20000" placeholder="10.1021/...">${esc(st.doi)}</textarea></label>
      <div class="xp-group"><button type="button" data-action="authorProfilePaste">解析粘贴内容</button>
        <span class="xp-meta">不访问网页；未勾选 AI 辅助时不调用模型。</span></div>
      <div data-author-profile-result>${profileResultHtml()}</div>
    </details>`;
  }
  function authorPickBarHtml(slot){
    const picks=authorPicks(slot),selected=authorSelected(slot);
    const linked=verifiedAuthorPicks(slot);
    const offer=linked.length>1&&linked.some(c=>!picks.includes(c))&&
      new Set(linked.map(c=>c.orcid).filter(Boolean)).size<=1&&new Set(linked.flatMap(authorIdsOf)).size<=20;
    return `${offer?`<button type="button" class="secondary small-btn" data-action="authorSelectVerified" data-value="${slot}">勾选官网关联档案（${linked.length}）</button>`:""}
      <b aria-live="polite">已选 ${picks.length} 份档案${selected?` · ${authorIdsOf(selected).length} 个编号`:""}</b>
      ${picks.length>1?`<button type="button" class="secondary small-btn" data-action="scholarSave" data-value="selected:${slot}" ${selected.saved?"disabled":""}>${selected.saved?"已合并保存":"合并保存到我的学者"}</button>`:""}
      ${selected?`<button type="button" class="secondary small-btn" data-action="authorCandidateClear" data-value="${slot}">清空选择</button>`:""}`;
  }
  function authorSelectedHtml(slot){
    const selected=authorSelected(slot),picks=authorPicks(slot),ids=authorIdsOf(selected);
    const selectedHtml=selected?`<div class="xp-author-selected">
      <div class="xp-adaptive-head"><b>已选作者：${esc(selected.name||selected.alias||"未命名作者")}</b>
        <span class="xp-mark xp-author-confirmed">已确认</span>
        <span class="xp-mark ${profileIsEnhanced()?"xp-profile-enhanced":"xp-profile-base"}" data-selected-profile-mode="${profileIsEnhanced()?"enhanced":"base"}">${profileIsEnhanced()?"增强档案":"基础身份"}</span>
        ${candidateSavedMark(selected)}
        <span class="xp-fill"></span>
        ${picks.length===1?`<button type="button" class="secondary small-btn" data-action="scholarSave" data-value="selected:${esc(slot)}" ${selected.saved?"disabled":""}>${selected.saved?"已保存":"保存到我的学者"}</button>`:""}
        ${!authorCandidates(slot).length?`<button type="button" class="secondary small-btn" data-action="authorCandidateClear" data-value="${esc(slot)}">清空选择</button>`:""}</div>
      <p class="xp-meta">${esc(selected.institution||selected.affiliation||selected.affiliations?.[0]||"机构未提供")}${selected.department?" · "+esc(selected.department):""}${selected.orcid?" · ORCID "+esc(selected.orcid):""}</p>
      <p class="xp-meta">${esc([...new Set(picks.map(c=>c.name))].join(" / "))} · ${ids.length} 个编号 · ${esc(ids.join("、"))}</p>
      ${new Set(picks.map(c=>c.orcid).filter(Boolean)).size>1?'<p class="xp-warning">所选档案的 ORCID 不同，请核实是否同一人。合并时不采用冲突的 ORCID。</p>':""}
    </div>`:"";
    const pendingSecondary=slot==="secondary"&&authorFlow.secondaryEnabled&&!selected
      ?`<p class="xp-warning xp-author-pending">${authorSlotHasInput("secondary")?"已填写第二位作者条件，需先查找并选择候选；未选择前不会按单作者提交。":"已添加第二位作者，请填写条件并查找选择候选，或移除第二位作者；未选择前不会按单作者提交。"}</p>`:"";
    return selectedHtml+pendingSecondary;
  }
  function authorSlotHtml(slot,title,optional){
    const st=authorSlot(slot);
    const candidates=authorCandidates(slot);
    const expanded=slot==="secondary"?Boolean(authorFlow.secondaryExpanded):Boolean(authorFlow.primaryExpanded);
    const loading=slot==="secondary"?authorFlow.loadingSecondary:authorFlow.loadingPrimary;
    const error=slot==="secondary"?authorFlow.errorSecondary:authorFlow.errorPrimary;
    const searched=slot==="secondary"?authorFlow.searchedSecondary:authorFlow.searchedPrimary;
    const warnings=slot==="secondary"?authorFlow.secondaryWarnings:authorFlow.primaryWarnings;
    const picked=new Set(authorPicks(slot));
    const visibleLimit=5;
    let resultsHtml="";
    if(loading)resultsHtml='<p class="xp-meta xp-adaptive-loading">正在查询候选作者…</p>';
    else if(error)resultsHtml=`<p class="xp-warning">作者查询失败：${esc(error)}</p>`;
    else if(searched&&!candidates.length)resultsHtml='<p class="xp-meta">未找到匹配作者。请检查姓名/ORCID/ID，补充大学、院系、代表作 DOI、合作者或主页资料后重试。</p>';
    else if(candidates.length){
      const indexed=candidates.map((c,i)=>[c,i]);
      const shown=indexed.filter(([c,i])=>expanded||i<visibleLimit||picked.has(c));
      const cards=shown.map(([c,i])=>authorCandidateCardHtml(c,slot,i,picked.has(c))).join("");
      const moreHtml=candidates.length>visibleLimit?`<div class="xp-author-more-actions">
        <button type="button" class="secondary small-btn" data-action="authorToggleMore" data-value="${esc(slot)}">${expanded?"收起候选":`展开更多候选（共 ${candidates.length} 份）`}</button>
        <span class="xp-meta">${expanded?"已展开全部候选":`先展示前 ${visibleLimit} 份和已选档案，可展开核对其余候选`}</span></div>`:"";
      resultsHtml=`<p class="xp-meta xp-author-result-count">找到 ${candidates.length} 份候选档案。同一人有多份档案时可多选，论文合并去重。请核对代表作，避免混入同名作者。</p>
        <div class="xp-group xp-author-picks">${authorPickBarHtml(slot)}</div>
        <div class="xp-author-results" role="list">${cards}</div>${moreHtml}`;
    }
    return `<div class="xp-author-slot" data-author-slot="${esc(slot)}">
      <div class="xp-adaptive-head"><b>${esc(title)}</b>${optional?'<span class="xp-meta">可选；需查找并选择候选后与主作者一起检索</span>':""}
        ${slot==="secondary"?'<span class="xp-fill"></span><button type="button" class="secondary small-btn" data-action="authorRemoveSecond">移除第二位作者</button>':""}</div>
      <div data-author-selected="${esc(slot)}">${authorSelectedHtml(slot)}</div>
      <div class="xp-plan-grid xp-author-grid">
        <label>姓名 / ORCID / OpenAlex ID<input data-author-field="query" data-slot="${esc(slot)}" value="${esc(st.query)}" maxlength="200" placeholder="如 Dingguo Xu、0000-0002-... 或 A123456"></label>
        <label>大学（用于识别，不是逐篇署名限制）<input data-author-field="institution" data-slot="${esc(slot)}" value="${esc(st.institution)}" maxlength="180" placeholder="如 Sichuan University / 四川大学"></label>
        <label>学院 / 院系<input data-author-field="department" data-slot="${esc(slot)}" value="${esc(st.department)}" maxlength="180" placeholder="可选"></label>
        <label>已知合作者（可选）<input data-author-field="coauthor" data-slot="${esc(slot)}" value="${esc(st.coauthor)}" maxlength="180" placeholder="用于辅助识别该作者"></label>
        ${slot==="secondary"?`<label>代表作 DOI（可选）<input data-author-field="doi" data-slot="secondary" value="${esc(st.doi)}" maxlength="180" placeholder="如 10.1021/..."></label>
        <label>公开主页链接（仅作参考）<input data-author-field="homepage" data-slot="secondary" type="url" value="${esc(st.homepage)}" maxlength="500" placeholder="https://..."></label>`:""}
      </div>
      <p class="xp-meta xp-author-help">${slot==="primary"?"只填教师官网即可检索。手动查找候选时，系统不会自动抓取主页内容。":"主页链接仅供核对，可补充公开简介和代表作 DOI。"}</p>
      ${slot==="primary"?authorSiteHtml():`<label class="xp-author-profile">公开简介 / 代表作文本（可选）<textarea data-author-field="profile_text" data-slot="secondary" rows="2" maxlength="4000">${esc(st.profile_text)}</textarea></label>`}
      <div class="xp-group"><button type="button" data-action="authorDiscover" data-value="${esc(slot)}">${slot==="secondary"?"查找第二位候选":"查找候选作者"}</button>
        <span class="xp-meta">手动选择候选，仅查询公开元数据，不调用模型。</span></div>
      ${warnings.length?`<div class="xp-warning xp-author-warnings">${warnings.map(w=>`<div>${esc(w)}</div>`).join("")}</div>`:""}
      <div data-author-results="${esc(slot)}">${resultsHtml}</div>
    </div>`;
  }
  function authorConstraintsHtml(){
    const role=["any","first","corresponding"].includes(authorFlow.role)?authorFlow.role:"any";
    const topic=String(authorFlow.topic||"");
    const hasTopic=Boolean(topic.trim());
    const local=Boolean(authorFlow.localEmbedding)&&hasTopic;
    const model=authorFlow.embeddingModel||$("embeddingModel")?.value||"Qwen3-Embedding-0.6B";
    const cas=new Set((authorFlow.cas||[]).map(String));
    const jcr=new Set((authorFlow.jcr||[]).map(String));
    return `<div class="xp-plan-block xp-author-constraints">
      <div class="xp-adaptive-head"><b>作者检索条件</b><span class="xp-meta">可核对修改角色、年份、文献类型、主题与期刊分区</span></div>
      <div class="xp-plan-grid">
        <label>作者角色<select data-author-constraint="role" aria-label="作者角色">${[["any","不限角色"],["first","第一作者"],["corresponding","通讯作者"]].map(([k,l])=>`<option value="${k}" ${role===k?"selected":""}>${l}</option>`).join("")}</select></label>
        <label>逐篇署名机构限制（可选）<input data-author-constraint="author_institution" value="${esc(authorFlow.authorInstitution||"")}" maxlength="180" placeholder="留空不限制；仅限制逐篇署名，不用于身份识别"></label>
      </div>
      <label class="xp-author-topic">组合主题（可选）<textarea data-author-constraint="topic" rows="2" maxlength="500" placeholder="留空表示不限主题，不启用本地向量">${esc(topic)}</textarea></label>
      <div class="xp-group xp-author-metrics"><label><input type="checkbox" data-author-constraint="local_embedding" ${local?"checked":""} ${hasTopic?"":"disabled"}> 本地向量排序</label>
        <select data-author-constraint="embedding_model" aria-label="本地向量模型" ${hasTopic?"":"disabled"}>${Object.entries(EMBEDDING_MODELS).map(([value,info])=>`<option value="${esc(value)}" ${model===value?"selected":""}>${esc(info.label)} · ${esc(info.note)}</option>`).join("")}</select>
        <span class="xp-meta">仅填写组合主题时可启用本地向量排序；留空不启用。</span></div>
      <div class="xp-group xp-author-metrics"><span class="xp-meta">中科院分区</span>${[1,2,3,4].map(n=>`<label><input type="checkbox" data-author-cas value="${n}" ${cas.has(String(n))?"checked":""}> ${n} 区</label>`).join("")}</div>
      <div class="xp-group xp-author-metrics"><span class="xp-meta">JCR 分区</span>${["Q1","Q2","Q3","Q4"].map(q=>`<label><input type="checkbox" data-author-jcr value="${q}" ${jcr.has(q)?"checked":""}> ${q}</label>`).join("")}</div>
      <div class="xp-group xp-author-metrics"><label><input type="checkbox" data-author-constraint="use_scopus" ${authorFlow.useScopus?"checked":""}> 同时用 Scopus 补充（显式选用）</label><span class="xp-meta">默认关闭；仅在勾选且服务已配置时查询。</span></div>
      <p class="xp-meta">年份、文献类型、检索篇数与期刊范围沿用主表单设置。识别用大学/院系不会自动写入逐篇署名机构限制。</p>
    </div>`;
  }
  function authorFlowHtml(){
    if(!authorFlow.active)return "";
    return `<section class="xp-box xp-adaptive xp-author-flow" id="xp-authorFlowPanel" aria-label="作者检索核对">
      <div class="xp-adaptive-head"><b>作者检索</b><span class="xp-meta">官网证据充分时自动检索，第二位共同作者需单独确认</span>
        <span class="xp-fill"></span><button type="button" class="secondary small-btn" data-action="authorExit">退出作者检索</button></div>
      <p class="xp-meta">${authorFlow.origin==="intent"?"已从主输入提取作者条件，可核对或补充资料。":authorFlow.origin==="saved"?"已从我的学者载入，可修改条件或重新查找候选；确认后才会创建检索。":"独立作者检索：无需填写主输入框，按姓名、ORCID 或 OpenAlex ID 查找并选择候选作者。"}</p>
      ${authorSlotHtml("primary","主作者",false)}
      ${authorFlow.secondaryEnabled?authorSlotHtml("secondary","第二位作者（共同署名，可选）",true):'<div class="xp-group"><button type="button" class="secondary small-btn" data-action="authorAddSecond">＋ 添加第二位共同作者</button><span class="xp-meta">两位作者分别确认后一起检索，身份记录不会混用</span></div>'}
      ${authorConstraintsHtml()}
      <div class="xp-group xp-author-force"><button type="button" class="secondary small-btn" data-action="authorForceTopic">按主题检索</button><span class="xp-meta">识别有误时改为按主输入框内容做主题检索，不会沿用当前作者身份。</span></div>
    </section>`;
  }
  function scholarListInnerHtml(){
    if(scholarsError)return `<p class="xp-warning">我的学者暂时无法加载：${esc(scholarsError)}</p>`;
    if(scholarsLoading&&!scholars.length)return '<p class="xp-meta">正在读取我的学者…</p>';
    if(!scholars.length)return `<p class="xp-meta">${scholarsLoaded?"尚未保存学者。发现作者后可保存到这里，便于快速复用。":"正在读取我的学者…"}</p>`;
    return `<div class="xp-author-results xp-scholar-list" role="list">${scholars.map((s,index)=>{
      const ids=authorIdsOf(s);
      const watching=Boolean(s.watching);
      const id=String(s.id||ids[0]||"").trim();
      const orcid=s.orcid?`ORCID ${esc(s.orcid)}`:"ORCID 未提供";
      const aff=[s.institution||s.affiliation||s.affiliations?.[0]||"",s.department||""].filter(Boolean).join(" · ");
      const ap=s.author_profile&&typeof s.author_profile==="object"?s.author_profile:null;
      const apRefs=ap&&Array.isArray(ap.references)?ap.references:[];
      const apLine=ap?`<div class="xp-meta xp-scholar-profile">已关联档案${ap.institution?` · ${esc(String(ap.institution))}`:""}${apRefs.length?` · 代表作已核验 ${apRefs.filter(r=>r?.status==="verified").length}/${apRefs.length}`:""}</div>`:"";
      return `<div class="xp-author-card xp-scholar-card" role="listitem" data-scholar-id="${esc(id)}">
        <div class="xp-author-main"><b>${esc(s.name||"未命名作者")}</b>
          ${watching?'<span class="xp-mark xp-watch-on">新刊追踪中</span>':'<span class="xp-mark xp-watch-off">未开启追踪</span>'}
          <span class="xp-meta">记录 ${esc(id||"未提供")}${s.works_count?` · ${Number(s.works_count)||0} 篇作品`:""}</span></div>
        ${s.alias&&s.alias!==s.name?`<div class="xp-meta">检索名：${esc(s.alias)}</div>`:""}
        <div class="xp-meta">${orcid}${aff?` · ${esc(aff)}`:""}</div>
        ${apLine}
        ${ids.length>1?`<details class="xp-meta xp-author-ids"><summary>同一学者 · ${ids.length} 个编号 · ${s.papers?.length||0} 篇代表作</summary>
          <div>${ids.map(x=>`<span class="xp-author-id">${esc(x)}</span>`).join("、")}</div>
          ${s.papers?.length?`<ul>${s.papers.map(p=>`<li>${esc(p.title||p.doi||"")}${p.year?" · "+esc(String(p.year)):""}</li>`).join("")}</ul>`:""}
        </details>`:""}
        <div class="xp-group">
          <button type="button" class="small-btn" data-action="scholarUse" data-value="${index}">快速复用</button>
          <button type="button" class="secondary small-btn" data-action="scholarWatch" data-value="${esc(id)}|${watching?"0":"1"}" ${id?"":"disabled"}>${watching?"取消新刊追踪":"开启新刊追踪"}</button>
          <button type="button" class="secondary small-btn" data-action="scholarRemove" data-value="${esc(id)}" ${id?"":"disabled"}>取消收藏</button>
        </div>
      </div>`;
    }).join("")}</div>
    <p class="xp-meta">收藏与追踪相互独立：保存或取消收藏不会自动开启或取消新刊追踪，追踪需单独点击。</p>`;
  }
  function renderScholars(){
    const host=$("scholars");
    if(host)host.innerHTML=scholarListInnerHtml();
  }
  function normalizeScholars(list){
    return (Array.isArray(list)?list:[]).map(item=>{
      const c=normalizeAuthorCandidate(item);
      c.watching=Boolean(item?.watching);
      return c;
    }).filter(c=>c.id||c.name);
  }
  function updateScholarsFromResponse(res){
    if(Array.isArray(res?.scholars))scholars=normalizeScholars(res.scholars);
    scholarsLoaded=true;scholarsError="";
  }
  async function loadScholars(){
    if(mode!=="sentence"||!$("search"))return;
    const seq=++scholarSeq;
    scholarsLoading=true;scholarsError="";
    renderScholars();
    try{
      const res=await post("scholar_list",{});
      if(seq!==scholarSeq)return;
      scholars=normalizeScholars(res?.scholars);
      scholarsLoaded=true;
    }catch(e){
      if(seq!==scholarSeq)return;
      scholarsError=e?.message?String(e.message):"请求失败";
    }
    scholarsLoading=false;
    if(mode==="sentence")renderScholars();
  }
  function authorCandidatePayload(candidate){
    const copy={...candidate};
    delete copy.watching;delete copy.saved;delete copy.picks;
    return copy;
  }
  function archivedMatches(){
    const query=($("find")?.value||"").trim().toLowerCase();
    return historyItems.filter(x=>x.archived&&(x.name+" "+x.query).toLowerCase().includes(query));
  }
  function clearArchivedSelection(){
    archivedSelection.clear();
    historyList();
  }
  function toggleAllArchived(){
    const matches=archivedMatches();
    if(!matches.length)return;
    const all=matches.every(x=>archivedSelection.has(Number(x.id)));
    for(const x of matches){
      const eid=Number(x.id);
      if(all)archivedSelection.delete(eid);else archivedSelection.add(eid);
    }
    historyList();
  }
  function archivedDeleteMessage(targets,scope){
    const count=targets.length;
    const names=targets.slice(0,3).map(x=>`「${x.name||x.query||"未命名探索"}」`).join("、");
    const sample=count>3?`${names} 等`:`${names}`;
    return `永久删除 ${count} 条已归档探索（${scope}）？包含：${sample}。此操作永久不可恢复，将删除这些探索的全部版本、统读结果和 AI 问答；已保存到文献库的论文和 Zotero 条目保留。`;
  }
  function renderArchivedTools(list,query){
    const host=$("archivedTools");
    if(!host)return;
    if(filter!=="archived"){host.hidden=true;host.innerHTML="";return;}
    host.hidden=false;
    const selectedCount=list.filter(x=>archivedSelection.has(Number(x.id))).length;
    const allSelected=list.length>0&&selectedCount===list.length;
    const hasSearch=Boolean(query);
    const scopeText=hasSearch?`当前筛选 ${list.length} 条`:`已归档 ${list.length} 条`;
    host.innerHTML=`<div class="xp-archive-tools-head">
      <span class="xp-meta" role="status" aria-live="polite">已选 ${selectedCount} 条 · ${esc(scopeText)}</span>
      <button type="button" class="xp-rail-btn" data-action="clearArchivedSelection" aria-label="清空已归档选择" ${selectedCount?"":"disabled"}>清空选择</button>
    </div>
    <div class="xp-archive-tools-actions">
      <button type="button" class="xp-rail-btn" data-action="toggleAllArchived" aria-label="${allSelected?"取消全选当前匹配结果":"全选当前匹配结果"}" ${list.length?"":"disabled"}>${allSelected?"取消全选":"全选当前匹配"}</button>
      <button type="button" class="xp-rail-btn xp-rail-danger" data-action="deleteSelectedArchived" aria-label="永久删除所选已归档探索（${selectedCount} 条）" ${selectedCount?"":"disabled"}>删除所选${selectedCount?`（${selectedCount}）`:""}</button>
      <button type="button" class="xp-rail-btn xp-rail-danger" data-action="deleteFilteredArchived" aria-label="${hasSearch?`永久删除当前筛选结果（${list.length} 条）`:`永久删除全部已归档探索（${list.length} 条）`}" ${list.length?"":"disabled"}>${hasSearch?`删除筛选结果（${list.length}）`:`全部删除（${list.length}）`}</button>
    </div>`;
  }
  function historyList(){
    const rail=$("rail"), railTop=rail?rail.scrollTop:0;
    const activeEl=document.activeElement;
    const historyFocus=activeEl?.closest?.("#xp-history [data-action], #xp-archivedTools [data-action]");
    const historyFocusAction=historyFocus?.dataset?.action||"";
    const historyFocusValue=historyFocus?.dataset?.value||"";
    const archiveCheckFocus=activeEl?.matches?.("[data-archive-check]")?activeEl.dataset.archiveCheck:"";
    const query=$("find").value.trim().toLowerCase();
    const list=historyItems.filter(x=>(filter==="archived"?x.archived:!x.archived && (!filter||x.mode===filter||x[filter])) &&
      (x.name+" "+x.query).toLowerCase().includes(query));
    if(filter==="archived"){
      const visible=new Set(list.filter(x=>x.archived).map(x=>Number(x.id)));
      for(const eid of [...archivedSelection])if(!visible.has(eid))archivedSelection.delete(eid);
    }else if(archivedSelection.size){
      archivedSelection.clear();
    }
    $("historyCount").textContent=list.length+" 条";
    renderArchivedTools(list,query);
    $("history").innerHTML=list.map(x=>{
      const eid=Number(x.id);
      const link=`<button class="xp-history-link" data-action="open" data-value="${eid}" title="${esc(x.name||x.query)}" ${x.id===id?'aria-current="page"':""}>
      <strong>${esc(x.name||x.query)}</strong><span data-history-job="${eid}" hidden></span><span>${esc(modes[x.mode])} · ${Number(x.count)} 篇</span>
      <span>${x.status==="running"?"检索中…":x.status==="error"?"检索失败":date(x.updated).slice(0,10)}${x.interval?" · 每 "+Number(x.interval)+" 天":""}</span></button>`;
      const check=filter==="archived"&&x.archived
        ?`<label class="xp-archive-check"><input type="checkbox" data-archive-check="${eid}" aria-label="选择已归档探索：${esc(x.name||x.query||"未命名探索")}" ${archivedSelection.has(eid)?"checked":""}></label>`:"";
      return `<article class="xp-history-item ${x.id===id?"current":""}">
      ${check?`<div class="xp-history-top">${check}${link}</div>`:link}
      <div class="xp-history-actions">${x.archived
        ?btn("archive","恢复",x.id,"xp-rail-btn")+btn("deleteArchived","永久删除",x.id,"xp-rail-btn xp-rail-danger")
        :btn("star",x.starred?"★ 已置顶":"☆ 置顶",x.id,"xp-rail-btn")+btn("archive","归档",x.id,"xp-rail-btn")}</div></article>`;
    }).join("")||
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
      const again=Array.from(root.querySelectorAll("#xp-history [data-action], #xp-archivedTools [data-action]"))
        .find(b=>b.dataset.action===historyFocusAction&&b.dataset.value===historyFocusValue);
      if(again)again.focus({preventScroll:true});
    }
    if(archiveCheckFocus&&$("history")){
      const box=$("history").querySelector(`[data-archive-check="${archiveCheckFocus}"]`);
      if(box)box.focus({preventScroll:true});
    }
  }
  function screenContext(){
    const sentence=mode==="sentence";
    const author=sentence&&(Boolean(adaptive.author)||authorFlow.active);
    const topic=sentence&&!author;
    const agent=topic&&Boolean($("agent")?.checked);
    return {sentence,author,topic,agent,ordinary:topic&&!agent};
  }
  function syncScreenOptions(){
    const host=$("screenOptions");
    if(!host)return;
    const ctx=screenContext();
    const available=Boolean(data.prescreen_available);
    host.hidden=!ctx.topic||!available;
    if(host.hidden)stopEmbeddingPoll();
    else if(embeddingStatus && ["running","cancelling"].includes(embeddingStatus.download?.status))scheduleEmbeddingPoll(embeddingSeq);
    $("screenUpgrade").hidden=!ctx.topic||available;
    const semanticWrap=$("semanticWrap");
    if(semanticWrap)semanticWrap.hidden=!ctx.agent;
    const oa=Boolean(root.querySelector("input[name=source][value=openalex]:checked"));
    $("semantic").disabled=!ctx.agent||!oa;
    if(!ctx.agent||!oa)$("semantic").checked=false;
    $("semanticHint").textContent=oa?"将研究需求发送给 OpenAlex，额外消耗数据库额度。":"请先在数据来源中选中 OpenAlex。";
    const local=$("localEmbedding");
    if(local){
      local.disabled=!available;
      if(!ctx.topic||!available)local.checked=false;
    }
  }

  const laneNames={relevance:"主题",recent:"近年",semantic:"语义",impact:"高被引",citation:"引文"};
  const branchName=b=>b==="cites"?"后续引用":b==="references"?"参考文献":b;
  function ordinaryPaper(){
    return Boolean(data.ordinary_ranking)&&!data.prescreen&&!data.agent;
  }
  function ordinaryLocked(){
    const r=data.ordinary_ranking;
    return Boolean(r&&(r.locked||r.rank_locked||r.rank_mode==="locked_append"));
  }
  function ordinaryRankingSummary(){
    const r=data.ordinary_ranking;
    if(!r||typeof r!=="object")return "";
    const local=r.mode==="local";
    const requested=Boolean(r.requested_local);
    const reason=String(r.fallback_reason||"");
    const attempted=local||Boolean(reason);
    const fallback=requested&&!local&&Boolean(reason);
    const locked=ordinaryLocked();
    const model=String(r.model||(requested?data.item?.embedding_model||"":"")||"");
    const rawDevice=String(r.device||"");
    const device=rawDevice==="cuda"?"GPU / CUDA":rawDevice==="cpu"?"CPU":rawDevice;
    const cache=Number(r.cache_hits||0);
    const facts=[];
    if(local){
      if(model)facts.push("模型 "+model);
      if(device)facts.push("设备 "+device);
      facts.push("缓存命中 "+cache+" 篇");
    }else if(fallback){
      facts.push("已请求本地向量排序，但整批回退基础排序");
      if(model)facts.push("请求模型 "+model);
    }else if(requested&&!attempted){
      facts.push("结果为空，未执行本地向量排序");
      if(model)facts.push("请求模型 "+model);
    }else{
      facts.push("未启用本地向量");
    }
    const eligible=Number(r.eligible??data.total??data.papers.length??0);
    const selected=Number(r.selected??data.papers.length??0);
    const limit=Number(r.limit||0);
    const more=data.has_more&&data.item?.status!=="running"&&Number(data.version)===Number(data.item?.version);
    return `<section class="xp-box xp-screen xp-ordinary-screen" aria-label="检索排序">
      <div class="xp-group"><strong>检索排序</strong><span class="xp-mark">${local?"本地向量增强":"基础排序"}</span>
        ${locked?'<span class="xp-mark">已锁定编号 · 新文追加</span>':""}
        <span class="xp-meta">${esc(facts.join(" · "))}</span>
        ${more?'<span class="xp-meta">仍有更多文献可继续拉取</span>':""}</div>
      <div class="xp-screen-counts">
        <span><b>${eligible}</b>匹配筛选条件</span>
        <span><b>${selected}</b>本版保留${limit?`（首批上限 ${limit} 篇，可继续追加）`:""}</span>
        <span><b>${data.papers.length}</b>当前列表</span>
      </div>
      <p class="xp-meta">排序依据：多来源检索路径名次、题名与摘要主题词匹配、概念命中、年份偏好及期刊分区/被引等有限同分信号；${locked?"已有引用，原排名编号已锁定，续查新文仅追加在末尾":"融合排名决定默认列表顺序"}，原检索分仅用于筛选与对照。排序不逐篇调用模型判读，也不会自动下载本地模型。</p>
      ${fallback?`<p class="xp-warning">本地向量排序未完成，已整批使用基础排序${reason?"："+esc(reason):""}。</p>`:""}
    </section>`;
  }
  function screenSummary(){
    const s=data.prescreen,a=data.agent;
    if(!s){
      if(data.ordinary_ranking)return ordinaryRankingSummary();
      if(!a)return "";
      const total=Number(a.pool_total??data.total), queued=Number(a.judged||0)+Number(a.unjudged||0);
      return `<section class="xp-box xp-screen"><strong>历史初筛</strong>
        <span>候选 ${total} 篇 · 进入判读 ${queued} 篇 · 未进入 ${Math.max(0,total-queued)} 篇</span>
        <p class="xp-meta">此版本未保存完整快照，只能查看已保留的 ${data.papers.length} 篇。重新检索会生成新版本。</p></section>`;
    }
    const last=s.rounds.filter(r=>r.mode!=="skipped").at(-1)||{}, paths=s.paths||[];
    const years=s.year_stats, recentPaths=paths.filter(p=>p.lane==="recent");
    const retry=data.item.status!=="running"&&!data.item.archived&&Number(data.version)===Number(data.item.version)&&data.retry_citation;
    const yearRows=years?[["eligible","候选"],["selected","入队"],["recommended","推荐"],["retained","保留"],["top","前十"]].map(([key,label])=>{
      const y=years[key];
      return `<span>${label} <b>${Number(y.recent)} / ${Number(y.total)}</b>${y.total?"（"+(100*y.recent/y.total).toFixed(1)+"%）":""}${y.unknown?" · 未知 "+Number(y.unknown):""}${y.future?" · 未来 "+Number(y.future):""}</span>`;
    }).join(""):"";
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
      ${years?`<details class="xp-year-summary"><summary>近五年分布（${Number(years.year)-4}—${Number(years.year)}） · 推荐 ${Number(years.recommended.recent)} / ${Number(years.recommended.total)}</summary>
      <div class="xp-screen-counts">${yearRows}</div>
      <p class="xp-meta">近期专用路径共 ${recentPaths.length} 条 · 尝试 ${recentPaths.filter(p=>p.attempts||p.pages).length} 条 · 成功返回 ${recentPaths.filter(p=>p.pages).length} 条。普通路径也可能取到近年论文。年份未知的论文计入分母。</p></details>`:""}
      ${retry?`<div class="xp-retry-citation"><strong>有未完成的引文扩展</strong>
      ${retry.kind==="choose"?`<select id="xp-retrySeed" aria-label="选择已核验种子"><option value="">请选择原种子论文</option>${retry.choices.map(p=>`<option value="${esc(p.key)}">${esc(p.title)} · ${esc(p.doi)}</option>`).join("")}</select>`:esc(retry.title||"只重试失败的引文路径")}
      ${btn("retryCitation","重试引文扩展 · 不调用 AI 判读")}</div>`:""}
      ${s.citation_recovered?'<p class="xp-meta">本版已执行引文恢复。下方原任务记录保留当时的失败原因。</p>':""}
      ${s.added_candidates!=null?`<p class="xp-meta">续查新增 ${Number(s.added_candidates)} 篇候选。保留原有判读结果，下方智能体记录来自原检索。</p>`:""}
      ${s.policy?.version>=3?`<p class="xp-meta">${["latest","recent"].includes(s.policy.mode)?(s.policy.recent_score_cap?"实验性年份加分上限 4%":"同分时近年优先")+" · ":""}临界摘要补查${s.policy.boundary_enabled?"已启用":"未启用"}</p>`:""}
      ${s.policy?.omitted?.length?`<p class="xp-warning">本轮未执行的原式 · ${esc(s.policy.omitted.join(" / "))}</p>`:""}
      ${s.rounds.filter(r=>r.fallback_reason).map(r=>`<p class="xp-warning">第 ${Number(r.round)} 轮 · ${esc(r.fallback_reason)}，已整轮使用基础排序。</p>`).join("")}
      ${(s.warnings||[]).map(w=>`<p class="xp-warning">${esc(w)}</p>`).join("")}
      <details><summary>检索路径与停止原因 · ${paths.length} 条</summary>
        <p class="xp-meta">各路径可能重复命中同一篇文献。原始返回量与去重后篇数分别统计。来源请求共 ${Number(s.requests)} 次，其中语义检索 ${paths.filter(p=>p.lane==="semantic").reduce((n,p)=>n+(p.attempts??p.pages),0)} 次。</p>
        ${s.rounds.map(r=>`<div class="xp-meta">第 ${Number(r.round)} 轮 · ${r.mode==="skipped"?"引文请求失败，未执行排序":r.mode==="local"?esc(r.model)+" · "+esc(r.device)+" · 缓存命中 "+Number(r.cache_hits)+" 篇":"基础排序"}</div>`).join("")}
        ${s.rounds.filter(r=>r.boundary_lookups).map(r=>`<p class="xp-meta">第 ${Number(r.round)} 轮 · 临界补查候选 ${Number(r.boundary_lookups)} 篇 · 整批新增摘要 ${Number(r.abstracts_added||0)} 篇</p>`).join("")}
        ${paths.map(p=>`<div class="xp-screen-path"><b>${esc(p.source)} · ${esc(laneNames[p.lane]||p.lane)} · ${esc(p.stop_reason)}${p.failure?" · "+esc(p.failure):""}</b>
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
          ${p.identity_note?`<div class="xp-meta">${esc(p.identity_note)}</div>`:""}
          ${(p.publication_relations||[]).map(link=>`<div class="xp-meta">${esc(link.source)} · ${esc(link.label)} · ${esc(link.doi)}</div>`).join("")}
          ${p.outcome?`<div class="xp-meta">${esc(p.outcome)} · ${p.retained?"已保留在结果列表":"未保留在结果列表"}</div>`:""}
          <p>${esc(p.abstract||"初筛时仅有标题")} </p>
          ${p.enriched_abstract?`<details><summary>初筛后补查的摘要 ${esc(p.enriched_source||"")}</summary><p>${esc(p.enriched_abstract)}</p></details>`:""}
          <p class="xp-meta">融合 ${fmt(p.prescreen_score)} · 基础名次 ${Number(p.basic_rank)} · RRF ${fmt(sig.rrf)} · BM25 ${fmt(sig.bm25)} · 概念 ${fmt(sig.concept)} · 向量 ${fmt(sig.embedding)}</p>
          ${p.topic_rank?`<p class="xp-meta">未计偏好第 ${Number(p.topic_rank)} 名 · 偏好加分 ${fmt(sig.preference_bonus)}${p.rank_before_lookup?" · 补查前第 "+Number(p.rank_before_lookup)+" 名":""} ${esc((sig.evidence_notes||[]).join("、"))}</p>`:""}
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
    if(x?.sort_preference||x?.prefer_recent)parts.push(({latest:"最新研究优先",recent:"近年优先（兼顾经典）",classic:"经典与高影响力优先",relevance:"综合相关"})[x.sort_preference]||"近年优先");
    const authorDirect=Boolean(x?.author_id||x?.author_name||(Array.isArray(x?.author_ids)&&x.author_ids.length));
    if(x?.agent)parts.push("智能体检索（共享调用预算）",x.local_embedding?"本地向量 · "+(x.embedding_model||"Qwen3-Embedding-0.6B"):"基础排序",x.openalex_semantic?"OpenAlex 语义检索已开启":"在线语义检索已关闭");
    else if(authorDirect&&x?.mode==="sentence"){
      parts.push("作者 "+(x.author_name||x.author_id||(x.author_ids||[]).join("、")));
      if(x.author_role&&x.author_role!=="any")parts.push({first:"第一作者",corresponding:"通讯作者"}[x.author_role]||x.author_role);
      if(x.author_institution)parts.push("逐篇署名机构 "+x.author_institution);
      if(x.coauthor_name||(Array.isArray(x.coauthor_ids)&&x.coauthor_ids.length))parts.push("共同作者 "+(x.coauthor_name||x.coauthor_ids.join("、")));
      if(x.author_topic)parts.push("组合主题 "+x.author_topic);
      if(Array.isArray(x.author_cas)&&x.author_cas.length)parts.push("中科院 "+x.author_cas.join("/")+" 区");
      if(Array.isArray(x.author_jcr)&&x.author_jcr.length)parts.push("JCR "+x.author_jcr.join("/"));
      if(x.author_topic)parts.push(x.local_embedding?"本地向量 · "+(x.embedding_model||"Qwen3-Embedding-0.6B"):"基础排序");
    }
    else if(x?.mode==="sentence"&&!x?.author_id&&!x?.author_name&&(x?.local_embedding!==undefined||x?.embedding_model))parts.push(x.local_embedding?"本地向量 · "+(x.embedding_model||"Qwen3-Embedding-0.6B"):"基础排序");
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
      <p class="xp-meta">推荐按研究相关性与证据核验分级。期刊分区和被引量另列，不能代替研究质量评价。</p>
      <p class="xp-meta">模型 ${esc(a.model||"")} · 检索 ${num(b.searches)}/${num(lim.searches)} · 摘要补查 ${num(b.abstract_lookups)}/${num(lim.abstract_lookups)} · 模型调用 ${num(b.model_calls)}/${num(lim.model_calls)}${b.citations!=null?` · 引文扩展 ${num(b.citations)}/${num(lim.citations)}`:""} · 判断 ${num(a.judged)} 篇${unjudged!=null?` · 队列内未判读 ${num(unjudged)} 篇`:""} · 失败 ${num(a.failed)} 篇</p>
      <p class="xp-meta">每批最多 ${num(lim.batch_size||6)} 篇。规划、判读、复核和补搜决策共用模型调用预算。请单独核对失败、未判读和判据冲突的条目。</p>
      ${a.coverage?`<p class="xp-meta">条件核验 · ${esc(a.coverage.status)}${a.coverage.joint?" · "+Number(a.coverage.joint)+" 篇独立满足全部必选条件":""}</p>`:""}
      ${topGaps?`<div class="xp-warning xp-coverage-gaps"><b>覆盖缺口</b> ${esc(topGaps)}</div>`:""}
      ${rounds.map(r=>{const roundUnjudged=r.unjudged??r.unprocessed??r.not_judged;const gaps=listLine(r.coverage_gaps,8);const queries=listLine(r.queries,6);const nextQueries=listLine(r.next?.queries,6);return `<div class="xp-note"><b>第 ${num(r.round)} 轮 · ${esc(r.action||"")}</b> · 候选 ${num(r.pool)} · 判断 ${num(r.judged)}${roundUnjudged!=null?` · 未判读 ${num(roundUnjudged)}`:""} · 高相关 ${num(r.high)} · 部分相关 ${num(r.medium)} · 待核实 ${num(r.uncertain)} · 不相关 ${num(r.irrelevant)} · 失败 ${num(r.failed)}${r.conflicts?" · 判据冲突 "+num(r.conflicts):""}${r.legacy_counts?" · 历史统计可能包含重叠项":""}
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
      ${criteria.length?`<div class="xp-plan-block"><b>研究判据（模型核验）</b>${criteria.slice(0,12).map(c=>`<p><b>${esc(kindLabels[c.kind]||"必须满足")} · ${esc(c.label||"未命名判据")}${c.any_of?`（任选组 ${esc(c.any_of)}）`:""}</b>${Array.isArray(c.terms)&&c.terms.length?` <span class="xp-meta">提示词：${esc(listText(c.terms,8))}</span>`:""}</p>`).join("")}${criteria.length>12?`<p class="xp-meta">另有 ${criteria.length-12} 条判据未展开</p>`:""}</div>`:""}
      <p class="xp-meta">${esc(r.model)} 生成检索条件。每组至少命中一个词，按检索时可用的题名和摘要判断。后续补查不会改变本版筛选结果。</p></details>`;
  }
  let readState={}, readScope=null, readFocus=null, minAI="";
  function setReadScope(){
    if(identityActive()){
      const visible=new Set(matches().map(x=>x.p.key));
      readScope=selected.size?new Set([...selected].filter(k=>visible.has(k))):new Set(visible);
      if(readScope.size===data.papers.length)readScope=null;
      return;
    }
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
        ${identityActive()?identityPanelHtml():""}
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
    if(filter==="none")return !p.cas_zone&&!p.jcr&&!p.scu_grade&&!Number.isFinite(p.impact_factor)&&p.journal_match!=="not_applicable";
    if(["incomplete","unlisted","conflict","not_applicable","unavailable"].includes(filter))return p.journal_match===filter;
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
  function identityMeta(){
    const a=data.author_filters?.identity;
    if(a&&typeof a==="object")return a;
    const b=data.result?.author_filters?.identity;
    return b&&typeof b==="object"?b:null;
  }
  function identityActive(){
    return Boolean(identityMeta())||data.papers.some(p=>p?.author_identity&&typeof p.author_identity==="object");
  }
  function identityStatusOf(p){
    const ai=p?.author_identity&&typeof p.author_identity==="object"?p.author_identity:null;
    const status=String(ai?.status||"");
    if(["confirmed","likely","review","excluded"].includes(status))return status;
    if(p?.author_status==="confirmed")return "confirmed";
    if(p?.author_status==="unknown")return "review";
    return "review";
  }
  const IDENTITY_LABELS={confirmed:"已确认",likely:"高度可能",review:"待核实",excluded:"已排除"};
  const identityRouteNames=new Map(Object.entries({
    "openalex-author":"OpenAlex 主档案","reference-doi":"代表作 DOI","reference-structured":"代表作题录",
    "reference-linked-id":"代表作关联档案","name-institution":"姓名与单位","name-history":"曾任单位",
    "name-recent":"近期署名",orcid:"ORCID",coauthor:"合作者",topic:"研究方向",email:"公开邮箱",
    name:"姓名",reference:"代表作",scopus:"Scopus",author_id:"作者标识"
  }));
  function identityRouteName(key){return identityRouteNames.get(key)||String(key||"未命名");}
  function identityCounts(){
    const meta=identityMeta();
    const src=meta?.counts&&typeof meta.counts==="object"?meta.counts:{};
    const out={confirmed:Number(src.confirmed)||0,likely:Number(src.likely)||0,review:Number(src.review)||0,excluded:Number(src.excluded)||0};
    if(!meta){
      for(const p of data.papers)out[identityStatusOf(p)]=(out[identityStatusOf(p)]||0)+1;
    }
    return out;
  }
  function identityPanelHtml(){
    if(!identityActive())return "";
    const meta=identityMeta()||{};
    const counts=identityCounts();
    const routes=Array.isArray(meta.routes)?meta.routes.filter(r=>r&&typeof r==="object"):[];
    const warnings=Array.isArray(meta.warnings)?meta.warnings.map(x=>String(x??"").trim()).filter(Boolean):[];
    const total=Number(meta.reference_total)||0;
    const matched=Number(meta.reference_matched)||0;
    const coverage=total?`已核验代表作覆盖 ${matched}/${total}`:"";
    return `<section class="xp-box xp-identity-panel" id="xp-identityPanel" aria-label="作者身份核验">
      <div class="xp-identity-head">
        <b>作者身份核验</b>
        <span class="xp-identity-counts">
          <button type="button" class="xp-ident-chip xp-ident-confirmed" data-action="identityFilter" data-value="confirmed">已确认 ${counts.confirmed}</button>
          <button type="button" class="xp-ident-chip xp-ident-likely" data-action="identityFilter" data-value="likely">高度可能 ${counts.likely}</button>
          <button type="button" class="xp-ident-chip xp-ident-review" data-action="identityFilter" data-value="review">待核实 ${counts.review}</button>
          <button type="button" class="xp-ident-chip xp-ident-excluded" data-action="identityFilter" data-value="excluded">已排除 ${counts.excluded}</button>
        </span>
        <span class="xp-meta">${coverage?esc(coverage):""}${coverage&&routes.length?" · ":""}${routes.length?`检索路径（可重叠） ${esc(routes.map(r=>`${identityRouteName(r.name)} ${Number(r.count)||0}`).join(" / "))}`:""}</span>
        <span class="xp-fill"></span>
        <span class="xp-meta">默认仅显示确认+高度可能</span>
      </div>
      ${warnings.length?`<div class="xp-warning xp-identity-warnings">${warnings.map(w=>`<div>${esc(w)}</div>`).join("")}</div>`:""}
    </section>`;
  }
  function identityEmptyHtml(){
    if(!identityActive())return empty("没有匹配的论文");
    const counts=identityCounts();
    const hidden=(counts.review||0)+(counts.excluded||0);
    return `<div class="xp-muted xp-identity-empty" role="status">
      <p>默认列表仅显示「确认 + 高度可能」，当前筛选下没有匹配文献。</p>
      ${hidden?`<p class="xp-meta">另有待核实 ${counts.review} 篇、已排除 ${counts.excluded} 篇未自动显示，可显式查看。</p>`:""}
      <div class="xp-group">
        <button type="button" class="secondary small-btn" data-action="identityFilter" data-value="all">查看全部</button>
        <button type="button" class="secondary small-btn" data-action="identityFilter" data-value="review">查看待核实（${counts.review}）</button>
        <button type="button" class="secondary small-btn" data-action="identityFilter" data-value="excluded">查看已排除（${counts.excluded}）</button>
      </div>
    </div>`;
  }
  function identityRowHtml(p){
    const ai=p?.author_identity&&typeof p.author_identity==="object"?p.author_identity:null;
    if(!ai)return "";
    const reasons=Array.isArray(ai.reasons)?ai.reasons.map(x=>String(x??"").trim()).filter(Boolean):[];
    const conflicts=Array.isArray(ai.conflicts)?ai.conflicts.map(x=>String(x??"").trim()).filter(Boolean):[];
    if(conflicts.length)return `<div class="xp-warning xp-ident-row-conflict"><b>身份冲突</b> ${esc(conflicts[0])}${conflicts.length>1?` 等 ${conflicts.length} 项`:""}</div>`;
    const status=identityStatusOf(p);
    if((status==="review"||status==="excluded")&&reasons.length)return `<div class="xp-meta xp-ident-row-reason">身份依据：${esc(reasons[0])}</div>`;
    return "";
  }
  function authorStatusBadge(p){
    const ai=p?.author_identity&&typeof p.author_identity==="object"?p.author_identity:null;
    const status=String(ai?.status||"");
    if(["confirmed","likely","review","excluded"].includes(status)){
      const reasons=Array.isArray(ai.reasons)?ai.reasons.map(x=>String(x??"")).filter(Boolean):[];
      const conflicts=Array.isArray(ai.conflicts)?ai.conflicts.map(x=>String(x??"")).filter(Boolean):[];
      const tip=[...conflicts,...reasons].join("；")||"作者身份核验";
      return `<span class="xp-mark xp-ident-${status}" title="${esc(tip)}">作者${esc(IDENTITY_LABELS[status])}</span> ${ai.manual?'<span class="xp-mark xp-ident-manual">手动</span> ':""}`;
    }
    if(p.author_status==="confirmed")return '<span class="xp-mark xp-author-confirmed" title="目标作者身份已确认">作者已确认</span> ';
    if(p.author_status==="unknown")return '<span class="xp-mark xp-author-unknown" title="目标作者身份信息缺失或待核验">作者待核验</span> ';
    return "";
  }
  function rowMeta(p){
    const warning=identityWarning(p);
    const suppressAgentTier=Boolean(String(p.agent_error??"").trim())||Boolean(p.agent_unjudged)||Boolean(String(p.agent_conflict??"").trim());
    const ordinary=ordinaryPaper();
    const ordinaryMarks=ordinary?`${p.basic_rank!=null?`<span class="xp-mark">基础名次 #${Number(p.basic_rank)}</span> `:""}${p.prescreen_score!=null?`<span class="xp-mark">融合分 ${Number(p.prescreen_score).toFixed(4)}</span> `:""}`:"";
    return `${warning?`<span class="xp-mark xp-identity-warn" title="${esc(warning)}">身份待核验</span> `:""}${authorStatusBadge(p)}${agentChecksBadge(p)}${ordinaryMarks}${p.ai_score!=null?`<span class="xp-mark">AI ${esc(p.ai_score)}</span> `:""}${p.agent_tier&&!suppressAgentTier?`<span class="xp-mark">智能体 · ${esc(agentTierLabel(p.agent_tier))}</span> `:""}${meta(p)}`;
  }
  function rowSummaryHtml(p){
    const warning=identityWarning(p);
    const warningHtml=warning?`<div class="xp-warning xp-identity-warning"><b>身份待核验</b> ${esc(warning)}</div>`:"";
    const summary=summaryLine(p);
    const ordinary=ordinaryPaper();
    const sig=p.prescreen_signals||{};
    const terms=ordinary&&Array.isArray(sig.matched_terms)?sig.matched_terms.filter(Boolean):[];
    const basis=ordinary?`<div class="xp-meta xp-ordinary-row">${terms.length?`匹配词 ${esc(terms.join("、"))}`:""}${terms.length&&sig.best_query?" · ":""}${sig.best_query?`最匹配检索式 ${esc(sig.best_query)}`:""}</div>`:"";
    return warningHtml+identityRowHtml(p)+(summary||`<div class="xp-meta xp-reason">${esc(p.ai_reason||p.reason)}</div>`)+basis;
  }
  function row(p,i,selectable){
    const isSelected=selectable&&selected.has(p.key);
    const ordinary=ordinaryPaper();
    return `<div class="xp-item ${selectable&&i===active?"active":""}" data-index="${i}" ${selectable?`role="option" aria-selected="${isSelected?"true":"false"}"`:""}>
      ${selectable?`<input type="checkbox" aria-label="选择第 ${i+1} 篇" data-check="${i}" ${isSelected?"checked":""}>`:""}
      <div class="xp-fill">
        <div class="xp-rowJournal">${journalLine(p)}</div>
        <div class="xp-meta"><span class="xp-label">${ordinary?`${ordinaryLocked()?"已锁定":"融合"} #${i+1} · 原检索分 ${Number(p.score).toFixed(1)}`:`#${i+1} · ${Number(p.score).toFixed(1)}`}</span> <span class="xp-rowMeta">${rowMeta(p)}</span></div>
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
      const fieldOptions=Object.entries(ordinaryPaper()?{...SORT_FIELDS,original:ordinaryLocked()?"已锁定编号（新文追加）":"融合排名",score:"原检索分"}:SORT_FIELDS).filter(([key])=>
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
  function canSupplementJournal(p){
    return p.doi&&["incomplete","unlisted"].includes(p.journal_match)&&!(p.journal_issns||[]).length;
  }
  function papers(){
    const journals=[...new Set(data.papers.map(p=>p.journal).filter(Boolean))].sort();
    const recoverable=data.papers.filter(canSupplementJournal);
    $("body").innerHTML=`${recoverable.length?`<div class="xp-group xp-meta">
      <button type="button" class="secondary small-btn" data-action="journalSupplement">补全期刊信息</button>
      <span>本版 ${recoverable.length} 篇可按 DOI 核对。仅查询所选或当前筛选范围内的论文，不调用 AI。</span></div>`:""}<div class="xp-filterbar" role="search" aria-label="筛选文献">
      <label class="xp-field xp-field-wide"><span>搜索</span><input id="xp-term" type="search" placeholder="中英文标题、作者、DOI、摘要"></label>
      <label class="xp-field"><span>期刊</span><select id="xp-journal" aria-label="期刊"><option value="">全部期刊</option>${journals.map(j=>`<option>${esc(j)}</option>`).join("")}</select></label>
      <label class="xp-field"><span>期刊等级</span><select id="xp-rank" aria-label="期刊等级"><option value="">全部等级</option>
        <option value="top">中科院 TOP</option><option value="cas12">中科院 1–2 区</option>${[1,2,3,4].map(z=>`<option value="${z}">中科院 ${z}区</option>`).join("")}
        ${[1,2,3,4].map(q=>`<option value="Q${q}">JCR Q${q}</option>`).join("")}
        <option value="none">无期刊指标</option><option value="incomplete">期刊信息待补全</option>
        <option value="unlisted">分区目录未匹配</option><option value="conflict">期刊身份待核实</option>
        <option value="not_applicable">不适用期刊分区</option><option value="unavailable">分区数据未安装</option></select></label>
      <label class="xp-field"><span>川大分级</span><select id="xp-scu" aria-label="川大分级" ${data.scu_available?"":"disabled"}>
        <option value="">${data.scu_available?"川大全部等级":"川大目录未加载"}</option>
        ${["A","A-","B","C","D","E"].map(g=>`<option value="${g}">川大 ${g}</option>`).join("")}
        <option value="none">川大未匹配</option></select></label>
      <label class="xp-field"><span>摘要状态</span><select id="xp-abstractFilter" aria-label="摘要状态"><option value="">全部摘要状态</option><option value="available">有摘要或描述</option><option value="missing">无摘要或描述</option><option value="translated">已译摘要</option><option value="pending">有摘要或描述待翻译</option></select></label>
      <label class="xp-field"><span>范围</span><select id="xp-flags" aria-label="范围"><option value="">全部候选</option><option value="new">本版新增</option><option value="oa">开放获取</option><option value="saved">已入库</option><option value="zotero">已关联 Zotero</option></select></label>
      ${identityActive()
        ?`<label class="xp-field"><span>作者身份</span><select id="xp-identityFilter" aria-label="作者身份"><option value="">默认（确认+高度可能）</option><option value="all">全部（含待核实/排除）</option><option value="confirmed">已确认</option><option value="likely">高度可能</option><option value="review">待核实</option><option value="excluded">已排除</option></select></label>`
        :(data.papers.some(p=>p.author_status)?'<label class="xp-field"><span>作者核验</span><select id="xp-authorFilter" aria-label="作者核验"><option value="">全部</option><option value="confirmed">已确认本人</option><option value="unknown">待核验</option></select></label>':"")}
      <label class="xp-field"><span>最低检索分</span><select id="xp-min" aria-label="最低检索相关性"><option value="0">全部分数</option><option value="5">≥ 5 分</option><option value="7">≥ 7 分</option><option value="8">≥ 8 分</option><option value="9">≥ 9 分</option></select></label>
      <label class="xp-field xp-field-num"><span>最低 IF</span><input id="xp-minIF" type="number" min="0" step="0.1" placeholder="不限"></label>
      <label class="xp-field xp-field-num"><span>年份从</span><input id="xp-yearFrom" type="number" min="1000" max="2100" placeholder="起始"></label>
      <label class="xp-field xp-field-num"><span>年份至</span><input id="xp-yearTo" type="number" min="1000" max="2100" placeholder="截止"></label>
      <label class="xp-field xp-check"><input type="checkbox" id="xp-excludeConf"> <span>排除会议论文</span></label>
      </div>
      ${identityActive()?identityPanelHtml():""}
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
      if(!matches().some(x=>x.i===index)&&identityActive()){
        const select=$("identityFilter");
        if(select)select.value="all";
      }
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
    const identOn=identityActive();
    const identityFilter=identOn?val("identityFilter"):"";
    const state=val("abstractFilter"), scu=val("scu"), authorFilter=identOn?"":val("authorFilter");
    const identOk=p=>{
      if(!identOn)return true;
      const st=identityStatusOf(p);
      if(!identityFilter)return st==="confirmed"||st==="likely";
      if(identityFilter==="all")return true;
      return st===identityFilter;
    };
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
      return accepts(p)&&identOk(p)&&(!scu||(p.scu_grade||"none")===scu)&&(!authorFilter||(p.author_status||"unknown")===authorFilter)&&rankMatch(p,rank)&&(!journal||p.journal===journal)&&(!flag||p[flag])&&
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
    $("list").innerHTML=pageItems.map(({p,i})=>row(p,i,true)).join("")||(list.length?empty("没有匹配的论文"):identityEmptyHtml());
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
  function authorIdentityDetailHtml(p){
    const ai=p.author_identity&&typeof p.author_identity==="object"?p.author_identity:null;
    if(!ai)return authorStatusHtml(p);
    const status=identityStatusOf(p);
    const label={confirmed:"已确认本人",likely:"高度可能",review:"待核实",excluded:"已排除"}[status]||"待核实";
    const reasons=Array.isArray(ai.reasons)?ai.reasons.map(x=>String(x??"").trim()).filter(Boolean):[];
    const conflicts=Array.isArray(ai.conflicts)?ai.conflicts.map(x=>String(x??"").trim()).filter(Boolean):[];
    const routes=Array.isArray(ai.routes)?ai.routes.map(x=>String(x??"").trim()).filter(Boolean):[];
    const archived=Boolean(data.item?.archived);
    const readonly=Boolean(data.readonly||data.item?.readonly);
    const current=Number(data.version)===Number(data.item?.version??data.version);
    const editable=!archived&&!readonly&&current;
    const key=String(p.key||"");
    const busy=authorDecisionBusy.has(key)||authorReviewBusy.has(key);
    const disabled=editable&&!busy?"":"disabled";
    const advice=authorReviewAdvice.get(`${id}:${data.version}:${key}`)||"";
    const note=archived?'<p class="xp-meta">已归档探索仅可查看，不能修改作者身份。</p>':
      readonly?'<p class="xp-meta">只读模式仅可查看，不能修改作者身份。</p>':
      !current?'<p class="xp-meta">历史版本仅可查看；手动纠错与 AI 复核请在最新版本操作。</p>':"";
    return `<div class="xp-box xp-author-status xp-ident-detail ${status}" data-identity-status="${esc(status)}">
      <div class="xp-adaptive-head"><b>作者身份 · ${esc(label)}</b>
        ${ai.manual?'<span class="xp-mark xp-ident-manual">手动判断</span>':""}
        <span class="xp-meta">作者身份状态</span></div>
      ${conflicts.length?`<div class="xp-warning xp-ident-conflict"><b>冲突</b><ul>${conflicts.map(x=>`<li>${esc(x)}</li>`).join("")}</ul></div>`:""}
      ${reasons.length?`<div class="xp-meta"><b>身份依据</b></div><ul class="xp-author-items">${reasons.map(x=>`<li>${esc(x)}</li>`).join("")}</ul>`:""}
      ${routes.length?`<p class="xp-meta">来源路径 · ${esc(routes.map(identityRouteName).join(" / "))}</p>`:""}
      ${note}
      <div class="xp-group xp-ident-actions">
        <button type="button" class="small-btn" data-action="authorDecision" data-value="${esc(key)}" data-decision="confirmed" ${disabled}>确认为本人</button>
        <button type="button" class="secondary small-btn" data-action="authorDecision" data-value="${esc(key)}" data-decision="excluded" ${disabled}>排除</button>
        <button type="button" class="secondary small-btn" data-action="authorDecision" data-value="${esc(key)}" data-decision="reset" ${disabled}>撤销手动</button>
        <button type="button" class="secondary small-btn" data-action="authorReview" data-value="${esc(key)}" ${disabled}>AI 复核（可能收费）</button>
      </div>
      <p class="xp-meta">手动纠错仅影响本探索当前版本；AI 复核只发送最少必要材料，结果仅供参考且不会自动改判。</p>
      ${advice?`<div class="xp-box xp-ident-advice"><b>AI 复核建议 · 仅供参考，不改判</b><p>${esc(advice)}</p></div>`:""}
    </div>`;
  }
  function ordinarySignalsHtml(p){
    if(!ordinaryPaper())return "";
    if(p.prescreen_score==null&&p.basic_rank==null&&!p.prescreen_signals&&!p.origins)return "";
    const sig=p.prescreen_signals||{};
    const fmt=x=>x==null?"未使用":Number(x).toFixed(4);
    const terms=Array.isArray(sig.matched_terms)?sig.matched_terms.filter(Boolean):[];
    const notes=Array.isArray(sig.evidence_notes)?sig.evidence_notes.filter(Boolean):[];
    const origins=Array.isArray(p.origins)?p.origins:[];
    const parts=[];
    if(p.prescreen_score!=null)parts.push(`融合分 ${fmt(p.prescreen_score)}`);
    if(p.basic_rank!=null)parts.push(`基础名次 #${Number(p.basic_rank)}`);
    if(p.topic_rank!=null)parts.push(`未计偏好第 ${Number(p.topic_rank)} 名`);
    parts.push(`原检索分 ${Number(p.score||0).toFixed(1)}`);
    const originLines=origins.map(o=>`<div class="xp-meta">${esc(o.source||"")} · ${esc(laneNames[o.lane]||o.lane||"检索")} 第 ${Number(o.rank||0)} 名${o.page!=null?" · 第 "+Number(o.page)+" 页":""} · ${esc(o.query||o.branch||"")}</div>`).join("");
    return `<div class="xp-box xp-ordinary-basis"><b>排序依据</b>
      <p class="xp-meta xp-ordinary-signals">${esc(parts.join(" · "))} · RRF ${fmt(sig.rrf)} · BM25 ${fmt(sig.bm25)} · 概念 ${fmt(sig.concept)} · 向量 ${fmt(sig.embedding)}${sig.preference_bonus!=null?` · 偏好加分 ${fmt(sig.preference_bonus)}`:""}${sig.evidence_factor!=null?` · 证据系数 ${Number(sig.evidence_factor).toFixed(3)}`:""}</p>
      <p class="xp-meta">匹配词 · ${esc(terms.join("、")||"无")}${sig.best_query?" · 最匹配检索式 "+esc(sig.best_query):""}</p>
      ${notes.length?`<p class="xp-meta">排序说明 · ${esc(notes.join("、"))}</p>`:""}
      ${originLines?`<details><summary>检索来源与名次 · ${origins.length} 条</summary>${originLines}</details>`:""}
    </div>`;
  }
  function panelSummaryHtml(p){
    const conflict=String(p.agent_conflict??"").trim();
    const failed=String(p.agent_error??"").trim();
    const unjudged=Boolean(p.agent_unjudged);
    const stateLabel=conflict?"判据冲突":failed?"判读失败":unjudged?"未判读":agentTierLabel(p.agent_tier);
    return `${summaryLine(p)}${authorIdentityDetailHtml(p)}${agentChecksHtml(p)}<b>匹配依据</b><p>${esc(p.reason)}</p>
      ${ordinarySignalsHtml(p)}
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
    $("panel").innerHTML=`<div class="xp-panel-head"><div class="xp-label">${ordinaryPaper()?(ordinaryLocked()?"已锁定编号 #":"融合 #"):"#"}${active+1} · ${esc((p.sources||[]).join(" / "))}</div>
      <button type="button" class="xp-panel-close" data-action="closeDetail" aria-label="关闭详情" title="关闭详情（Esc）">×</button></div>
      <div class="xp-rowJournal">${journalLine(p)}</div><h3>${esc(p.title)}</h3>
      <div class="xp-zh-slot" id="xp-panelTitleZh">${translatedTitle(p)}</div>
      <div class="xp-meta" id="xp-panelMeta">${esc(p.authors)}<br>${meta(p)}</div>
      <div id="xp-panelIdentity">${identityWarningHtml(p)}</div>
      ${data.scu_available?`<div class="xp-meta">${p.scu_grade?`川大 ${esc(p.scu_grade)} · ${esc(p.scu_field||"学科未注明")} · 目录第 ${Number(p.scu_page)} 页`:"川大分级未匹配"} · <a href="https://chromewebstore.google.com/detail/aikhhfekpgfmdcoloneojoijaaoomnen" target="_blank" rel="noopener noreferrer">分级助手${p.scu_version?" v"+esc(p.scu_version):""} ↗</a> · <a href="https://lib.scu.edu.cn/" target="_blank" rel="noopener noreferrer">校图书馆核对 ↗</a></div>`:""}
      ${p.metric_origin==="local_csv"?'<div class="xp-meta">本机分区表 · CAS 2025</div>':p.metric_source==="cas2025"?'<div class="xp-meta">2025 版 · 中科院大类 / JCR 最佳分区 · <a href="https://github.com/yeahzelin/journal-rank-data" target="_blank" rel="noopener noreferrer">指标来源 ↗</a></div>':""}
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
  async function finishArchivedDelete(ids,res){
    for(const eid of ids)archivedSelection.delete(Number(eid));
    if(id&&ids.includes(Number(id))){
      lastOpened=null;
      await open(0);
    }else{
      await refreshHistory();
    }
    return res?.message||`已永久删除 ${ids.length} 条已归档探索`;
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
  async function action(a,v,el){
    switch(a){
      case "settings":
        if(!id){
          const fields=Object.fromEntries(["query","focus","start","end","preferRecent","type","limit","limitMode","pauseEvery","name"].map(k=>[k,$(k)?.value??""]));
          draft={fields,sources:[...root.querySelectorAll("input[name=source]:checked")].map(x=>x.value),deep:$("deep").checked,agent:$("agent").checked,local_embedding:$("localEmbedding").checked,embedding_model:$("embeddingModel").value,openalex_semantic:$("semantic").checked,scope:scopeCtrl?scopeCtrl.value(false):null};
        }
        showView("settings");return;
      case "mode":switchMode(v);return;
      case "home":resetHomeDefaults();forceHomeRender=true;return open(0);
      case "showHistory":resetHomeDefaults();forceHomeRender=true;return open(0);
      case "authorMode":{
        if(mode!=="sentence")switchMode("sentence");
        intentSeq++;
        resetAuthorFlowState();
        adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
        if($("agent"))$("agent").checked=false;
        authorFlow.active=true;authorFlow.origin="manual";authorFlow.primarySiteOpen=true;
        authorFlow.embeddingModel=$("embeddingModel")?.value||"Qwen3-Embedding-0.6B";
        renderAdaptive();
        scrollAuthorFlowIntoView();
        root.querySelector('#xp-authorFlow [data-author-field="query"][data-slot="primary"]')?.focus();
        return "请填写作者身份信息并查找候选作者。";
      }
      case "authorExit":resetAuthorFlowState();renderAdaptive();return "";
      case "authorToggleMore":{
        syncAuthorInputsFromDom();
        const slot=v==="secondary"?"secondary":"primary";
        if(slot==="secondary")authorFlow.secondaryExpanded=!authorFlow.secondaryExpanded;
        else authorFlow.primaryExpanded=!authorFlow.primaryExpanded;
        renderAdaptive();
        return "";
      }
      case "authorAddSecond":{
        syncAuthorInputsFromDom();
        authorFlow.secondaryEnabled=true;
        renderAdaptive();
        root.querySelector('#xp-authorFlow [data-author-field="query"][data-slot="secondary"]')?.focus();
        return "";
      }
      case "authorRemoveSecond":{
        syncAuthorInputsFromDom();
        discoverSeq.secondary++;
        authorFlow.secondaryEnabled=false;
        authorFlow.secondary=emptyAuthorSlot();
        authorFlow.secondarySelected=null;authorFlow.secondaryCandidates=[];
        authorFlow.loadingSecondary=false;authorFlow.errorSecondary="";
        authorFlow.searchedSecondary=false;authorFlow.secondaryWarnings=[];
        renderAdaptive();
        return "";
      }
      case "authorDiscover":{
        const slot=v==="secondary"?"secondary":"primary";
        if(slot==="secondary"&&!authorFlow.secondaryEnabled)throw Error("请先添加第二位作者。");
        const ok=await runAuthorDiscover(slot);
        if(!ok)return "";
        const err=slot==="secondary"?authorFlow.errorSecondary:authorFlow.errorPrimary;
        if(err)throw Error("作者查询失败："+err);
        const list=authorCandidates(slot);
        if(!list.length)return "未找到匹配作者，请调整姓名、机构或补充资料后重试。";
        return `找到 ${list.length} 位候选作者，请核对身份并选择。`;
      }
      case "authorProfileFetch":case "authorProfilePaste":{
        const fetchHomepage=a==="authorProfileFetch";
        const ok=await runAuthorProfile(fetchHomepage);
        const p=authorFlow.primaryProfile;
        if(!ok){
          if(p.error)throw Error((p.rateLimited?"请求受限/限流：":"解析失败：")+p.error);
          return "";
        }
        const c=authorProfileCounts(p.data);
        return `已解析作者档案：已核验 ${c.verified} 篇，待核验 ${c.pending} 篇。可重新查找候选或直接确认检索。`;
      }
      case "authorProfileDiscover":{
        if(!profileValid())throw Error("档案已失效或尚未解析，请重新解析后再查找候选。");
        const ok=await runAuthorDiscover("primary");
        if(!ok)return "";
        if(authorFlow.errorPrimary)throw Error("作者查询失败："+authorFlow.errorPrimary);
        const list=authorCandidates("primary");
        if(!list.length)return "未找到匹配作者，请调整资料后重试。";
        return `已结合档案重新查找候选，找到 ${list.length} 位，请核对后选择。`;
      }
      case "authorProfileRetryRefs":{
        syncAuthorInputsFromDom();
        const host=$("authorFlow");
        const edit=host?.querySelector("[data-author-ref-edit]")?.value||"";
        const refText=String(edit||"").trim();
        if(!refText)throw Error("请填写待核实文献文本或 DOI 后再重新解析。");
        if(!profileValid())throw Error("请先重新解析作者档案。");
        authorFlow.primaryProfile.refEdit=refText;
        const ok=await runAuthorProfile(false,{profile_text:refText,doi:"",previous_profile_token:authorFlow.primaryProfile.token});
        const p=authorFlow.primaryProfile;
        if(!ok){
          if(p.error)throw Error((p.rateLimited?"请求受限/限流：":"解析失败：")+p.error);
          return "";
        }
        const c=authorProfileCounts(p.data);
        return `已用修订文本重新解析：已核验 ${c.verified} 篇，待核验 ${c.pending} 篇。`;
      }
      case "authorCandidateSelect":
      case "authorSelectVerified":
      case "authorCandidateClear":{
        const [slot,idx]=String(v).split(":");
        changeAuthorPicks(slot,a==="authorSelectVerified"?"verified":a==="authorCandidateClear"?"clear":"toggle",Number(idx));
        return "";
      }
      case "authorForceTopic":{
        syncAuthorInputsFromDom();
        const queryText=$("query")?.value.trim()||"";
        if(!queryText)throw Error("请先在主输入框填写主题需求，再按主题检索。");
        const sources=[...root.querySelectorAll("input[name=source]:checked")].map(x=>x.value);
        if(!sources.length)throw Error("请至少选择一个来源。");
        const modeVal=$("limitMode")?.value||"0";
        let limit=0;
        if(modeVal==="custom"){
          limit=Number($("limit").value);
          if(!Number.isInteger(limit)||limit<1)throw Error("自定义篇数需为大于 0 的整数。");
        }else{
          limit=Number(modeVal)||0;
        }
        const pause_every=Number($("pauseEvery")?.value||0);
        const pause_seconds=pause_every===0?0:(pause_every>=1000?180:120);
        const deep=limit===0||limit>200;
        const journal_scope=scopeCtrl?scopeCtrl.value():"";
        const sort_preference=$("preferRecent")?.value||"relevance";
        const prefer_recent=["latest","recent"].includes(sort_preference);
        const body={mode:"sentence",sources,name:$("name")?.value.trim()||"",query:queryText,focus:"",
          year_from:Number($("start")?.value)||0,year_to:Number($("end")?.value)||0,type:$("type")?.value||"",
          limit,pause_every,pause_seconds,deep,prefer_recent,sort_preference,use_ai:false,agent:false,force_topic:true};
        if(journal_scope)body.journal_scope=journal_scope;
        if(data.prescreen_available){
          body.local_embedding=Boolean($("localEmbedding")?.checked);
          body.embedding_model=$("embeddingModel")?.value||"";
        }
        const result=await post("create",body);
        resetAuthorFlowState();adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
        await open(result.id,0,"papers");
        return "";
      }
      case "scholarSave":{
        syncAuthorInputsFromDom();
        const [slotRaw,idxRaw]=String(v||"").split(":");
        let candidate=null;
        if(slotRaw==="selected")candidate=authorSelected(idxRaw==="secondary"?"secondary":"primary");
        else{
          const slot=slotRaw==="secondary"?"secondary":"primary";
          candidate=authorCandidates(slot)[Number(idxRaw)];
        }
        if(!candidate)throw Error("请先选择或查找候选作者。");
        if(!candidate.id&&!authorIdsOf(candidate).length)throw Error("该候选缺少 OpenAlex ID，无法保存。");
        const primaryCandidate=slotRaw==="primary"||(slotRaw==="selected"&&idxRaw!=="secondary");
        const saveProfileToken=primaryCandidate&&profileValid()?authorFlow.primaryProfile.token:"";
        let res;
        try{
          const payload={author:authorCandidatePayload(candidate)};
          if(candidate.picks)payload.merge_records=true;
          if(saveProfileToken)payload.profile_token=saveProfileToken;
          if(candidate.picks||(primaryCandidate&&authorFlow.primaryCandidates.length>1))payload.author_selection_only=true;
          res=await post("scholar_save",payload);
        }catch(e){
          if(isProfileTokenError(e?.message)){invalidatePrimaryProfile("edit");renderAdaptive();}
          throw e;
        }
        updateScholarsFromResponse(res);
        candidate.saved=true;
        if(candidate.picks)candidate.picks.forEach(c=>{c.saved=true;});
        renderScholars();renderAdaptive();
        return candidate.picks?`已合并为一位学者，包含 ${authorIdsOf(candidate).length} 个编号，可在「我的学者」快速复用。`:"已保存到我的学者；新刊追踪需单独开启。";
      }
      case "scholarRemove":{
        const authorId=String(v||"").trim();
        if(!authorId)throw Error("缺少作者 ID。");
        const removedIds=new Set(authorIdsOf(scholars.find(s=>s.id===authorId)));
        const res=await post("scholar_remove",{author_id:authorId});
        updateScholarsFromResponse(res);
        for(const c of [...authorFlow.primaryCandidates,...authorFlow.secondaryCandidates,...[authorFlow.primarySelected,authorFlow.secondarySelected].filter(Boolean)]){
          if(removedIds.has(c.id)||String(c.id)===authorId)c.saved=false;
        }
        renderScholars();
        if(authorFlow.active)renderAdaptive();
        return "已从我的学者移除；新刊追踪设置保持不变。";
      }
      case "scholarWatch":{
        const [idRaw,flag]=String(v||"").split("|");
        const authorId=String(idRaw||"").trim();
        if(!authorId)throw Error("缺少作者 ID。");
        const enabled=flag==="1";
        const res=await post("scholar_watch",{author_id:authorId,enabled});
        updateScholarsFromResponse(res);
        renderScholars();
        return enabled?"已开启该学者的新刊追踪。":"已关闭该学者的新刊追踪。";
      }
      case "scholarUse":{
        const s=scholars[Number(v)];
        if(!s)throw Error("已保存学者不存在，请刷新重试。");
        if(mode!=="sentence")switchMode("sentence");
        resetAuthorFlowState();adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;
        authorFlow.active=true;authorFlow.origin="saved";
        const c={...s,saved:true};
        c.author_ids=authorIdsOf(c);
        authorFlow.primarySelected=c;
        authorFlow.primary.query=String(c.name||c.alias||c.id||"");
        authorFlow.primary.institution=String(c.institution||c.affiliation||c.affiliations?.[0]||"");
        authorFlow.primary.department=String(c.department||"");
        authorFlow.primary.orcid=String(c.orcid||"");
        const ap=s.author_profile&&typeof s.author_profile==="object"?s.author_profile:null;
        const reuseEid=String(s.profile_eid||s.eid||"").trim();
        const reuseScholarId=String(s.profile_scholar_id||s.scholar_id||s.id||"").trim();
        if(reuseEid||reuseScholarId){
          authorFlow.primaryReuse={};
          if(reuseEid)authorFlow.primaryReuse.profile_eid=reuseEid;
          if(reuseScholarId)authorFlow.primaryReuse.profile_scholar_id=reuseScholarId;
        }
        if(ap){
          authorFlow.primaryProfile.data=normalizeAuthorProfile(ap);
          authorFlow.primaryProfile.reused=true;
          authorFlow.primaryProfile.token="";
          authorFlow.primaryProfile.stale=false;
        }
        authorFlow.role="any";
        authorFlow.embeddingModel=$("embeddingModel")?.value||"Qwen3-Embedding-0.6B";
        renderAdaptive();
        return "已载入我的学者，请核对条件后确认检索。";
      }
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
        adaptive=emptyAdaptive();authorSeq++;resetAuthorFlowState();forceHomeRender=true;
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
      case "toggleAllArchived":toggleAllArchived();return "";
      case "clearArchivedSelection":clearArchivedSelection();return "";
      case "deleteArchived":{
        const target=historyItems.find(x=>x.id===Number(v));
        if(!target||!target.archived)return refreshHistory();
        const targetName=target.name||target.query||"该探索";
        if(!confirm(`永久删除探索「${targetName}」？此操作永久不可恢复，将删除该探索的全部版本、统读结果和 AI 问答；已保存到文献库的论文和 Zotero 条目保留。`))return;
        const ids=[Number(target.id)];
        const res=await post("deleteArchived",{ids,confirm:true});
        return finishArchivedDelete(ids,res);
      }
      case "deleteSelectedArchived":{
        if(filter!=="archived")throw Error("请先切换到已归档筛选");
        const targets=archivedMatches().filter(x=>archivedSelection.has(Number(x.id)));
        if(!targets.length)throw Error("请先勾选要删除的已归档探索");
        const ids=targets.map(x=>Number(x.id));
        if(!confirm(archivedDeleteMessage(targets,"所选已归档探索")))return;
        const res=await post("deleteArchived",{ids,confirm:true});
        return finishArchivedDelete(ids,res);
      }
      case "deleteFilteredArchived":{
        if(filter!=="archived")throw Error("请先切换到已归档筛选");
        const query=$("find")?.value.trim()||"";
        const targets=archivedMatches();
        if(!targets.length)throw Error("没有可删除的已归档探索");
        const ids=targets.map(x=>Number(x.id));
        const scope=query?`当前筛选结果，搜索词「${query}」`:"全部已归档";
        if(!confirm(archivedDeleteMessage(targets,scope)))return;
        const res=await post("deleteArchived",{ids,confirm:true});
        return finishArchivedDelete(ids,res);
      }
      case "refine":{
        const x=data.item;
        adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;resetAuthorFlowState();
        mode=x.mode;forceHomeRender=true;await open(0);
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
        const authorDirect=Boolean(x.author_id||x.author_name||(Array.isArray(x.author_ids)&&x.author_ids.length));
        $("agent").checked=Boolean(x.agent)&&!authorDirect;
        for(const [field,value] of Object.entries({query:x.query,focus:x.focus,start:x.year_from,end:x.year_to,type:x.type})){
          $(field).value=value||"";
        }
        if($("preferRecent"))$("preferRecent").value=x.sort_preference||(x.prefer_recent?"recent":"relevance");
        root.querySelectorAll("input[name=source]").forEach(el=>{el.checked=(x.sources||[]).includes(el.value);});
        const ctx=screenContext();
        $("localEmbedding").checked=Boolean(ctx.topic&&data.prescreen_available&&x.local_embedding);
        if(x.embedding_model&&EMBEDDING_MODELS[x.embedding_model])$("embeddingModel").value=x.embedding_model;
        $("semantic").checked=Boolean(ctx.agent&&x.openalex_semantic);
        renderEmbeddingMeta();
        renderEmbeddingState();
        scopeCtrl.restore(x.journal_scope);
        if(mode==="sentence"&&authorDirect){
          const rawIds=Array.isArray(x.author_ids)?x.author_ids.map(v=>String(v||"").trim()).filter(Boolean):[];
          const pid=String(x.author_id||rawIds[0]||"").trim();
          const primaryIds=[...new Set([...(pid?[pid]:[]),...rawIds])];
          const primary={id:pid,author_ids:primaryIds,name:String(x.author_name||""),alias:String(x.author_name||""),
            affiliation:"",affiliations:[],orcid:String(x.author_orcid||""),works_count:0,saved:false};
          authorFlow.active=true;authorFlow.origin="refine";
          authorFlow.primarySelected=primary;
          authorFlow.primary.query=String(x.author_name||pid||"");
          authorFlow.role=["any","first","corresponding"].includes(x.author_role)?x.author_role:"any";
          authorFlow.authorInstitution=String(x.author_institution||"");
          authorFlow.topic=String(x.author_topic||"");
          authorFlow.cas=Array.isArray(x.author_cas)?x.author_cas.map(Number).filter(n=>[1,2,3,4].includes(n)):[];
          authorFlow.jcr=Array.isArray(x.author_jcr)?x.author_jcr.map(s=>String(s).toUpperCase()).filter(q=>["Q1","Q2","Q3","Q4"].includes(q)):[];
          authorFlow.localEmbedding=Boolean(x.author_topic&&x.local_embedding);
          authorFlow.embeddingModel=x.embedding_model||$("embeddingModel")?.value||"Qwen3-Embedding-0.6B";
          const coIds=Array.isArray(x.coauthor_ids)?x.coauthor_ids.map(v=>String(v||"").trim()).filter(Boolean):[];
          if(coIds.length||x.coauthor_name){
            authorFlow.secondaryEnabled=true;
            const co={id:coIds[0]||"",author_ids:coIds,name:String(x.coauthor_name||""),alias:String(x.coauthor_name||""),
              affiliation:"",affiliations:[],orcid:"",works_count:0,saved:false};
            authorFlow.secondarySelected=co;
            authorFlow.secondary.query=String(x.coauthor_name||coIds[0]||"");
          }
          authorFlow.primary.institution=String(x.identity_institution||"");
          authorFlow.primary.department=String(x.identity_department||"");
          authorFlow.primary.coauthor=String(x.identity_coauthor||"");
          authorFlow.primary.orcid=String(x.author_orcid||"");
          const ap=x.author_profile&&typeof x.author_profile==="object"?x.author_profile:null;
          if(ap||x.profile_eid||x.profile_scholar_id){
            const reuse={};
            const sourceId=Number(x.id||id);
            const eid=String(x.profile_eid||(ap&&sourceId>0?sourceId:"")).trim();
            const sid=String(x.profile_scholar_id||"").trim();
            if(eid)reuse.profile_eid=eid;
            if(sid)reuse.profile_scholar_id=sid;
            if(eid||sid)authorFlow.primaryReuse=reuse;
            if(ap){
              authorFlow.primaryProfile.data=normalizeAuthorProfile(ap);
              authorFlow.primaryProfile.reused=true;
              authorFlow.primaryProfile.token="";
              authorFlow.primaryProfile.stale=false;
              authorFlow.primarySiteOpen=true;
            }
          }
        }
        syncAgent();
        updateSourceHint();
        renderAdaptive();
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
      case "retryCitation":{
        const seed_key=$("retrySeed")?.value||"";
        if(data.retry_citation?.kind==="choose"&&!seed_key)throw Error("请先选择原种子论文");
        await post("retryCitation",{id,version:data.version,seed_key});
        return open(id,0,tab);
      }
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
          await post("delete",{id});resetHomeDefaults();forceHomeRender=true;await open(0);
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
      case "identityFilter":{
        const value=String(v||"");
        if(tab!=="papers"){tab="papers";renderTab();}
        const select=$("identityFilter");
        if(select)select.value=["all","confirmed","likely","review","excluded"].includes(value)?value:"";
        listPage=1;
        renderList();
        return "";
      }
      case "authorDecision":{
        const key=String(v||"");
        const decision=String(el?.dataset?.decision||"");
        if(!["confirmed","excluded","reset"].includes(decision))throw Error("无效的作者身份操作。");
        if(!id||!data.item)throw Error("请先打开探索结果。");
        if(data.item.archived)throw Error("已归档探索不可修改作者身份。");
        if(data.readonly||data.item.readonly)throw Error("只读模式不可修改作者身份。");
        if(Number(data.version)!==Number(data.item.version??data.version))throw Error("仅当前版本可修改作者身份，请切换到最新版本。");
        if(!data.papers.some(p=>String(p.key)===key))throw Error("当前版本找不到该论文，请刷新后重试。");
        if(authorDecisionBusy.has(key)||authorReviewBusy.has(key))return "";
        authorDecisionBusy.add(key);
        try{
          await post("author_decision",{id,version:data.version,key,decision});
          authorReviewAdvice.delete(`${id}:${data.version}:${key}`);
          authorDecisionBusy.delete(key);
          await refresh();
          return decision==="reset"?"已撤销手动作者身份判断。":decision==="confirmed"?"已手动确认该文献作者身份。":"已手动排除该文献。";
        }catch(err){
          authorDecisionBusy.delete(key);
          if(tab==="papers"&&$("list"))redrawPapers();
          throw err;
        }
      }
      case "authorReview":{
        const key=String(v||"");
        if(!id||!data.item)throw Error("请先打开探索结果。");
        if(data.item.archived)throw Error("已归档探索不可调用 AI 复核。");
        if(data.readonly||data.item.readonly)throw Error("只读模式不可调用 AI 复核。");
        if(Number(data.version)!==Number(data.item.version??data.version))throw Error("仅当前版本可调用 AI 复核，请切换到最新版本。");
        if(!data.papers.some(p=>String(p.key)===key))throw Error("当前版本找不到该论文，请刷新后重试。");
        if(authorDecisionBusy.has(key)||authorReviewBusy.has(key))return "";
        if(!confirm("AI 复核将仅发送该论文的题名、DOI、作者与当前身份线索至模型，可能产生费用；建议仅供参考，不会自动改判。继续吗？"))return "";
        authorReviewBusy.add(key);
        let advice="";
        try{
          const res=await post("author_review",{id,version:data.version,key});
          advice=String(res?.advice||"").trim();
          authorReviewAdvice.set(`${id}:${data.version}:${key}`,advice||"模型未返回建议。");
        }finally{
          authorReviewBusy.delete(key);
          if(tab==="papers"&&$("list"))redrawPapers();
        }
        return advice?`AI 复核建议（仅供参考，不改判）：${advice}`:"已获取 AI 复核建议（仅供参考，未改判）。";
      }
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
        adaptive=emptyAdaptive();adaptivePlanSeq++;authorSeq++;resetAuthorFlowState();
        mode="similar";forceHomeRender=true;await open(0);$("query").value=doi;$("query").focus();return;
      }
      case "all":matches().forEach(({p})=>selected.add(p.key));renderList();return;
      case "clear":selected.clear();renderList();return;
      case "prompt":$("question").value=question=v;return;
      case "abstracts":case "abstractOne":return fillAbstracts(a==="abstractOne");
      case "translateAbstract":case "translateAbstractOne":return translateAbstracts(a==="translateAbstractOne");
      case "translate":case "translateOne":return translateTitles(a==="translateOne");
      case "journalSupplement":{
        const pool=selected.size?data.papers.filter(p=>selected.has(p.key)):matches().map(x=>x.p);
        const keys=pool.filter(canSupplementJournal).map(p=>p.key);
        if(!keys.length)throw Error("当前范围没有可按 DOI 补全的论文。");
        if(keys.length>500)throw Error("请缩小筛选范围，每次最多核对 500 篇。");
        if(!confirm("将向 OpenAlex 发送当前范围内 "+keys.length+" 篇论文的 DOI 核对期刊信息，继续吗？"))return "";
        notice("正在按 DOI 核对期刊…");
        const result=await post("journalSupplement",{id,version:data.version,keys});
        if(result.filled)await refresh();
        return "已核对 "+result.checked+" 个 DOI，补全 "+result.filled+" 条期刊信息。"+
          (result.failed_batches?"另有 "+result.failed_batches+" 批查询失败，可重试。":"");
      }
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
      if(a==="cancelResolution"){e.preventDefault();cancelResolution();notice("已停止官网检索。");return;}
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
      if(a==="toggleAllArchived"||a==="clearArchivedSelection"){
        e.preventDefault();
        if(a==="toggleAllArchived")toggleAllArchived();else clearArchivedSelection();
        return;
      }
      if(authorIntentPending&&(a==="mode"||a==="home"||a==="showHistory")){
        if(a==="mode"){
          try{action(a,v);}catch(err){notice(err.message,true);}
          return;
        }
        intentSeq++;
        action(a,v).catch(err=>notice(err.message,true));
        return;
      }
      const msg=({ask:"正在生成回答…",score:"正在分析文献…",confirm:"正在导入 Zotero…",recheckSync:"",dismissSync:"",
        authorDiscover:"正在查询候选作者…",scholarSave:"正在保存学者…",scholarRemove:"正在移除学者…",
        scholarWatch:"正在更新新刊追踪…",scholarUse:"正在载入我的学者…",authorForceTopic:"正在创建主题探索…",
        authorProfileFetch:"正在解析官网…",authorProfilePaste:"正在解析粘贴内容…",authorProfileDiscover:"正在结合档案查找候选…",
        authorProfileRetryRefs:"正在重新解析…",authorDecision:"正在更新作者身份…",authorReview:"正在请求 AI 复核…"})[a];
      task(()=>action(a,v,b),msg===undefined?"正在处理…":msg);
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
  root.addEventListener("input",e=>{
    const el=e.target;
    if(el.matches?.("[data-author-site]")){syncAuthorSiteFromEl(el);return;}
    if(el.matches?.("[data-author-field]")){syncAuthorFieldFromEl(el);return;}
    if(el.matches?.("[data-author-ref-edit]")){authorFlow.primaryProfile.refEdit=el.value;return;}
    if(el.matches?.("[data-author-constraint]")){syncAuthorConstraintFromEl(el);return;}
    if(el.matches?.("[data-author-cas],[data-author-jcr]")){syncAuthorMetricsFromEl(el);return;}
  });
  root.addEventListener("change",e=>{
    if(e.target.matches?.("[data-author-site]")){syncAuthorSiteFromEl(e.target);return;}
    if(e.target.matches?.("[data-author-field]")){syncAuthorFieldFromEl(e.target);return;}
    if(e.target.matches?.("[data-author-constraint]")){syncAuthorConstraintFromEl(e.target);return;}
    if(e.target.matches?.("[data-author-cas],[data-author-jcr]")){syncAuthorMetricsFromEl(e.target);return;}
    if(e.target.matches("[data-author-pick]")){
      const [slot,idx]=e.target.dataset.authorPick.split(":");
      try{
        if(busy){e.target.checked=!e.target.checked;return;}
        changeAuthorPicks(slot,"toggle",Number(idx));
        notice("");
      }catch(err){e.target.checked=!e.target.checked;notice(err.message,true);}
      return;
    }
    if(e.target.matches("[data-archive-check]")){
      const eid=Number(e.target.dataset.archiveCheck);
      if(e.target.checked&&historyItems.some(x=>Number(x.id)===eid&&x.archived))archivedSelection.add(eid);
      else archivedSelection.delete(eid);
      historyList();
      return;
    }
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
