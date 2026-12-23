"use strict";
const InterestDraft = (() => {
  const clean = s => s.trim().replace(/\s+/g," ").toLowerCase();
  function mount(host,model){
    const root=document.createElement("section");
    root.className="card interest-assistant";
    host.replaceChildren(root);
    root.innerHTML=`<h3>AI 研究方向助手</h3>
      <p class="small">用中文描述研究兴趣。生成成功后，勾选的方向和对应分组会替换下方两份草稿，可撤销。保存配置后生效。</p>
      <div class="ia-log" role="log" aria-label="方向讨论"></div>
      <div class="ia-options"></div>
      <button type="button" class="secondary ia-undo" hidden>撤销替换</button>
      <textarea rows="3" maxlength="1500" aria-label="描述研究兴趣" placeholder="例如，关注 MOF 吸附力场的优化，重点比较模拟与实验的一致性，排除纯合成研究。"></textarea>
      <div class="ia-controls"><button type="button" class="secondary ia-reset">重新开始</button><button type="button" class="ia-send">生成研究方向</button></div>
      <p class="small">点击生成时，将对话、上轮候选和下方研究方向发给已保存的模型 <b></b>，可能产生费用。不会发送文献库或自动保存。</p>
      <div class="ia-status" role="status"></div>`;
    const q=s=>root.querySelector(s);
    const box=q("textarea"),log=q(".ia-log"),out=q(".ia-options"),send=q(".ia-send"),status=q(".ia-status");
    q("p b").textContent=model||"（尚未配置）";
    const field=()=>document.getElementById("s_topics");
    const lines=()=>field().value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
    let history=[],previous=[];
    const undo=q(".ia-undo");
    const groups=()=>document.getElementById("s_tgroups");
    const snapshot=()=>[field().value,groups().value];
    const unchanged=values=>values && snapshot().every((v,i)=>v===values[i]);
    let original=null,applied=null;
    function replace(values){
      [field(),groups()].forEach((el,i)=>{
        el.value=values[i];
        el.dispatchEvent(new Event("input",{bubbles:true}));
      });
    }
    undo.onclick=()=>{
      replace(original);
      original=applied=null;
      undo.hidden=true;
      out.replaceChildren();
      status.textContent="已恢复替换前的研究方向和分组。";
    };
    function draw(items,before){
      if(!items.length){out.replaceChildren();return}
      out.innerHTML=`<strong>研究方向与标签 · ${items.length} 条</strong>`+items.map((t,i)=>
        `<label><input type="checkbox" value="${i}" checked><span><b>${API.esc(t.zh)}</b><br><span lang="en">${API.esc(t.en)}</span><br><small>${API.esc(t.group)} · ${API.esc(t.keywords.join(", "))}</small></span></label>`
      ).join("")+`<button type="button" class="ia-add" hidden>用勾选项替换手动修改的方向与分组</button>`;
      const apply=q(".ia-add");
      function update(expected){
        const checked=[...out.querySelectorAll("input:checked")];
        out.querySelectorAll("input").forEach(c=>c.disabled=checked.length===1&&c.checked);
        if(!unchanged(expected)){
          apply.hidden=false;
          status.textContent="检测到手动修改，已保留当前草稿。";
          return;
        }
        const selected=checked.map(c=>items[Number(c.value)]);
        const byGroup=new Map();
        for(const t of selected){
          if(!byGroup.has(t.group))byGroup.set(t.group,new Map());
          const words=byGroup.get(t.group);
          for(const k of t.keywords)if(!words.has(clean(k)))words.set(clean(k),k);
        }
        if(!original||!unchanged(applied))original=snapshot();
        replace([selected.map(t=>t.en).join("\n"),
          [...byGroup].map(([name,words])=>name+": "+[...words.values()].join(", ")).join("\n")]);
        applied=snapshot();
        undo.hidden=false;
        apply.hidden=true;
        status.textContent=`已替换为 ${selected.length} 条方向、${byGroup.size} 个分组。保存配置后生效。`;
      }
      out.onchange=()=>update(applied);
      apply.onclick=()=>update(snapshot());
      update(before);
    }
    async function ask(){
      const request=box.value.trim(),before=snapshot();
      if(!request||send.disabled){box.focus();return}
      undo.disabled=send.disabled=box.disabled=q(".ia-reset").disabled=true;
      out.inert=true;
      status.textContent="正在生成研究方向…";
      try{
        const res=await API.post("/api/interest-draft",{request,current:lines(),previous,history});
        if(!root.isConnected)return;
        const user=document.createElement("p"),answer=document.createElement("p");
        user.textContent=request;answer.textContent=res.reply;
        log.append(user,answer);
        log.scrollTop=log.scrollHeight;
        history=[...history,"用户："+request,"助手："+res.reply].slice(-6);
        if(res.topics.length)previous=res.topics.map(t=>t.en);
        status.textContent="";
        draw(res.topics,before);
        box.value="";box.placeholder="继续调整，例如，只保留与乙烷和乙烯分离相关的三个方向。";
        send.textContent="继续调整";
      }catch(e){
        status.textContent=e.message||"生成失败，请重试。";
      }finally{
        undo.disabled=send.disabled=box.disabled=q(".ia-reset").disabled=false;
        out.inert=false;
      }
    }
    send.onclick=ask;
    box.onkeydown=e=>{if(e.key==="Enter"&&(e.ctrlKey||e.metaKey)&&!e.isComposing){e.preventDefault();ask()}};
    q(".ia-reset").onclick=()=>{mount(host,model);host.querySelector("textarea").focus()};
  }
  return {mount};
})();
