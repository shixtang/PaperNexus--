"use strict";
const Monitor = (() => {
  const el=id=>document.getElementById(id);
  const esc=API.esc;
  const PREF_KEY="dailyPaper.newIssue.v1.";
  const DEFAULTS=Object.freeze({publisher:"",basis:"published",period:"last7",sort:"score"});
  const filters={profile_id:0,basis:DEFAULTS.basis,period:DEFAULTS.period,date:"",scope:"relevant",
    publisher:DEFAULTS.publisher,sort:DEFAULTS.sort,topic:"",rank:"",scu:"",journal:"",q:"",
    abstract:"",library:"",min_score:"",show_read:0,offset:0,limit:15};
  let prefs={...DEFAULTS};
  let sequence=0, saving=false, currentItems=[], lastToday="", searchTimer=null;
  const chosen=new Set();
  let reading=null;
  let zoteroPicker=null, zoteroPending=null, zoteroBusy=false, zoteroContext=null;
  const ZOTERO_TARGET_KEY="dailyPaper.zoteroTarget.v1.";
  const readLimit=10;
  const canRead=a=>!!a.abstract?.trim()&&!a.reading;

  function storageKey(){return PREF_KEY+Number(filters.profile_id||0)}
  function loadPrefs(){
    const next={...DEFAULTS};
    try{
      const raw=JSON.parse(localStorage.getItem(storageKey())||"null");
      if(raw&&typeof raw==="object"){
        if(typeof raw.publisher==="string")next.publisher=raw.publisher;
        if(["published","collected"].includes(raw.basis))next.basis=raw.basis;
        if(["today","last7","month","all"].includes(raw.period))next.period=raw.period;
        if(["score","newest","impact"].includes(raw.sort))next.sort=raw.sort;
      }
    }catch{/* ignore unavailable or malformed storage */}
    prefs=next;
    filters.publisher=prefs.publisher;
    filters.basis=prefs.basis;
    filters.period=prefs.period;
    filters.sort=prefs.sort;
  }
  function savePrefs(){
    prefs={
      publisher:filters.publisher,
      basis:filters.basis,
      period:filters.period==="day"?(prefs.period||DEFAULTS.period):filters.period,
      sort:filters.sort
    };
    try{localStorage.setItem(storageKey(),JSON.stringify(prefs))}catch{/* storage may be blocked */}
  }
  function clearPrefs(){
    prefs={...DEFAULTS};
    try{localStorage.removeItem(storageKey())}catch{/* storage may be blocked */}
  }

  function readingHtml(card){
    if(!card)return "";
    const fields=[["problem","研究问题"],["method","方法"],["findings","关键发现"],["insight","启发"],["limits","待核实"]];
    return `<div class="candidate-card">
      <strong>AI 统读</strong> ${esc(card.summary)}
      <details><summary>查看速读卡 · 基于摘要 · ${esc(card.model)}</summary>
        <dl>${fields.map(([key,title])=>`<dt>${title}</dt><dd>${esc(card[key])}</dd>`).join("")}</dl>
      </details>
    </div>`;
  }
  function progress(message,active=false){
    el("candidateProgress").hidden=!message;
    el("candidateReadStatus").textContent=message;
    el("candidateReadStop").hidden=!active;
  }
  function stopReading(){
    if(!reading)return;
    reading.stop=true;
    progress("当前论文处理完成后停止。");
  }
  async function readPapers(id){
    if(saving||reading||el("view-monitor").hasAttribute("aria-busy"))return;
    const rows=currentItems.filter(a=>id?a.id===Number(id):chosen.has(a.id));
    const todo=rows.filter(canRead),queue=todo.slice(0,readLimit);
    const skipped=rows.length-todo.length;
    if(!queue.length){progress("所选文献均已统读或缺少摘要，无需调用模型。");return}
    const warning=(skipped?`跳过已统读或缺摘要的 ${skipped} 篇。`:"")+
      (todo.length>readLimit?`每次最多 ${readLimit} 篇，剩余 ${todo.length-readLimit} 篇可再次点击生成。`:"");
    if(!confirm(`将 ${queue.length} 篇的标题、原文摘要和当前研究方向发送给已配置的模型，可能产生费用。
${warning}开始 AI 统读吗？`))return;
    const job=reading={pid:filters.profile_id,stop:false};
    syncChecks();
    let done=0,failed=0,problem="";
    try{
      for(const paper of queue){
        if(job.stop||el("view-monitor").hidden||job.pid!==filters.profile_id)break;
        progress(`AI 统读 · 正在处理第 ${done+failed+1} / ${queue.length} 篇`,true);
        try{
          const res=await API.post("/api/candidate-read",{profile_id:job.pid,id:paper.id});
          if(!res.ok||!res.card)throw new Error(API.errorMessage(res.error));
          done++;
          if(job.pid!==filters.profile_id)break;
          const visible=currentItems.find(a=>a.id===paper.id&&a.abstract===paper.abstract);
          if(visible){
            visible.reading=res.card;
            const slot=el("trackItems").querySelector(`[data-card="${paper.id}"]`);
            if(slot)slot.innerHTML=readingHtml(res.card);
            el("trackItems").querySelector(`[data-read="${paper.id}"]`)?.remove();
          }
        }catch(e){
          failed++;problem=API.errorMessage(e);
          // Avoid repeating failed paid requests or continuing with changed model settings.
          break;
        }
      }
    }finally{
      reading=null;
      const remaining=queue.length-done-failed;
      progress(job.pid===filters.profile_id?`AI 统读完成 ${done} 篇。${failed?"已暂停，"+problem+" ":""}${remaining?"未处理 "+remaining+" 篇。":""}${warning}`:"");
      syncChecks();
    }
  }
  const inLibrary=a=>a.in_library&&!a.library_removed_at;
  const ignored=a=>a.ignored||a.archived;
  function notice(message="",error=false){
    const box=el("candidateNotice");
    box.hidden=!message;
    box.classList.toggle("candidate-error",error);
    box.textContent=message;
  }
  function syncChecks(){
    const checkAll=el("candidateCheckAll");
    checkAll.disabled=!currentItems.length||saving;
    checkAll.checked=!!currentItems.length&&chosen.size===currentItems.length;
    checkAll.indeterminate=chosen.size>0&&!checkAll.checked;
    el("candidateCount").textContent=chosen.size ? `已选 ${chosen.size} 篇` :
      filters.scope==="ignored" ? "恢复后将重新出现在候选池" : "仅主动保存的论文进入我的文献库";
    el("candidateBatch").hidden=!chosen.size;
    const eligible=currentItems.filter(a=>chosen.has(a.id)&&canRead(a)).length;
    el("candidateReadBatch").textContent="AI 统读"+(eligible?" · "+Math.min(readLimit,eligible):"");
    el("trackData").querySelectorAll("[data-read],[data-abs]").forEach(b=>b.disabled=!!reading||saving||abstractBusy);
    const toggle=el("candidateToggle");
    toggle.dataset.candidate=filters.scope==="ignored"?"restore":"ignore";
    toggle.textContent=filters.scope==="ignored"?"恢复所选":"忽略所选";
    el("candidateArchive").hidden=!!chosen.size||filters.scope==="ignored";
    for(const checkbox of el("trackItems").querySelectorAll("input[data-pick]")){
      checkbox.checked=chosen.has(Number(checkbox.dataset.pick));
      checkbox.disabled=saving;
    }
    el("trackData").querySelectorAll("[data-candidate]").forEach(b=>{
      b.disabled=saving||(b.dataset.candidate==="save"&&!b.dataset.id&&
        !currentItems.some(a=>chosen.has(a.id)&&(!inLibrary(a)||ignored(a))));
    });
  }
  function holdLabel(a){
    return a.score_status==="failed"?"评分失败":({
      needs_date:"缺日期", outside_window:"超出时段", eligible:"待评分"
    })[a.processing_status]||a.hold_reason||"未评分";
  }
  let abstractBusy=false;
  function abstractView(a){
    const id=Number(a.id);
    const button=(action,label)=>`<button class="secondary" data-abs="${action}" data-id="${id}">${label}</button>`;
    if(!a.abstract)return a.doi?button("fetch","获取原文摘要"):'<span class="small">暂无摘要，缺少 DOI</span>';
    return `<details class="ni-abstract"><summary>${a.abstract_zh?"查看中英摘要":"查看原文摘要"}</summary>
      ${a.abstract_zh?`<div class="ni-zh"><strong>中文译文</strong> · ${esc(a.abstract_model||"AI")}<p>${esc(a.abstract_zh)}</p></div>`:""}
      <strong>原文摘要</strong>${a.abstract_source?" · "+esc(a.abstract_source):""}
      <p>${esc(a.abstract)}</p></details>
      ${a.abstract_zh?"":button("translate","翻译摘要")}`;
  }
  async function abstracts(action,id){
    if(abstractBusy||saving||reading)return;
    const pid=filters.profile_id, seq=sequence;
    const translate=action==="translate";
    const targets=currentItems.filter(a=>(id?a.id===Number(id):chosen.has(a.id))&&
      (translate?!a.abstract_zh&&(a.abstract||a.doi):!a.abstract&&a.doi));
    if(!targets.length)return notice(translate?"没有待翻译的可用摘要。":"没有可按 DOI 补全的摘要。");
    const batch=targets.slice(0,readLimit);
    const label=translate?"翻译摘要":"补全摘要";
    let done=0,failed=0,problem="";
    abstractBusy=true;
    syncChecks();
    try{
      for(const a of batch){
        if(pid!==filters.profile_id||sequence!==seq)return;
        const slot=el("trackItems").querySelector(`[data-abstract-slot="${a.id}"]`);
        const status=slot.querySelector("[role=status]");
        notice(`${label} · ${done+failed+1} / ${batch.length}`);
        status.textContent=translate?"正在翻译…":"正在获取…";
        try{
          const res=await API.post("/api/candidate-abstract",{profile_id:pid,id:a.id,action});
          if(seq!==sequence||pid!==filters.profile_id)return;
          if(!res.ok||!res.abstract)throw new Error(API.errorMessage(res.error));
          Object.assign(a,{abstract:res.abstract,abstract_source:res.abstract_source,abstract_zh:res.abstract_zh,abstract_model:res.abstract_model});
          slot.querySelector(".ni-text").innerHTML=abstractView(a);
          status.textContent="";
          if(id)slot.querySelector("details").open=true;
          const actions=slot.closest("article").querySelector(".ni-card-actions");
          if(canRead(a)&&!actions.querySelector("[data-read]"))actions.insertAdjacentHTML("beforeend",`<button class="secondary" data-read="${a.id}">AI 统读</button>`);
          done++;
          syncChecks();
        }catch(e){
          failed++;
          problem=API.errorMessage(e);
          status.textContent=problem;
          if(translate&&a.abstract)break;
        }
      }
      if(seq===sequence)notice(`${label}完成 ${done} 篇`+(failed?`，失败 ${failed} 篇。 ${problem}`:"")+
        (targets.length>done+failed?`，剩余 ${targets.length-done-failed} 篇可再次点击继续。`:""),!!failed);
    }finally{abstractBusy=false;syncChecks()}
  }
  function zoteroFullPath(path){
    const value=String(path||"").trim();
    if(!value)return "";
    return value.startsWith("我的文库")?value:`我的文库 / ${value}`;
  }
  function zoteroStorageKey(userId){return ZOTERO_TARGET_KEY+String(userId||"")}
  function readRememberedZotero(userId){
    if(!userId)return null;
    try{
      const raw=JSON.parse(localStorage.getItem(zoteroStorageKey(userId))||"null");
      if(!raw||typeof raw!=="object")return null;
      const collection_key=typeof raw.collection_key==="string"?raw.collection_key:"";
      const new_collection=typeof raw.new_collection==="string"?raw.new_collection:"";
      if(!collection_key&&!new_collection)return null;
      return {collection_key,new_collection,path:typeof raw.path==="string"?raw.path:""};
    }catch{return null}
  }
  function rememberZoteroTarget(userId,target){
    if(!userId)return;
    try{localStorage.setItem(zoteroStorageKey(userId),JSON.stringify(target))}catch{/* storage may be blocked */}
  }
  function forgetZoteroTarget(userId){
    if(!userId)return;
    try{localStorage.removeItem(zoteroStorageKey(userId))}catch{/* storage may be blocked */}
  }
  function resolveRememberedZotero(remembered,rows){
    if(!remembered)return {kind:"none"};
    const list=Array.isArray(rows)?rows:[];
    if(remembered.new_collection){
      const matches=list.filter(r=>r.parent===String(remembered.collection_key||"")&&r.name===remembered.new_collection);
      if(matches.length===1)return {kind:"row",row:matches[0]};
      return {kind:matches.length>1?"ambiguous":"missing"};
    }
    if(remembered.collection_key){
      const row=list.find(r=>r.key===remembered.collection_key);
      return row?{kind:"row",row}:{kind:"missing"};
    }
    return {kind:"none"};
  }
  function zoteroError(message=""){
    const box=el("ztError");
    if(!box)return;
    box.hidden=!message;
    box.textContent=message;
  }
  function zoteroStatus(message=""){
    const box=el("ztStatus");
    if(box)box.textContent=message;
  }
  function updateZoteroDialog(state){
    const st=state||zoteroPicker?.getState();
    if(!el("ztTarget"))return;
    const d=zoteroContext?.defaultTarget;
    const fallbackPath=(d&&d.status==="ok")
      ?((d.kind==="library"||(!d.path&&!d.collection_key))?"我的文库 / 未分类条目":zoteroFullPath(d.path||d.collection_name||""))
      :"请选择目标分类";
    let target=fallbackPath;
    if(st?.childVisible){
      const parent=st.current?.path?zoteroFullPath(st.current.path):"我的文库";
      target=`${parent} / ${st.newName||"请输入新分类名"}（确认时创建，同级同名则复用）`;
    }else if(st?.current){
      target=zoteroFullPath(st.current.path);
    }
    el("ztTarget").textContent=target;
    if(el("ztDefault")){
      if(!d)el("ztDefault").textContent="正在读取默认分类…";
      else if(d.status!=="ok")el("ztDefault").textContent=d.message||"默认分类不可用，请选择目标分类。";
      else if(d.kind==="library")el("ztDefault").textContent=d.message||"未配置默认分类，将使用「我的文库 / 未分类条目」。";
      else el("ztDefault").textContent="已配置默认分类："+zoteroFullPath(d.path||d.collection_name||"");
    }
    if(el("ztCount"))el("ztCount").textContent=zoteroPending?`将处理 ${zoteroPending.ids.length} 篇文献。`:"";
    const confirm=el("ztConfirm");
    if(confirm){
      const pickerState=zoteroPicker?.getState();
      confirm.disabled=!zoteroContext?.userId||!d||zoteroBusy||!pickerState||!pickerState.loaded||!!pickerState.error||
        (pickerState.childVisible? !pickerState.newName :
          !pickerState.current&&(!d||d.status!=="ok"||(zoteroContext?.invalidRemembered&&!zoteroContext?.touched)));
      confirm.textContent=zoteroBusy?(zoteroPending?.saved?"正在提交任务…":"正在保存并提交…"):(zoteroPending?.saved?"重试提交":"确认推送");
    }
  }
  function setZoteroBusy(busy){
    zoteroBusy=busy;
    const dialog=el("zoteroTargetDialog");
    if(dialog)dialog.setAttribute("aria-busy",String(busy));
    for(const id of ["ztClose","ztCancel","ztAddChild"]){
      const button=el(id);
      if(button)button.disabled=busy;
    }
    if(zoteroPicker)zoteroPicker.update();
  }
  function initZoteroDialog(){
    const dialog=el("zoteroTargetDialog");
    if(!dialog||!el("ztTree")||typeof ZoteroPicker==="undefined")return;
    zoteroPicker=ZoteroPicker.create({
      els:{
        picker:el("ztPicker"),tree:el("ztTree"),search:el("ztSearch"),child:el("ztChild"),
        addChild:el("ztAddChild"),chosen:el("ztChosen"),destination:el("ztDestination"),
        desktopNote:el("ztDesktopNote"),confirm:el("ztConfirm"),
      },
      destinationText:()=>"",
      rootLabel:"使用默认分类",
      newParentLabel:"我的文库",
      emptyTarget:"default",
      loadCollections:()=>{zoteroError("");return API.post("/api/explore",{action:"zoteroCollections"});},
      canConfirm:state=>{
        if(!zoteroContext?.userId||!zoteroContext.defaultTarget||!state.loaded||state.loading||state.error||zoteroBusy)return false;
        if(state.childVisible)return !!state.newName;
        if(state.current)return true;
        const def=zoteroContext.defaultTarget;
        if(!def||def.status!=="ok")return false;
        return !(zoteroContext.invalidRemembered&&!zoteroContext.touched);
      },
      onChange:state=>updateZoteroDialog(state),
      onSelect:()=>{
        if(zoteroContext){
          zoteroContext.touched=true;
          if(zoteroContext.invalidRemembered){zoteroContext.invalidRemembered=false;zoteroError("");}
        }
        if(zoteroPicker)zoteroPicker.update();
      },
      onAddChild:()=>{
        if(zoteroContext){
          zoteroContext.touched=true;
          if(zoteroContext.invalidRemembered){zoteroContext.invalidRemembered=false;zoteroError("");}
        }
        if(zoteroPicker)zoteroPicker.update();
      },
      onError:()=>zoteroError("读取分类失败，请检查连接和读取权限。"),
      onLoaded:(result,api)=>{
        if(el("ztDesktopNote")&&result.desktop?.reachable)el("ztDesktopNote").textContent="本机 Zotero 已连接，云端写入后桌面同步可能稍有延迟。";
        const userId=String(result.user_id||"");
        zoteroContext.userId=userId;
        zoteroContext.defaultTarget=result.default_target||null;
        if(!userId||!zoteroContext.defaultTarget){
          zoteroStatus("");
          zoteroError("当前服务尚未加载分类推送功能，请重启 PaperNexus 服务并刷新页面后再推送。");
          api.update();
          return;
        }
        zoteroContext.invalidRemembered=false;
        zoteroContext.touched=true;
        zoteroStatus("");
        const remembered=readRememberedZotero(userId);
        if(remembered){
          const resolved=resolveRememberedZotero(remembered,result.collections);
          if(resolved.kind==="row"){
            api.selectKey(resolved.row.key);
            zoteroStatus(`已恢复上次选择：${api.getState().current.path}`);
          }else{
            zoteroContext.invalidRemembered=true;
            zoteroContext.touched=false;
            api.selectKey("");
            forgetZoteroTarget(userId);
            zoteroError(resolved.kind==="ambiguous"
              ?"上次选择的新分类对应多个同名分类，请重新选择目标分类。"
              :"上次选择的分类已不存在，请重新选择目标分类。");
          }
        }else{
          zoteroStatus("请选择目标分类，或直接使用默认分类。");
        }
        api.update();
      },
    });
    el("ztClose").onclick=()=>closeZoteroDialog();
    el("ztCancel").onclick=()=>closeZoteroDialog();
    el("ztConfirm").onclick=()=>confirmZoteroDialog();
    dialog.addEventListener("cancel",event=>{event.preventDefault();closeZoteroDialog();});
  }
  let activePush="";
  async function showPushResult(task){
    if(!task?.task_id)return;
    const box=el("monitorZoteroResult");
    const id=activePush=task.task_id;
    box.hidden=false;
    for(let i=0;activePush===id;i++){
      if(task.status!=="running"||i>=120){
        const rows=Array.isArray(task.results)?task.results:[];
        box.innerHTML=`<div class="card small"><strong>Zotero · ${task.status==="running"?"仍在处理":task.status==="success"?"推送完成":task.status==="partial"?"部分完成":"请核对任务"}</strong>
          <button class="link-btn" data-go="tasks">查看全部结果</button>
          <button class="link-btn" data-hide-push>收起</button>
          ${rows.slice(0,3).map(r=>`<p>${esc(r.title||"文献")} · ${BatchTasks.zoteroResultHtml(r)}</p>`).join("")}</div>`;
        box.querySelector("[data-hide-push]").onclick=()=>{box.hidden=true;};
        return;
      }
      box.textContent=`Zotero 推送中 · 已处理 ${Number(task.completed)||0} / ${Number(task.total)||0} 篇`;
      await new Promise(resolve=>setTimeout(resolve,2500));
      if(activePush!==id)return;
      try{
        const res=await API.get("/api/batch-tasks/"+encodeURIComponent(id));
        if(!res.task)throw Error();
        task=res.task;
      }catch{
        if(activePush===id)box.textContent="暂时无法读取推送进度，请到运行记录查看。";
        return;
      }
    }
  }
  function openZoteroDialog(ids){
    if(!zoteroPicker)return notice("Zotero 目标选择器未就绪，请刷新页面后重试。",true);
    const dialog=el("zoteroTargetDialog");
    if(!dialog)return;
    zoteroPending={ids:[...ids],profileId:filters.profile_id,saved:false};
    zoteroContext={userId:"",defaultTarget:null,invalidRemembered:false,touched:true};
    zoteroError("");
    zoteroStatus("正在读取 Zotero 分类…");
    if(el("ztChild")){el("ztChild").hidden=true;el("ztChild").value="";}
    if(el("ztSearch"))el("ztSearch").value="";
    if(el("ztPicker"))el("ztPicker").open=false;
    zoteroPicker.selectKey("");
    setZoteroBusy(false);
    updateZoteroDialog(zoteroPicker.getState());
    dialog.showModal();
    zoteroPicker.load();
  }
  function closeZoteroDialog(){
    if(zoteroBusy)return;
    const dialog=el("zoteroTargetDialog");
    if(dialog&&dialog.open)dialog.close();
    if(zoteroPicker)zoteroPicker.destroy();
    const pending=zoteroPending;
    zoteroPending=null;
    if(pending?.saved&&pending.profileId===filters.profile_id){
      notice("本地已入库，Zotero 任务提交未确认，请检查后台任务或重新推送。",true);
      pending.ids.forEach(id=>chosen.delete(id));
      load();
    }
  }
  async function confirmZoteroDialog(){
    if(zoteroBusy||!zoteroPending||!zoteroPicker||!zoteroContext?.userId||!zoteroContext.defaultTarget)return;
    let target;
    try{target=zoteroPicker.read();}catch(e){zoteroError(API.errorMessage(e));return;}
    const def=zoteroContext?.defaultTarget;
    let chosenDefault=false;
    if(!target.collection_key&&!target.new_collection){
      if(zoteroContext?.invalidRemembered&&!zoteroContext.touched){
        zoteroError("上次选择的分类已不存在，请重新选择目标分类。");
        return;
      }
      if(!def||def.status!=="ok"){
        zoteroError(def?.message||"默认分类不可用，请选择目标分类。");
        return;
      }
      chosenDefault=true;
      target={collection_key:String(def.collection_key||""),new_collection:""};
    }
    const state=zoteroPicker.getState();
    const current=state.current;
    const targetPath=state.childVisible
      ?(current?.path?zoteroFullPath(current.path)+" / "+state.newName:zoteroFullPath(state.newName))
      :(current?.path?zoteroFullPath(current.path):"");
    const remembered=chosenDefault?null:{collection_key:target.collection_key||"",new_collection:target.new_collection||"",path:targetPath};
    const options={...target};
    if(zoteroContext?.userId)options.user_id=zoteroContext.userId;
    const pending=zoteroPending;
    setZoteroBusy(true);
    zoteroError("");
    zoteroStatus(pending.saved?"正在提交 Zotero 后台任务…":"正在保存至本地文献库…");
    try{
      if(!pending.saved){
        const result=await API.post("/api/candidates",{action:"save",ids:pending.ids,profile_id:pending.profileId});
        if(!result.ok)throw new Error(API.errorMessage(result.error));
        pending.saved=true;
        zoteroStatus("本地已入库，正在提交 Zotero 后台任务…");
        updateZoteroDialog(zoteroPicker.getState());
      }
      const submitted=await BatchTasks.submit("zotero",pending.ids,options);
      void showPushResult(submitted);
      const userId=zoteroContext?.userId||"";
      if(remembered&&(remembered.collection_key||remembered.new_collection))rememberZoteroTarget(userId,remembered);
      else forgetZoteroTarget(userId);
      el("zoteroTargetDialog").close();
      if(zoteroPicker)zoteroPicker.destroy();
      zoteroPending=null;
      setZoteroBusy(false);
      if(pending.profileId===filters.profile_id){
        notice(`已保存至本地，已提交 ${pending.ids.length} 篇至 Zotero 后台任务。可在本页提示或「运行记录 → 后台推送与翻译」查看进度。`);
        el("candidateNotice").insertAdjacentHTML("beforeend",'<button class="link-btn" data-go="tasks">查看进度</button>');
        pending.ids.forEach(id=>chosen.delete(id));
        await load();
      }
    }catch(e){
      const message=(pending.saved?"本地已入库，Zotero 任务提交未确认，请重试提交或检查后台任务。":"操作未完成。")+API.errorMessage(e);
      zoteroError(message);
      zoteroStatus(pending.saved?"本地已保存，可重试提交。":"");
      setZoteroBusy(false);
    }finally{
      if(zoteroPending===pending)updateZoteroDialog(zoteroPicker.getState());
    }
  }
  function candidate(a){
    const id=Number(a.id);
    const saved=inLibrary(a),hidden=ignored(a);
    const mark=a.archived?"已归档":hidden?"已忽略":"";
    const zotero=!!(a.zotero||a.zotero_key);
    const scored=a.relevance!=null;
    const reason=scored&&a.relevance_reason?esc(a.relevance_reason):"";
    const hold=holdLabel(a);
    const reasonHtml=reason?`<p class="ni-reason"><b>${filters.profile_id?"主题评分依据":"推荐理由"}</b> ${reason}</p>`:
      (!scored?`<p class="ni-reason ni-noreason">${esc(hold)} · 暂无推荐理由</p>`:"");
    return `<article class="ni-card${scored?"":" ni-card-unscored"}">
      <div class="ni-card-side candidate-pick">
        <input type="checkbox" data-pick="${id}" aria-label="选择 ${esc(a.title||id)}">
        ${scored?`<span class="ni-score" title="相关性评分">${Number(a.relevance).toFixed(1)}</span>`:
          `<span class="ni-score ni-unscored" title="${esc(hold)}">${esc(hold)}</span>`}
      </div>
      <div class="ni-card-main monitor-paper">
        <div class="ni-card-top">
          ${API.journalLine(a)}
          <span class="ni-publisher">${esc(a.publisher||"出版社未知")}</span>
        </div>
        <button class="xp-text ni-title" data-detail="${id}">${esc(API.cleanTitle(a.title))}</button>
        ${a.title_zh?'<div class="xp-zh">'+esc(a.title_zh)+'</div>':""}
        <div class="ni-meta">
          <span><b>发表</b> ${esc(a.pub_date||"日期未知")}</span>
          ${a.collected_date||a.date?`<span><b>采集</b> ${esc(a.collected_date||a.date)}</span>`:""}
          <span>${esc(a.topic||"未分类")}</span>
          ${a.starred?"<span>已收藏</span>":""}${a.has_analysis?"<span>已解读</span>":""}${zotero?"<span>已关联 Zotero</span>":""}${mark?`<span>${mark}</span>`:""}${a.library_removed_at?"<span>在回收站</span>":""}
        </div>
        ${reasonHtml}
        <div data-card="${id}">${readingHtml(a.reading)}</div>
        <div class="ni-abs-row" data-abstract-slot="${id}"><div class="ni-text">${abstractView(a)}</div><span class="small" role="status"></span></div>
      </div>
      <div class="candidate-actions ni-card-actions">
        ${saved?'<span class="candidate-saved">已入库</span>':`<button data-candidate="save" data-id="${id}">${a.library_removed_at?"恢复入库":"加入文献库"}</button>`}
        ${canRead(a)?`<button class="secondary" data-read="${id}">AI 统读</button>`:""}
        <button class="secondary" data-candidate="zotero" data-id="${id}">${zotero?"选择 Zotero 分类":"推送 Zotero"}</button>
        ${(a.doi||a.title)?`<button type="button" class="link-btn" data-explore-similar="${esc(a.doi||a.title)}" title="以这篇论文为种子发起相似论文探索">探索相似</button>`:""}
        ${/^[A-Z0-9]{8}$/.test(a.zotero_key||"")?`<a class="link-btn" href="zotero://select/library/items/${a.zotero_key}">在 Zotero 中打开</a>`:""}
        <div><button class="link-btn" data-detail="${id}">${filters.profile_id?"原始详情":"详情"}</button>
        <button class="link-btn" data-candidate="${hidden?"restore":"ignore"}" data-id="${id}">${hidden?"恢复":"忽略"}</button></div>
      </div>
    </article>`;
  }
  async function act(action,id){
    if(saving||el("view-monitor").hasAttribute("aria-busy"))return;
    const profile_id=filters.profile_id;
    const ids=action==="archive"?[]:id?[Number(id)]:[...chosen];
    if(!ids.length&&action!=="archive")return;
    if(action==="archive"&&!confirm("归档本主题中采集超过 90 天且未入库的候选？此操作覆盖全部时段和筛选条件，可在「已忽略」中恢复。"))return;
    if(action==="zotero"){openZoteroDialog(ids);return;}
    let saved=false;
    saving=true;
    syncChecks();
    notice("正在处理…");
    try{
      const result=await API.post("/api/candidates",{action,ids,profile_id});
      if(!result.ok)throw new Error(API.errorMessage(result.error));
      saved=true;
      if(profile_id!==filters.profile_id)return;
      const n=Number(result.changed);
      const messages={
        save:`已处理 ${ids.length} 篇，新增或恢复入库 ${n} 篇。`,
        ignore:`已忽略 ${n} 篇，可在「已忽略」中恢复。已保存的文献不受影响。`,
        restore:`已恢复 ${n} 篇候选文献。`,
        archive:`已归档 ${n} 篇旧候选，可在「已忽略」中恢复。`,

      };
      notice(messages[action]);

    }catch(e){
      if(profile_id===filters.profile_id)notice("操作未完成。"+API.errorMessage(e),true);
    }finally{
      saving=false;
      if(saved&&profile_id===filters.profile_id){
        ids.forEach(i=>chosen.delete(i));
        await load();
      }else syncChecks();
    }
  }
  const short=day=>day.slice(5).replace("-","/");
  const shift=(iso,days)=>{
    const d=new Date(iso+"T00:00:00Z");
    if(Number.isNaN(d.getTime()))return iso;
    d.setUTCDate(d.getUTCDate()+days);
    return d.toISOString().slice(0,10);
  };
  function select(id,entries,value){
    el(id).replaceChildren(...entries.map(([key,label])=>new Option(label,key,false,key===value)));
  }
  function rankFilter(name){
    if(name.startsWith("川大 "))return {key:"scu",value:name.slice(3)};
    if(name==="TOP")return {key:"rank",value:"top"};
    if(name==="分区未匹配")return {key:"rank",value:"none"};
    if(name.startsWith("中科院 "))return {key:"rank",value:name.slice(4).replace("区","")};
    if(name.startsWith("JCR "))return {key:"rank",value:name.slice(4)};
    return {key:"rank",value:name};
  }
  function chartPressed(key,name){
    if(key!=="rank")return filters[key]===name;
    const mapped=rankFilter(name);
    return filters[mapped.key]===mapped.value;
  }
  function chart(id,key,entries){
    const max=Math.max(1,...entries.map(x=>x.count));
    el(id).innerHTML=entries.map(({name,count})=>
      `<button type="button" data-facet="${key}" data-name="${esc(name)}" aria-pressed="${chartPressed(key,name)}">
        <span>${esc(name)}</span><i><i style="width:${100*count/max}%"></i></i><b>${count}</b></button>`
    ).join("")||"<p>此时段暂无记录</p>";
  }
  function rangeLabel(d){
    const today=d.today||lastToday||"";
    const basisName=filters.basis==="published"?"发表":"采集";
    let span;
    if(filters.period==="today")span=today;
    else if(filters.period==="last7")span=shift(today,-6)+" 至 "+today;
    else if(filters.period==="month")span=shift(today,-29)+" 至 "+today;
    else if(filters.period==="all")span="全部时间";
    else span=filters.date||today;
    return `按${basisName}日期 · ${span}`;
  }
  function hasActiveFilters(){
    return !!(filters.q||filters.journal||filters.rank||filters.scu||filters.abstract||
      filters.library||filters.min_score||filters.topic||filters.publisher);
  }
  function secondaryFilterCount(){
    return [filters.journal,filters.rank,filters.scu,filters.abstract,filters.library,filters.min_score,filters.publisher].filter(Boolean).length;
  }
  let historySnapshot=null, moreFiltersOpen=false;
  function syncFilterPanel(){
    const count=secondaryFilterCount();
    const btn=el("niMoreFiltersBtn");
    const box=el("niCombo");
    if(count>0)moreFiltersOpen=true;
    if(box)box.hidden=!moreFiltersOpen;
    if(btn){
      btn.setAttribute("aria-expanded",String(moreFiltersOpen));
      btn.textContent=count?`更多筛选 (${count})`:"更多筛选";
    }
    const inHist=filters.scope==="saved"&&filters.period==="all";
    const banner=el("niHistoryBanner");
    if(banner)banner.hidden=!inHist;
    const histBtn=el("niHistory");
    if(histBtn)histBtn.setAttribute("aria-pressed",String(inHist));
  }
  function emptyHtml(d){
    const actions=[];
    const clear=hasActiveFilters()?'<button type="button" class="secondary" data-ni-empty="clear">清除筛选条件</button>':"";
    if(filters.scope==="relevant"){
      actions.push('<button type="button" data-ni-empty="all">查看全部新文</button>');
      actions.push('<button type="button" class="secondary" data-ni-empty="pending">查看待评分</button>');
      if(filters.period!=="all")actions.push('<button type="button" class="secondary" data-ni-empty="all-time">查看全部时段</button>');
      if(clear)actions.push(clear);
      return `<div class="ni-empty"><b>当前范围内暂无达到阈值的相关推荐。</b>
        <span>${d.counts.relevant?"试试清除期刊、分区或关键词筛选。":d.counts.total?`已评分 ${d.counts.total-d.counts.pending} 篇，待评分 ${d.counts.pending} 篇。推荐门槛为 ${Number(d.threshold)} 分。`:"试试扩大时间范围或切换出版社。"}</span>
        <div class="ni-empty-actions">${actions.join("")}</div></div>`;
    }
    if(filters.scope==="pending"){
      actions.push('<button type="button" data-ni-empty="relevant">查看推荐</button>');
      actions.push('<button type="button" class="secondary" data-ni-empty="all">查看全部新文</button>');
      if(clear)actions.push(clear);
      return `<div class="ni-empty"><b>当前范围内没有待评分论文。</b>
        <span>新采集的论文完成评分后会出现在推荐中。</span>
        <div class="ni-empty-actions">${actions.join("")}</div></div>`;
    }
    if(filters.scope==="ignored"){
      return `<div class="ni-empty"><b>当前筛选没有已忽略或归档的文献。</b>
        ${clear?`<div class="ni-empty-actions">${clear}</div>`:""}</div>`;
    }
    if(filters.scope==="all"){
      actions.push('<button type="button" data-ni-empty="pending">查看待评分</button>');
      if(filters.period!=="all")actions.push('<button type="button" class="secondary" data-ni-empty="all-time">查看全部时段</button>');
      if(clear)actions.push(clear);
      return `<div class="ni-empty"><b>当前条件下暂无新发表论文。</b>
        <span>可调整出版社、日期轴或时段。</span>
        <div class="ni-empty-actions">${actions.join("")}</div></div>`;
    }
    return `<div class="ni-empty"><b>当前筛选无匹配文献。</b>
      <div class="ni-empty-actions"><button type="button" class="secondary" data-ni-empty="relevant">回到推荐</button>${clear}</div></div>`;
  }
  function render(d){
    const top=[["relevant","推荐"],["all","全部新文"],["pending","待评分"]];
    const scopes=[["relevant","推荐"],["all","全部新文"],["pending","待评分"],["unread","未读"],
      ["saved","收藏历史（已入库）"],["ignored","已忽略"],["high","高分 ≥ 8"],["starred","已收藏"]];
    lastToday=d.today||lastToday;
    el("niBasis").querySelectorAll("button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.basis===filters.basis)));
    el("periods").querySelectorAll("button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.period===filters.period)));
    el("trackDay").value=filters.period==="day"?filters.date:"";
    el("trackDay").max=d.today||"";
    if(document.activeElement!==el("niSearch")&&el("niSearch").value!==filters.q)el("niSearch").value=filters.q;
    const publishers=(Array.isArray(d.publishers)?d.publishers:[]).map(p=>
      typeof p==="string"?{name:p,count:""}:{name:String(p?.name??""),count:p?.count??""}).filter(p=>p.name);
    const pubEntries=[["","全部出版社"],...publishers.map(p=>[p.name,p.count===""?p.name:`${p.name}（${p.count}）`])];
    if(filters.publisher&&!pubEntries.some(([key])=>key===filters.publisher))pubEntries.push([filters.publisher,filters.publisher]);
    select("niPublisher",pubEntries,filters.publisher);
    const journalList=(Array.isArray(d.journals)?d.journals:[]).map(j=>
      typeof j==="string"?{name:j,count:""}:{name:String(j?.name??""),count:j?.count??""}).filter(j=>j.name);
    const journalEntries=[["","全部期刊"],...journalList.map(j=>[j.name,j.count===""?j.name:`${j.name}（${j.count}）`])];
    if(filters.journal&&!journalEntries.some(([key])=>key===filters.journal))journalEntries.push([filters.journal,filters.journal]);
    select("niJournal",journalEntries,filters.journal);
    el("niSort").value=filters.sort;
    for(const [id,key] of [["trackRank","rank"],["niScu","scu"],["niAbstract","abstract"],
      ["niLibrary","library"],["niMinScore","min_score"]])el(id).value=filters[key]||"";
    el("trackRange").textContent=rangeLabel(d)+(d.latest_date?(d.basis==="published"?" · 最新发表 ":" · 最近采集 ")+d.latest_date:"");
    const showRead=el("niShowRead");
    if(showRead){
      showRead.hidden=filters.scope!=="relevant" || d.show_read===undefined;
      el("niTodayUnread").hidden=d.show_read===undefined;
      showRead.setAttribute("aria-pressed",String(!!filters.show_read));
      showRead.textContent=filters.show_read?"隐藏已读":"显示已读";
    }
    el("trackCounts").innerHTML=top.map(([k,label])=>
      `<button type="button" data-scope="${k}" aria-pressed="${filters.scope===k}"><span>${esc(label)}</span><b>${Number(d.counts[k==="all"?"total":k]||0)}</b></button>`).join("");
    el("trendLabel").textContent=filters.basis==="published"?"发表趋势":"采集趋势";
    const trend=Array.isArray(d.trend)?d.trend:[];
    const max=Math.max(1,...trend.map(t=>t.count));
    if(trend.length){
      el("trendDates").textContent=short(trend[0].date)+" – "+short(d.trend_end||trend[trend.length-1].date);
      el("trackTrend").innerHTML=trend.map(({date,count},i)=>{
        const tip=date+" · "+count+" 篇";
        return `<button type="button" title="${tip}" aria-label="${tip}" data-day="${date}" aria-pressed="${filters.period==="day"&&date===filters.date}">
          <i style="height:${Math.max(2,100*count/max)}%" class="${count?"":"no-count"}"></i>
          ${[0,10,20,29].includes(i)?"<small>"+short(date)+"</small>":""}
          ${count===max&&count?"<b>"+count+"</b>":""}</button>`;
      }).join("");
    }else{
      el("trendDates").textContent="";
      el("trackTrend").innerHTML="<p>此时段暂无记录</p>";
    }
    chart("trackTopics","topic",d.topics||[]);
    chart("trackRanks","rank",d.ranks||[]);
    const topicOptions=(d.topics||[]).map(x=>[x.name,x.name]);
    if(filters.topic&&!topicOptions.some(([key])=>key===filters.topic))topicOptions.push([filters.topic,filters.topic]);
    select("trackTopic",[["","全部方向"],...topicOptions],filters.topic);
    select("trackScope",scopes,filters.scope);
    el("trackTotal").textContent="匹配 "+d.total+" 篇";
    el("candidateScoreHint").hidden=!filters.profile_id;
    currentItems=Array.isArray(d.items)?d.items:[];
    const visible=new Set(currentItems.map(a=>a.id));
    for(const id of chosen)if(!visible.has(id))chosen.delete(id);
    el("trackItems").innerHTML=currentItems.map(candidate).join("")||emptyHtml(d);
    el("trackPages").innerHTML=d.total>d.limit?`<button type="button" class="secondary" data-step="-1" ${d.offset?"":"disabled"}>上一页</button>
      第 ${Math.floor(d.offset/d.limit)+1} / ${Math.ceil(d.total/d.limit)} 页
      <button type="button" class="secondary" data-step="1" ${d.offset+d.limit>=d.total?"disabled":""}>下一页</button>`:"";
    syncChecks();
    syncFilterPanel();
    el("trackData").hidden=false;
  }
  async function load(){
    const seq=++sequence;
    if(typeof TrackProfiles!=="undefined")TrackProfiles.init();
    el("trackError").hidden=true;
    el("view-monitor").setAttribute("aria-busy","true");
    try{
      const query={...filters};
      query.show_read=filters.show_read?1:0;
      if(query.period!=="day")query.date="";
      const data=await API.get("/api/tracking-dashboard?"+new URLSearchParams(query));
      if(seq!==sequence)return;
      if(data.offset&&data.offset>=data.total){filters.offset=0;return load()}
      render(data);
      if(data.show_read!==undefined)runSummary();
      else el("niRunSummary").textContent="重启网页服务后可使用增量统计和未读筛选。";
    }catch(e){
      if(seq!==sequence)return;
      el("trackData").hidden=true;
      el("trackError").textContent="新刊速览读取失败，请刷新重试。"+API.errorMessage(e);
      el("trackError").hidden=false;
    }finally{if(seq===sequence)el("view-monitor").removeAttribute("aria-busy")}
  }
  function cancelSearch(){
    if(searchTimer){clearTimeout(searchTimer);searchTimer=null}
  }
  function resetCombo(){
    cancelSearch();
    Object.assign(filters,{journal:"",q:"",scu:"",abstract:"",library:"",min_score:""});
    if(el("niSearch"))el("niSearch").value="";
    for(const id of ["niJournal","niScu","niAbstract","niLibrary","niMinScore"])if(el(id))el(id).value="";
  }
  function setProfile(id){
    stopReading();
    progress("");
    filters.profile_id=Number(id)||0;
    loadPrefs();
    filters.date="";
    filters.scope="relevant";
    filters.show_read=0;
    resetCombo();
    resetAdvanced();
    return load();
  }
  function resetAdvanced(){
    chosen.clear();
    notice();
    Object.assign(filters,{topic:"",rank:"",offset:0});
    if(el("trackTopic"))el("trackTopic").value="";
    if(el("trackRank"))el("trackRank").value="";
  }
  function clearFilters(){
    resetCombo();
    resetAdvanced();
    filters.publisher="";
    filters.show_read=0;
    savePrefs();
  }
  function restoreDefaults(){
    clearPrefs();
    filters.publisher=DEFAULTS.publisher;
    filters.basis=DEFAULTS.basis;
    filters.period=DEFAULTS.period;
    filters.sort=DEFAULTS.sort;
    filters.date="";
    filters.scope="relevant";
    filters.show_read=0;
    resetCombo();
    resetAdvanced();
  }
  function statValue(stats, keys){
    if(!stats)return null;
    for(const key of keys){
      if(Object.prototype.hasOwnProperty.call(stats,key)&&stats[key]!==null&&stats[key]!==undefined)return stats[key];
    }
    return null;
  }
  async function runSummary(){
    const box=el("niRunSummary");
    if(!box)return;
    try{
      const {items}=await API.get("/api/tracking-runs");
      const formal=(items||[]).find(t=>["light","deep","default","normal"].includes(t.mode)&&t.ended_at&&
        !(t.stats&&(t.stats.trial||t.stats.preview)));
      if(!formal){box.textContent="";return}
      const stats=formal.stats;
      const value=keys=>{const v=statValue(stats,keys);return v===null?"—":esc(v)};
      const fields=[
        ["抓取",["fetched","fetched_raw"]],
        ["批内重复",["batch_duplicates","cross_source_duplicates"]],
        ["库内重复",["db_duplicates","already_in_db"]],
        ["新增",["new_articles"]],
        ["新文评分",["new_article_scored"]],
        ["历史补评",["backlog_scored"]],
        ["历史重评",["historical_rescore","rescored_ok"]],
        ["合并少发请求",["merge_savings"]],
        ["延期",["score_deferred"]],
        ["主题评分",["profile_scored"]]
      ];
      if(stats?.local_priority_selected!=null){
        fields.push(["本地优先入选",["local_priority_selected"]],["参与向量匹配",["local_vector_selected"]]);
      }
      const when=esc(String(formal.started_at||"—").replace("T"," ").slice(0,16));
      box.innerHTML=`<b>最近正式运行</b> ${when} · `+
        fields.map(([label,keys])=>`${label} ${value(keys)}`).join(" · ");
    }catch{box.textContent="最近正式运行摘要读取失败。";}
  }
  async function runs(){
    const modes={default:"常规采集",light:"粗筛",deep:"深度运行",weekly:"周报"};
    const states={success:"成功",partial:"部分失败",failed:"失败",interrupted:"已中断",running:"运行中"};
    const time=v=>esc(String(v||"—").replace("T"," ").slice(0,16));
    try{
      const {items}=await API.get("/api/tracking-runs");
      el("trackRuns").innerHTML=items.length?`<table><thead><tr><th>开始时间</th><th>类型</th><th>触发方式</th><th>结果</th><th>结束时间</th></tr></thead>
        <tbody>${items.map(t=>`<tr><td>${time(t.started_at)}</td><td>${esc(modes[t.mode]||t.mode)}</td><td>${t.trigger==="schedule"?"定时":esc(t.trigger||"—")}</td><td>${esc(states[t.status]||t.status)}</td><td>${time(t.ended_at)}</td></tr>`).join("")}</tbody></table>`:"暂无运行记录";
    }catch{el("trackRuns").textContent="运行记录读取失败，请重新打开此页。"}
  }
  function init(){
    initZoteroDialog();
    el("candidateBatch").insertAdjacentHTML("afterbegin",'<button class="secondary" data-abs="fetch">补全摘要</button><button class="secondary" data-abs="translate">翻译摘要</button><button class="secondary" id="candidateReadBatch" data-read="">AI 统读</button>');
    el("candidateBatch").insertAdjacentHTML("beforeend",'<button class="secondary" data-export="doi">复制 DOI</button><button class="secondary" data-export="dialog">导出 / Zotero 文件</button>');
    el("candidateNotice").insertAdjacentHTML("afterend",`<div id="candidateProgress" hidden>
      <span id="candidateReadStatus" role="status"></span>
      <button class="link-btn" id="candidateReadStop">停止后续统读</button>
    </div>`);
    el("candidateReadStop").onclick=stopReading;
    el("candidateCheckAll").onchange=e=>{
      chosen.clear();
      if(e.target.checked)for(const row of currentItems)chosen.add(row.id);
      syncChecks();
    };
    el("trackItems").onchange=e=>{
      if(!e.target.matches("input[data-pick]"))return;
      const id=Number(e.target.dataset.pick);
      if(e.target.checked)chosen.add(id);else chosen.delete(id);
      syncChecks();
    };
    el("trackRun").onclick=()=>el("runChoice").showModal();
    el("runChoice").onclick=e=>{
      const mode=e.target.closest("[data-run]")?.dataset.run;
      if(!mode)return;
      el("runChoice").close();
      if(mode==="weekly"){showView("reports");Reports.genWeekly();return}
      showView("tasks");
      Tasks.trigger(mode==="deep"?"deep":"light",["trial","preview"].includes(mode)?mode:"normal");
    };
    el("view-monitor").onclick=async e=>{
      const b=e.target.closest("button");
      if(!b||b.closest("#trackProfiles"))return;
      if(b.dataset.abs)return abstracts(b.dataset.abs,b.dataset.id);
      if(b.dataset.export){
        if(typeof ExportDialog==="undefined")return;
        const ids=chosen.size?[...chosen]:currentItems.map(a=>a.id);
        if(!ids.length){notice("当前没有可导出的文献");return;}
        const fetchByIds=(list,opts)=>API.post("/api/articles/export",{ids:list,...opts});
        if(b.dataset.export==="doi"){
          ExportDialog.quickCopyDoi({label:`已选 ${ids.length} 篇`,fetchExport:opts=>fetchByIds(ids,opts)})
            .then(m=>notice(m)).catch(err=>notice(API.errorMessage(err),true));
        }else{
          ExportDialog.open({
            title:"导出新刊文献 · DOI 与 Zotero 格式",
            defaultScope:chosen.size?"selected":"page",
            scopes:[
              {id:"selected",label:"已勾选文献",count:chosen.size,fetchExport:opts=>fetchByIds([...chosen],opts)},
              {id:"page",label:"当前页全部文献",count:currentItems.length,fetchExport:opts=>fetchByIds(currentItems.map(a=>a.id),opts)},
            ],
          });
        }
        return;
      }
      if(b.hasAttribute("data-read"))return readPapers(b.dataset.read);
      if(b.dataset.candidate)return act(b.dataset.candidate,b.dataset.id);
      if(b.dataset.exploreSimilar){
        if(typeof Explorer!=="undefined"&&Explorer.openSimilar)Explorer.openSimilar(b.dataset.exploreSimilar);
        return;
      }
      if(b.id==="niMoreFiltersBtn"){
        moreFiltersOpen=!moreFiltersOpen;
        syncFilterPanel();
        return;
      }
      if(b.id==="niExitHistory"){
        if(historySnapshot){
          Object.assign(filters,historySnapshot,{offset:0});
          historySnapshot=null;
        }else{
          filters.scope="relevant";filters.period=prefs.period||DEFAULTS.period;filters.date="";filters.offset=0;
        }
        chosen.clear();notice();
        await load();return;
      }
      if(b.id==="niShowRead"){
        filters.show_read=filters.show_read?0:1;
        chosen.clear();notice();filters.offset=0;
        await load();return;
      }
      if(b.id==="niTodayUnread"){
        filters.basis="collected";filters.period="today";filters.date="";
        filters.scope="unread";filters.show_read=0;
        savePrefs();chosen.clear();notice();filters.offset=0;
        await load();return;
      }
      if(b.dataset.niEmpty){
        const choice=b.dataset.niEmpty;
        chosen.clear();notice();
        if(choice==="clear"){clearFilters();await load();return}
        if(choice==="all-time"){filters.period="all";filters.date="";savePrefs();}
        else filters.scope=choice;
        filters.offset=0;
        await load();return;
      }
      if(b.dataset.basis){
        if(!["published","collected"].includes(b.dataset.basis))return;
        filters.basis=b.dataset.basis;savePrefs();
        chosen.clear();notice();filters.offset=0;
        await load();return;
      }
      const {scope,period,facet,name,day,detail,step}=b.dataset;
      if(detail)return Detail.open(Number(detail));
      if(period||day){
        filters.offset=0;
        if(period==="day"){
          const date=el("trackDay").value||filters.date||lastToday;
          if(date){filters.period="day";filters.date=date}
          else{filters.period=prefs.period||DEFAULTS.period;filters.date=""}
        }else if(period){
          filters.period=period;filters.date="";savePrefs();
        }else{
          filters.period="day";filters.date=day;
        }
      }
      else if(scope)filters.scope=scope;
      else if(facet){
        if(facet==="rank"){
          const mapped=rankFilter(name);
          filters[mapped.key]=filters[mapped.key]===mapped.value?"":mapped.value;
        }else filters[facet]=filters[facet]===name?"":name;
      }
      else if(step)filters.offset+=Number(step)*filters.limit;
      else if(b.id==="trackReset"){resetAdvanced();filters.scope="relevant";filters.offset=0}
      else if(b.id==="niReset")restoreDefaults();
      else if(b.id==="niClearFilters")clearFilters();
      else if(b.id==="niHistory"){
        if(filters.scope==="saved"&&filters.period==="all"){
          if(historySnapshot){Object.assign(filters,historySnapshot,{offset:0});historySnapshot=null;}
          else{filters.scope="relevant";filters.period=DEFAULTS.period;filters.date="";filters.offset=0;}
        }else{
          historySnapshot={scope:filters.scope,period:filters.period,date:filters.date,show_read:filters.show_read};
          filters.scope="saved";filters.period="all";filters.date="";filters.offset=0;
        }
      }
      else if(b.id==="trackRefresh")Workspace.overview();
      else return;
      chosen.clear();
      notice();
      if(!step)filters.offset=0;
      await load();
      if(step)el("trackItems").scrollIntoView({block:"start"});
    };
    for(const [id,key] of [["trackTopic","topic"],["trackRank","rank"],["trackScope","scope"],
      ["niJournal","journal"],["niScu","scu"],["niAbstract","abstract"],
      ["niLibrary","library"],["niMinScore","min_score"]]){
      el(id).onchange=e=>{
        chosen.clear();notice();
        filters[key]=e.target.value;filters.offset=0;load();
      };
    }
    el("niPublisher").onchange=e=>{
      chosen.clear();notice();
      filters.publisher=e.target.value;savePrefs();filters.offset=0;load();
    };
    el("niSort").onchange=e=>{
      filters.sort=["score","newest","impact"].includes(e.target.value)?e.target.value:"score";
      savePrefs();chosen.clear();notice();filters.offset=0;load();
    };
    const search=el("niSearch");
    const applySearch=()=>{
      const value=search.value.trim();
      if(value===filters.q)return;
      chosen.clear();notice();
      filters.q=value;filters.offset=0;load();
    };
    search.oninput=()=>{
      cancelSearch();
      searchTimer=setTimeout(()=>{searchTimer=null;applySearch()},300);
    };
    search.onkeydown=e=>{
      if(e.isComposing||e.key!=="Enter")return;
      e.preventDefault();
      cancelSearch();
      applySearch();
    };
    el("trackDay").onchange=e=>{
      chosen.clear();notice();
      if(e.target.value){filters.period="day";filters.date=e.target.value}
      else if(filters.period==="day"){filters.period=prefs.period||DEFAULTS.period;filters.date=""}
      filters.offset=0;load();
    };
    loadPrefs();
  }
  return {init,load,runs,setProfile,openZoteroDialog,get profileId(){return filters.profile_id},wasRunning:false};
})();
