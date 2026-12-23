/* One modal at a time. Reuse the real controls so edits, tests and saves keep
   the same API contracts and field-diff protection as the settings page. */
"use strict";
const TrackConfig = (() => {
  const byId = id => document.getElementById(id);
  const sections = {
    interests: ["定制速览 · 研究兴趣", "关注范围以现有订阅为准；默认研究兴趣用于后续评分，不回溯重评分。可在此调整研究方向与相关性阈值。"],
    sources: ["来源管理", "期刊订阅决定新刊速览的关注范围；作者与引文等关注操作单独生效。检查间隔等配置需点击保存。"],
    ai: ["AI 处理", "评分预算按每轮计算。模型和接口与文献探索共用。"],
    schedule: ["定时与推送", "每日采集和每周报告可独立开启。定时任务需要本机服务保持运行。"],
  };
  const cards = {
    s_topics: "interests", s_digest_cat: "interests", s_tgroups: "interests",
    s_track_on: "tracking", s_oa_key: "openalex",
    s_scorebudget: "ai", s_provider: "ai",
    s_sched_enable: "schedule", s_email: "schedule", s_zot_on: "schedule",
  };
  let panel, busy, dirty, active, source, generation=0;
  const restore = [];
  const loadedSources = new Set();

  function build() {
    panel = document.createElement("dialog");
    panel.id = "trackConfig";
    panel.setAttribute("aria-labelledby", "tcTitle");
    panel.innerHTML = `
      <div class="tc-heading"><h2 id="tcTitle">定制速览与配置</h2>
        <button type="button" class="secondary" data-tc="close" aria-label="关闭配置">×</button></div>
      <div class="tc-tabs" role="group" aria-label="配置分类">
        ${Object.entries(sections).map(([k,[label]])=>`<button data-section="${k}">${label}</button>`).join("")}
      </div>
      <div id="tcBody">
        <p id="tcNote"></p>
        <div id="tcSources" role="group" aria-label="来源类别" hidden>
          <button data-source="subscriptions">期刊订阅</button>
          <button data-source="tracking">作者与引文</button>
          <button data-source="openalex">OpenAlex</button>
        </div>
        <div id="tcLoading" role="status">正在加载配置…</div>
        <div id="interestDraft" hidden></div>
        <div id="tcForm"></div>
        <div id="tcLists"></div>
      </div>
      <div class="tc-footer">
        <div id="tcFeedback" role="status"></div>
        <div class="tc-actions">
          <button class="secondary" data-tc="close">取消</button>
          <button id="tcSave" disabled>保存配置</button>
        </div>
      </div>
      <div id="tcDiscard" hidden>
        <b>当前有未保存的配置，确定放弃吗？</b>
        <div class="tc-actions"><button class="secondary" data-tc="discard">放弃修改</button>
        <button data-tc="continue">继续编辑</button></div>
      </div>`;
    document.body.append(panel);
    panel.addEventListener("cancel", e=>{e.preventDefault();requestClose()});
    panel.addEventListener("click", e=>{
      const button=e.target.closest("button");
      if(!button || busy)return;
      if(button.dataset.section)show(button.dataset.section);
      if(button.dataset.source)show("sources",button.dataset.source);
      if(button.dataset.tc==="close")requestClose();
      if(button.dataset.tc==="discard")close();
      if(button.dataset.tc==="continue")discardPrompt(false);
      if(button.id==="tcSave")save();
    });
    panel.addEventListener("input",e=>{
      if(e.target.closest("#settingsContent")){
        dirty=true;
        byId("settingsMsg").textContent="有未保存的修改";
      }
    });
  }

  function borrow(node,host){
    const marker=document.createComment("tracking panel");
    const hidden=node.hidden;
    node.replaceWith(marker);
    host.append(node);
    restore.push(()=>{node.hidden=hidden;marker.replaceWith(node)});
  }

  function show(tab,sub=source){
    active=Object.hasOwn(sections,tab)?tab:"interests";
    source=["tracking","subscriptions","openalex"].includes(sub)?sub:"subscriptions";
    const key=active==="sources"?source:active;
    byId("tcNote").textContent=sections[active][1];
    byId("interestDraft").hidden=active!=="interests"||!byId("interestDraft").childElementCount;
    byId("tcSources").hidden=active!=="sources";
    for(const button of panel.querySelectorAll("[data-section]"))
      button.setAttribute("aria-pressed",String(button.dataset.section===active));
    for(const button of panel.querySelectorAll("[data-source]"))
      button.setAttribute("aria-pressed",String(button.dataset.source===source));
    for(const card of panel.querySelectorAll("#settingsContent>.card")){
      const field=Object.keys(cards).find(id=>card.querySelector("#"+id));
      card.hidden=cards[field]!==key;
      if(!card.hidden)for(const label of card.querySelectorAll(".field>label:first-child")){
        const input=label.parentElement.querySelector("input,select,textarea");
        if(input?.id)label.htmlFor=input.id;
      }
    }
    for(const id of ["subscriptions","tracking"]){
      const view=byId("view-"+id);
      if(!view || !panel.contains(view))continue;
      view.hidden=id!==key;
      if(!view.hidden && !loadedSources.has(id)){
        loadedSources.add(id);
        (id==="subscriptions"?Journals:Tracking).load();
      }
    }
    if(key==="ai" && panel.querySelector("#s_model"))Settings.maybeAutoFetchModels();
    byId("tcBody").scrollTop=0;
  }

  async function open(tab="interests",sub="subscriptions"){
    if(!panel)build();
    if(panel.open){show(tab,sub);return}
    const seq=++generation;
    busy=false;
    dirty=false;
    loadedSources.clear();
    byId("tcLoading").textContent="正在加载配置…";
    byId("tcSave").disabled=true;
    for(const id of ["view-subscriptions","view-tracking"])
      borrow(byId(id),byId("tcLists"));
    show(tab,sub);
    panel.showModal();
    panel.querySelector('[aria-pressed="true"]').focus();
    try{
      const c=await API.get("/api/settings");
      if(seq!==generation)return;
      // Park existing controls (including unsaved global edits) off-document.
      // This avoids duplicate IDs and a drawer save never submits global drafts.
      const saved={cached:Settings.cached,_loaded:Settings._loaded};
      const form=byId("settingsContent"),msg=byId("settingsMsg");
      const oldFields=[...form.childNodes],oldMessage=[...msg.childNodes];
      borrow(form,byId("tcForm"));
      borrow(msg,byId("tcFeedback"));
      restore.push(()=>{
        Object.assign(Settings,saved);
        form.replaceChildren(...oldFields);
        msg.replaceChildren(...oldMessage);
      });
      Settings.cached=c;
      form.innerHTML=Settings.render(c);
      InterestDraft.mount(byId("interestDraft"),c.llm?.model);
      msg.textContent="";
      byId("tcLoading").textContent="";
      byId("tcSave").disabled=false;
      show(active);
    }catch(e){
      if(seq===generation)byId("tcLoading").textContent="配置读取失败，请关闭后重试。"+e.message;
    }
  }

  async function save(){
    if(busy || byId("tcSave").disabled)return;
    const invalid=panel.querySelector("#settingsContent input:invalid");
    if(invalid){
      const key=cards[Object.keys(cards).find(id=>invalid.closest(".card")?.querySelector("#"+id))];
      if(key==="tracking")show("sources",key);
      else if(key)show(key);
      invalid.reportValidity();
      return;
    }
    busy=true;
    byId("tcSave").disabled=true;
    byId("tcBody").inert=true;
    try{
      await Settings.save();
      if(byId("settingsMsg").querySelector(".ok")){
        dirty=false;
        InterestDraft.mount(byId("interestDraft"),Settings.cached.llm?.model);
      }
      if(!byId("s_topics"))return;
      show(active);
    }finally{
      byId("tcSave").disabled=!byId("s_topics");
      byId("tcBody").inert=false;
      busy=false;
    }
  }

  function discardPrompt(visible){
    byId("tcDiscard").hidden=!visible;
    for(const node of panel.children)if(node.id!=="tcDiscard")node.inert=visible;
    panel.querySelector(visible?'[data-tc="continue"]':'[data-tc="close"]').focus();
  }
  function requestClose(){
    if(busy)return;
    if(!byId("tcDiscard").hidden){discardPrompt(false);return}
    if(dirty){discardPrompt(true);return}
    close();
  }
  function close(){
    generation++;
    discardPrompt(false);
    panel.close();
    byId("interestDraft").replaceChildren();
    while(restore.length)restore.pop()();
    document.dispatchEvent(new CustomEvent("track-config:close"));
  }

  return {open};
})();
