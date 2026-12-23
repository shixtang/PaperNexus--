import json
import unittest
from unittest.mock import patch

from core import read_ai


def entry(rank):
    return dict(rank=rank, **{k: "中文示例" for k in read_ai._FIELDS})


def response(ranks):
    return json.dumps([dict(section="研究方向", text="研究分子筛选", ranks=ranks)])


class ReadTests(unittest.TestCase):
    def setUp(self):
        mock = patch("core.explore_ai._complete")
        self.complete = mock.start()
        self.addCleanup(mock.stop)
        self.paper = dict(
            title="Title", abstract="Abstract", secret="private", abstract_zh="译文"
        )
        self.record = entry(5)
        del self.record["rank"]

    def test_only_original_data(self):
        self.complete.return_value = json.dumps(self.record)
        result = read_ai.card({}, self.paper, "软件？", "材料")
        self.assertEqual(result, self.record)
        self.assertEqual(
            self.complete.call_args.args[2],
            dict(
                title="Title", abstract="Abstract", focus="软件？", topic_request="材料"
            ),
        )
        self.assertEqual(read_ai.card({}, self.paper, "", "材料")["focus_answer"], "")

    def test_require_evidence(self):
        for p in [
            {},
            dict(self.paper, abstract_source="OpenAIRE · 文献描述"),
            dict(self.paper, abstract="x" * 24001),
        ]:
            with self.assertRaises(ValueError):
                read_ai.card({}, p, "", "")
        self.complete.assert_not_called()

    def test_bad_card(self):
        for reply in [
            "not json",
            "[]",
            json.dumps(dict(self.record, summary="English")),
            json.dumps(dict(self.record, topic=" ")),
            json.dumps(dict(self.record, focus_answer=[])),
            json.dumps(self.record)[:-1] + ',"topic":"重复"}',
        ]:
            self.complete.return_value = reply
            with self.assertRaises(ValueError):
                read_ai.card({}, self.paper, "", "")

    def test_batch_overview(self):
        self.complete.side_effect = [response([2]), response([22]), response([2, 22])]
        cards = [entry(i) for i in range(2, 23)]
        result = read_ai.overview({}, cards, "", "筛选")
        self.assertEqual(result[0]["ranks"], [2, 22])
        self.assertIn("group_points", self.complete.call_args.args[2])

    def test_no_unsupported_final_citations(self):
        self.complete.side_effect = [response([2]), response([22]), response([3])]
        with self.assertRaises(ValueError):
            read_ai.overview({}, [entry(i) for i in range(2, 23)], "", "")

    def test_bad_citations(self):
        for ranks in ([True], [1, 1], [2], ["1"], []):
            self.complete.return_value = response(ranks)
            with self.assertRaises(ValueError):
                read_ai.overview({}, [entry(1)], "", "")
