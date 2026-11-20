"""Offline tests for cinii_research.py. No network: urllib.request.urlopen is replaced.

Fixtures are real CiNii responses recorded on 2026-11-20 (JST) and trimmed, stored in
references/samples/. nii_doc_example_crid_1390006432294648704.json is NII's own
documented JSON-LD example (support.nii.ac.jp/en/cinii/api/api_outline), used because
the live detail route answered with a firewall challenge when we checked.
"""

import contextlib
import email.utils
import io
import json
import sys
import unittest
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import cinii_research as cr  # noqa: E402

SAMPLES = ROOT / "references" / "samples"
APPID = "SeCrEtAppId123"


def sample(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Base(unittest.TestCase):
    """Route table: list of (predicate(url) -> bool, response or list of responses)."""

    def setUp(self):
        self._urlopen = urllib.request.urlopen
        self.calls = []
        self.routes = []
        self.sleeps = []
        self.err = io.StringIO()
        cr._APPID_NOTE_SHOWN = False

        def fake(req, timeout=None, context=None):
            url = req.full_url
            self.calls.append(req)
            for pred, resp in self.routes:
                if pred(url):
                    r = resp.pop(0) if isinstance(resp, list) and len(resp) > 1 else (
                        resp[0] if isinstance(resp, list) else resp)
                    if isinstance(r, Exception):
                        raise r
                    status, headers, body = r
                    if status >= 400:
                        raise HTTPError(url, status, "err", headers, io.BytesIO(body.encode("utf-8")))
                    return FakeResponse(body.encode("utf-8"), status, headers)
            raise AssertionError(f"unexpected URL {url}")

        urllib.request.urlopen = fake

    def tearDown(self):
        urllib.request.urlopen = self._urlopen

    def client(self, appid: str = "", **kw) -> cr.CiNiiClient:
        return cr.CiNiiClient(appid=appid, min_interval=0, sleep=self.sleeps.append,
                              stderr=self.err, **kw)

    def route(self, fragment: str, *responses):
        self.routes.append((lambda u, f=fragment: f in u, list(responses)))

    def qs(self, i: int = -1) -> dict:
        p = urllib.parse.urlparse(self.calls[i].full_url)
        return {k: v[0] for k, v in urllib.parse.parse_qs(p.query).items()}


OK = lambda body: (200, {"Content-Type": "application/json"}, body)  # noqa: E731
CHALLENGE = (202, {"x-amzn-waf-action": "challenge", "Content-Length": "0"}, "")


class TestSearch(Base):
    def test_url_building_utf8_and_format_json(self):
        self.route("/opensearch/articles", OK(sample("research_articles_title.json")))
        self.client().search(type="articles", title="経済倫理と儒学", creator="谷口",
                             year_from="2005", year_until="2005", language_type="ja")
        url = self.calls[0].full_url
        self.assertIn("title=%E7%B5%8C%E6%B8%88%E5%80%AB%E7%90%86%E3%81%A8%E5%84%92%E5%AD%A6", url)
        q = self.qs()
        self.assertEqual(q["format"], "json")
        self.assertEqual(q["from"], "2005")
        self.assertEqual(q["languageType"], "ja")
        self.assertEqual(q["start"], "1")
        self.assertIn("humanities-skills/cinii-research", self.calls[0].get_header("User-agent"))

    def test_parse_article_hit(self):
        self.route("/opensearch/articles", OK(sample("research_articles_title.json")))
        res = self.client().search(type="articles", title="経済倫理と儒学")
        self.assertEqual(res["status"], "ok")
        self.assertEqual((res["total"], res["start"], res["count"]), (1, 1, 1))
        it = res["items"][0]
        self.assertEqual(it["source_id"], "1520572357593323264")
        self.assertEqual(it["creators"], ["谷口 典子"])
        self.assertEqual(it["date"], "2005-02")
        self.assertEqual(cr.identifier(it, "NAID"), "40007363600")
        self.assertEqual(cr.identifier(it, "ISSN"), "13457977")
        self.assertEqual(cr.identifier(it, "NDL_BIB_ID"), "8002551")
        self.assertEqual(it["publication"]["number"], "6")
        self.assertNotIn("volume", it["publication"])
        roles = {l["role"] for l in it["links"]}
        self.assertEqual(roles, {"permalink", "record_json", "source_record"})
        for i in it["identifiers"]:
            self.assertIsInstance(i["value"], str)
        vias = {f["via"] for f in cr.follow_links(it)}
        self.assertEqual(vias, {"NAID", "ISSN"})

    def test_genuine_zero_results(self):
        self.route("/opensearch/articles", OK(sample("research_articles_zero.json")))
        res = self.client().search(type="articles", title="経済倫理と儒学", creator="ZZZXYZ")
        self.assertEqual(res["status"], "zero")
        self.assertEqual(res["total"], 0)
        self.assertEqual(res["items"], [])

    def test_empty_200_is_not_zero(self):
        self.route("/opensearch/all", OK(""))
        res = self.client().search("儒学")
        self.assertEqual(res["status"], "unavailable")
        self.assertIsNone(res["total"])
        self.assertIn("empty response, cause unknown", res["error"])

    def test_researchers_use_v2_and_parse(self):
        self.route("/opensearch/v2/researchers", OK(sample("research_researchers_v2.json")))
        res = self.client().search("儒学", type="researchers", count=1)
        self.assertIn("/opensearch/v2/researchers?", self.calls[0].full_url)
        it = res["items"][0]
        self.assertEqual(it["type"], "Researcher")
        self.assertEqual(cr.identifier(it, "KAKEN_RESEARCHERS"), "70708031")

    def test_v1_all_is_default_and_v2_flag(self):
        self.route("/opensearch/", OK(sample("research_articles_zero.json")))
        c = self.client()
        c.search("儒学")
        c.search("儒学", v2=True)
        self.assertIn("/opensearch/all?", self.calls[0].full_url)
        self.assertIn("/opensearch/v2/all?", self.calls[1].full_url)

    def test_paging_and_limits(self):
        self.route("/opensearch/articles", OK(sample("research_articles_title.json")))
        self.client().search("儒学", type="articles", start=21, count=200)
        self.assertEqual((self.qs()["start"], self.qs()["count"]), ("21", "200"))
        with self.assertRaises(ValueError):
            self.client().search("儒学", count=201)
        with self.assertRaises(ValueError):
            self.client().search("儒学", start=10001)

    def test_filter_rules(self):
        self.route("/opensearch/", OK(sample("research_articles_zero.json")))
        with self.assertRaises(ValueError):
            self.client().search(type="articles", title="儒学", full_title=True)
        self.client().search(type="books", title="儒学", full_title=True)
        self.assertEqual(self.qs()["isFullTitle"], "true")
        self.client().search("儒学", type="articles", has_fulltext=False)
        self.assertNotIn("hasLinkToFullText", self.qs())
        self.client().search("儒学", type="articles", has_fulltext=True, sortorder=10, data_source="IRDB")
        q = self.qs()
        self.assertEqual((q["hasLinkToFullText"], q["sortorder"], q["dataSourceType"]), ("true", "10", "IRDB"))

    def test_dissertation_date_and_pid_link(self):
        self.route("/opensearch/dissertations", OK(sample("research_dissertations.json")))
        it = self.client().search("儒学", type="dissertations")["items"][0]
        self.assertEqual(it["date"], "2001-02-22")
        self.assertEqual(cr.identifier(it, "DOI"), "10.11501/3181693")
        self.assertIn({"role": "source_record", "url": "https://dl.ndl.go.jp/pid/3181693"}, it["links"])
        self.assertEqual(it["degreeName"], "博士 (文化史学)")

    def test_404_and_403(self):
        self.route("/opensearch/all", (404, {}, ""))
        self.assertEqual(self.client().search("x")["status"], "error")
        self.routes.clear()
        self.route("/opensearch/all", (403, {"Content-Type": "text/html"}, "<html>Forbidden</html>"))
        res = self.client(appid=APPID).search("x")
        self.assertEqual(res["status"], "error")
        self.assertIn("403", res["error"])
        self.assertIn("CINII_APPID", res["error"])

    def test_network_error(self):
        self.route("/opensearch/all", URLError("no route"))
        res = self.client().search("x")
        self.assertEqual(res["status"], "error")
        self.assertIn("network error", res["error"])


class TestRetry(Base):
    def test_429_with_retry_after_seconds_then_ok(self):
        self.route("/opensearch/all", (429, {"Retry-After": "7"}, ""), OK(sample("research_articles_title.json")))
        res = self.client().search("儒学")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(self.sleeps, [7.0])
        self.assertEqual(len(self.calls), 2)

    def test_429_without_retry_after_backoff_then_rate_limited(self):
        self.route("/opensearch/all", (429, {}, ""))
        res = self.client().search("儒学")
        self.assertEqual(res["status"], "rate_limited")
        self.assertEqual(self.sleeps, [5.0, 15.0, 45.0])
        self.assertEqual(len(self.calls), 4)            # first request + 3 retries
        self.assertIsNone(res["total"])
        self.assertIn("retry_at", res)

    def test_retry_after_longer_than_budget_no_early_retry(self):
        self.route("/opensearch/all", (429, {"Retry-After": "120"}, ""))
        res = self.client().search("儒学")
        self.assertEqual(res["status"], "rate_limited")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.sleeps, [])
        self.assertEqual(res["retry_after"], 120.0)

    def test_budget_is_cumulative(self):
        self.route("/opensearch/all", (429, {"Retry-After": "50"}, ""))
        res = self.client().search("儒学")
        self.assertEqual(self.sleeps, [50.0])            # 50 + 50 > 90: stop before the second wait
        self.assertEqual(res["status"], "rate_limited")
        self.assertEqual(len(self.calls), 2)

    def test_retry_after_http_date(self):
        when = datetime.now(timezone.utc) + timedelta(seconds=30)
        self.route("/opensearch/all", (429, {"Retry-After": email.utils.format_datetime(when, usegmt=True)}, ""),
                   OK(sample("research_articles_title.json")))
        self.assertEqual(self.client().search("儒学")["status"], "ok")
        self.assertTrue(25 <= self.sleeps[0] <= 31, self.sleeps)

    def test_invalid_retry_after_treated_as_absent(self):
        self.route("/opensearch/all", (429, {"Retry-After": "soon-ish"}, ""), OK(sample("research_articles_title.json")))
        self.client().search("儒学")
        self.assertEqual(self.sleeps, [5.0])
        self.assertIsNone(cr.parse_retry_after("-5"))
        self.assertIsNone(cr.parse_retry_after(""))
        self.assertEqual(cr.parse_retry_after("12"), 12.0)

    def test_503_over_budget_is_unavailable_not_rate_limited(self):
        self.route("/opensearch/all", (503, {"Retry-After": "600"}, ""))
        res = self.client().search("儒学")
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(len(self.calls), 1)

    def test_throttle_spaces_requests(self):
        t = [100.0]
        c = cr.CiNiiClient(appid="", min_interval=1.0, sleep=lambda s: (self.sleeps.append(s), t.__setitem__(0, t[0] + s)),
                           clock=lambda: t[0], stderr=self.err)
        self.route("/opensearch/all", OK(sample("research_articles_zero.json")))
        c.search("a")
        c.search("b")
        self.assertEqual(self.sleeps, [1.0])


class TestRecord(Base):
    def test_challenge_keeps_summary_no_retry(self):
        hit = cr.CiNiiClient.normalise_research_hit(json.loads(sample("research_articles_title.json"))["items"][0])
        self.route("/crid/", CHALLENGE)
        res = self.client().record("1520572357593323264", summary=hit)
        self.assertEqual(res["status"], "unavailable")
        self.assertIn("browser challenge", res["error"])
        self.assertEqual(len(self.calls), 1)               # no retry, no fallback search needed
        self.assertEqual(res["item"]["title"], "経済倫理と儒学")
        self.assertEqual(cr.identifier(res["item"], "NAID"), "40007363600")
        self.assertIn({"role": "permalink", "url": "https://cir.nii.ac.jp/crid/1520572357593323264"},
                      res["item"]["links"])
        self.assertEqual(res["item"]["status"], "unavailable")

    def test_bare_crid_unavailable_with_permalink_only(self):
        self.route("/crid/", CHALLENGE)
        res = self.client().record("https://cir.nii.ac.jp/crid/1520572357593323264.json")
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["item"]["links"], [{"role": "permalink",
                                                 "url": "https://cir.nii.ac.jp/crid/1520572357593323264"}])
        self.assertIsNone(res["item"]["title"])
        self.assertEqual(len(self.calls), 1)

    def test_title_fallback_reused_only_if_same_crid(self):
        self.route("/crid/", CHALLENGE)
        self.route("/opensearch/all", OK(sample("research_articles_title.json")))
        ok = self.client().record("1520572357593323264", title="経済倫理と儒学")
        self.assertEqual(ok["item"]["title"], "経済倫理と儒学")
        self.assertIn("title search", ok["item"]["summary_source"])
        other = self.client().record("1390006432294648704", title="経済倫理と儒学")
        self.assertIsNone(other["item"]["title"])
        self.assertIn("nothing reused", other["note"])

    def test_summary_with_other_crid_not_used(self):
        self.route("/crid/", CHALLENGE)
        res = self.client().record("1390006432294648704", summary={"source_id": "999", "title": "X"})
        self.assertIsNone(res["item"]["title"])

    def test_books_fallback_names_its_source(self):
        hit = cr.CiNiiClient.normalise_research_hit({
            "@id": "https://cir.nii.ac.jp/crid/1970867909861418798", "title": "日本儒學年表",
            "dc:identifier": [{"@type": "cir:NCID", "@value": "BN03966690"}]})
        self.route("/crid/", CHALLENGE)
        self.route("/ncid/BN03966690.json", OK(sample("books_ncid_BN03966690_trimmed.json")))
        res = self.client().record("1970867909861418798", summary=hit)
        self.assertEqual(res["fallback"]["source"], "cinii_books_ncid")
        self.assertEqual(res["fallback"]["status"], "ok")
        self.assertEqual(res["fallback"]["item"]["source_id"], "BN03966690")

    def test_detail_parser_with_nii_documented_example(self):
        self.route("/crid/", OK(sample("nii_doc_example_crid_1390006432294648704.json")))
        res = self.client().record("1390006432294648704")
        self.assertEqual(res["status"], "ok")
        it = res["item"]
        self.assertEqual(it["source_id"], "1390006432294648704")
        self.assertEqual(it["title"], "共通性と固有性のあいだ")
        self.assertEqual(it["creators"], ["大向 一輝"])
        self.assertEqual(cr.identifier(it, "DOI"), "10.11517/jjsai.36.3_331")   # productIdentifier[].identifier
        self.assertEqual(cr.identifier(it, "NAID"), "130008033475")
        self.assertEqual(cr.identifier(it, "PISSN"), "2188-2266")
        self.assertEqual(it["publication"]["volume"], "36")
        self.assertEqual(it["date"], "2021-05-01")

    def test_related_products_parsed(self):
        d = json.loads(sample("nii_doc_example_crid_1390006432294648704.json"))
        d["relatedProduct"] = [{"@id": "https://cir.nii.ac.jp/crid/111", "@type": "Article",
                                "productIdentifier": [{"@type": "DOI", "@value": "10.1/x"}],
                                "relationType": ["references"]}]
        d["relatedProductListTruncated"] = True
        it = cr.CiNiiClient.parse_detail(d)
        self.assertEqual(it["related"][0]["identifiers"], [{"type": "DOI", "value": "10.1/x"}])
        self.assertTrue(it["related_truncated"])

    def test_bad_crid(self):
        with self.assertRaises(ValueError):
            self.client().record("BN03966690")


class TestBooksAndHoldings(Base):
    def test_books_search_paging_and_ncid(self):
        self.route("p=2", OK(sample("books_search_p2.json")))
        self.route("/books/opensearch/search", OK(sample("books_search_p1.json")))
        c = self.client()
        r1 = c.books_search("日本儒學年表", count=2)
        self.assertEqual((r1["total"], r1["start"], r1["count"]), (3, 1, 2))   # startIndex "0" → start 1
        self.assertEqual(r1["items"][0]["source_id"], "BN03966690")
        self.assertEqual(r1["items"][0]["owner_count"], 50)
        r2 = c.books_search("日本儒學年表", count=2, p=2)
        self.assertEqual(self.qs()["p"], "2")
        self.assertEqual(r2["items"][0]["source_id"], "BN05051729")
        self.assertEqual(r2["start"], 3)                                       # startIndex "2" → start 3

    def test_books_issn_gives_journal_ncid(self):
        self.route("/books/opensearch/search", OK(sample("books_search_issn.json")))
        it = self.client().books_search(issn="13457977", count=1)["items"][0]
        self.assertEqual(it["source_id"], "AA1258552X")
        self.assertEqual(cr.identifier(it, "ISSN"), "13457977")

    def test_ncid_record_owners_repeated_and_missing_opac(self):
        self.route("/ncid/BN03966690.json", OK(sample("books_ncid_BN03966690_trimmed.json")))
        res = self.client().book("BN03966690")
        self.assertEqual(len(self.calls), 1)
        it = res["item"]
        self.assertEqual(it["title"], "日本儒學年表")
        self.assertEqual(it["title_reading"], "ニホン ジュガク ネンピョウ")
        self.assertEqual(it["alternative_titles"], ["日本儒学年表"])
        s = res["holdings_summary"]
        self.assertEqual((s["provider_count"], s["entries"], s["unique_libraries"]), (50, 6, 5))
        self.assertEqual(s["without_opac_link"], 2)
        names = [h["name"] for h in it["holdings"]]
        self.assertIn("オックスフォード大学 ボドリアン図書館", names)

    def test_bad_ncid(self):
        with self.assertRaises(ValueError):
            self.client().book("12345")

    def test_holders_one_call_repeated_ids(self):
        self.route("/opensearch/holder", OK(sample("research_holder_BN03966690_trimmed.json")))
        res = self.client().holders("BN03966690")
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("p", self.qs())
        s = res["holdings_summary"]
        self.assertEqual((s["provider_count"], s["entries"], s["unique_libraries"]), (50, 4, 3))
        hok = [h for h in res["items"] if h["library_id"] == "FA001007"][0]
        roles = {l["role"] for l in hok["links"]}
        self.assertEqual(roles, {"permalink", "library_json", "opac"})

    def test_holders_journal_filters(self):
        self.route("/opensearch/holder", OK(sample("research_holder_AA1258552X_year2005_issue6.json")))
        res = self.client().holders("AA1258552X", year="2005", issue="6")
        q = self.qs()
        self.assertEqual((q["year"], q["issue"]), ("2005", "6"))
        self.assertNotIn("vol", q)
        self.assertEqual(res["filters"], {"year": "2005", "issue": "6"})
        self.assertEqual(res["items"][0]["name"], "人間文化研究機構 国文学研究資料館")

    def test_library(self):
        self.route("/opensearch/library", OK(sample("research_library_FA001007.json")))
        res = self.client().library("FA001007")
        self.assertEqual(res["items"][0]["library_id"], "FA001007")
        self.assertEqual(res["start"], 1)


class TestAppid(Base):
    def test_appid_sent_and_masked_everywhere(self):
        body = sample("research_articles_title.json").replace("count=1", f"count=1&appid={APPID}")
        self.route("/opensearch/all", OK(body))
        res = self.client(appid=APPID).search("儒学", raw=True)
        self.assertEqual(self.qs()["appid"], APPID)
        dumped = json.dumps(res, ensure_ascii=False)
        self.assertNotIn(APPID, dumped)
        self.assertIn("appid=***", res["request_url"])
        self.assertIn("appid=***", res["raw"])
        self.assertEqual(self.err.getvalue(), "")

    def test_appid_masked_in_errors(self):
        self.route("/opensearch/all", (429, {"Retry-After": "999"}, ""))
        res = self.client(appid=APPID).search("儒学")
        self.assertNotIn(APPID, json.dumps(res))

    def test_no_appid_one_note_and_request_sent(self):
        self.route("/opensearch/", OK(sample("research_articles_zero.json")))
        c = self.client()
        c.search("a")
        c.search("b")
        self.client().search("c")                      # a new client in the same process: still one note
        self.assertEqual(len(self.calls), 3)
        self.assertNotIn("appid", self.calls[0].full_url)
        self.assertEqual(self.err.getvalue().count("CINII_APPID"), 1)
        self.assertIn(cr.REGISTER_URL, self.err.getvalue())

    def test_env_var_used(self):
        import os
        old = os.environ.get(cr.APPID_ENV)
        os.environ[cr.APPID_ENV] = "  " + APPID + " "
        try:
            self.route("/opensearch/all", OK(sample("research_articles_zero.json")))
            cr.CiNiiClient(min_interval=0, sleep=self.sleeps.append, stderr=self.err).search("x")
            self.assertEqual(self.qs()["appid"], APPID)
        finally:
            if old is None:
                del os.environ[cr.APPID_ENV]
            else:
                os.environ[cr.APPID_ENV] = old

    def test_cli_json_never_leaks_appid(self):
        import os
        old = os.environ.get(cr.APPID_ENV)
        os.environ[cr.APPID_ENV] = APPID
        try:
            self.route("/crid/", CHALLENGE)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cr._main(["record", "1520572357593323264", "--json", "--raw"])
            self.assertEqual(code, 1)
            self.assertNotIn(APPID, out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["status"], "unavailable")
            self.assertIn(APPID, self.calls[0].full_url)
        finally:
            if old is None:
                del os.environ[cr.APPID_ENV]
            else:
                os.environ[cr.APPID_ENV] = old


class TestCli(Base):
    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cr._main(list(args))
        return code, out.getvalue()

    def test_cli_search_text(self):
        self.route("/opensearch/articles", OK(sample("research_articles_title.json")))
        code, out = self.run_cli("search", "--type", "articles", "--title", "経済倫理と儒学")
        self.assertEqual(code, 0)
        self.assertIn("[ok] total 1", out)
        self.assertIn("経済倫理と儒学", out)
        self.assertIn("NAID 40007363600", out)

    def test_cli_holders_text_and_json(self):
        self.route("/opensearch/holder", OK(sample("research_holder_BN03966690_trimmed.json")))
        code, out = self.run_cli("holders", "BN03966690")
        self.assertIn("unique libraries: 3", out)
        code, out = self.run_cli("holders", "BN03966690", "--json")
        self.assertEqual(json.loads(out)["holdings_summary"]["entries"], 4)

    def test_cli_book_and_books(self):
        self.route("/ncid/", OK(sample("books_ncid_BN03966690_trimmed.json")))
        self.route("/books/opensearch/search", OK(sample("books_search_p1.json")))
        code, out = self.run_cli("book", "BN03966690")
        self.assertIn("北海道大学 附属図書館 (FA001007)", out)
        code, out = self.run_cli("books", "日本儒學年表")
        self.assertIn("held by 50 libraries", out)

    def test_cli_record_challenge_text(self):
        self.route("/crid/", CHALLENGE)
        code, out = self.run_cli("record", "1520572357593323264")
        self.assertEqual(code, 1)
        self.assertIn("browser challenge", out)
        self.assertIn("https://cir.nii.ac.jp/crid/1520572357593323264", out)

    def test_cli_value_error_json(self):
        code, out = self.run_cli("search", "--type", "articles", "--full-title", "--title", "x", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "error")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
