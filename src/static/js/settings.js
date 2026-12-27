/* settings.js - 设置视图：在线编辑写回 config.yaml（保留注释） */
"use strict";

const Settings = {
  fieldRow(label, inner) {
    return `<div class="field"><label>${API.esc(label)}</label>${inner}</div>`;
  },

  render(c) {
    const f = c.fetcher || {};
    const out = c.output || {};
    const sched = c.scheduler || {};
    const zot = c.zotero || {};
    const track = c.tracking || {};
    const llm = c.llm || {};
    const known = llm.providers || {};
    const knownNames = Object.keys(known);
    const dg = c.digest || {};
    const labels = {mlip:"机器学习势",ai_materials:"AI 材料",dft:"DFT",llm_science:"大模型科学应用",top_chemistry:"化学重点期刊",other:"其他"};
    const tGroups = c.topic_groups || [];
    const tGroupsText = tGroups.map((g) => `${g.name}: ${(g.keywords || []).join(", ")}`).join("\n");

    // 脏字段基准：记录本次加载时各字段的值，save() 只提交有变化的部分，
    // 避免旧页面上一次无关的保存把其他窗口/手改过的配置覆盖回去（丢失更新）。
    this._loaded = {
      "llm.provider": llm.provider || "",
      "llm.base_url": llm.base_url || "",
      "llm.model": llm.model || "",
      "relevance_threshold": Number(c.relevance_threshold ?? 4),
      "research_topics": (c.research_topics || []),
      "fetcher.use_browser": !!f.use_browser,
      "fetcher.max_articles_per_journal": Number(f.max_articles_per_journal ?? 100),
      "fetcher.date_filter_days": Number(f.date_filter_days ?? 3),
      "processing.max_score_articles_per_run": Number((c.processing || {}).max_score_articles_per_run ?? 100),
      "output.email_enabled": !!out.email_enabled,
      "output.email_recipients": (out.email_recipients || []),
      "output.email_smtp_server": out.email_smtp_server || "",
      "output.email_smtp_port": Number(out.email_smtp_port ?? 465),
      "output.email_username": out.email_username || "",
      "output.feishu_enabled": !!out.feishu_enabled,
      "output.feishu_webhook": "",  // 已存 webhook 不回显，基准即表单空值
      "scheduler.run_time": sched.run_time || "08:00",
      "scheduler.timezone": sched.timezone || "UTC",
      "scheduler.weekly_day": Number(sched.weekly_day ?? 6),
      "scheduler.weekly_time": sched.weekly_time || "18:00",
      "web.enable_weekly_scheduler": !!c.web?.enable_weekly_scheduler,
      "web.protect_read": !!(c.web && c.web.protect_read),
      "web.enable_scheduler": !!(c.web && c.web.enable_scheduler),
      "zotero.enabled": !!zot.enabled,
      "zotero.user_id": zot.user_id || "",
      "zotero.collection": zot.collection || "",
      "zotero.include_note": !!zot.include_note,
      "zotero.attach_oa_pdf": !!zot.attach_oa_pdf,
      "tracking.enabled": !!track.enabled,
      "tracking.citation_check_days": Number(track.citation_check_days ?? 3),
      "tracking.author_check_days": Number(track.author_check_days ?? 3),
      "digest.categories": dg.categories !== false,
      // 快照与保存走同一个解析函数，保证未编辑时逐字相等（不触发提交）
      "topic_groups": this.parseTopicGroups(tGroupsText).groups,
    };

    // 提供方下拉：当前值 + 常见默认项 + 已保存的提供方；"✏️ 新建"入口保留自定义命名
    const providerNames = [...new Set([llm.provider, "deepseek", "qwen", ...knownNames].filter(Boolean))];
    const providerOptions = providerNames.map((name) =>
      `<option value="${API.esc(name)}"${name === llm.provider ? " selected" : ""}>${API.esc(name)}${known[name] ? "" : "（未配置）"}</option>`
    ).join("");
    const currentModel = llm.model || "";

    return `
      <div class="card model-config"><h3>模型服务</h3>
        <div class="model-live"><span>当前生效</span><strong>${API.esc(llm.provider || "未设置")} · ${API.esc(currentModel || "未指定模型")}</strong></div>
        <div id="modelPending" role="status" hidden></div>
        ${this.fieldRow("提供方", `<select id="s_provider" onchange="Settings.onProviderChange()">${providerOptions}
            <option value="__custom__">＋ 新建提供方…</option></select>
          <input id="s_provider_custom" oninput="Settings.connectionEdited()" style="display:none;" placeholder="输入新提供方名，如 siliconflow" />`)}
        ${this.fieldRow("Base URL", `<input id="s_baseurl" value="${API.esc(llm.base_url || "")}" placeholder="https://api.deepseek.com 等任意 OpenAI 兼容地址" oninput="Settings.connectionEdited()" />`)}
        ${this.fieldRow("API Key", `<input id="s_apikey" type="password" placeholder="${llm.api_key_set ? "已配置（" + API.esc(llm.api_key_masked) + "），留空保持不变" : "未配置，请输入"}" oninput="Settings.connectionEdited()" />`)}
        ${this.fieldRow("使用模型", `<select id="s_model" onchange="Settings.onModelSelectChange()">
            ${currentModel
              ? `<option value="${API.esc(currentModel)}" selected>${API.esc(currentModel)}</option>`
              : `<option value="" selected>请选择模型</option>`}
            <option value="__custom__">手动输入模型 ID…</option></select>
          <input id="s_model_custom" oninput="Settings.modelStatus()" style="display:none;" placeholder="输入模型 ID" />
          <button type="button" class="secondary small-btn" onclick="Settings.fetchModels()">刷新模型</button>`)}
        <div id="modelCatalog" class="small" role="status"></div>
        <div class="row model-test">
          <button type="button" class="secondary" onclick="Settings.testLLM()">测试所选模型</button>
          <span id="llmTestMsg" class="small" role="status">发送一次简短对话，可能产生费用。</span>
        </div>
        <p class="small">刷新只读取模型列表。接口不提供列表时可手动输入模型 ID。保存后，后续评分、翻译和 AI 研究方向等任务使用新配置。</p>
      </div>
      <div class="card"><h3>相关性过滤</h3>
        ${this.fieldRow("阈值（0-10）", `<input id="s_threshold" type="number" min="0" max="10" step="0.5" value="${API.esc(c.relevance_threshold ?? 4)}" />`)}
        ${this.fieldRow("研究方向（每行一个）", `<textarea id="s_topics" rows="4">${API.esc((c.research_topics || []).join("\n"))}</textarea>`)}
      </div>
      <div class="card"><h3>日报如何选文</h3>
        <p class="small">从候选文献中选出每日精选${dg.daily_limit?"，每天最多 "+API.esc(dg.daily_limit)+" 篇":""}。这里不改变采集范围或原始相关性评分。</p>
        ${this.fieldRow("领域偏好", `<label class="small"><input id="s_digest_cat" type="checkbox" ${dg.categories !== false ? "checked" : ""} ${dg.category_limits_configured && dg.categories !== false ? "disabled" : ""} /> 按内置领域加分并分配名额</label>`)}
        <p class="small">开启时，综合分由相关性 55%、新鲜度 25%、领域 15% 和期刊 5% 构成。关闭后，各领域加分相同，不限制各类篇数。</p>
        ${dg.categories !== false && dg.limits ? `<details class="daily-quota"><summary>查看当前领域名额</summary>
          <p>候选充足时先满足各类优先名额，再按综合分补齐，每类不超过上限。</p>
          <table><thead><tr><th>内置领域</th><th>优先名额</th><th>上限</th></tr></thead><tbody>
          ${Object.entries(dg.limits).map(([k,v])=>`<tr><td>${API.esc(labels[k]||k)}</td><td>${Number(v.min)}</td><td>${Number(v.max)}</td></tr>`).join("")}</tbody></table></details>`:""}
        ${dg.category_limits_configured ? '<p class="small">当前配置文件已指定配额。关闭领域偏好前，需先移除 digest.daily 下的 category_limits 或 quotas。</p>' : ""}
      </div>
      <div class="card"><h3>文献标签与分组</h3>
        ${this.fieldRow("子方向分组（每行：名称: 关键词1, 关键词2）", `<textarea id="s_tgroups" rows="4" placeholder="催化 / 反应机理: catalysis, photocatalysis">${API.esc(tGroupsText)}</textarea>`)}
        <p class="small" style="margin:0 0 8px;">AI 会随研究方向生成分组。标题或摘要命中任一关键词时，使用首个匹配的分组作为标签，未命中归入「其他」。留空使用内置分组，不影响相关性评分。</p>
      </div>
      <div class="card"><h3>抓取</h3>
        ${this.fieldRow("浏览器渲染", `<label class="small"><input id="s_browser" type="checkbox" ${f.use_browser ? "checked" : ""} /> 启用</label>`)}
        ${this.fieldRow("每刊上限（篇）", `<input id="s_maxart" type="number" min="1" value="${API.esc(f.max_articles_per_journal ?? 100)}" />`)}
        ${this.fieldRow("日期过滤（天）", `<input id="s_datedays" type="number" min="0" value="${API.esc(f.date_filter_days ?? 3)}" />`)}
        ${this.fieldRow("每轮评分预算（篇）", `<input id="s_scorebudget" type="number" min="1" max="5000" title="每轮任务最多评分的文章数；没评完的积压会在后续轮次继续处理，调大可加快清空速度" value="${API.esc((c.processing || {}).max_score_articles_per_run ?? 100)}" />`)}
        <p class="small" style="margin:0 0 8px;">评分预算=每轮任务最多评多少篇（默认 100）。每天新进文章多时，积压会按这个额度逐轮消化；调大可当轮清空，模型调用量相应增加。</p>
      </div>
      <div class="card"><h3>推送</h3>
        ${this.fieldRow("邮件", `<label class="small"><input id="s_email" type="checkbox" ${out.email_enabled ? "checked" : ""} /> 启用</label>`)}
        ${this.fieldRow("SMTP 服务器", `<input id="s_smtp_server" value="${API.esc(out.email_smtp_server || "")}" placeholder="smtp.163.com" />`)}
        ${this.fieldRow("SMTP 端口", `<input id="s_smtp_port" type="number" min="1" max="65535" value="${API.esc(out.email_smtp_port ?? 465)}" />`)}
        ${this.fieldRow("发件账号", `<input id="s_smtp_user" value="${API.esc(out.email_username || "")}" placeholder="you@163.com" />`)}
        ${this.fieldRow("授权码", `<input id="s_smtp_pass" type="password" placeholder="${out.email_password_set ? "已配置（" + API.esc(out.email_password_masked) + "），留空保持不变" : "邮箱服务商处获取的 SMTP 授权码"}" />
          <label class="small" style="margin-left:8px;"><input id="s_smtp_pass_clear" type="checkbox" /> 清除</label>`)}
        ${this.fieldRow("收件人（逗号分隔）", `<input id="s_recipients" value="${API.esc((out.email_recipients || []).join(", "))}" placeholder="a@x.com, b@y.com" />`)}
        ${this.fieldRow("飞书", `<label class="small"><input id="s_feishu" type="checkbox" ${out.feishu_enabled ? "checked" : ""} /> 启用</label>`)}
        ${this.fieldRow("飞书 Webhook", `<input id="s_webhook" placeholder="${out.feishu_webhook_set ? "已配置，留空保持不变" : "启用飞书后填写"}" />`)}
        <p class="small" style="margin:10px 0 0;">授权码是邮箱服务商生成的 SMTP 专用密码（非登录密码），只保存在本机 config.yaml，不回显明文；勾选「清除」并保存可移除。</p>
      </div>
      <div class="card"><h3>Zotero</h3>
        ${this.fieldRow("推送开关", `<label class="small"><input id="s_zot_on" type="checkbox" ${zot.enabled ? "checked" : ""} /> 启用推送</label>`)}
        ${this.fieldRow("User ID", `<input id="s_zot_uid" value="${API.esc(zot.user_id || "")}" placeholder="留空自动解析" />`)}
        ${this.fieldRow("API Key", `<input id="s_zot_key" type="password" placeholder="${zot.api_key_set ? "已配置，留空保持不变" : "zotero.org/settings/keys 申请"}" />`)}
        ${this.fieldRow("目标 Collection", `<input id="s_zot_coll" value="${API.esc(zot.collection || "")}" placeholder="collection key（可用测试连接查看）" />`)}
        ${this.fieldRow("附带笔记", `<label class="small"><input id="s_zot_note" type="checkbox" ${zot.include_note ? "checked" : ""} /> 推送时附阅读笔记与AI速记</label>`)}
        ${this.fieldRow("OA PDF 附件", `<label class="small"><input id="s_zot_pdf" type="checkbox" ${zot.attach_oa_pdf ? "checked" : ""} /> 尝试挂 OA PDF（PDF 存 Zotero，不存本地）</label>`)}
        <div class="row" style="margin-top:12px;">
          <button class="secondary" onclick="Settings.testZotero()">测试连接</button>
          <span id="zotTestMsg" class="small"></span>
        </div>
      </div>
      <div class="card"><h3>追踪</h3>
        ${this.fieldRow("引文/作者追踪", `<label class="small"><input id="s_track_on" type="checkbox" ${track.enabled ? "checked" : ""} /> 启用（随每日任务自动执行）</label>`)}
        ${this.fieldRow("引用检查间隔（天）", `<input id="s_track_cit" type="number" min="1" value="${API.esc(track.citation_check_days ?? 3)}" />`)}
        ${this.fieldRow("作者检查间隔（天）", `<input id="s_track_au" type="number" min="1" value="${API.esc(track.author_check_days ?? 3)}" />`)}
      </div>
      <div class="card"><h3>连接（已有 Token）</h3>
        ${this.fieldRow("输入服务端 Token", `<input id="s_connect_token" type="password" placeholder="服务端已配置 Token 时，在此连接本浏览器" />
          <button type="button" class="secondary" onclick="Settings.connectToken()">连接</button>
          <span id="connectTokenMsg" class="small"></span>`)}
        <p class="small" style="margin:8px 0 0;">新浏览器 / 清空缓存后：粘贴服务端 Token 点「连接」即可继续操作，无需改服务端配置。</p>
      </div>
      <div class="card"><h3>OpenAlex（可选）</h3>
        ${this.fieldRow("OpenAlex API Key", `<input id="s_oa_key" type="password" value="" oninput="Settings.oaKeyStatus()" placeholder="${c.openalex.api_key_set ? "已配置 " + API.esc(c.openalex.api_key_masked) + "（留空保持不变）" : "列表查询消耗额度，无 key 时很小；openalex.org 永久免费申请"}" />
          <button type="button" id="s_oa_credits_btn" class="secondary small-btn" onclick="Settings.oaCredits()">查询剩余额度</button>`)}
        <div id="oaCreditsMsg" class="small" role="status"></div>
        <p class="small" style="margin:8px 0 0;"><span id="oaKeyStatus">${c.openalex?.api_key_set ? "当前使用已保存的 Key" : "尚未配置 Key"}</span>。保存后立即生效（采集/追踪/摘要补全共用）。未配置 key 时也能用，只是额度很小容易 429。</p>
      </div>
      <div class="card"><h3>Elsevier 摘要 API（可选）</h3>
        ${this.fieldRow("API Key", `<input id="s_els_key" type="password" value="" placeholder="${c.elsevier?.api_key_set ? "已配置 " + API.esc(c.elsevier.api_key_masked) + "（留空保持不变）" : "仅用于补 Elsevier 论文摘要，留空则跳过"}" />
          <label class="small" style="margin-left:8px;"><input id="s_els_key_clear" type="checkbox" /> 清除</label>`)}
        ${this.fieldRow("机构 Token", `<input id="s_els_inst" type="password" value="" placeholder="${c.elsevier?.inst_token_set ? "已配置 " + API.esc(c.elsevier.inst_token_masked) + "（留空保持不变）" : "没有就留空"}" />
          <label class="small" style="margin-left:8px;"><input id="s_els_inst_clear" type="checkbox" /> 清除</label>`)}
        <p class="small" style="margin:8px 0 0;">仅用于补 Elsevier（ScienceDirect / Scopus）论文摘要，不下载全文；留空则自动跳过。也可用环境变量 ELSEVIER_API_KEY / ELSEVIER_INST_TOKEN。</p>
      </div>
      <div class="card"><h3>屏蔽名单 <span class="small muted" id="blCount"></span></h3>
        <p class="small muted" style="margin:0 0 8px;">清理低分删除的文章会记录在此，抓取时不再回流入库。误删的可在下方解除屏蔽。</p>
        <div id="blockListBox" class="small"></div>
      </div>
      <div class="card"><h3>调度</h3>
        ${this.fieldRow("定时调度", `<label class="small"><input id="s_sched_enable" type="checkbox" ${(c.web && c.web.enable_scheduler) ? "checked" : ""} /> 启用后，服务运行期间每天在下方时间自动执行采集评分（默认关闭；错过当次不补跑）</label>`)}
        ${this.fieldRow("每日运行时间", `<input id="s_runtime" value="${API.esc(sched.run_time || "08:00")}" placeholder="08:00" />`)}
        ${this.fieldRow("每周报告", `<label class="small"><input id="s_weekly_enable" type="checkbox" ${c.web?.enable_weekly_scheduler ? "checked" : ""} /> 每周生成本周报告，仅保存报告，不自动推送</label>`)}
        ${this.fieldRow("周报生成时间", `<select id="s_weekly_day" aria-label="周报生成日">${["一","二","三","四","五","六","日"].map((d,i)=>`<option value="${i}" ${Number(sched.weekly_day ?? 6)===i?"selected":""}>周${d}</option>`).join("")}</select>
          <input type="time" id="s_weekly_time" aria-label="周报生成时间" value="${API.esc(sched.weekly_time || "18:00")}" />`)}
        ${this.fieldRow("调度时区", `<input id="s_timezone" value="${API.esc(sched.timezone || "UTC")}" placeholder="例如 Asia/Shanghai" />`)}
      </div>
      <div class="card"><h3>服务访问</h3>
        ${this.fieldRow("启用 API Token（可选）", `<input id="s_token" type="password" value="" placeholder="${c.web.api_token_set ? "已配置（留空保持不变）" : "本机自用可留空；需要时填写并保存"}" />
          ${c.web.api_token_set ? '<button type="button" class="secondary small-btn" onclick="Settings.clearToken()">清除 Token</button>' : ""}`)}
        ${this.fieldRow("保护读取", `<label class="small"><input id="s_protect" type="checkbox" ${c.web.protect_read ? "checked" : ""} /> 开启后 GET 接口也需 Token（默认关闭，仅本机使用无需打开）</label>`)}
        <p class="small" style="margin:8px 0 0;">默认不启用 Token，写操作可直接用。若把服务暴露到局域网/公网，建议填写 Token 并保存，浏览器会自动记住。配置文件：<span class="mono">${API.esc(c.config_path)}</span></p>
      </div>
    `;
  },

  /** 读取当前表单里的提供方名（下拉或"新建"输入框） */
  getProvider() {
    const sel = document.getElementById("s_provider");
    if (!sel) return "";
    if (sel.value === "__custom__") {
      return (document.getElementById("s_provider_custom")?.value ?? "").trim();
    }
    return (sel.value || "").trim();
  },

  /** 读取当前表单里的模型名（下拉或"手动输入"框） */
  getModelValue() {
    const sel = document.getElementById("s_model");
    if (!sel) return "";
    if (sel.value === "__custom__") {
      return (document.getElementById("s_model_custom")?.value ?? "").trim();
    }
    return (sel.value || "").trim();
  },

  onProviderChange() {
    // 切换提供方（下拉）：回填该提供方已保存的 base_url / model；选"新建"时显示名称输入框
    const sel = document.getElementById("s_provider");
    if (!sel) return;
    const customEl = document.getElementById("s_provider_custom");
    if (sel.value === "__custom__") {
      if (customEl) { customEl.style.display = ""; customEl.focus(); }
      this._fillProviderFields("");  // 新提供方：清空待填
    } else {
      if (customEl) customEl.style.display = "none";
      this._fillProviderFields(sel.value);
    }
    const selModel = document.getElementById("s_model");
    delete selModel.dataset.loaded;
    delete selModel.dataset.request;
    document.getElementById("modelCatalog").textContent = "";
    this.maybeAutoFetchModels();
  },

  modelStatus() {
    const pending = document.getElementById("modelPending");
    const saved = this.cached?.llm;
    if (!pending || !saved) return;
    const provider = this.getProvider(), model = this.getModelValue();
    pending.hidden = provider === saved.provider && model === saved.model &&
      document.getElementById("s_baseurl").value.trim() === saved.base_url &&
      !document.getElementById("s_apikey").value.trim();
    pending.textContent = pending.hidden ? "" : `待保存 · ${provider || "请填写提供方"} · ${model || "请选择模型"}`;
    document.getElementById("llmTestMsg").modelRequest = null;
    document.getElementById("llmTestMsg").textContent = "发送一次简短对话，可能产生费用。";
  },

  connectionEdited() {
    const sel = document.getElementById("s_model");
    delete sel.dataset.request;
    delete sel.dataset.loaded;
    if (sel.value !== "__custom__") this._setModelOptions(this.getModelValue());
    document.getElementById("modelCatalog").textContent = "连接已修改，点击「刷新模型」读取新列表。";
    this.modelStatus();
  },

  maybeAutoFetchModels() {
    const sel = document.getElementById("s_model");
    if (!sel || sel.dataset.loaded || sel.dataset.request) return;
    const known = this.cached?.llm?.providers?.[this.getProvider()];
    if (known?.api_key_set && known.base_url && known.base_url === document.getElementById("s_baseurl").value.trim()
        && !document.getElementById("s_apikey").value) this.fetchModels(true);
  },

  onModelSelectChange() {
    const sel = document.getElementById("s_model");
    const customEl = document.getElementById("s_model_custom");
    if (!sel || !customEl) return;
    if (sel.value === "__custom__") { customEl.style.display = ""; customEl.focus(); }
    else customEl.style.display = "none";
    this.modelStatus();
  },

  _setModelOptions(current, models = []) {
    const sel = document.getElementById("s_model");
    const options = [...new Set([current, ...models].filter(Boolean))];
    sel.replaceChildren(...options.map(m => new Option(m, m)));
    if (!current) sel.prepend(new Option("请选择模型", ""));
    sel.add(new Option("手动输入模型 ID…", "__custom__"));
    sel.value = current || "";
    document.getElementById("s_model_custom").style.display = "none";
  },

  _fillProviderFields(name) {
    const known = this.cached && this.cached.llm && this.cached.llm.providers
      ? this.cached.llm.providers[name] : null;
    const baseUrlEl = document.getElementById("s_baseurl");
    const keyEl = document.getElementById("s_apikey");
    if (!baseUrlEl || !keyEl) return;
    document.getElementById("s_model_custom").value = "";
    if (known) {
      baseUrlEl.value = known.base_url || "";
      this._setModelOptions(known.model || "");
      keyEl.value = "";
      keyEl.placeholder = known.api_key_set ? "该提供方已配置 key，留空保持不变" : "未配置，请输入";
    } else {
      baseUrlEl.value = "";
      this._setModelOptions("");
      keyEl.value = "";
      keyEl.placeholder = "未配置，请输入";
    }
    this.modelStatus();
  },

  async testLLM() {
    const msgEl = document.getElementById("llmTestMsg");
    const provider = this.getProvider(), model = this.getModelValue();
    const base_url = document.getElementById("s_baseurl").value.trim();
    const api_key = document.getElementById("s_apikey").value.trim();
    if (!provider || !model || !base_url) {
      msgEl.textContent = "请先填写提供方、Base URL 和模型 ID。"; return;
    }
    if (!api_key && this.cached?.llm?.providers?.[provider]?.base_url !== base_url) {
      msgEl.textContent = "新地址请填写对应的 API Key。"; return;
    }
    const request = Symbol();
    msgEl.modelRequest = request;
    msgEl.textContent = "正在测试 " + model + "…";
    try {
      const data = await API.post("/api/llm/test", {provider, base_url, model, api_key});
      if (msgEl.modelRequest !== request) return;
      if (data.ok) {
        msgEl.innerHTML = `<span class="ok">✓ ${API.esc(model)} 连接正常 · ${data.latency_ms}ms · 模型回复「${API.esc(data.reply || "(空)")}」</span>`;
      } else {
        msgEl.innerHTML = `<span class="err">✗ ${API.esc(data.error || "测试失败")}</span>`;
      }
    } catch (e) {
      if (msgEl.modelRequest !== request) return;
      msgEl.innerHTML = `<span class="err">✗ 测试失败: ${API.esc(e.message)}</span>`;
    }
  },

  async fetchModels(auto = false) {
    const sel = document.getElementById("s_model");
    const msg = document.getElementById("modelCatalog");
    const provider = this.getProvider(), base_url = document.getElementById("s_baseurl").value.trim();
    const api_key = document.getElementById("s_apikey").value.trim();
    if (!provider || !base_url) { msg.textContent = "请先填写提供方和 Base URL。"; return; }
    if (!api_key && this.cached?.llm?.providers?.[provider]?.base_url !== base_url) {
      msg.textContent = "新地址请填写对应的 API Key。"; return;
    }
    const id = String(this._catalogSeq = (this._catalogSeq || 0) + 1);
    sel.dataset.request = id;
    const active = () => sel.isConnected && sel.dataset.request === id;
    msg.textContent = auto ? "正在读取服务商模型列表…" : "正在刷新模型列表…";
    try {
      const data = await API.post("/api/llm/models", {provider, base_url, api_key});
      if (!active()) return;
      if (!data.ok) throw new Error(data.error || "获取失败");
      const models = data.models || [];
      const manual = sel.value === "__custom__";
      const current = this.getModelValue();
      this._setModelOptions(manual ? "" : current, models);
      if (manual) {
        sel.value = "__custom__";
        document.getElementById("s_model_custom").style.display = "";
      }
      sel.dataset.loaded = "1";
      msg.textContent = `服务商返回 ${models.length} 个模型` +
        (current && !models.includes(current) ? "。当前 ID 未列出，已保留，请测试后使用。" : "。");
    } catch (e) {
      if (active()) msg.textContent = "列表读取失败，已保留当前选择，可手动输入模型 ID。" + e.message;
    } finally {
      if (sel.dataset.request === id) delete sel.dataset.request;
    }
  },

  async testZotero() {
    const msgEl = document.getElementById("zotTestMsg");
    const val = (id) => (document.getElementById(id)?.value ?? "").trim();
    msgEl.textContent = "测试中...";
    try {
      // 带上表单里未保存的 key/uid，与 LLM 测试一致（先测后存）
      const data = await API.post("/api/zotero/test", {
        api_key: val("s_zot_key"),
        user_id: val("s_zot_uid"),
      });
      if (data.ok) {
        const names = (data.collections || []).slice(0, 8).map((c) => `${c.name}(${c.key})`).join("，");
        msgEl.innerHTML = `<span class="ok">✓ ${API.esc(data.username)}（${API.esc(String(data.user_id))}）</span>` +
          (names ? `<div class="small muted">Collections：${API.esc(names)}</div>` : "");
      } else {
        msgEl.innerHTML = `<span class="err">✗ ${API.esc(data.error || "失败")}</span>`;
      }
    } catch (e) {
      msgEl.innerHTML = `<span class="err">✗ ${API.esc(e.message)}</span>`;
    }
  },

  async reseedMetrics() {
    if (!confirm("用内置种子覆盖期刊指标？会丢失手工修改的影响因子与分区。")) return;
    const msgEl = document.getElementById("jcrMsg");
    try {
      const data = await API.post("/api/journal-metrics/reseed", {});
      if (!data.ok) throw new Error(data.error || "失败");
      msgEl.innerHTML = `<span class="ok">已重置 ${data.updated} 条内置指标</span>`;
    } catch (e) {
      msgEl.innerHTML = `<span class="err">${API.esc(e.message)}</span>`;
    }
  },

  async loadBlocklist() {
    const box = document.getElementById("blockListBox");
    if (!box) return;
    try {
      const data = await API.get("/api/blocklist");
      const items = data.items || [];
      document.getElementById("blCount").textContent = items.length ? `(${items.length})` : "";
      if (!items.length) {
        box.innerHTML = '<span class="muted">暂无屏蔽记录。</span>';
        return;
      }
      const shown = items.slice(0, 50).map((b) => `
        <div class="row" style="justify-content:space-between; margin:2px 0;">
          <span class="mono small">${API.esc((b.title || b.doi || b.url || "?").slice(0, 60))}</span>
          <button class="secondary small-btn" onclick="Settings.unblock(${b.id})">解除</button>
        </div>`).join("");
      // Collapsed by default: the list regularly grows to hundreds of entries.
      box.innerHTML = `
        <details>
          <summary class="small" style="cursor:pointer;">展开查看前 ${Math.min(50, items.length)} 条${items.length > 50 ? `（其余 ${items.length - 50} 条略）` : ""}</summary>
          <div style="max-height:320px; overflow:auto; margin-top:6px;">${shown}</div>
        </details>`;
    } catch (e) {
      box.innerHTML = `<span class="err">${API.esc(e.message)}</span>`;
    }
  },

  oaKeyStatus() {
    this._oaCreditsSeq = (this._oaCreditsSeq || 0) + 1;
    this._oaCreditsBusy = false;
    const button = document.getElementById("s_oa_credits_btn");
    if (button) button.disabled = false;
    const msg = document.getElementById("oaCreditsMsg");
    if (msg) msg.textContent = "";
    const input = document.getElementById("s_oa_key");
    const status = document.getElementById("oaKeyStatus");
    if (!input || !status) return;
    const hasSaved = !!this.cached?.openalex?.api_key_set;
    const legacy = input.value.trim() && !this.cached?.openalex?.temporary_credits_query;
    if (button) button.textContent = legacy ? "保存 Key 并查询" : "查询剩余额度";
    if (legacy) {
      status.textContent = "当前服务需先保存 Key。此按钮只保存 OpenAlex Key，其他设置不变";
    } else if (input.value.trim()) {
      status.textContent = "新输入的 Key 尚未保存（查询仅临时使用）";
    } else if (hasSaved) {
      status.textContent = "当前使用已保存的 Key";
    } else {
      status.textContent = "尚未配置 Key";
    }
  },

  async oaCredits() {
    const msg = document.getElementById("oaCreditsMsg");
    const input = document.getElementById("s_oa_key");
    if (!msg || !input || this._oaCreditsBusy) return;
    const typedKey = input.value.trim();
    const hasSaved = !!this.cached?.openalex?.api_key_set;
    if (!typedKey && !hasSaved) {
      this.oaKeyStatus();
      msg.textContent = "请先输入 OpenAlex API Key。";
      return;
    }
    const legacy = typedKey && !this.cached?.openalex?.temporary_credits_query;
    if (legacy && !confirm("当前服务不支持临时查询。确定保存此 OpenAlex Key 并查询额度？其他设置不会保存。")) return;
    const seq = (this._oaCreditsSeq = (this._oaCreditsSeq || 0) + 1);
    const btn = document.getElementById("s_oa_credits_btn");
    this._oaCreditsBusy = true;
    if (btn) btn.disabled = true;
    msg.textContent = legacy ? "正在保存 OpenAlex Key…" : typedKey ? "临时查询中…" : "使用已保存的 Key 查询中…";
    try {
      if (legacy) {
        const saved = await API.post("/api/settings", {"openalex.api_key": typedKey});
        if (seq !== this._oaCreditsSeq || !msg.isConnected) return;
        if (!saved.ok) throw new Error(API.errorMessage(saved.error || "保存失败"));
        this.cached.openalex.api_key_set = true;
        input.value = "";
        input.placeholder = "已配置（留空保持不变）";
        document.getElementById("oaKeyStatus").textContent = "OpenAlex Key 已保存";
        if (btn) btn.textContent = "查询剩余额度";
        msg.textContent = "已保存，正在查询额度…";
      }
      const d = typedKey && !legacy
        ? await API.post("/api/openalex/credits", { api_key: typedKey })
        : await API.get("/api/openalex/credits");
      if (seq !== this._oaCreditsSeq || !msg.isConnected) return;
      if (!d || d.ok === false) throw new Error(API.errorMessage((d && d.error) || "查询失败"));
      const parts = [];
      if (d.credits_remaining !== null && d.credits_remaining !== undefined) {
        const limit = d.credits_limit !== null && d.credits_limit !== undefined
          ? ` / ${d.credits_limit}` : "";
        let text = `剩余 ${d.credits_remaining}${limit} credits`;
        if (Number(d.resets_in_seconds) > 0) {
          text += `（约 ${Math.ceil(Number(d.resets_in_seconds) / 60)} 分钟后重置）`;
        }
        parts.push(text);
      }
      if (d.balance_usd !== null && d.balance_usd !== undefined) {
        const balance = Number(d.balance_usd);
        parts.push(`余额 $${Number.isFinite(balance) ? balance.toFixed(2) : d.balance_usd}`);
      }
      let text = parts.length ? parts.join("，") : "查询成功";
      if (typedKey && !legacy) {
        text += "（临时查询，保存后用于采集）";
      } else {
        text += "（使用已保存的 Key）";
      }
      msg.textContent = text;
    } catch (e) {
      if (seq !== this._oaCreditsSeq || !msg.isConnected) return;
      msg.textContent = "查询失败：" + API.errorMessage(e);
    } finally {
      if (seq === this._oaCreditsSeq) {
        this._oaCreditsBusy = false;
        if (btn) btn.disabled = false;
      }
    }
  },

  async unblock(id) {
    try {
      await API.del("/api/blocklist/" + id);
      this.loadBlocklist();
    } catch (e) { alert("解除失败: " + e.message); }
  },

  async clearToken() {
    if (!confirm("确定清除网页 API Token 吗？清除后所有写操作将不再需要 Token（直到重新设置）。")) return;
    const msgEl = document.getElementById("settingsMsg");
    try {
      const data = await API.post("/api/settings", { "web.api_token_clear": true });
      if (data.ok) {
        msgEl.innerHTML = '<span class="ok">已清除 API Token（立即生效）</span>';
        API.setToken("");
        await this.load();
      } else {
        msgEl.innerHTML = `<span class="err">${API.esc(data.error || "清除失败")}</span>`;
      }
    } catch (e) {
      msgEl.innerHTML = `<span class="err">清除失败: ${API.esc(e.message)}</span>`;
    }
  },

  /** 公开接口：把已有 Token 写入本浏览器（服务端已配 Token、本机无 Token 时用） */
  async connectToken() {
    const msgEl = document.getElementById("connectTokenMsg");
    const token = (document.getElementById("s_connect_token")?.value || "").trim();
    if (!token) {
      msgEl.innerHTML = '<span class="err">请填写 Token</span>';
      return;
    }
    msgEl.textContent = "验证中...";
    try {
      const res = await fetch("/api/auth/token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || "验证失败");
      API.setToken(token);
      msgEl.innerHTML = '<span class="ok">✓ 已连接，本浏览器将自动携带该 Token</span>';
      if (typeof this.load === "function") await this.load();
    } catch (e) {
      msgEl.innerHTML = `<span class="err">${API.esc(e.message)}</span>`;
    }
  },

  async journalStatus() {
    const box=document.getElementById("journalDataStatus");
    if(!box)return;
    clearTimeout(this.journalTimer);
    const seq=this.journalSeq=(this.journalSeq||0)+1;
    try{
      const data=await API.get("/api/journal-metrics/data");
      if(seq!==this.journalSeq)return;
      const {cas,scu}=data;
      const source=x=>x.invalid?"本机文件无效":({local:"本机", "built-in":"随包内置",missing:"未安装"})[x.origin];
      const line=cas.count?"中科院 "+cas.version+" 版 · "+cas.count+" 条 · JCR "+cas.jcr+" 条 · IF "+cas.impact+" 条":"分区数据未安装";
      const status=data.running?(data.running==="check"?"正在检查数据源…":"正在获取或校验数据…"):[data.message,data.error].filter(Boolean).join(" ");
      box.innerHTML="<p>"+API.esc(line+"（"+source(cas)+(cas.invalid&&cas.count?"，已回退内置数据":"")+"）")+
        "</p><p>"+API.esc("川大分级 "+(scu.version||"")+" · "+scu.count+" 条（"+source(scu)+"）")+
        '</p><p class="'+(data.error?"err":"small")+'">'+API.esc(status)+"</p>";
      const actions=document.getElementById("journalDataActions");
      actions.querySelectorAll("button").forEach(b=>{b.disabled=Boolean(data.readonly||data.running);});
      actions.onclick=e=>{
        const op=e.target.closest("[data-journal-operation]")?.dataset.journalOperation;
        if(!op)return;
        if(op==="import"){document.getElementById("journalDataFile").click();return;}
        this.changeJournalData(op==="check"?"check":"download",op);
      };
      document.getElementById("journalDataFile").onchange=e=>{
        const file=e.target.files?.[0];
        e.target.value="";
        if(file)this.changeJournalData("import",/\.json$/i.test(file.name)?"scu":"cas",file);
      };
      if(data.running)this.journalTimer=setTimeout(()=>this.journalStatus(),1200);
    }catch(e){if(seq===this.journalSeq)box.textContent="读取期刊指标失败，"+e.message;}
  },

  async changeJournalData(action,kind,file) {
    const box=document.getElementById("journalDataStatus");
    if(file&&(!/\.(csv|json)$/i.test(file.name)||file.size>12*1024*1024)){
      box.textContent="请选择不超过 12 MB 的 CSV 或 JSON 文件。";return;
    }
    if(action!=="check"&&!confirm("校验通过后将替换本机"+(kind==="cas"?"分区表":"川大分级")+"，继续吗？"))return;
    try{
      const payload={action,kind};
      if(file)payload.content=await file.text();
      await API.post("/api/journal-metrics/data",payload);
      await this.journalStatus();
    }catch(e){box.textContent="操作失败，"+e.message;}
  },

  async load() {
    try {
      this._oaCreditsSeq = (this._oaCreditsSeq || 0) + 1;
      this._oaCreditsBusy = false;
      const c = await API.get("/api/settings");
      this.cached = c;
      document.getElementById("settingsContent").innerHTML = this.render(c);
      if (!document.getElementById("s_model")?.closest("#trackConfig")) this.maybeAutoFetchModels();
      this.loadBlocklist();
      this.journalStatus();
    } catch (e) {
      document.getElementById("settingsContent").innerHTML =
        `<span class="err">设置读取失败: ${API.esc(e.message)}</span>`;
    }
  },

  /** 解析子方向分组 textarea：每行「名称: 关键词1, 关键词2」，返回 {groups} 或 {error} */
  parseTopicGroups(text) {
    const groups = [];
    for (const line of String(text || "").split("\n")) {
      const t = line.trim();
      if (!t) continue;
      const m = t.match(/^(.+?)[:=：](.*)$/);
      const name = m ? m[1].trim() : "";
      const keywords = m ? m[2].split(/[,，]/).map((s) => s.trim()).filter(Boolean) : [];
      if (!name) return { error: `分组行「${t}」缺少名称（格式：名称: 关键词1, 关键词2）` };
      if (!keywords.length) return { error: `分组「${name}」至少需要一个关键词（逗号分隔）` };
      groups.push({ name, keywords });
    }
    return { groups };
  },

  async save() {
    const msgEl = document.getElementById("settingsMsg");
    msgEl.innerText = "保存中...";
    const val = (id) => document.getElementById(id)?.value ?? "";
    const chk = (id) => document.getElementById(id)?.checked ?? false;
    // 提供方名与后端同规则校验：空名/非法名会被后端 400，这里提前拦截给出明确提示
    const provider = this.getProvider();
    if (!provider) {
      msgEl.innerHTML = '<span class="err">提供方名不能为空：请填写「新建提供方」名称或从下拉框选择</span>';
      return;
    }
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(provider)) {
      msgEl.innerHTML = '<span class="err">提供方名只能包含字母、数字、下划线、短横线（1-32 位）</span>';
      return;
    }
    // 子方向分组：逐行校验，非法行直接拦截（服务端也会 400）
    if (this._loaded && (provider !== this._loaded["llm.provider"] || this.getModelValue() !== this._loaded["llm.model"] ||
        val("s_baseurl").trim() !== this._loaded["llm.base_url"] || val("s_apikey").trim())) {
      if (!this.getModelValue() || !val("s_baseurl").trim()) {
        msgEl.textContent = "请填写 Base URL 并选择或输入模型 ID。";
        return;
      }
      if (!val("s_apikey").trim() && this.cached?.llm?.providers?.[provider]?.base_url !== val("s_baseurl").trim()) {
        msgEl.textContent = "新地址请填写对应的 API Key。";
        return;
      }
    }
    const parsedGroups = this.parseTopicGroups(val("s_tgroups"));
    if (parsedGroups.error) {
      msgEl.innerHTML = `<span class="err">${API.esc(parsedGroups.error)}</span>`;
      return;
    }
    const candidate = {
      "llm.provider": provider,
      "llm.base_url": val("s_baseurl").trim(),
      "llm.model": this.getModelValue(),
      "relevance_threshold": parseFloat(val("s_threshold")) || 0,
      "research_topics": val("s_topics").split("\n").map((s) => s.trim()).filter(Boolean),
      "digest.categories": chk("s_digest_cat"),
      "topic_groups": parsedGroups.groups,
      "fetcher.use_browser": chk("s_browser"),
      "fetcher.max_articles_per_journal": parseInt(val("s_maxart")) || 100,
      "fetcher.date_filter_days": parseInt(val("s_datedays")) || 0,
      "processing.max_score_articles_per_run": parseInt(val("s_scorebudget")) || 100,
      "output.email_enabled": chk("s_email"),
      "output.email_recipients": val("s_recipients").split(",").map((s) => s.trim()).filter(Boolean),
      "output.feishu_enabled": chk("s_feishu"),
      "output.feishu_webhook": val("s_webhook").trim(),
      "scheduler.run_time": val("s_runtime").trim(),
      "scheduler.timezone": val("s_timezone").trim(),
      "scheduler.weekly_day": Number(val("s_weekly_day") || "6"),
      "scheduler.weekly_time": val("s_weekly_time") || "18:00",
      "web.enable_weekly_scheduler": chk("s_weekly_enable"),
    };
    // SMTP：服务器/账号已填写才提交；授权码留空 = 不修改，勾选「清除」= 显式移除
    const smtpServer = val("s_smtp_server").trim();
    if (smtpServer) candidate["output.email_smtp_server"] = smtpServer;
    const smtpPort = parseInt(val("s_smtp_port"));
    if (smtpPort) candidate["output.email_smtp_port"] = smtpPort;
    const smtpUser = val("s_smtp_user").trim();
    if (smtpUser) candidate["output.email_username"] = smtpUser;
    const smtpPass = val("s_smtp_pass").trim();
    if (chk("s_smtp_pass_clear")) candidate["output.email_password_clear"] = true;
    else if (smtpPass) candidate["output.email_password"] = smtpPass;
    // Token 留空 = 不修改；输入新值则提交，并同步写入浏览器，之后写操作自动带上
    const newToken = val("s_token").trim();
    if (newToken) candidate["web.api_token"] = newToken;
    candidate["web.protect_read"] = chk("s_protect");
    candidate["web.enable_scheduler"] = chk("s_sched_enable");
    candidate["zotero.enabled"] = chk("s_zot_on");
    candidate["zotero.user_id"] = val("s_zot_uid").trim();
    const zotKey = val("s_zot_key").trim();
    if (zotKey) candidate["zotero.api_key"] = zotKey;
    candidate["zotero.collection"] = val("s_zot_coll").trim();
    candidate["zotero.include_note"] = chk("s_zot_note");
    candidate["zotero.attach_oa_pdf"] = chk("s_zot_pdf");
    const oaKey = val("s_oa_key").trim();
    if (oaKey) candidate["openalex.api_key"] = oaKey;
    const elsKey = val("s_els_key").trim();
    if (chk("s_els_key_clear")) candidate["elsevier.api_key_clear"] = true;
    else if (elsKey) candidate["elsevier.api_key"] = elsKey;
    const elsInst = val("s_els_inst").trim();
    if (chk("s_els_inst_clear")) candidate["elsevier.inst_token_clear"] = true;
    else if (elsInst) candidate["elsevier.inst_token"] = elsInst;
    candidate["tracking.enabled"] = chk("s_track_on");
    candidate["tracking.citation_check_days"] = parseInt(val("s_track_cit")) || 3;
    candidate["tracking.author_check_days"] = parseInt(val("s_track_au")) || 3;

    // 脏字段过滤：只提交与本次加载快照不同的字段（丢失更新防护）。
    // 无快照（如测试直接调用）时保持旧行为：全量提交。
    const apiKey = val("s_apikey").trim();
    let payload = candidate;
    const loaded = this._loaded;
    if (loaded) {
      payload = {};
      for (const [k, v] of Object.entries(candidate)) {
        if (!(k in loaded) || JSON.stringify(v) !== JSON.stringify(loaded[k])) payload[k] = v;
      }
      if ("llm.provider" in payload) {
        payload["llm.base_url"] = candidate["llm.base_url"];
        payload["llm.model"] = candidate["llm.model"];
      }
      if ("research_topics" in payload && payload["research_topics"].length === 0
          && loaded["research_topics"].length > 0
          && !confirm("研究方向将被清空，相关性评分会失去参照。确定保存吗？")) {
        msgEl.innerText = "已取消保存。";
        return;
      }
    }
    // 密钥类字段：留空 = 保持不变，不参与 diff，填了才提交
    if (apiKey) payload["llm.api_key"] = apiKey;
    if (loaded && !Object.keys(payload).length) {
      msgEl.innerHTML = '<span class="ok">没有修改任何设置。</span>';
      return;
    }
    try {
      const data = await API.post("/api/settings", payload);
      if (data.ok) {
        let msg = `已保存：${(data.changed || []).join(", ")}`;
        if (data.warning) msg += `（注意：${data.warning}）`;
        if (newToken) API.setToken(newToken);
        if (typeof Workspace !== "undefined") Workspace.overview();
        msgEl.innerHTML = `<span class="ok">${API.esc(msg)}</span>`;
        await this.load();
      } else {
        msgEl.innerHTML = `<span class="err">${API.esc(data.error || "保存失败")}</span>`;
      }
    } catch (e) {
      msgEl.innerHTML = `<span class="err">保存失败: ${API.esc(e.message)}</span>`;
    }
  },
};
