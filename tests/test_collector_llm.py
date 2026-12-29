"""No-network provider, collector and cache regression tests."""
import datetime as dt
import email.utils
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import collector_llm as llm
import collect_radar as radar
import collect_insights as insights
import collect_travel as travel


class Reply:
    def __init__(self, data):
        self.data = data
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return json.dumps(self.data).encode()


def response(content, finish="stop"):
    return Reply({"choices": [{"finish_reason": finish,
                                "message": {"content": json.dumps(content)}}]})


class TestProviders(unittest.TestCase):
    @mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-only"}, clear=True)
    def test_deepseek_non_thinking_json_and_token_cap(self):
        with mock.patch.object(llm.urllib.request, "urlopen",
                               return_value=response({"items": [{"index": 0}]})) as call:
            fallback = mock.Mock()
            result, provider = llm.collector_json("Return JSON items", "items", 300, fallback)
        self.assertEqual(provider, "deepseek")
        self.assertEqual(result["items"][0]["index"], 0)
        fallback.assert_not_called()
        request = call.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["max_tokens"], 300)
        self.assertEqual(request.get_header("Authorization"), "Bearer test-only")
        self.assertNotIn("tools", body)
        self.assertNotIn("test-only", request.full_url)

    @mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-only"}, clear=True)
    def test_truncated_response_falls_back_once_without_respending(self):
        with mock.patch.object(llm.urllib.request, "urlopen",
                               return_value=response({}, "length")) as call:
            fallback = mock.Mock(return_value={"items": [{"index": 0}]})
            result, provider = llm.collector_json("JSON", "items", 100, fallback)
        self.assertEqual(provider, "gemini")
        call.assert_called_once()
        fallback.assert_called_once()

    @mock.patch.dict(os.environ, {}, clear=True)
    def test_no_deepseek_key(self):
        with mock.patch.object(llm.urllib.request, "urlopen") as call:
            self.assertEqual(llm.collector_json("JSON", "items", 100, lambda: None),
                             (None, "fallback"))
        call.assert_not_called()

    @mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-only"}, clear=True)
    def test_malformed_json_structure_falls_back(self):
        with mock.patch.object(llm.urllib.request, "urlopen",
                               return_value=response({"items": [123]})):
            self.assertEqual(llm.collector_json("JSON", "items", 100, lambda: None),
                             (None, "fallback"))

    @mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-only"}, clear=True)
    def test_daily_brief_preserves_numeric_gate(self):
        data = {"bullets": [
            {"cat":"prices","sec":"fuel","t_en":"Value 3.77","t_ms":"Nilai 3.77"},
            {"cat":"prices","sec":"fuel","t_en":"Value 999","t_ms":"Nilai 999"},
        ]}
        with mock.patch.object(llm.urllib.request, "urlopen", return_value=response(data)):
            result = insights.build_brief({"fuel":{"latest":{"ron95":3.77}}},
                                          {}, {}, {}, {}, [])
        self.assertEqual(len(result["bullets"]), 1)
        self.assertEqual(result["bullets"][0]["t_en"], "Value 3.77")

    @mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-only"}, clear=True)
    def test_travel_preserves_calendar_gate(self):
        data = {"periods": [
            {"start":"2027-01-01","end":"2027-01-01","impact":"high","t_en":"Book early"},
            {"start":"2027-02-02","end":"2027-02-02","impact":"high","t_en":"Invented"},
        ], "tips": []}
        slow = {"holidays":[["2027-01-01", "New Year", 1, ["*"]]]}
        with mock.patch.object(llm.urllib.request, "urlopen", return_value=response(data)):
            result = travel.build_outlook(slow, dt.date(2026, 12, 29))
        self.assertEqual(result["source"], "deepseek")
        self.assertEqual(len(result["periods"]), 1)
        self.assertEqual(result["periods"][0]["start"], "2027-01-01")


class TestRadarCache(unittest.TestCase):
    def signal(self):
        return {"source":"malaymail","lang":"en",
                "title":"Malaysia government announces fiscal policy reform",
                "url":"https://www.malaymail.com/news/123",
                "pub":email.utils.format_datetime(dt.datetime.now(dt.timezone.utc)),
                "description":"Malaysian government announces a new policy."}

    @mock.patch.object(radar, "editor_pick_breaking")
    def test_editor_reuses_exact_fresh_shortlist_and_expires(self, editor):
        def pick(candidates, limit=10):
            return [{**candidates[0][3], "rank":1, "bullets":["Policy announced"]}]
        editor.side_effect = pick
        signals = [self.signal()]
        cache = {}
        old = radar.extract_breaking_news(signals, cache_out=cache)
        previous = {"breaking_news": old, "_editor_cache": cache}
        reused = {}
        new = radar.extract_breaking_news(signals, previous=previous, cache_out=reused)
        self.assertEqual(editor.call_count, 1)
        self.assertEqual(new[0]["bullets"], old[0]["bullets"])
        self.assertEqual(cache, reused)
        modified = [dict(signals[0], description="New details")]
        radar.extract_breaking_news(modified, previous=previous)
        self.assertEqual(editor.call_count, 2)
        cache["checked_at"] = (dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=13)).isoformat()
        radar.extract_breaking_news(signals, previous=previous)
        self.assertEqual(editor.call_count, 3)

    def test_claim_fingerprint_changes_on_material_input(self):
        issue = {"title_bm":"Tajuk","title_en":"Headline","claim":"Claim one",
                 "sources":[{"name":"malaymail","title":"Headline","url":"https://example.com/1"}]}
        fingerprint = radar.claim_fingerprint(issue)
        self.assertTrue(fingerprint)
        self.assertNotEqual(fingerprint, radar.claim_fingerprint(dict(issue, claim="Claim two")))
        self.assertIsNone(radar.claim_fingerprint(dict(issue, sources=[])))
        self.assertFalse(radar.fresh({"checked_at":"2020-01-01T00:00:00+00:00"}, 48))

    @mock.patch.object(radar, "gemini_key", return_value="test-only")
    def test_only_grounded_factcheck_is_cacheable(self, key):
        verdict = {"verdict":"TRUE","claim":"Claim","fact_details":"Facts","sources":["PDRM"]}
        cand = {"finishReason":"STOP","content":{"parts":[{"text":json.dumps(verdict)}]}}
        with mock.patch.object(radar, "gemini_post", return_value={"candidates":[cand]}):
            ungrounded = radar.factcheck_with_search({"title_bm":"Tajuk"})
        self.assertEqual(ungrounded["verdict"], "UNVERIFIED")
        self.assertFalse(ungrounded["_cacheable"])
        cand["groundingMetadata"] = {"groundingChunks":[{"web":{"uri":"https://example.com"}}]}
        with mock.patch.object(radar, "gemini_post", return_value={"candidates":[cand]}):
            grounded = radar.factcheck_with_search({"title_bm":"Tajuk"})
        self.assertEqual(grounded["verdict"], "TRUE")
        self.assertTrue(grounded["_cacheable"])
        self.assertEqual(grounded["grounding_sources"][0]["url"], "https://example.com")
        self.assertEqual(grounded["sources"], ["example.com"])

    def test_bad_search_source_not_accepted(self):
        metadata = {"groundingMetadata":{"groundingChunks":[
            {"web":{"uri":"javascript:alert(1)"}},
            {"web":{"uri":"https://user@bad.example"}},
            {"web":{"uri":"http://insecure.example"}},
            {"web":{"uri":"https://good.example/article","title":"Cited article"}},
        ]}}
        self.assertEqual(radar.grounding_sources(metadata), [
            {"url":"https://good.example/article","name":"Cited article","title":"Cited article"}])

    def test_daily_main_reuses_fresh_grounded_claim(self):
        import copy
        issue = {"title_bm":"Tajuk","title_en":"Headline","claim":"Claim",
                 "sources":[{"name":"malaymail","title":"Headline","url":"https://example.com/1"}]}
        result = {"verdict":"TRUE","status":"verified_claim","claim":"Claim",
                  "fact_details":"Facts","sources":["PDRM"],"_cacheable":True}
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(radar, "OUT", str(Path(td)/"radar.json")), \
             mock.patch.object(radar, "fetch_signals", return_value=[]), \
             mock.patch.object(radar, "merge_history", return_value=[]), \
             mock.patch.object(radar, "cluster_with_gemini", side_effect=lambda _: [copy.deepcopy(issue)]), \
             mock.patch.object(radar, "backfill_urls", side_effect=lambda i,s:i), \
             mock.patch.object(radar, "extract_breaking_news", return_value=[]), \
             mock.patch.object(radar, "factcheck_with_search", side_effect=lambda _:dict(result)) as fc:
            radar.main()
            radar.main()
            self.assertEqual(fc.call_count, 1)
            data = json.loads(Path(radar.OUT).read_text())
            self.assertEqual(data["top_issues"][0]["fact_check"]["verdict"], "TRUE")
            self.assertNotIn("_cacheable", data["top_issues"][0]["fact_check"])
