/* Navigation only. Model calls, task launches and delivery stay in their original views. */
"use strict";
const Workspace = (() => {
  const el = id => document.getElementById(id);
  const text = (id, value) => { el(id).textContent = value; };
  const anchors = {delivery:"s_sched_enable", channels:"s_email", scoring:"s_threshold", "save-settings":"settingsMsg"};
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
      const list=el("recentTopics");
      list.replaceChildren();
      for(const t of items.filter(x=>!x.archived && x.count>0).slice(0,4)){
        const b=document.createElement("button");
        b.textContent=t.name||t.query;
        b.title=b.textContent+" · "+t.count+" 篇";
        b.onclick=()=>Explorer.openPapers(t.id);
        list.append(b);
      }
    }catch{if(seq===recentRequest)el("recentTopics").replaceChildren()}
  }

  async function overview(){
    const [settings,journals]=await Promise.allSettled([API.get("/api/settings"),API.get("/api/journals")]);
    const items=journals.value?.items;
    text("digestSources",items?items.filter(j=>j.enabled).length+" / "+items.length+" 个订阅源已启用":"订阅读取失败");
    const c=settings.value;
    if(!c){
      text("digestSchedule","无法读取配置，请检查设置与访问权限");
      text("navSchedule","未知");
      text("digestScore","配置不可用");
      text("digestChannels","配置不可用");
      return;
    }
    const enabled=c.web?.enable_scheduler;
    const time=c.scheduler?.run_time||"08:00";
    text("navSchedule",enabled?time:"未开启");
    text("digestSchedule",(enabled?"每日 "+time+" 自动运行":"定时采集未开启 · 预设 "+time)+" "+(c.scheduler?.timezone||""));
    text("digestScore",(c.research_topics||[]).length+" 个研究方向 · 阈值 "+(c.relevance_threshold??"—"));
    const channels=[c.output?.email_enabled&&"邮件",c.output?.feishu_enabled&&"飞书"].filter(Boolean);
    text("digestChannels",channels.length?channels.join("、")+"已启用":"未启用邮件或飞书");
  }

  function status(task,label){
    text("navRun",task?.running?"运行中":"");
    const modes={light:"粗筛",deep:"深度运行",weekly:"周报"};
    text("digestLast",task?[task.running?"当前任务":"最近任务",modes[task.mode]||task.mode,label,
      String((task.running?task.started_at:task.ended_at)||"").replace("T"," ").slice(0,16)].filter(Boolean).join(" · "):"任务状态暂不可用");
  }

  function change(name){
    current=name;
    menu(false);
    const daily=Object.hasOwn(anchors,name);
    el("dailySettingsBar").hidden=!daily;
    el("view-settings").classList.toggle("daily-only",daily);
    el("view-settings").querySelector("h2").textContent=daily?"日报设置":"设置";
    select(daily?"delivery":name);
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
    if(Object.hasOwn(anchors,name)){
      const inSettings=!el("view-settings").hidden;
      if(!inSettings)await showView("settings",name);
      else change(name);
      if(current!==name)return;
      const target=el(anchors[name]);
      if(target){
        target.closest(".card").scrollIntoView({block:"center"});
        target.focus({preventScroll:true});
      }
      return;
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
      const b=e.target.closest(".sidebar [data-view], [data-go]");
      if(!b||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
      e.preventDefault();
      go(b.dataset.view||b.dataset.go);
    });
    document.addEventListener("explorer:tab",e=>{
      if(el("view-explorer").hidden)return;
      const name=({reading:"read-ai",papers:"papers"})[e.detail]||"explorer";
      select(name);
      history.replaceState(null,"","#"+name);
      if(e.detail==="home" || e.detail==="overview")recent();
    });
    if(location.hash && location.hash!=="#today"){recent();overview()}
  }
  return {init,go,change,status,overview};
})();
