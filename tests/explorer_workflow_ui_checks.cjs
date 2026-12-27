// Explorer workflow UI checks: sorting/filtering helpers and translation task contract wiring.
// Run: node tests/explorer_workflow_ui_checks.cjs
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

const helpers = [
  'sortValue',
  'comparePapers',
  'normalizeSortRules',
  'comparePapersMulti',
  'stepDisplayIndex',
  'identityWarning',
  'paperYear',
  'isConferencePaper',
  'rankMatch',
].map(extractFn).join('\n');

const ctx = {
  AGENT_TIER_ORDER: { high: 4, medium: 3, uncertain: 2, irrelevant: 1 },
  SORT_FIELDS: { original: '原始排名', score: '检索相关性', impact_factor: '影响因子', year: '年份', citations: '被引次数', ai_score: 'AI 评分', agent_tier: '智能体分级' },
};
vm.createContext(ctx);
vm.runInContext(`${helpers}
  globalThis.__api = { sortValue, comparePapers, normalizeSortRules, comparePapersMulti, stepDisplayIndex, identityWarning, paperYear, isConferencePaper, rankMatch };`, ctx);
const { sortValue, comparePapers, normalizeSortRules, comparePapersMulti, stepDisplayIndex, identityWarning, paperYear, isConferencePaper, rankMatch } = ctx.__api;

const items = [
  { i: 0, p: { key: 'a', score: 8, impact_factor: 5.0, year: 2021, citations: 10, ai_score: 7, agent_tier: 'high' } },
  { i: 1, p: { key: 'b', score: 8, impact_factor: 5.0, year: 2023, citations: 0, ai_score: null, agent_tier: 'irrelevant' } },
  { i: 2, p: { key: 'c', score: 9, impact_factor: null, year: 0, citations: null, ai_score: 9, agent_tier: 'medium' } },
  { i: 3, p: { key: 'd', score: 6, impact_factor: 2.5, year: 2020, citations: 50, ai_score: 5, agent_tier: 'uncertain' } },
];
const keys = (field, dir) => [...items].sort((a, b) => comparePapers(a, b, field, dir)).map(x => x.p.key);

// Unknown values always last; ties stay in original rank order.
assert.deepEqual(keys('impact_factor', 'desc'), ['a', 'b', 'd', 'c']);
assert.deepEqual(keys('impact_factor', 'asc'), ['d', 'a', 'b', 'c']);
assert.deepEqual(keys('year', 'desc'), ['b', 'a', 'd', 'c']);
assert.deepEqual(keys('year', 'asc'), ['d', 'a', 'b', 'c']);
assert.deepEqual(keys('citations', 'desc'), ['d', 'a', 'b', 'c']);
assert.deepEqual(keys('citations', 'asc'), ['b', 'a', 'd', 'c']);
assert.deepEqual(keys('relevance', 'desc'), ['c', 'a', 'b', 'd']);
assert.deepEqual(keys('relevance', 'asc'), ['d', 'a', 'b', 'c']);
assert.deepEqual(keys('ai_score', 'desc'), ['c', 'a', 'd', 'b']);
assert.deepEqual(keys('ai_score', 'asc'), ['d', 'a', 'c', 'b']);
assert.deepEqual(keys('agent_tier', 'desc'), ['a', 'c', 'd', 'b']);
assert.deepEqual(keys('agent_tier', 'asc'), ['b', 'd', 'c', 'a']);
assert.equal(sortValue({ citations: 0 }, 'citations'), 0);
assert.equal(sortValue({ citations: null }, 'citations'), null);
assert.equal(sortValue({ year: 0 }, 'year'), null);
assert.equal(paperYear({ year: 0 }), 0);

// Multi-level sorting: priority order, independent directions, dedupe, missing last, original-rank fallback.
const multiItems = [
  { i: 0, p: { key: 'a', score: 8, impact_factor: 5.0, year: 2022, citations: 10 } },
  { i: 1, p: { key: 'b', score: 8, impact_factor: 7.0, year: 2022, citations: 2 } },
  { i: 2, p: { key: 'c', score: 8, impact_factor: 7.0, year: 2022, citations: 20 } },
  { i: 3, p: { key: 'd', score: 8, impact_factor: 9.0, year: 2021, citations: 100 } },
  { i: 4, p: { key: 'e', score: 8, impact_factor: null, year: 2022, citations: 50 } },
];
const multiKeys = rules => [...multiItems].sort((a, b) => comparePapersMulti(a, b, rules)).map(x => x.p.key);

const ruleJson = rules => JSON.stringify(normalizeSortRules(rules));
assert.equal(ruleJson([]), JSON.stringify([{ field: 'original', dir: 'asc' }]));
assert.equal(ruleJson([{ field: 'year', dir: 'desc' }, { field: 'year', dir: 'asc' }, { field: 'impact_factor', dir: 'desc' }]),
  JSON.stringify([{ field: 'year', dir: 'desc' }, { field: 'impact_factor', dir: 'desc' }]));
assert.equal(ruleJson([{ field: 'original', dir: 'asc' }, { field: 'year', dir: 'desc' }]),
  JSON.stringify([{ field: 'year', dir: 'desc' }]));
assert.equal(ruleJson([{ field: 'unknown', dir: 'asc' }, { field: 'year', dir: 'asc' }]),
  JSON.stringify([{ field: 'year', dir: 'asc' }]));
assert.deepEqual(multiKeys([]), ['a', 'b', 'c', 'd', 'e']);
assert.deepEqual(multiKeys([{ field: 'year', dir: 'desc' }]), ['a', 'b', 'c', 'e', 'd']);
assert.deepEqual(multiKeys([{ field: 'year', dir: 'desc' }, { field: 'impact_factor', dir: 'desc' }, { field: 'citations', dir: 'desc' }]),
  ['c', 'b', 'a', 'e', 'd']);
assert.deepEqual(multiKeys([{ field: 'year', dir: 'desc' }, { field: 'impact_factor', dir: 'asc' }, { field: 'citations', dir: 'desc' }]),
  ['a', 'c', 'b', 'e', 'd']);
assert.deepEqual(multiKeys([{ field: 'impact_factor', dir: 'asc' }]), ['a', 'b', 'c', 'd', 'e']);
assert.deepEqual(multiKeys([{ field: 'impact_factor', dir: 'desc' }]), ['d', 'b', 'c', 'a', 'e']);
assert.deepEqual(multiKeys([{ field: 'year', dir: 'desc' }, { field: 'year', dir: 'asc' }, { field: 'impact_factor', dir: 'desc' }]),
  ['b', 'c', 'a', 'e', 'd']);

// Keyboard navigation follows the displayed (sorted) order, not the original index order.
const displayed = [{ i: 2 }, { i: 0 }, { i: 3 }, { i: 1 }];
assert.equal(stepDisplayIndex(displayed, 2, 1), 0);
assert.equal(stepDisplayIndex(displayed, 0, -1), 2);
assert.equal(stepDisplayIndex(displayed, 1, 1), 1);
assert.equal(stepDisplayIndex(displayed, 1, -1), 3);
assert.equal(identityWarning({ identity_warning: '  历史候选待核验  ' }), '历史候选待核验');
assert.equal(identityWarning({ identity_warning: '' }), '');
assert.equal(identityWarning({}), '');

// Historical candidate warning: hide single save/continue and reuse the update action.
const panelCtx = {};
vm.createContext(panelCtx);
vm.runInContext(`${extractFn('identityWarning')}
  ${extractFn('panelActionsHtml')}
  const btn=(a,t,v="",cls="secondary small-btn")=>\`[\${a}:\${t}:\${v}:\${cls}]\`;
  const esc=s=>String(s??"");
  globalThis.__panelActionsHtml=panelActionsHtml;`, panelCtx);
const warnedActions = panelCtx.__panelActionsHtml({ title_zh: 't', doi: '10.1/x', identity_warning: '身份待核验' });
assert.ok(!warnedActions.includes('[single:'));
assert.ok(!warnedActions.includes('[expand:'));
assert.ok(warnedActions.includes('[update:'));
const normalActions = panelCtx.__panelActionsHtml({ title_zh: 't', doi: '10.1/x' });
assert.ok(normalActions.includes('[single:'));
assert.ok(normalActions.includes('[expand:'));
assert.ok(!normalActions.includes('[update:'));

// Combined filter helpers: CAS 1-2 option and conference detection.
assert.equal(rankMatch({ cas_zone: 1 }, 'cas12'), true);
assert.equal(rankMatch({ cas_zone: 2 }, 'cas12'), true);
assert.equal(rankMatch({ cas_zone: 3 }, 'cas12'), false);
assert.equal(isConferencePaper({ type: 'proceedings-article' }), true);
assert.equal(isConferencePaper({ journal: 'IEEE International Conference on Robotics' }), true);
assert.equal(isConferencePaper({ type: 'article', journal: 'Nature' }), false);

// Contract wiring: translation uses background jobs, not blocking loops.
assert.ok(src.includes('post("startTranslation",{id,version:data.version,kind,keys})'));
assert.ok(src.includes('cancelTranslation'));
assert.ok(src.includes('retryTranslation'));
assert.ok(src.includes('translation_jobs'));
assert.ok(!src.includes('post("translate",'));
assert.ok(!src.includes('post("translateAbstract",'));
assert.ok(src.includes('xp-excludeConf'));
assert.ok(src.includes('xp-minIF'));
assert.ok(src.includes('xp-yearFrom'));
assert.ok(src.includes('xp-yearTo'));
assert.ok(src.includes('xp-sortDir'));
assert.ok(src.includes('xp-sortRules'));
assert.ok(src.includes('addSortRule'));
assert.ok(src.includes('removeSortRule'));
assert.ok(src.includes('resetSort'));
assert.ok(src.includes('comparePapersMulti'));
assert.ok(src.includes('identity_warning'));
assert.ok(src.includes('xp-identity-warning'));
assert.ok(src.includes('panelIdentity'));
assert.ok(extractFn('moveActive').includes('stepDisplayIndex'));
assert.ok(src.includes('xp-taskdock'));
assert.ok(src.includes('closeDetail'));
assert.ok(src.includes('Ctrl+Alt+N'));
assert.ok(src.includes('data-check'));
assert.ok(src.includes('resetHomeDefaults'));
assert.ok(src.includes('forceHomeRender'));
assert.ok(src.includes('if(forceHomeRender||!$("search"))'));
assert.ok(src.includes('resetAuthorFlowState'));
assert.ok(src.includes('renderScholars'));
assert.ok(src.includes('conditionText'));
assert.ok(src.includes('x.author_topic'));
assert.ok(src.includes('x.coauthor_name'));

console.log('explorer_workflow_ui_checks: PASS');
