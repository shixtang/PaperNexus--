/* Navigation only. Model calls, task launches and delivery stay in their original views. */
"use strict";
const Workspace = (() => {
  const el = id => document.getElementById(id);
  const text = (id, value) => { el(id).textContent = value; };
  const configRoutes = {delivery:"schedule", channels:"schedule", scoring:"ai", subscriptions:"sources", tracking:"sources"};
  const trackViews = ["monitor","reports","tasks","trends"];
  let current, recentRequest=0;

  function menu(open) {
    document.body.classList.toggle("menu-open",open);
    el("menuShade").hidden=!open;
    el("menuToggle").setAttribute("aria-expanded",String(open));
    if(open)el("menuClose").focus();
  }

  function select(name) {
    document.querySelectorAll(".sidebar [data-view]").forEach(link=>{
      const active=link.dataset.view===name;
      link.classList.toggle("active",active);
      if(active){
        link.setAttribute("aria-current","page");
        const group=link.closest("details");
        if(group)group.open=true;
      } else link.removeAttribute("aria-current");
    });
  }

  async function recent(){
    const seq=++recentRequest;
    try{
      const {items}=await API.get("/api/explore");
      if(seq!==recentRequest)return;
      const list=el("homeResume");
      const latest=items.find(x=>!x.archived && x.count>0);
      list.hidden=!latest;
      if(!latest)return;
      list.innerHTML=`<b>继续探索</b><button class="resume-title"></button><span>${Number(latest.count)} 篇</span><button class="secondary">AI 统读 →</button>`;
      list.querySelector("button").textContent=latest.name||latest.query;
      list.querySelector("button").onclick=()=>Explorer.openPapers(latest.id);
      list.lastElementChild.onclick=()=>Explorer.openReading(latest.id);
    }catch{el("homeResume").hidden=true}
  }

  async function overview(){
    const [settings,journals]=await Promise.allSettled([API.get("/api/settings"),API.get("/api/journals")]);
    const items=journals.value?.items;
    text("digestSources",items?items.filter(j=>j.enabled).length+" / "+items.length+" 个订阅源已启用":"订阅读取失败");
    const c=settings.value;
    if(!c){
      text("digestSchedule","无法读取配置，请检查设置与访问权限");
      text("trackSchedule","无法读取配置，请检查访问权限");
      text("digestScore","配置不可用");
      text("digestChannels","配置不可用");
      return;
    }
    const enabled=c.web?.enable_scheduler;
    const time=c.scheduler?.run_time||"08:00";
    const weekly=c.web?.enable_weekly_scheduler;
    const week="周"+"一二三四五六日"[c.scheduler?.weekly_day??6]+" "+(c.scheduler?.weekly_time||"18:00");
    text("trackSchedule",[enabled?"日报 每天 "+time:"日报未开启",weekly?"周报 每"+week:"周报未开启",c.scheduler?.timezone].filter(Boolean).join("　·　"));
    text("trackSources",items?"订阅源 "+items.filter(j=>j.enabled).length+" / "+items.length:"检查订阅源");
    const customize=el("newIssueCustomize");
    if(customize)customize.title="当前 "+(c.research_topics||[]).length+" 个研究方向 · 阈值 "+(c.relevance_threshold??"—")+"；关注范围以现有订阅为准，不回溯重评分。";
    text("trackModel",(c.llm?.model||"未配置模型")+" · 每轮 "+(c.processing?.max_score_articles_per_run??100)+" 篇");
    text("digestSchedule",(enabled?"每日 "+time+" 自动运行":"定时采集未开启 · 预设 "+time)+" "+(c.scheduler?.timezone||""));
    text("digestScore",(c.research_topics||[]).length+" 个研究方向 · 阈值 "+(c.relevance_threshold??"—"));
    const channels=[c.output?.email_enabled&&"邮件",c.output?.feishu_enabled&&"飞书"].filter(Boolean);
    text("trackSend",channels.length?channels.join("、")+"已启用":"推送未开启");
    text("digestChannels",channels.length?channels.join("、")+"已启用":"未启用邮件或飞书");
  }

  function status(task,label){
    el("trackRun").disabled=!!task?.running;
    el("trackRun").textContent=task?.running?"更新中…":"更新新刊";
    text("trackStatus",task?(task.running?"正在运行":task.last_status?"上次任务 · "+label:"暂无任务"):"状态不可用");
    if(task && Monitor.wasRunning && !task.running && current==="monitor")Monitor.load();
    if(task && current==="tasks" && Monitor.wasRunning!==task.running)Monitor.runs();
    Monitor.wasRunning=task?.running;
    const modes={light:"粗筛",deep:"深度运行",weekly:"周报"};
    text("digestLast",task?[task.running?"当前任务":"最近任务",modes[task.mode]||task.mode,label,
      String((task.running?task.started_at:task.ended_at)||"").replace("T"," ").slice(0,16)].filter(Boolean).join(" · "):"任务状态暂不可用");
  }

  function change(name){
    current=name;
    menu(false);
    const track=trackViews.includes(name);
    const library=["database","reading"].includes(name);
    el("trackHead").hidden=!track;
    el("libraryNav").hidden=!library;
    document.querySelectorAll(".panel-tabs [data-go]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.go===name)));
    select(track?"monitor":library?"database":name);
    if(track)overview();
    if(name==="tasks")Monitor.runs();
    const hash=location.hash.slice(1);
    if(!(name==="reports" && hash.startsWith("digest_version=")) && !(name==="database" && hash.startsWith("q="))){
      history.replaceState(null,"","#"+name);
    }
    window.scrollTo(0,0);
    if(name==="today"){overview();recent()}
  }

  async function go(name){
    if(name==="papers")return Explorer.openPapers();
    if(name==="read-ai")return Explorer.openReading();
    if(name==="explorer")return Explorer.openHome();
    if(Object.hasOwn(configRoutes,name)){
      if(!current)showView("monitor");
      return TrackConfig.open(configRoutes[name],name==="tracking"?"tracking":undefined);
    }
    if(name==="settings"&&!el("view-settings").hidden)return change(name);
    if(Object.hasOwn(VIEW_LOADERS,name))showView(name);
    else showView("today");
  }

  function init(){
    document.querySelector(".skip-link").onclick=e=>{
      e.preventDefault();
      el("workspaceMain").focus();
    };
    el("menuToggle").onclick=()=>menu(true);
    el("menuClose").onclick=el("menuShade").onclick=()=>menu(false);
    document.addEventListener("keydown",e=>{if(e.key==="Escape")menu(false)});
    document.addEventListener("click",e=>{
      const cfg=e.target.closest("[data-config]");
      if(cfg)return TrackConfig.open(cfg.dataset.config);
      const b=e.target.closest(".sidebar [data-view], [data-go]");
      if(!b||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
      e.preventDefault();
      go(b.dataset.view||b.dataset.go);
    });
    document.addEventListener("explorer:tab",e=>{
      if(el("view-explorer").hidden)return;
      const name=({reading:"read-ai",papers:"papers"})[e.detail]||"explorer";
      select("explorer");
      history.replaceState(null,"","#"+name);

    });
    document.addEventListener("track-config:close",()=>{
      overview();
      if(current==="monitor")Monitor.load();
    });
    Monitor.init();
  }
  return {init,go,change,status,overview};
})();
