"use strict";
const $ = id => document.getElementById(id);
const esc = s => String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const icons = {
 home:"M3 10 12 3l9 7v11h-7v-7h-4v7H3z",find:"M20 20l-5-5 M17 10A7 7 0 1 1 3 10a7 7 0 1 1 14 0",
 books:"M3 4h4v16H3z M10 4v16 M14 5l4-1 4 15-4 1z",
 folder:"M2 6q0-2 2-2h6l2 3h8q2 0 2 2v10H2z",pulse:"M2 12h5l3-8 4 16 3-8h5",
 gear:"M3 6h5m4 0h9M3 18h10m4 0h4M8 3h4v6H8zM13 15h4v6h-4z",
 menu:"M3 4h18v16H3zM9 4v16",plus:"M12 4v16M4 12h16",arrow:"M4 12h16m-6-6 6 6-6 6",
 star:"M12 3l3 6 6 1-4.5 4.5L18 21l-6-3-6 3 1.5-6.5L3 10l6-1z",close:"M5 5l14 14M5 19 19 5",
 spark:"M10 4q0 9 8 9-8 0-8 9 0-9-8-9 8 0 8-9M19 2v6m-3-3h6",clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l4 2",
 pin:"M9 4h9l-1 7 3 4H7l3-4zM13 15v6",back:"M20 12H4m6-6-6 6 6 6"
};
const ico = k => '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+icons[k]+'"/></svg>';
const btn = (act,label,cls="",title="")=>`<button class="${cls}" data-act="${act}" ${title?'title="'+title+'" aria-label="'+title+'"':''}>${label}</button>`;
const papers=window.samplePapers;
const nav=["科研首页","文献发现","我的文献","研究专题","学术动态","设置与管理"];
const modes=["一句话找文献","关键词","相似论文","综合调研"];
const tabs=["文献列表","AI 统读","AI 调研","引文网络"];
const key="daily-studio-preview-v1";
let state;
try {state=JSON.parse(localStorage.getItem(key))} catch {}
state ||= {page:0,current:0,saved:[0,1,4],topics:[
 {name:"MOF 与 AI 智能体",ids:papers.map((_,i)=>i),pin:true},
 ...["吸附","力场","模拟"].map((t,i)=>({name:["气体吸附与分离","MOF 力场优化","分子模拟与筛选"][i],ids:papers.flatMap((p,j)=>p.topic===t?[j]:[])}))
],library:{name:"我的文献"},collapsed:false};
const mobile=()=>innerWidth<=900;
function save(){try{localStorage.setItem(key,JSON.stringify(state))}catch{}}
const topic=()=>state.page===2?state.library:state.topics[state.current];
const ids=()=>state.page===2?state.saved:topic().ids;
function historyList(q=""){
 $("history").innerHTML=state.topics.map((t,i)=>({t,i})).filter(({t})=>t.name.toLowerCase().includes(q.toLowerCase()))
 .sort((a,b)=>Number(!!b.t.pin)-Number(!!a.t.pin)).map(({t,i})=>`<div class="hist ${state.page===1&&state.current===i?'on':''}">${btn('topic:'+i,esc(t.name),'clip')}${btn('pin:'+i,t.pin?ico('pin'):t.ids.length,'count',t.pin?'取消置顶':'置顶')}</div>`).join("")||'<small>没有匹配的探索</small>';
}
function rail(){
 document.body.classList.toggle("thin",state.collapsed);
 $("rail").innerHTML=`<div class="brand"><svg viewBox="0 0 32 32" aria-hidden="true"><path fill="#00866d" d="M3 5a3 3 0 0 1 3-3h12l8 8v17a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3z"/><path fill="#86edd1" d="M18 2v6a2 2 0 0 0 2 2h6z"/><path fill="none" stroke="white" stroke-width="2" d="m9 21 7-7 10 8"/><circle fill="white" cx="9" cy="21" r="2.5"/><circle fill="white" cx="16" cy="14" r="2.5"/><circle fill="#8956d9" stroke="white" stroke-width="1.6" cx="26" cy="22" r="4.5"/></svg><b>PaperNexus</b></div>
 ${btn("new",ico("plus")+"<span>新建探索</span>","primary wide","新建探索")}
 <nav>${nav.slice(0,5).map((n,i)=>btn("nav:"+i,ico(["home","find","books","folder","pulse"][i])+"<span>"+n+"</span>",state.page===i?"on":"",n)).join("")}</nav>
 <section class="recent"><div class="line"><small>最近探索</small>${btn("search",ico("find"),"","搜索探索")}</div><input hidden id="hq" placeholder="搜索探索" aria-label="搜索探索"><div id="history"></div></section>
 <footer>${btn("nav:5",ico("gear")+"<span>设置与管理</span>",state.page===5?"on":"","设置与管理")}</footer>`;
 historyList();$("hq").oninput=e=>historyList(e.target.value);
 $("bar").innerHTML=btn("toggle",ico("menu"),"","切换侧栏")+nav[state.page]+'<span class="preview">交互预览 · 示例数据</span>';
}
function lattice(){
 let edges="",nodes="";
 for(let i=0;i<8;i++)for(let j=0;j<5;j++){
 const x=42+i*51+(j%2)*25,y=12+j*45+Math.sin(i*1.4)*13;
 for(const [k,l] of [[i+1,j],[i,j+1],[i+(j%2?1:-1),j+1]]){
 if(k<0||k>7||l>4)continue;
 edges+=`<path d="M${x} ${y}L${42+k*51+(l%2)*25} ${12+l*45+Math.sin(k*1.4)*13}"/>`;
 }
 nodes+=`<circle cx="${x}" cy="${y}" r="${(i+j)%3?3:8}" fill="${(i+j)%3?'#73a99b':i%2?'#175e57':'#c57844'}"/>`;
 }
 return '<svg class="art" viewBox="0 0 450 210" aria-hidden="true"><g stroke="#77aa9b" stroke-width="1.3" fill="none">'+edges+'</g>'+nodes+'</svg>';
}
function journal(p){return `<div class="journal">${esc(p.journal)} ${p.rank?'<em>JCR '+p.rank+'</em>':''}<small>${p.year}</small></div>`}
const star=i=>btn("star:"+i,ico("star"),state.saved.includes(i)?"gold":"",state.saved.includes(i)?"从我的文献移除":"保存到我的文献");
function home(){
 const t=topic();
 $("page").innerHTML=`<div class="home"><section class="hero">${lattice()}<div><small>继续上次探索</small><h1>${esc(t.name)}</h1>
 <p>${t.ids.length} 篇文献　·　${t.ids.filter(i=>papers[i].abstract).length} 篇有摘要　·　${t.ids.filter(i=>state.saved.includes(i)).length} 篇已收藏</p>
 ${btn("topic:"+state.current,"继续阅读 "+ico("arrow"),"primary")}${btn("new","新建探索","outline")}</div></section>
 <div class="columns"><section><div class="line"><h2>今日精选</h2>${btn("nav:1","进入文献发现 "+ico("arrow"),"link")}</div>
 ${papers.slice(0,5).map((p,i)=>`<article class="pick">${btn("open:"+i,journal(p)+'<strong>'+esc(p.zh)+'</strong><small>'+esc(p.title)+'</small>',"body")}${star(i)}</article>`).join("")}</section>
 <section><h2>研究进度</h2>${state.topics.slice(0,4).map((t,i)=>{let n=t.ids.filter(id=>state.saved.includes(id)).length;return btn("topic:"+i,`<b>${esc(t.name)}</b><small>${t.ids.length} 篇文献 · 已收藏 ${n} 篇</small><progress max="${t.ids.length||1}" value="${n}"></progress>`,"progress")}).join("")}
 <div class="line status"><h3>采集与追踪</h3>${btn("nav:4",ico("arrow"),"","查看学术动态")}</div><p>订阅源 31 个　·　定时采集关闭</p>${btn("collect","模拟采集","outline")}</section></div></div>`;
}
function matches(){
 const t=topic(),q=(t.q||"").trim().toLowerCase();
 return ids().filter(i=>{const p=papers[i];return (!q||[p.title,p.zh,p.journal,p.abstract,p.summary].join(" ").toLowerCase().includes(q))&&(!t.rank||p.rank===t.rank)&&(!t.abs||p.abstract)&&(!t.saved||state.saved.includes(i))&&(!t.min||p.score>=8)});
}
function workspace(){
 const t=topic(); t.tab??=0;
 $("page").innerHTML=`<section class="work"><div class="line heading"><h1>${esc(t.name)}</h1>${btn("new",ico("plus")+"新建探索","outline")}</div>
 <div class="tabs">${tabs.map((n,i)=>btn("tab:"+i,n,t.tab===i?"active":"")).join("")}</div>
 <div class="filters"><label>${ico("find")}<input id="q" type="search" placeholder="搜索标题、期刊、摘要" aria-label="搜索文献" value="${esc(t.q)}"></label>
 <select id="rank" aria-label="期刊分区"><option value="">全部分区</option><option value="Q1">JCR Q1</option><option value="Q2">JCR Q2</option></select>
 ${[["abs","有摘要"],["saved","已收藏"],["min","检索分 ≥ 8"]].filter(([k])=>state.page!==2||k!=="saved").map(([k,v])=>btn("filter:"+k,v,t[k]?"on":"outline")).join("")}${btn("clear","重置","link")}<small id="total"></small></div>
 <div class="split"><section id="list"></section><section id="detail"></section></div></section>`;
 $("rank").value=t.rank||"";
 $("q").oninput=e=>{t.q=e.target.value;resetScroll();results()};
 $("rank").onchange=e=>{t.rank=e.target.value;resetScroll();results()};
 results();
}
function resetScroll(){topic().tops={};topic().detailTop=0}
function results(){
 const t=topic(),list=matches(),shown=t.tab===1?list.filter(i=>papers[i].abstract):list;
 t.tops??={};
 if(!shown.includes(t.active)){t.active=shown[0];t.detailTop=0}
 $("total").textContent=shown.length+" 篇";
 const intro=t.tab===1?`按摘要统读 · 跳过 ${list.length-shown.length} 篇缺摘要文献`:t.tab===2?"按研究方向归纳 · 点击论文核对依据":t.tab===3?"示例引文关系 · 箭头指向被引论文":"";
 const row=i=>{const p=papers[i];return `<article class="row ${t.active===i?'selected':''}">${btn("paper:"+i,journal(p)+
 '<strong>'+esc(t.tab?p.zh:p.title)+'</strong>'+(t.tab===0?'<span class="zh">'+esc(p.zh)+'</span>':t.tab===3?'<p>引用 → '+esc(papers[(i+1)%papers.length].zh)+'</p>':'<p>'+esc(p.summary||"暂无摘要")+'</p>')+
 '<small>检索分 '+p.score+'　·　'+p.topic+'　·　'+(p.abstract?"有摘要":"缺摘要")+'</small>',"body")}${star(i)}</article>`};
 $("list").innerHTML=(intro?'<div class="intro">'+intro+'</div>':'')+(shown.length?(t.tab===2?[...new Set(shown.map(i=>papers[i].topic))].map(k=>'<h3>'+k+'</h3>'+shown.filter(i=>papers[i].topic===k).map(row).join("")).join(""):shown.map(row).join("")):'<div class="empty">没有符合条件的文献<br>'+btn("clear","清除筛选","link")+'</div>');
 $("list").scrollTop=t.tops[t.tab]||0;
 $("list").onscroll=e=>{if(e.target.clientHeight){t.tops[t.tab]=e.target.scrollTop;save()}};
 detail();save();
}
function detail(){
 const t=topic(),p=papers[t.active],el=$("detail");
 el.innerHTML=p?`<div class="line">${btn("back",ico("back")+"列表","back")}<small>文献详情</small>${star(t.active)}</div>
 <h2>${esc(p.zh)}</h2><p>${esc(p.title)}</p>${journal(p)}
 ${p.abstract?`<div class="summary"><b>${ico("spark")} AI 速览</b><p>${esc(p.summary)}</p></div><h3>研究方法</h3><p>${esc(p.method)}</p><h3>主要发现</h3><p>${esc(p.result)}</p><h3>原文摘要</h3><p lang="en">${esc(p.abstract)}</p>`:'<p>暂无原文摘要，已跳过 AI 速览。</p>'}`:"";
 el.scrollTop=t.detailTop||0;
 el.onscroll=()=>{if(el.clientHeight){t.detailTop=el.scrollTop;save()}};
}

function extras(){
 const lines=state.page===3?state.topics.map((t,i)=>btn("topic:"+i,esc(t.name)+" · "+t.ids.length+" 篇 "+ico("arrow"),"progress")).join(""):state.page===4?
 '<h3>每日追踪</h3><p>31 个订阅源 · 1 篇引文追踪 · 暂无关注作者</p>'+btn("collect","模拟采集","primary"):
 '<h3>预览环境</h3><p>使用本地示例，不连接模型、Zotero 或正式数据库。收藏、阅读位置和探索记录保存在当前浏览器。</p>'+btn("toggle",ico("menu")+"切换侧栏","outline");
 $("page").innerHTML='<div class="home"><h1>'+nav[state.page]+'</h1>'+lines+'</div>';
}
function render(){
 document.body.classList.remove("drawer","reading");
 rail();
 if(state.page===0)home();else if(state.page<3)workspace();else extras();
 save();
}
function create(mode=0){
 const d=$("modal"),value=$("query")?.value||"";
 d.innerHTML=`<form><div class="line"><h2>新建探索</h2>${btn("close",ico("close"),"","关闭")}</div>
 <div class="tabs">${modes.map((n,i)=>btn("mode:"+i,n,i===mode?"active":"")).join("")}</div>
 <p>仅匹配本地示例，四种入口均不发送网络请求。</p>
 <textarea required id="query" maxlength="140" placeholder="${["例如，寻找用智能体自动模拟 MOF 的论文","输入关键词，如 adsorption","输入示例论文标题，如 SimMOF","输入研究主题，如 MOF 力场"][mode]}">${esc(value)}</textarea>
 <p id="hint"></p><button class="primary">预览检索 ${ico("arrow")}</button></form>`;
 d.querySelectorAll("[data-act]").forEach(b=>b.type="button");
 d.querySelector("form").onsubmit=e=>{
 e.preventDefault();const name=$("query").value.trim(),q=name.toLowerCase();
 if(!q)return;
 const terms=(q.match(/[a-z0-9-]+/g)||[]).filter(s=>s.length>2&&!["mof","for","the","and"].includes(s));
 const tags=["力场","模拟","智能体","吸附","分离","筛选"].filter(s=>q.includes(s));
 const scores=papers.map((p,i)=>{const str=[p.title,p.zh,p.summary,p.journal,p.topic].join(" ").toLowerCase();
 return {i,n:str.includes(q)?100:[...tags,...terms].filter(k=>str.includes(k)).length}});
 let matches=scores.filter(x=>x.n).sort((a,b)=>b.n-a.n).map(x=>x.i);
 if(mode===2&&matches.length){const first=matches[0];matches=papers.flatMap((p,i)=>i!==first&&p.topic===papers[first].topic?[i]:[])}
 if(!matches.length){$("hint").textContent="示例库无匹配，请试试 SimMOF、吸附或力场。";return}
 state.current=state.topics.push({name,ids:matches,mode})-1;state.page=1;d.close();render();
 };
 if(!d.open)d.showModal();$("query").focus();
}
let timer;
function notify(msg){$("toast").textContent=msg;clearTimeout(timer);timer=setTimeout(()=>$("toast").textContent="",2600)}
document.addEventListener("click",e=>{
 const b=e.target.closest("[data-act]");if(!b)return;
 const [a,k]=b.dataset.act.split(":"),i=Number(k),t=topic();
 switch(a){
 case "toggle":if(mobile())document.body.classList.toggle("drawer");else{state.collapsed=!state.collapsed;rail();save()}return;
 case "search":$("hq").hidden=!$("hq").hidden;$("hq").value="";historyList();$("hq").focus();return;
 case "pin":state.topics[i].pin=!state.topics[i].pin;historyList($("hq").value);save();return;
 case "nav":state.page=i;break;
 case "topic":state.current=i;state.page=1;break;
 case "open":state.page=1;state.current=0;Object.assign(topic(),{tab:0,q:"",rank:"",saved:false,min:false,abs:false,active:i});resetScroll();render();document.body.classList.add("reading");$("list").querySelector(".selected")?.scrollIntoView({block:"nearest"});return;
 case "new":create();return;
 case "mode":create(i);return;
 case "close":$("modal").close();return;
 case "tab":t.tab=i;break;
 case "filter":t[k]=!t[k];resetScroll();break;
 case "clear":Object.assign(t,{q:"",rank:"",saved:false,min:false,abs:false});resetScroll();break;
 case "paper":t.active=i;t.detailTop=0;document.body.classList.add("reading");results();return;
 case "back":document.body.classList.remove("reading");results();return;
 case "star":{
 const has=state.saved.includes(i);state.saved=has?state.saved.filter(j=>j!==i):[...state.saved,i];
 notify(has?"已移出示例收藏":"已保存到我的文献");
 if(state.page===0)home();else{results();if(!papers[t.active])document.body.classList.remove("reading")}save();return;
 }
 case "collect":notify("模拟采集完成，未请求真实订阅源");return;
 }
 render();
});
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!$("modal").open)document.body.classList.remove("drawer","reading")});
render();
