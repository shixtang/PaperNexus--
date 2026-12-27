/* api.js - 请求封装：Token 管理、JSON 请求、SSE 流式读取、工具函数 */
"use strict";

const API = {
  TOKEN_KEY: "dsh_api_token",

  token() {
    return localStorage.getItem(this.TOKEN_KEY) || "";
  },

  setToken(t) {
    localStorage.setItem(this.TOKEN_KEY, t || "");
  },

  headers(json = true) {
    const h = {};
    if (json) h["Content-Type"] = "application/json";
    const t = this.token();
    if (t) h["X-API-Token"] = t;
    return h;
  },

  errorMessage(error) {
    if (!error) return "未知错误";
    if (typeof error === "string") return error;
    return [error.message || error.code || "请求失败", error.recovery_action].filter(Boolean).join("；");
  },

  async response(url, options = {}) {
    const res = await fetch(url, options);
    if (!res.ok) {
      let msg = "HTTP " + res.status;
      try {
        const j = await res.json();
        if (j && (j.error || j.message)) msg = this.errorMessage(j.error || j.message);
      } catch (e) { /* 忽略非 JSON 错误体 */ }
      const err = new Error(msg);
      err.status = res.status;
      if (res.status === 401) {
        err.needToken = true;
        err.message = this.token()
          ? "服务端 Token 未通过：可能已在服务端变更，请到「设置 → 输入服务端 Token」重新连接"
          : "服务端已启用 Token：请到「设置 → 输入服务端 Token」填入后连接（本机使用可留空服务端 Token）";
      }
      throw err;
    }
    return res;
  },

  async json(url, options = {}) {
    return (await this.response(url, options)).json();
  },

  async blob(url, options = {}) {
    const target = new URL(url, location.origin);
    if (target.origin !== location.origin || !target.pathname.startsWith("/reports/") || target.search) {
      throw new Error("无效的报告地址，请刷新报告列表");
    }
    return (await this.response(target.href, {
      ...options, headers: this.headers(false), cache: "no-store", redirect: "error",
    })).blob();
  },

  get(url) {
    return this.json(url, { headers: this.headers(false) });
  },

  post(url, body) {
    return this.json(url, { method: "POST", headers: this.headers(), body: JSON.stringify(body || {}) });
  },

  del(url) {
    return this.json(url, { method: "DELETE", headers: this.headers(false) });
  },

  /**
   * POST 并消费 SSE 流。
   * 事件格式：data: {"delta": "..."} / {"error": "..."} / {"done": true}
   */
  async stream(url, body, { onDelta, onDone, onError, onContext } = {}) {
    let errored = false;
    try {
      const res = await fetch(url, {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(body || {}),
      });
      if (!res.ok) {
        let msg = "HTTP " + res.status;
        try {
          const j = await res.json();
          if (j && j.error) msg = j.error;
        } catch (e) { /* 忽略 */ }
        throw new Error(msg);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const raw = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          const line = raw.split("\n").find((l) => l.startsWith("data:"));
          if (!line) continue;
          let payload;
          try {
            payload = JSON.parse(line.slice(5).trim());
          } catch (e) {
            continue;
          }
          if (payload.error) {
            errored = true;
            if (onError) onError(payload.error);
            return;
          }
          if (payload.context && onContext) onContext(payload.context);
          if (payload.done) {
            if (onDone) onDone(payload);
            return;
          }
          if (payload.delta && onDelta) onDelta(payload.delta);
        }
      }
      if (onDone && !errored) onDone({});
    } catch (e) {
      if (onError) onError(e.message);
    }
  },

  esc(s) {
    return (s ?? "").toString().replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  },

  journalLine(p){
    const esc=API.esc;
    const badges=[];
    const zone=Number(p.cas_zone);
    const local=p.metric_source!=="cas2025";
    if([1,2,3,4].includes(zone)) badges.push(`<span class="xp-badge xp-z${zone}">中科院 ${zone}区</span>`);
    if(p.cas_top) badges.push('<span class="xp-badge xp-top">TOP</span>');
    if(/^Q[1-4]$/.test(p.jcr)) badges.push(`<span class="xp-badge xp-jcr">JCR ${esc(p.jcr)}</span>`);
    if(Number.isFinite(p.impact_factor)) badges.push(`<span class="xp-badge xp-if">IF ${esc(p.impact_factor)}</span>`);
    if((local || p.metric_override) && badges.length) badges.push('<span class="xp-meta">本地参考</span>');
    if(p.scu_grade) badges.unshift(`<span class="xp-badge xp-scu" title="四川大学 · ${esc(p.scu_field||"学科未注明")} · 目录第 ${Number(p.scu_page)} 页">川大 ${esc(p.scu_grade)}</span>`);
    const match={issn:"ISSN",name:"标准刊名",alias:"唯一别名",catalog:"期刊目录",local:"本地期刊表"}[p.journal_match];
    const label={incomplete:"期刊信息待补全",unlisted:"分区目录未匹配",conflict:"期刊身份待核实",
      not_applicable:"不适用期刊分区",unavailable:"分区数据未安装",loading:"分区数据加载中"}[p.journal_match]||"分区未匹配";
    const tip=esc([p.metric_source==="cas2025"?"2025 版 · 中科院大类分区及 Top · JCR 最佳分区与影响因子 · "+
      (p.metric_origin==="local_csv"?"本机分区表":"journal-rank-data"):
      p.metric_source==="local"?"本地期刊指标 "+String(p.metric_date||"").slice(0,10):"",
      p.metric_override?"本机修订 "+p.metric_override.map(k=>k==="cas_zone"?"中科院分区":"IF").join("、")+" "+String(p.metric_date||"").slice(0,10):"",
      p.scu_version?"川大分级 "+p.scu_version:"",match?"依据 "+match:"",
      p.journal_metadata_source==="openalex-doi"?"OpenAlex DOI 补全":"",
      [].concat(p.matched_issns||p.journal_issns||[]).join(" / ")].filter(Boolean).join(" · "));
    if(p.scu_conflict && badges.length)badges.push('<span class="xp-badge">川大分级待核实</span>');
    return '<div class="xp-publication"><strong>'+esc(p.journal||p.resolved_journal||"未提供刊名")+'</strong> '+
      '<span class="xp-badges" title="'+(tip||esc(label))+'">'+
      (badges.length?badges.join(""):'<span class="xp-badge">'+esc(label)+'</span>')+'</span></div>';
  },

  casZoneLabel(zone) {
    const value = Number(zone);
    return Number.isInteger(value) && value >= 1 && value <= 4 ? `${value}区` : "";
  },

  /**
   * 清洗学术文献标题中的 LaTeX 数学格式及特殊标记（如 APS 期刊中的 ${\mathrm{PbZrO}}_{3}$ 等）
   */
  cleanTitle(raw) {
    if (!raw) return "";
    let s = String(raw);
    // 1. 处理常见化学式/数学 LaTeX：${\mathrm{PbZrO}}_{3}$ -> PbZrO₃
    // 剥离 ${\mathrm{...}} -> ...
    s = s.replace(/\$\s*\{\s*\\mathrm\{([^}]+)\}\s*\}\s*(\^|\_)?(\{?[^}$]*\}?)?\s*\$/g, (m, chem, subsup, val) => {
      let cleanVal = (val || "").replace(/[{}]/g, "");
      return chem + cleanVal;
    });
    // 剥离普通的 $\mathrm{...}$ 或 $...$
    s = s.replace(/\$\s*\\mathrm\{([^}]+)\}\s*\$/g, "$1");
    s = s.replace(/\$([^\$]+)\$/g, (m, inner) => {
      return inner.replace(/\\mathrm\{([^}]+)\}/g, "$1").replace(/[{}]/g, "");
    });
    // 移除剩余裸露的 \mathrm{...}、\mathit{...}、\mathbf{...}
    s = s.replace(/\\math[a-z]+\{([^}]+)\}/g, "$1");
    // 移除多余的花括号
    s = s.replace(/_\{([^}]+)\}/g, "$1").replace(/\^\{([^}]+)\}/g, "$1");
    // 压缩多余空格
    return s.replace(/\s+/g, " ").trim();
  },
};
