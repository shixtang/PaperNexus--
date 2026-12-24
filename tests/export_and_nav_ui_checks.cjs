// Frontend checks for Stage 1 (navigation/history), Stage 2 (unlimited pagination), and Stage 3 (DOI/Zotero export).
// Run: node tests/export_and_nav_ui_checks.cjs
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const read = rel => fs.readFileSync(path.join(__dirname, '..', rel), 'utf8');

const indexHtml = read('src/static/index.html');
const workspaceJs = read('src/static/js/workspace.js');
const monitorJs = read('src/static/js/monitor.js');
const explorerJs = read('src/static/js/explorer.js');
const exportJs = read('src/static/js/export_dialog.js');

// Stage 1: Sticky navigation, history return banner, and cross-module new-explore hooks
for (const id of ['niBackToList', 'niNewExplore', 'niHistoryBanner', 'niExitHistory', 'niMoreFiltersBtn', 'export_dialog.js']) {
  assert.ok(indexHtml.includes(id), `index.html missing ${id}`);
}
assert.ok(workspaceJs.includes('history.pushState'), 'workspace.js must push browser history');
assert.ok(workspaceJs.includes('popstate'), 'workspace.js must handle browser Back/Forward');
assert.ok(workspaceJs.includes('Explorer.openRoute'), 'workspace.js must route explorer deep links');
assert.ok(monitorJs.includes('data-explore-similar'), 'monitor.js must link cards to similar exploration');
assert.ok(monitorJs.includes('niExitHistory'), 'monitor.js must allow exiting history view');

// Stage 2: Unlimited mode, auto-pause checkpoint, stop/continue/finishMore, list pagination
for (const tok of ['xp-limitMode', 'xp-pauseEvery', 'xp-runBanner', 'xp-moreBar', 'xp-listPages', 'xp-back', 'xp-crumb', 'case "stop":', 'case "continue":', 'case "finishMore":', 'openRoute', 'openSimilar']) {
  assert.ok(explorerJs.includes(tok), `explorer.js missing ${tok}`);
}

// Stage 3: Export wiring in both Explorer and Monitor + ExportDialog VM behavior tests
assert.ok(explorerJs.includes('case "copyDoi":'), 'explorer.js missing copyDoi action');
assert.ok(explorerJs.includes('case "export":'), 'explorer.js missing export action');
assert.ok(monitorJs.includes('/api/articles/export'), 'monitor.js missing /api/articles/export');

const store = new Map();
let copied = '';
const ctx = {
  API: { esc: s => String(s ?? ''), errorMessage: e => String(e?.message || e || '') },
  localStorage: {
    getItem: k => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
  },
  navigator: {
    clipboard: {
      writeText: async t => { copied = t; },
    },
  },
  document: {},
};
vm.createContext(ctx);
vm.runInContext(exportJs + '\nglobalThis.__ExportDialog = ExportDialog;', ctx);
const ED = ctx.__ExportDialog;

assert.equal(ED.loadPrefs().format, 'ris');
ED.savePrefs({ format: 'doi', doi_style: 'url', doi_sep: 'comma' });
assert.equal(ED.loadPrefs().format, 'doi');
assert.equal(ED.loadPrefs().doi_style, 'url');

(async () => {
  let receivedOpts = null;
  const msg = await ED.quickCopyDoi({
    label: '测试文献',
    fetchExport: async opts => {
      receivedOpts = opts;
      return { ok: true, exported: 2, skipped_no_doi: 1, content: 'https://doi.org/10.1/a, https://doi.org/10.1/b' };
    },
  });
  assert.equal(receivedOpts.format, 'doi');
  assert.equal(receivedOpts.doi_style, 'url');
  assert.equal(receivedOpts.doi_sep, 'comma');
  assert.equal(copied, 'https://doi.org/10.1/a, https://doi.org/10.1/b');
  assert.ok(msg.includes('2 个 DOI') && msg.includes('1 篇无 DOI'), msg);
  console.log('export_and_nav_ui_checks: PASS');
})();
