// Adaptive exploration UI checks: plan normalization helpers and contract wiring.
// Run: node tests/adaptive_ui.cjs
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

const helpers = ['splitTerms', 'normalizeCriteria', 'hasMeaningfulCriteria', 'isPureAuthorPlan', 'institutionMatches', 'normalizePlan'].map(extractFn).join('\n');
const ctx = {};
vm.createContext(ctx);
vm.runInContext(`${helpers}
  globalThis.__api = { splitTerms, normalizeCriteria, hasMeaningfulCriteria, isPureAuthorPlan, institutionMatches, normalizePlan };`, ctx);
const { splitTerms, normalizeCriteria, hasMeaningfulCriteria, isPureAuthorPlan, institutionMatches, normalizePlan } = ctx.__api;
const plain = value => JSON.parse(JSON.stringify(value));

assert.deepEqual(plain(splitTerms('MOF, CO2、吸附; DFT')), ['MOF', 'CO2', '吸附', 'DFT']);
assert.deepEqual(plain(normalizeCriteria([
  { label: '计算主导', kind: 'must', terms: ['DFT', 'simulation'] },
  { label: '', kind: 'other', terms: 'adsorption, separation' },
  { label: '空白', kind: 'prefer', terms: [] },
])), [
  { label: '计算主导', kind: 'must', terms: ['DFT', 'simulation'] },
  { label: '', kind: 'must', terms: ['adsorption', 'separation'] },
  { label: '空白', kind: 'prefer', terms: [] },
]);
const plan = plain(normalizePlan({
  queries: ['MOF ethane ethylene', '  '],
  concepts: [{ label: 'MOF', terms: 'metal organic framework, MOF' }],
  criteria: [{ label: '排除', kind: 'exclude', terms: ['review'] }],
  exclude: 'review, editorial',
  year_from: '2020',
  year_to: 0,
  type: 'article',
  cas: ['1', '9'],
  jcr: ['q1', 'Q5'],
  scu: ['a-', 'Z'],
  top: true,
  limit: '50',
  note: 'note',
  author_name: ' Dingguo Xu ',
  institution: ' Sichuan University ',
  role: 'corresponding',
  extra_field: 'kept',
}));
assert.equal(plan.queries.length, 1);
assert.deepEqual(plan.criteria, [{ label: '排除', kind: 'exclude', terms: ['review'] }]);
assert.deepEqual(plan.exclude, ['review', 'editorial']);
assert.equal(plan.year_from, 2020);
assert.equal(plan.top, true);
assert.equal(plan.limit, 50);
assert.deepEqual(plan.cas, ['1']);
assert.deepEqual(plan.jcr, ['Q1']);
assert.deepEqual(plan.scu, ['A-']);
assert.equal(plan.author_name, 'Dingguo Xu');
assert.equal(plan.institution, 'Sichuan University');
assert.equal(plan.role, 'corresponding');
assert.equal(plan.extra_field, 'kept');
assert.deepEqual(plan.hard_exclude, []);
assert.equal(normalizePlan({ role: 'invalid' }).role, 'any');
assert.deepEqual(plain(normalizePlan({ hard_exclude: 'review, editorial' }).hard_exclude), ['review', 'editorial']);
assert.equal(hasMeaningfulCriteria({ criteria: [{ label: '', terms: [] }] }), false);
assert.equal(hasMeaningfulCriteria({ criteria: [{ label: '研究设计', terms: [] }] }), true);
assert.equal(hasMeaningfulCriteria({ criteria: [{ label: '', terms: ['DFT'] }] }), true);
assert.equal(isPureAuthorPlan({ author_name: 'Dingguo Xu', queries: [], concepts: [] }), true);
assert.equal(isPureAuthorPlan({ author_name: 'Dingguo Xu', queries: ['epoxy'], concepts: [] }), false);
assert.equal(institutionMatches(['Sichuan University', 'West China Hospital'], 'sichuan university'), true);
assert.equal(institutionMatches(['Sichuan University'], 'Peking University'), false);

// Contract wiring and safe rendering.
assert.ok(src.includes('post("adaptive_plan",{query:'));
assert.ok(src.includes('post("author_lookup",{query,'));
assert.ok(src.includes('adaptive_plan:plan'));
assert.ok(src.includes('author_id:String(author.id||"")'));
assert.ok(src.includes('author_role:role'));
assert.ok(src.includes('author_institution'));
assert.ok(src.includes('data-action="adaptivePlan"'));
assert.ok(src.includes('data-action="authorLookup"'));
assert.ok(src.includes('data-action="authorSelect"'));
assert.ok(src.includes('data-action="planAddCriterion"'));
assert.ok(src.includes('data-action="planRemoveQuery"'));
assert.ok(src.includes('data-action="refineAdaptive"'));
assert.ok(src.includes('xp-authorFilter'));
assert.ok(src.includes('p.agent_checks'));
assert.ok(src.includes('p.author_status'));
assert.ok(src.includes('esc(evidence)'));
assert.ok(src.includes('esc(String(c?.label??"")'));
assert.ok(src.includes('esc(a.name||'));
assert.ok(src.includes('esc(a.affiliation)'));
assert.ok(src.includes('esc(selected.name)'));
assert.ok(src.includes('esc(selected.id)'));

// Focused adaptive/author UI fixes.
assert.ok(src.includes('sources:["openalex"]'));
assert.ok(src.includes('body.year_from=plan.year_from;'));
assert.ok(src.includes('body.year_to=plan.year_to;'));
assert.ok(src.includes('body.type=plan.type;'));
assert.ok(src.includes('body.limit=plan.limit;'));
assert.ok(src.includes('authorQueryFilled'));
assert.ok(src.includes('adaptivePlanSeq'));
assert.ok(src.includes('if(seq!==authorSeq)return false;'));
assert.ok(src.includes('if(seq!==adaptivePlanSeq)return null;'));
assert.ok(src.includes('不应用检索式、主题判据、排除词或期刊分区'));
assert.ok(src.includes('if(el.dataset.planField==="role"&&adaptive.plan)'));
assert.ok(src.includes('adaptive.plan.role=next;'));
assert.ok(!src.includes('每条判据至少填写一个匹配词组'));
assert.ok(src.includes('b.dataset.value'));

// Second-stage guards: literal hard_exclude, nonempty thematic criteria, author grouping and distinct agent states.
assert.ok(src.includes('data-plan-field="hard_exclude"'));
assert.ok(src.includes('硬排除词'));
assert.ok(src.includes('字面'));
assert.ok(src.includes('模型生成的排除条件'));
assert.ok(src.includes('hasMeaningfulCriteria(plan)'));
assert.ok(src.includes('isPureAuthorPlan(plan)'));
assert.ok(src.includes('body.author_ids=author.author_ids'));
assert.ok(src.includes('author.author_ids.length>1'));
assert.ok(src.includes('...(institution?{institution}:{})'));
assert.ok(src.includes('p.agent_conflict'));
assert.ok(src.includes('p.agent_unjudged'));
assert.ok(src.includes('p.agent_error'));
assert.ok(src.includes('coverage_gaps'));
assert.ok(src.includes('每批 3 篇'));
assert.ok(src.includes('24 次'));
assert.ok(src.includes('判据冲突'));
assert.ok(src.includes('判读失败'));
assert.ok(src.includes('未判读'));
assert.ok(src.includes('author_ids'));
assert.ok(src.includes('affiliations'));
assert.ok(src.includes('xp-affil-match'));
assert.ok(src.includes('plan.hard_exclude'));

vm.runInContext(['agentChecksBadge','checkStatusLabel','prioritizeAffiliations'].map(extractFn).join('\n'),ctx);
const badgeFor=status=>ctx.agentChecksBadge({agent_checks:[{kind:'must',status:'met'},{kind:'exclude',status}]});
assert.match(badgeFor('met'),/命中排除/);
assert.doesNotMatch(badgeFor('met'),/判据均满足/);
assert.doesNotMatch(badgeFor('unmet'),/命中排除/);
assert.match(badgeFor('unmet'),/判据均满足/);
assert.equal(ctx.checkStatusLabel('unmet','exclude'),'未命中排除');
const history=['a','b','c','d','e','f','University of California, Berkeley'];
assert.equal(ctx.prioritizeAffiliations(history,'Berkeley')[0],history[6]);
console.log('adaptive_ui: PASS');
