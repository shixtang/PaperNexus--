import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.explore_extra_sources import search_page

PUBMED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>12345678</PMID>
      <Article>
        <Journal>
          <ISSN IssnType="Print">1234-5678</ISSN>
          <JournalIssue><PubDate><Year>2023</Year></PubDate></JournalIssue>
          <Title>Journal of MOF Science</Title>
        </Journal>
        <ArticleTitle>A <i>MOF</i> membrane</ArticleTitle>
        <Abstract>
          <AbstractText>Real <b>abstract</b> text.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Smith</LastName><ForeName>Ann</ForeName></Author>
          <Author><CollectiveName>MOF Group</CollectiveName></Author>
        </AuthorList>
        <PublicationTypeList>
          <PublicationType>Review</PublicationType>
        </PublicationTypeList>
        <ArticleIdList>
          <ArticleId IdType="pubmed">12345678</ArticleId>
          <ArticleId IdType="doi">10.1000/ABC</ArticleId>
        </ArticleIdList>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""


def response(*, payload=None, text="", status=200):
    resp = SimpleNamespace(status_code=status, json=lambda: payload, text=text,
                           raise_for_status=lambda: None, close=lambda: None)
    return resp


class ExtraSourcesTests(unittest.TestCase):
    def test_pubmed_query_normalization_and_paging(self):
        responses = [
            response(payload={"esearchresult": {"count": "5", "idlist": ["12345678"]}}),
            response(text=PUBMED_XML),
        ]
        with patch("core.explore_extra_sources.requests.get", side_effect=responses) as get, \
                patch("core.explore_extra_sources.time.sleep"):
            papers, more = search_page(
                "pubmed", "MOF separation", start=2020, end=2024, kind="review",
                offset=2, limit=1, issns=["1234-5678", "8765-4321"])
        self.assertEqual(len(papers), 1)
        self.assertTrue(more)
        first = get.call_args_list[0]
        self.assertEqual(first.args[0], "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")
        params = first.kwargs["params"]
        self.assertIn("MOF separation", params["term"])
        self.assertIn("2020:2024[dp]", params["term"])
        self.assertIn('"1234-5678"[is]', params["term"])
        self.assertIn('"8765-4321"[is]', params["term"])
        self.assertIn(" OR ", params["term"])
        self.assertIn("review[pt]", params["term"])
        self.assertEqual(params["retstart"], "2")
        self.assertEqual(params["retmax"], "1")
        second = get.call_args_list[1]
        self.assertEqual(second.args[0], "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi")
        self.assertEqual(second.kwargs["params"]["id"], "12345678")
        paper = papers[0]
        self.assertEqual(paper["doi"], "10.1000/abc")
        self.assertEqual(paper["title"], "A MOF membrane")
        self.assertEqual(paper["journal"], "Journal of MOF Science")
        self.assertEqual(paper["abstract"], "Real abstract text.")
        self.assertEqual(paper["authors"], "Ann Smith, MOF Group")
        self.assertEqual(paper["year"], 2023)
        self.assertEqual(paper["type"], "review")
        self.assertEqual(paper["issns"], ["1234-5678"])
        self.assertEqual(paper["sources"], ["pubmed"])
        self.assertEqual(paper["url"], "https://doi.org/10.1000/abc")
        self.assertEqual(paper["abstract_source"], "PubMed")
        self.assertEqual(paper["abstract_url"], paper["url"])
        self.assertEqual(paper["score"], 0)
        self.assertIs(paper["oa"], False)

    def test_pubmed_failure_raises_value_error(self):
        with patch("core.explore_extra_sources.requests.get",
                   side_effect=__import__("requests").ConnectionError("down")), \
                patch("core.explore_extra_sources.time.sleep"):
            with self.assertRaises(ValueError):
                search_page("pubmed", "MOF")

    def test_europepmc_query_normalization_and_cursor(self):
        item = {
            "source": "MED", "id": "999", "doi": "10.1000/XYZ",
            "title": "MOF <i>adsorption</i>", "abstractText": "<p>Abstract text</p>",
            "authorString": "A. Author, B. Author", "pubYear": "2022",
            "firstPublicationDate": "2022-05-01", "citedByCount": 7,
            "isOpenAccess": "Y",
            "journalInfo": {"journal": {"title": "Chem Journal", "issn": "1111-2222",
                                       "essn": "3333-4444"}},
            "pubTypeList": {"pubType": ["review", "Journal Article"]},
        }
        payload = {"hitCount": 3, "nextCursorMark": "NEXT==",
                   "resultList": {"result": [item]}}
        with patch("core.explore_extra_sources.requests.get",
                   return_value=response(payload=payload)) as get:
            papers, more = search_page(
                "europepmc", "MOF adsorption", start=2020, end=2023,
                offset=0, limit=2, issns=["1111-2222", "5555-6666"])
        self.assertEqual(len(papers), 1)
        self.assertTrue(more)
        url = get.call_args.args[0]
        self.assertEqual(url, "https://www.ebi.ac.uk/europepmc/webservices/rest/search")
        params = get.call_args.kwargs["params"]
        self.assertIn('TITLE_ABS:"MOF adsorption"', params["query"])
        self.assertIn("FIRST_PDATE:[2020-01-01 TO 2023-12-31]", params["query"])
        self.assertIn('ISSN:"1111-2222" OR ISSN:"5555-6666"', params["query"])
        self.assertEqual(params["resultType"], "core")
        self.assertEqual(params["format"], "json")
        self.assertEqual(params["cursorMark"], "*")
        self.assertEqual(params["pageSize"], 2)
        paper = papers[0]
        self.assertEqual(paper["title"], "MOF adsorption")
        self.assertEqual(paper["abstract"], "Abstract text")
        self.assertEqual(paper["doi"], "10.1000/xyz")
        self.assertEqual(paper["journal"], "Chem Journal")
        self.assertEqual(paper["year"], 2022)
        self.assertEqual(paper["citations"], 7)
        self.assertEqual(paper["issns"], ["1111-2222", "3333-4444"])
        self.assertEqual(paper["type"], "review")
        self.assertEqual(paper["sources"], ["europepmc"])
        self.assertEqual(paper["abstract_source"], "Europe PMC")
        self.assertIs(paper["oa"], True)
        self.assertEqual(paper["url"], "https://doi.org/10.1000/xyz")

        with patch("core.explore_extra_sources.requests.get",
                   return_value=response(payload=payload)) as get:
            search_page("europepmc", "MOF", offset=2, limit=2, state={"cursor": "NEXT=="})
        self.assertEqual(get.call_args.kwargs["params"]["cursorMark"], "NEXT==")
        self.assertEqual(get.call_args.kwargs["params"]["pageSize"], 2)

    def test_europepmc_offset_without_state_and_failure(self):
        payload = {"hitCount": 5, "nextCursorMark": "C2", "resultList": {"result": []}}
        with patch("core.explore_extra_sources.requests.get",
                   return_value=response(payload=payload)) as get:
            papers, more = search_page("europepmc", "MOF", offset=2, limit=2)
        self.assertEqual(papers, [])
        self.assertFalse(more)
        self.assertEqual(get.call_args.kwargs["params"]["pageSize"], 4)
        with patch("core.explore_extra_sources.requests.get",
                   return_value=response(payload={})):
            with self.assertRaises(ValueError):
                search_page("europepmc", "MOF")

    def test_arxiv_normalization_published_not_updated_and_paging(self):
        entries = [
            {
                "id": "http://arxiv.org/abs/2001.12345v2",
                "title": "MOF paper",
                "summary": "<p>Arxiv abstract</p>",
                "published": "2020-02-01T00:00:00Z",
                "updated": "2025-01-01T00:00:00Z",
                "link": "http://arxiv.org/abs/2001.12345v2",
                "authors": [{"name": "Ann Smith"}],
                "arxiv_primary_category": {"term": "cond-mat.mtrl-sci"},
                "arxiv_doi": "",
            },
            {
                "id": "http://arxiv.org/abs/2101.00001v1",
                "title": "No published paper",
                "summary": "Text",
                "updated": "2024-01-01T00:00:00Z",
                "link": "http://arxiv.org/abs/2101.00001v1",
                "authors": [{"name": "Bob"}],
            },
        ]
        feed = SimpleNamespace(feed={"opensearch_totalresults": "10"}, entries=entries)
        with patch("core.explore_extra_sources.arxiv.fetch_feed", return_value=feed) as fetch:
            papers, more = search_page("arxiv", "MOF", start=2019, end=2021,
                                       offset=5, limit=2)
        self.assertTrue(more)
        url = fetch.call_args.args[0]
        self.assertTrue(url.startswith("https://export.arxiv.org/api/query?"))
        self.assertIn("start=5", url)
        self.assertIn("max_results=3", url)
        self.assertIn("submittedDate", url)
        self.assertIn("2019", url)
        self.assertIn("2021", url)
        self.assertEqual(len(papers), 2)
        first, second = papers
        self.assertEqual(first["title"], "MOF paper")
        self.assertEqual(first["abstract"], "Arxiv abstract")
        self.assertEqual(first["authors"], "Ann Smith")
        self.assertEqual(first["year"], 2020)
        self.assertEqual(first["pub_date"], "2020-02-01")
        self.assertEqual(first["url"], "https://arxiv.org/abs/2001.12345")
        self.assertEqual(first["sources"], ["arxiv"])
        self.assertEqual(first["abstract_source"], "arXiv")
        self.assertEqual(first["issns"], [])
        self.assertIs(first["oa"], True)
        self.assertEqual(first["type"], "article")
        self.assertEqual(second["year"], 0)
        self.assertEqual(second["pub_date"], "")
        self.assertEqual(second["url"], "https://arxiv.org/abs/2101.00001")

    def test_arxiv_failure_and_validation(self):
        with patch("core.explore_extra_sources.arxiv.fetch_feed",
                   side_effect=RuntimeError("down")):
            with self.assertRaises(ValueError):
                search_page("arxiv", "MOF")
        with self.assertRaises(ValueError):
            search_page("unknown", "MOF")
        with self.assertRaises(ValueError):
            search_page("pubmed", "   ")
        with self.assertRaises(ValueError):
            search_page("pubmed", "MOF", start=2025, end=2020)


if __name__ == "__main__":
    unittest.main()
