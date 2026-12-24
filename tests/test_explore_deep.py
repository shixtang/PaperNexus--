import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import explore_intent, explore_search, explore_scope
from core.explorer import Explorer, params_for


def work(i, title, year=2023, issns=(), journal='Journal A'):
    return dict(
        id=f'https://openalex.org/W{i}', doi=f'https://doi.org/10.5555/a{i}',
        title=title, publication_year=year,
        primary_location={'source': {'display_name': journal, 'issn': list(issns)}},
        referenced_works=[],
    )


def catalog_item(id_, name, issns=None, publisher='Elsevier', cas=1, jcr='Q1',
                 scu='A', impact=10.0):
    return dict(id=id_, name=name, issns=list(issns or [id_]), publisher=publisher,
                cas_zone=cas, jcr=jcr, scu_grade=scu, impact_factor=impact)


class DeepParamsTests(unittest.TestCase):
    def test_deep_limits_and_scope_validation(self):
        p = params_for(dict(mode='keyword', query='mof'))
        self.assertIs(p['deep'], False)
        self.assertEqual(p['limit'], 0)
        self.assertEqual(p['pause_every'], 500)
        self.assertIsNone(p['journal_scope'])
        self.assertEqual(params_for(dict(mode='keyword', query='mof', limit=201))['limit'], 201)
        p = params_for(dict(mode='keyword', query='mof', deep=True, limit=1000,
                            sources=['openalex', 'pubmed', 'europepmc', 'arxiv'],
                            journal_scope=dict(ids=['12345678'], publisher=' Else ',
                                               cas=[2, 1], jcr=['q1'], scu=['a-'],
                                               min_if=3)))
        self.assertTrue(p['deep'])
        self.assertEqual(p['limit'], 1000)
        self.assertEqual(p['journal_scope'], dict(
            ids=['1234-5678'], publisher='Else', cas=[1, 2], jcr=['Q1'],
            scu=['A-'], min_if=3.0))
        self.assertEqual(params_for(dict(mode='keyword', query='mof', deep=True, limit=1500))['limit'], 1500)
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', limit=-1))
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', pause_every=-1))
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', deep='yes'))
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', sources=['unknown']))
        with self.assertRaises(ValueError):
            params_for(dict(mode='similar', query='x', sources=['pubmed', 'arxiv']))
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', journal_scope={'ids': ['bad']}))
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', journal_scope={'ids': ['1234-5678'] * 51}))
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', journal_scope={'cas': [9]}))
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', journal_scope={'min_if': -1}))
        with self.assertRaises(ValueError):
            params_for(dict(mode='keyword', query='mof', journal_scope={'extra': 1}))
        with self.assertRaises(ValueError):
            explore_search.search(dict(mode='similar', query='10.1/x', sources=['pubmed']))

    def test_scope_catalog_resolution_and_local_filter(self):
        catalog = (
            catalog_item('1234-5678', 'Journal A', ['1234-5678', '8765-4321']),
            catalog_item('2222-3333', 'Journal B', publisher='Wiley', cas=2,
                         jcr='Q2', scu='B', impact=5.0),
        )
        with patch('core.journal_catalog.load_catalog', return_value=catalog):
            resolved = explore_scope.resolve_scope({'ids': ['1234-5678']}, 'x.db')
            self.assertEqual(resolved['issns'], ['1234-5678', '8765-4321'])
            self.assertIn('journal a', resolved['names'])
            self.assertEqual(resolved['count'], 1)
            self.assertTrue(explore_scope.matches_paper(
                {'journal_issns': ['8765-4321']}, resolved))
            self.assertTrue(explore_scope.matches_paper(
                {'journal': 'Journal A'}, resolved))
            self.assertFalse(explore_scope.matches_paper(
                {'journal': 'Journal A', 'issns': ['2222-3333']}, resolved))
            self.assertEqual(explore_scope.resolve_scope(
                {'ids': ['8765-4321']}, 'x.db')['ids'], {'1234-5678'})
            self.assertFalse(explore_scope.matches_paper(
                {'journal': 'Journal B'}, resolved))
            with self.assertRaisesRegex(ValueError, '未匹配'):
                explore_scope.resolve_scope({'cas': [3]}, 'x.db')
            with self.assertRaisesRegex(ValueError, '未加载'):
                with patch('core.journal_catalog.load_catalog', return_value=()):
                    explore_scope.resolve_scope({'cas': [1]}, 'x.db')
        missing = (catalog_item('1234-5678', 'Journal A', cas=None),)
        with patch('core.journal_catalog.load_catalog', return_value=missing):
            with self.assertRaisesRegex(ValueError, '指标'):
                explore_scope.resolve_scope({'cas': [1]}, 'x.db')

    def test_oa_scope_pushdown_and_local_filtering(self):
        catalog = (
            catalog_item('1234-5678', 'Journal A', ['1234-5678', '8765-4321']),
            catalog_item('2222-3333', 'Journal B', publisher='Wiley', cas=2,
                         jcr='Q2', scu='B', impact=5.0),
        )
        works = [
            work(1, 'In by alias ISSN', issns=['8765-4321'], journal='Other'),
            work(2, 'Out by other ISSN', issns=['9999-9999'], journal='Journal B'),
            work(3, 'In by normalized name', issns=[], journal='Journal A'),
        ]
        params = dict(query='mof', sources=['openalex'],
                      journal_scope={'ids': ['1234-5678']}, db_path='x.db')
        with patch('core.journal_catalog.load_catalog', return_value=catalog), \
                patch('core.explore_search._get', return_value={'results': works}) as get:
            result = explore_search.search(params)
        self.assertEqual([p['title'] for p in result['papers']],
                         ['In by alias ISSN', 'In by normalized name'])
        flt = get.call_args.args[2]['filter']
        self.assertIn('primary_location.source.issn:1234-5678|8765-4321', flt)
        self.assertNotIn('secret', str(result))

    def test_large_scope_local_fallback_warning(self):
        items = tuple(
            catalog_item(f'{1000 + i:04d}-0001', f'Journal {i}', [f'{1000 + i:04d}-0001', f'{2000 + i:04d}-0002'])
            for i in range(30)
        )
        ids = [item['id'] for item in items]
        with patch('core.journal_catalog.load_catalog', return_value=items), \
                patch('core.explore_search._get',
                      return_value={'results': [work(1, 'Keep', issns=[items[0]['issns'][1]])]}) as get:
            result = explore_search.search(dict(
                query='mof', sources=['openalex'],
                journal_scope={'ids': ids}, db_path='x.db'))
        self.assertNotIn('source.issn', get.call_args.args[2].get('filter', ''))
        self.assertTrue(any('非全库' in w for w in result['warnings']))
        self.assertEqual(len(result['papers']), 1)

    def test_s2_scope_local_only_and_warning(self):
        catalog = (catalog_item('1234-5678', 'Journal A'),)
        data = {'data': [
            {'title': 'Keep', 'venue': 'Journal A', 'year': 2023,
             'externalIds': {'DOI': '10.5555/s1'}},
            {'title': 'Drop', 'venue': 'Other Journal', 'year': 2023,
             'externalIds': {'DOI': '10.5555/s2'}},
        ]}
        with patch('core.journal_catalog.load_catalog', return_value=catalog), \
                patch('core.explore_search._get', return_value=data):
            result = explore_search.search(dict(
                query='mof', sources=['s2'], journal_scope={'ids': ['1234-5678']},
                db_path='x.db'))
        self.assertEqual([p['title'] for p in result['papers']], ['Keep'])
        self.assertTrue(any('非全库' in w for w in result['warnings']))

    def test_broad_scope_uses_local_filter_for_pubmed(self):
        catalog = tuple(catalog_item(f'{1000+i:04d}-0001', f'Journal {i}', cas=1)
                        for i in range(60))
        with patch('core.journal_catalog.load_catalog', return_value=catalog), \
                patch('core.explore_extra_sources.search_page', return_value=([
                    {'title': 'Inside', 'issns': ['1001-0001']},
                    {'title': 'Outside', 'issns': ['2000-0001']}], False)) as page:
            result = explore_search.search(dict(query='energy', sources=['pubmed'],
                                                journal_scope={'cas': [1]}))
        self.assertEqual(page.call_args.kwargs['issns'], [])
        self.assertEqual([r['title'] for r in result['papers']], ['Inside'])
        self.assertTrue(any('非全库' in msg for msg in result['warnings']))

    def test_deep_pagination_over_200_and_duplicate_page(self):
        pages = [
            {'results': [work(i, f'Paper {i}') for i in range(1, 101)]},
            {'results': [work(i, f'Paper {i}') for i in range(101, 201)]},
            {'results': [work(i, f'Paper {i}') for i in range(201, 301)]},
        ]
        with patch('core.explore_search._get', side_effect=pages) as get:
            result = explore_search.search(dict(
                query='mof', sources=['openalex'], deep=True, limit=300))
        self.assertEqual(len(result['papers']), 300)
        self.assertEqual([c.args[2].get('page') for c in get.call_args_list], [1, 2, 3])

        dup = {'results': [work(i, f'Paper {i}') for i in range(1, 101)]}
        with patch('core.explore_search._get', side_effect=[dup, dup]) as get:
            result = explore_search.search(dict(
                query='mof', sources=['openalex'], deep=True, limit=250))
        self.assertEqual(len(result['papers']), 100)
        self.assertEqual(get.call_count, 2)

    def test_deep_partial_and_total_failure(self):
        with patch('core.explore_search._get', side_effect=[
                {'results': [work(1, 'Keep')]}, ValueError('HTTP 503')]):
            result = explore_search.search(dict(
                query='mof', sources=['openalex', 'crossref'], deep=True, limit=50))
        self.assertEqual([p['title'] for p in result['papers']], ['Keep'])
        self.assertTrue(any('503' in w for w in result['warnings']))
        with patch('core.explore_search._get', side_effect=[
                ValueError('HTTP 503'), ValueError('HTTP 500')]):
            with self.assertRaisesRegex(ValueError, '503'):
                explore_search.search(dict(
                    query='mof', sources=['openalex', 'crossref'], deep=True))

    def test_extra_sources_pagination_and_arxiv_scope_skip(self):
        calls = []

        class FakeExtra:
            @staticmethod
            def search_page(src, text, *, start, end, kind, offset, limit, issns):
                calls.append((src, offset, limit, list(issns)))
                if offset == 0:
                    return ([dict(doi=f'10.5555/e{i}', title=f'Extra {i}', year=2023,
                                  journal='J') for i in range(100)], True)
                return ([dict(doi=f'10.5555/e{i}', title=f'Extra {i}', year=2023,
                              journal='J') for i in range(100, 150)], False)

        with patch('core.explore_search._extra_module', return_value=FakeExtra):
            result = explore_search.search(dict(
                query='mof', sources=['pubmed'], deep=True, limit=150))
        self.assertEqual(len(result['papers']), 150)
        self.assertEqual([(c[1], c[2]) for c in calls], [(0, 100), (100, 100)])
        self.assertEqual(calls[0][3], [])

        catalog = (catalog_item('1234-5678', 'Journal A'),)
        with patch('core.journal_catalog.load_catalog', return_value=catalog), \
                patch('core.explore_search._extra_module', return_value=FakeExtra), \
                patch('core.explore_search._get',
                      return_value={'results': [work(1, 'Keep', issns=['1234-5678'])]}):
            result = explore_search.search(dict(
                query='mof', sources=['openalex', 'arxiv'], deep=True,
                journal_scope={'ids': ['1234-5678']}, db_path='x.db'))
        self.assertTrue(any('arXiv' in w for w in result['warnings']))
        self.assertTrue(all(c[0] != 'arxiv' for c in calls))

    def test_sentence_limits_follow_deep(self):
        rule = dict(queries=['mof'], concepts=[], exclude=[], year_from=0,
                    year_to=0, type='', cas=[], jcr=[], scu=[], top=False,
                    limit=0, note='')
        params = dict(mode='sentence', query='q', year_from=0, year_to=0,
                      type='', limit=800, deep=True)
        explore_intent.prepare(params, rule)
        self.assertEqual(params['limit'], 1000)
        self.assertEqual(rule['limit'], 800)
        result = {'papers': [dict(title=f'P{i}', doi=f'10.1/{i}', journal='J',
                                  year=2023, abstract='a') for i in range(250)],
                  'warnings': []}
        with tempfile.TemporaryDirectory() as tmp:
            explore_intent.screen(result, rule, str(Path(tmp) / 'db.sqlite'))
        self.assertEqual(len(result['papers']), 250)

        normal_rule = dict(rule, limit=0)
        normal = dict(mode='sentence', query='q', year_from=0, year_to=0,
                      type='', limit=50, deep=False)
        explore_intent.prepare(normal, normal_rule)
        self.assertEqual(normal['limit'], 200)
        self.assertEqual(normal_rule['limit'], 50)

    def test_explorer_persists_deep_scope_and_caps_abstracts(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'lib.db'
        from core.db import Database
        ctx = SimpleNamespace(db_path=path, db=Database(str(path)), api_token='t',
                              config={'web': {'readonly': False}, 'llm': {}})
        self.addCleanup(ctx.db.close)
        explorer = Explorer(ctx)
        ctx.explorer = explorer
        captured = {}

        def fake_start(eid, version, papers, config):
            captured['papers'] = papers
            return dict(ok=True, message='started')

        explorer.abstracts.start = fake_start
        papers = [dict(doi=f'10.5555/m{i}', title=f'Missing {i}', year=2023,
                       abstract='', score=1) for i in range(250)]
        with patch('core.explore_search.search', return_value={'papers': papers}) as search:
            explorer.launch(dict(mode='keyword', query='mof', deep=True, limit=1000,
                                 journal_scope={'ids': ['1234-5678']}))
            for _ in range(200):
                details = explorer.read()
                item = details['items'][0]
                if item['status'] != 'running' and 'papers' in captured:
                    break
                time.sleep(0.01)
        time.sleep(0.05)
        self.assertEqual(item['status'], 'ready')
        self.assertTrue(item['deep'])
        self.assertEqual(item['journal_scope'], {'ids': ['1234-5678']})
        self.assertEqual(len(captured['papers']), 200)
        detail = explorer.read(item['id'])
        self.assertTrue(any('200' in w for w in detail['warnings']))
        self.assertEqual(search.call_args.args[0]['db_path'], path)
        self.assertNotIn('db_path', str(detail['item']))


if __name__ == '__main__':
    unittest.main()
