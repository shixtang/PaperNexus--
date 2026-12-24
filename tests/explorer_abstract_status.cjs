// Abstract status UI checks: distinguish untried/checking/failed/missing-DOI/description states.
// Run: node tests/explorer_abstract_status.cjs
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const src = fs.readFileSync(path.join(__dirname, '../src/static/js/explorer.js'), 'utf8');

function extractFn(name) {
  const start = src.indexOf(`function ${name}(`);
  const asyncStart = src.indexOf(`async function ${name}(`);
  const idx = asyncStart !== -1 && (start === -1 || asyncStart < start) ? asyncStart : start;
  assert.ok(idx !== -1, `missing ${name}`);
  let depth = 0;
  let started = false;
  for (let i = idx; i < src.length; i++) {
    if (src[i] === '{') {
      depth++;
      started = true;
    } else if (src[i] === '}') {
      depth--;
      if (started && depth === 0) return src.slice(idx, i + 1);
    }
  }
  throw new Error(`unterminated ${name}`);
}

const helperNames = [
  'hasAbstract',
  'identityWarning',
  'isOpenAireDescription',
  'abstractErrorList',
  'abstractErrorKind',
  'abstractStatus',
  'abstractStatusDetail',
  'isTitleOnlyAgentBasis',
  'needsAgentRejudge',
  'staleAgentCount',
  'abstractStatusCounts',
];
const ctx = {};
vm.createContext(ctx);
vm.runInContext(`${helperNames.map(extractFn).join('\n')}
  globalThis.__api = { ${helperNames.join(', ')} };`, ctx);
const {
  abstractStatus,
  abstractStatusDetail,
  abstractStatusCounts,
  abstractErrorKind,
  staleAgentCount,
} = ctx.__api;

const DOI = '10.1000/example';
const runningJob = { running: true, total: 2, done: 0, found: 0 };

// Has abstract / OpenAIRE description states.
assert.equal(abstractStatus({ abstract: 'Full abstract' }), '有摘要');
assert.equal(abstractStatus({ abstract: 'Full abstract', abstract_zh: '译文' }), '已译摘要');
assert.equal(abstractStatus({ abstract: 'Description', abstract_source: 'OpenAIRE · 文献描述' }), '仅有文献描述');
assert.equal(abstractStatus({ abstract: 'Description', abstract_source: 'OpenAIRE · 文献描述', abstract_zh: '译文' }), '已译文献描述');
assert.match(abstractStatusDetail({ abstract: 'Description', abstract_source: 'OpenAIRE · 文献描述' }), /OpenAIRE.*未经出版社/);

// Missing abstract: untried, checking, no DOI, identity warning, failed categories, attempted-not-found.
assert.equal(abstractStatus({ doi: DOI }), '未补查');
assert.equal(abstractStatus({ doi: DOI }, runningJob), '补查中');
assert.equal(abstractStatus({}), '无 DOI，无法补查');
assert.equal(abstractStatus({ abstract_errors: ['缺少 DOI，无法精确补查'] }), '无 DOI，无法补查');
assert.equal(abstractStatus({ doi: DOI, identity_warning: '历史候选身份待核验' }), '身份待核验');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['OpenAlex 本地请求限流'] }), '补查受限流');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['OpenAlex HTTP 429'] }), '补查受限流');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['Europe PMC 请求失败'] }), '补查网络失败');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['元数据服务暂不可用'] }), '补查网络失败');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['OpenAlex 连接失败或响应无效'] }), '补查网络失败');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['所查来源未提供可核验摘要'] }), '未获取到摘要');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['出版社网页未找到可核实的摘要'] }), '未获取到摘要');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['OpenAlex 已撤稿'] }), '已撤稿，未补查');
assert.equal(abstractStatus({ doi: DOI, abstract_errors: ['OpenAlex 响应格式错误'] }), '补查失败');
assert.equal(abstractStatus({ doi: DOI, abstract_date: '2026-01-01T00:00:00' }), '已补查，未获取');
assert.equal(abstractErrorKind(['出版社网页：超时或限流']), 'rate_limit');

// Explanations cover rate limiting, network failures and not-found results.
assert.match(abstractStatusDetail({ doi: DOI, abstract_errors: ['OpenAlex 本地请求限流'] }), /限流/);
assert.match(abstractStatusDetail({ doi: DOI, abstract_errors: ['Europe PMC 请求失败'] }), /网络|暂不可用/);
assert.match(abstractStatusDetail({ doi: DOI, abstract_errors: ['所查来源未提供可核验摘要'] }), /未找到|未获取/);
assert.match(abstractStatusDetail({ doi: DOI }), /补查/);
assert.equal(abstractStatusDetail({ abstract: 'Full abstract' }), '');

// Stale agent judgments: only title-based judgment followed by newly available abstract/description.
assert.equal(staleAgentCount([]), 0);
assert.equal(staleAgentCount(null), 0);
assert.equal(staleAgentCount([{ agent_basis: '仅标题', abstract: '' }]), 0);
assert.equal(staleAgentCount([{ agent_basis: '仅标题', abstract: 'Now available' }]), 1);
assert.equal(staleAgentCount([{ agent_basis: '仅标题', abstract: 'Desc', abstract_source: 'OpenAIRE · 文献描述' }]), 1);
assert.equal(staleAgentCount([{ agent_basis: '摘要', abstract: 'Available' }]), 0);
assert.equal(staleAgentCount([{ agent_basis: '仅标题' }]), 0);

const counts = abstractStatusCounts([
  { abstract: 'a', abstract_zh: '译' },
  { abstract: 'desc', abstract_source: 'OpenAIRE · 文献描述' },
  { doi: DOI },
  { doi: DOI, abstract_errors: ['OpenAlex HTTP 429'] },
  { doi: DOI, abstract_errors: ['Europe PMC 请求失败'] },
  { doi: DOI, abstract_errors: ['所查来源未提供可核验摘要'] },
  { abstract_errors: ['缺少 DOI，无法精确补查'] },
  { doi: DOI, abstract_date: '2026-01-01T00:00:00' },
  { doi: DOI, agent_basis: '仅标题', abstract: 'new' },
], {});
assert.equal(counts.untried, 1);
assert.equal(counts.failed, 2);
assert.equal(counts.notFound, 2);
assert.equal(counts.noDoi, 1);
assert.equal(counts.staleAgent, 1);
assert.equal(abstractStatusCounts([{ doi: DOI }], runningJob).checking, 1);

// Detail keeps existing errors and the per-paper recovery button.
const abstractView = extractFn('abstractView');
assert.ok(abstractView.includes('abstractErrorList(p)'));
assert.ok(abstractView.includes('查看补查记录'));
assert.ok(abstractView.includes('abstractOne'));
assert.ok(abstractView.includes('补全此篇摘要'));
assert.ok(abstractView.includes('abstractStatusDetail(p,job)'));

// Toolbar reports stale agent judgments and reuses the update action.
const renderAbstractStatus = extractFn('renderAbstractStatus');
assert.ok(renderAbstractStatus.includes('补查后尚未重新判读'));
assert.ok(renderAbstractStatus.includes('btn("update"'));
assert.ok(renderAbstractStatus.includes('abstractStatusCounts'));
assert.ok(renderAbstractStatus.includes('btn("abstracts"'));
assert.ok(!renderAbstractStatus.includes('缺摘要'));

// Update requires explicit confirmation describing new version, variability and model call.
const updateCase = src.slice(src.indexOf('case "update":'), src.indexOf('case "delete":'));
assert.ok(updateCase.includes('confirm('));
assert.ok(updateCase.includes('按原条件重新检索'));
assert.ok(updateCase.includes('生成新版本'));
assert.ok(updateCase.includes('结果可能变化'));
assert.ok(updateCase.includes('调用当前模型'));
assert.ok(updateCase.indexOf('confirm(') < updateCase.indexOf('post("update"'));

console.log('explorer_abstract_status: PASS');
