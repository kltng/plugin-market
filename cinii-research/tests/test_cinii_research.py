"""Offline tests for cinii_research.py. No network: urllib.request.urlopen is replaced.

Fixtures are real CiNii responses recorded on 2026-11-20 (JST) and trimmed, stored in
references/samples/. nii_doc_example_crid_1390006432294648704.json is NII's own
documented JSON-LD example (support.nii.ac.jp/en/cinii/api/api_outline), used because
the live detail route answered with a firewall challenge when we checked.
"""

from __future__ import annotations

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
        cr._SHARED.update(last=None, clock=None)

        def fake(req, timeout=None, context=None):
            url = req.full_url
            self.calls.append(req)
            for pred, resp in self.routes:
                if pred(url):
                    r = resp.pop(0) if isinstance(resp, list) and len(resp) > 1 else (
                        resp[0] if isinstance(resp, list) else resp)
                    if callable(r) and not isinstance(r, Exception):
                        r = r(url)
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


def ECHO(name: str):
    """A recorded answer whose channel @id is the URL actually requested.

    Use it when a fixture recorded on one endpoint (e.g. /opensearch/articles) is
    served to another of the same kind (e.g. /opensearch/all) in a test about something else.
    """
    def respond(url: str):
        d = json.loads(sample(name))
        (d["@graph"][0] if "@graph" in d else d)["@id"] = url
        return OK(json.dumps(d, ensure_ascii=False))
    return respond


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
        self.route("/opensearch/", ECHO("research_articles_zero.json"))
        c = self.client()
        c.search("儒学")
        c.search("儒学", v2=True)
        self.assertIn("/opensearch/all?", self.calls[0].full_url)
        self.assertIn("/opensearch/v2/all?", self.calls[1].full_url)

    def test_paging_and_limits(self):
        self.route("/opensearch/articles", OK(sample("research_articles_title.json")))
        self.client().search("儒学", type="articles", start=21, count=200)
        self.assertEqual((self.qs()["start"], self.qs()["count"]), ("21", "200"))
        for bad in ({"count": 201}, {"start": 10001}, {"count": 0}):
            res = self.client().search("儒学", **bad)
            self.assertEqual(res["status"], "error")
            self.assertEqual((res["total"], res["count"], res["items"]), (None, 0, []))
        self.assertEqual(len(self.calls), 1)

    def test_filter_rules(self):
        self.route("/opensearch/", ECHO("research_articles_zero.json"))
        bad = self.client().search(type="articles", title="儒学", full_title=True)
        self.assertEqual(bad["status"], "error")
        self.assertEqual(self.calls, [])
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
        self.route("/opensearch/all", (429, {"Retry-After": "7"}, ""), ECHO("research_articles_title.json"))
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
                   ECHO("research_articles_title.json"))
        self.assertEqual(self.client().search("儒学")["status"], "ok")
        self.assertTrue(25 <= self.sleeps[0] <= 31, self.sleeps)

    def test_invalid_retry_after_treated_as_absent(self):
        self.route("/opensearch/all", (429, {"Retry-After": "soon-ish"}, ""), ECHO("research_articles_title.json"))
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
        self.route("/opensearch/all", ECHO("research_articles_zero.json"))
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
        self.route("/opensearch/all", ECHO("research_articles_title.json"))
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
        self.route("/opensearch/articles", OK(body))
        res = self.client(appid=APPID).search("儒学", type="articles", raw=True)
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
        self.route("/opensearch/", ECHO("research_articles_zero.json"))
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
            self.route("/opensearch/all", ECHO("research_articles_zero.json"))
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
            cr._SHARED.update(last=None, clock=None)  # no real sleeps between CLI runs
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
        self.assertIn("CiNii owner count: 50", out)
        self.assertNotIn("held by", out)
        self.assertNotIn("50 libraries", out)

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


class TestReviewR1(Base):
    """Adversarial tests from code review r1. Each one failed on the code before the fix."""

    def env_appid(self, value):
        import os
        old = os.environ.get(cr.APPID_ENV)
        os.environ[cr.APPID_ENV] = value
        self.addCleanup(lambda: os.environ.__setitem__(cr.APPID_ENV, old) if old is not None
                        else os.environ.pop(cr.APPID_ENV, None))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                cr._SHARED.update(last=None, clock=None)  # no real sleeps between CLI runs
                code = cr._main(list(args))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    # 1 appid never leaves the output boundary
    def test_1_appid_in_item_urls_masked_all_modes(self):
        self.env_appid(APPID)
        d = json.loads(sample("research_articles_title.json"))
        d["items"][0]["link"]["@id"] += "?appid=" + APPID
        d["items"][0]["dc:source"] = [{"@id": "https://example.invalid/item?appid=" + APPID}]
        d["@id"] = "https://cir.nii.ac.jp/opensearch/all?q=x"
        self.route("/opensearch/all", OK(json.dumps(d, ensure_ascii=False)))
        for flags in ([], ["--raw"], ["--json"], ["--json", "--raw"]):
            code, out, err = self.run_cli("search", "儒学", *flags)
            self.assertEqual(code, 0)
            self.assertNotIn(APPID, out, flags)
            self.assertNotIn(APPID, err, flags)
        res = self.client(appid=APPID).search("儒学")
        perma = [l["url"] for l in res["items"][0]["links"] if l["role"] == "permalink"][0]
        self.assertEqual(perma, "https://cir.nii.ac.jp/crid/1520572357593323264")   # no appid at all

    def test_1_appid_in_malformed_input_masked(self):
        self.env_appid(APPID)
        for cmd in ("record", "book"):
            for flags in ([], ["--json"]):
                code, out, err = self.run_cli(cmd, "https://invalid.example/bad?appid=" + APPID, *flags)
                self.assertEqual(code, 1)
                self.assertNotIn(APPID, out + err)
        self.assertEqual(self.calls, [])
        with self.assertRaises(ValueError) as cm:
            self.client(appid=APPID).record("x/" + APPID)
        self.assertNotIn(APPID, str(cm.exception))

    def test_1_appid_in_bad_argument_masked_in_argparse(self):
        self.env_appid(APPID)
        for flags in ([], ["--json"]):
            code, out, err = self.run_cli("search", "--count", APPID, *flags)
            self.assertEqual(code, 2)
            self.assertIn("invalid int value", err)
            self.assertNotIn(APPID, out + err)

    # 2 record returns at once after terminal 503/429/403
    def test_2_record_no_fallback_after_503_403_429(self):
        hit = cr.CiNiiClient.normalise_research_hit({
            "@id": "https://cir.nii.ac.jp/crid/123", "title": "T",
            "dc:identifier": [{"@type": "cir:NCID", "@value": "BN03966690"}]})
        for resp in ((503, {"Retry-After": "120"}, "service maintenance"), (403, {}, "x"),
                     (429, {"Retry-After": "999"}, "")):
            self.calls.clear(); self.routes.clear()
            self.route("/crid/", resp)
            self.route("/opensearch/", ECHO("research_articles_zero.json"))
            self.route("/ncid/", OK(sample("books_ncid_BN03966690_trimmed.json")))
            r1 = self.client().record("123", title="x")
            self.assertEqual(len(self.calls), 1, resp[0])
            r2 = self.client().record("123", summary=hit)
            self.assertEqual(len(self.calls), 2, resp[0])
            self.assertEqual(r2["item"]["title"], "T")       # matching summary still kept
            self.assertNotIn("fallback", r2)
            self.assertNotEqual(r1["status"], "ok")

    # 3 serial across threads and clients
    def test_3_threads_never_overlap(self):
        import threading
        import time as _t
        active, peak = [0], [0]
        lock = threading.Lock()

        def slow(url, accept):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            _t.sleep(0.05)
            with lock:
                active[0] -= 1
            return 200, {}, sample("research_articles_zero.json").encode()

        c = self.client()
        c._http_get = slow
        threads = [threading.Thread(target=c.search, args=(w,)) for w in ("a", "b", "c")]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(peak[0], 1)
        self.assertEqual(self.err.getvalue().count("CINII_APPID"), 1)

    def test_3_two_clients_share_spacing(self):
        t = [100.0]
        clock = lambda: t[0]  # noqa: E731

        def sleep(s):
            self.sleeps.append(s)
            t[0] += s
        self.route("/opensearch/all", ECHO("research_articles_zero.json"))
        a = cr.CiNiiClient(appid="", min_interval=1.0, sleep=sleep, clock=clock, stderr=self.err)
        b = cr.CiNiiClient(appid="", min_interval=1.0, sleep=sleep, clock=clock, stderr=self.err)
        a.search("x")
        b.search("y")
        self.assertEqual(self.sleeps, [1.0])

    # 4 owner count wording and unique IDs
    def test_4_missing_library_id_not_counted(self):
        k = cr.CiNiiClient.parse_books_record({"dc:title": [{"@value": "儒學"}],
                                               "bibo:owner": [{"foaf:name": "Library"}]})
        self.assertEqual(k["holdings_summary"]["entries"], 1)
        self.assertEqual(k["holdings_summary"]["unique_libraries"], 0)

    # 5 unexpected success shapes
    def test_5_bad_success_shapes_are_errors(self):
        for body in ('{"error":"maintenance"}', "null", "[]", '{"items": {"x": 1}, "opensearch:totalResults": 1}'):
            self.routes.clear()
            self.route("/opensearch/all", OK(body))
            res = self.client().search("x", raw=True)
            self.assertEqual(res["status"], "error", body)
            self.assertIn("unexpected response shape", res["error"])
            self.assertEqual(res["raw"], body)

    def test_5_wrong_endpoint_json(self):
        self.route("/opensearch/all", OK(sample("books_search_p1.json")))
        self.route("/opensearch/holder", OK(sample("research_articles_title.json")))
        self.route("/opensearch/library", OK("[]"))
        self.route("/books/opensearch/search", OK(sample("research_articles_title.json")))
        self.route("/ncid/", OK(sample("books_search_p1.json")))
        self.route("/crid/", OK(sample("nii_doc_example_crid_1390006432294648704.json")))
        c = self.client()
        self.assertEqual(c.search("x")["status"], "error")
        self.assertEqual(c.holders("BN03966690")["status"], "error")
        self.assertEqual(c.library("FA001007")["status"], "error")
        self.assertEqual(c.books_search("x")["status"], "error")
        self.assertEqual(c.book("BN03966690")["status"], "error")
        self.assertEqual(c.record("1520572357593323264")["status"], "error")   # @id is another CRID

    # 6 retry budget edges
    def test_6_huge_retry_after(self):
        for value in ("99999999999999", "9" * 320):
            self.calls.clear(); self.routes.clear(); self.sleeps.clear()
            self.route("/opensearch/all", (429, {"Retry-After": value}, ""))
            res = self.client().search("x")
            self.assertEqual(res["status"], "rate_limited")
            self.assertIsNone(res["retry_after"])
            self.assertEqual(res["retry_at"], "unknown")
            self.assertEqual((len(self.calls), self.sleeps), (1, []))
        self.routes.clear()
        self.route("/opensearch/all", (503, {"Retry-After": "9" * 30}, ""))
        self.assertEqual(self.client().search("x")["status"], "unavailable")

    def test_6_spacing_counts_toward_budget(self):
        t = [0.0]

        def sleep(s):
            self.sleeps.append(s)
            t[0] += s
        self.route("/opensearch/all", *[(429, {"Retry-After": v}, "x") for v in ("0", "45", "45", "45")])
        c = cr.CiNiiClient(appid="", min_interval=1.0, sleep=sleep, clock=lambda: t[0], stderr=self.err)
        res = c.search("x")
        self.assertEqual(res["status"], "rate_limited")
        self.assertLessEqual(sum(self.sleeps), 90.0)

    def test_6_incomplete_read_is_error_envelope(self):
        import http.client
        self.route("/opensearch/all", http.client.IncompleteRead(b"part", 100))
        res = self.client().search("x")
        self.assertEqual(res["status"], "error")
        self.assertIn("IncompleteRead", res["error"])

    # 7 raw bodies of terminal responses; challenge body size
    def test_7_terminal_raw_and_challenge_message(self):
        self.route("/opensearch/all", (503, {"Retry-After": "120"}, "service maintenance"))
        res = self.client().search("x", raw=True)
        self.assertEqual(res["raw"], "service maintenance")
        self.routes.clear()
        self.route("/crid/", (202, {"x-amzn-waf-action": "challenge"}, "challenge page"))
        self.calls.clear()
        rec = self.client().record("123")
        self.assertEqual(rec["status"], "unavailable")
        self.assertNotIn("empty body", rec["error"])
        self.assertIn("body of 14 bytes", rec["error"])
        self.assertEqual(len(self.calls), 1)

    # 8 extra cannot bypass the appid policy or the limits
    def test_8_extra_cannot_override(self):
        for extra in ({"appid": "placeholder"}, {"APPID": "x"}, {"format": "rss"},
                      {"count": 201}, {"start": 10001}):
            res = self.client().search("x", extra=extra)
            self.assertEqual(res["status"], "error", extra)
        self.assertEqual(self.calls, [])

    # 10 Korean reading and null dates
    def test_10_korean_reading_and_null_date(self):
        self.route("/ncid/AA12583160.json", OK(sample("books_ncid_AA12583160_trimmed.json")))
        it = self.client().book("AA12583160")["item"]
        self.assertEqual(it["title"], "儒學研究")
        self.assertEqual((it["title_reading"], it["title_reading_language"]), ("유학 연구", "ko"))
        self.assertIsNone(it["date"])
        self.routes.clear()
        self.route("/ncid/BN03966690.json", OK(sample("books_ncid_BN03966690_trimmed.json")))
        it = self.client().book("BN03966690")["item"]
        self.assertEqual(it["title_reading_language"], "ja-hrkt")
        self.assertEqual(it["date"], "1922.11")

    # 11 subjects and related titles
    def test_11_subjects_and_related_title(self):
        it = cr.CiNiiClient.normalise_research_hit({"@id": "https://cir.nii.ac.jp/crid/1",
                                                    "dc:subject": ["人生の意味", "分析哲学"]})
        self.assertEqual(it["subjects"], ["人生の意味", "分析哲学"])
        d = cr.CiNiiClient.parse_detail({"relatedProduct": [{
            "jpcoar:relatedTitle": [{"@language": "en", "@value": "Linked title"}],
            "relationType": ["references"]}]})
        self.assertEqual(d["related"][0]["title"], "Linked title")

    # 15 one item contract; holders position; validation envelope
    def test_15_library_and_holder_items_have_common_fields(self):
        self.route("/opensearch/library", OK(sample("research_library_FA001007.json")))
        self.route("/opensearch/holder", OK(sample("research_holder_BN03966690_trimmed.json")))
        for row in (self.client().library("FA001007")["items"][0],
                    self.client().holders("BN03966690")["items"][0]):
            for key in ("source_id", "title", "creators", "date", "identifiers", "links",
                        "provider", "status", "library_id", "name"):
                self.assertIn(key, row)
            self.assertEqual(row["identifiers"][0]["type"], "FANO")

    def test_15_zero_holders_start_and_text(self):
        zero = json.dumps({"@graph": [{"@id": "https://cir.nii.ac.jp/opensearch/holder?ncid=AA1258552X",
                                       "opensearch:totalResults": 0, "items": []}]})
        self.route("/opensearch/holder", OK(zero))
        res = self.client().holders("AA1258552X", year="1800")
        self.assertEqual((res["status"], res["start"], res["count"]), ("zero", 1, 0))
        code, out, err = self.run_cli("holders", "AA1258552X", "--year", "1800")
        self.assertNotIn("position", out)
        self.assertNotIn("None", out)

    def test_15_cli_search_validation_gives_envelope(self):
        code, out, err = self.run_cli("search", "x", "--count", "500", "--json")
        res = json.loads(out)
        self.assertEqual(code, 1)
        for key in ("status", "total", "start", "count", "items", "error"):
            self.assertIn(key, res)
        self.assertEqual(self.calls, [])


class TestReviewR2(Base):
    """Adversarial tests from code review r2. Each one failed on commit 39d0d15."""

    def research_body(self, path: str, **changes) -> str:
        d = json.loads(sample("research_articles_title.json"))
        d["@id"] = f"https://cir.nii.ac.jp{path}?q=x&format=json"
        d.update(changes)
        return json.dumps(d, ensure_ascii=False)

    # HIGH: an answer from the wrong endpoint is never accepted
    def test_wrong_endpoint_substitutions(self):
        c = self.client()
        cases = [
            (lambda: c.holders("AA1258552X"), "/opensearch/holder", sample("books_search_issn.json")),
            (lambda: c.books_search(issn="13457977"), "/books/opensearch/search",
             sample("research_holder_AA1258552X_year2005_issue6.json")),
            (lambda: c.holders("AA1258552X"), "/opensearch/holder", sample("research_library_FA001007.json")),
            (lambda: c.library("FA001007"), "/opensearch/library",
             sample("research_holder_AA1258552X_year2005_issue6.json")),
            (lambda: c.search("x", type="articles"), "/opensearch/articles",
             self.research_body("/opensearch/articles", **{"opensearch:totalResults": 0})),   # total 0 + a row
            (lambda: c.search("x", type="articles"), "/opensearch/articles",
             json.dumps({"@id": "https://cir.nii.ac.jp/opensearch/articles?q=x",
                         "opensearch:totalResults": 3})),                                 # rows missing
            (lambda: c.search("x"), "/opensearch/all", sample("research_articles_title.json")),  # other path
        ]
        for call, route, body in cases:
            self.routes.clear()
            self.route(route, OK(body))
            res = call()
            self.assertEqual(res["status"], "error", route)
            self.assertIn("unexpected response shape", res["error"])

    def test_wrong_record_ids(self):
        for body in ({"@id": 123}, {"@id": "https://ci.nii.ac.jp/library/123"}, {"@id": "https://cir.nii.ac.jp/crid/999"}):
            self.routes.clear()
            self.route("/crid/", OK(json.dumps(body)))
            res = self.client().record("123")
            self.assertEqual(res["status"], "error", body)
        self.routes.clear()
        self.route("/ncid/", OK(json.dumps({"@graph": [{"@id": "https://ci.nii.ac.jp/library/BN03966690"}]})))
        self.assertEqual(self.client().book("BN03966690")["status"], "error")

    def test_books_zero_and_past_end_without_items(self):
        self.route("p=2", OK(sample("books_search_past_end.json")))
        self.route("/books/opensearch/search", OK(sample("books_search_zero.json")))
        zero = self.client().books_search(title="CiNiiRoundTwoNoSuchBook640739", count=1)
        self.assertEqual((zero["status"], zero["total"], zero["count"]), ("zero", 0, 0))
        past = self.client().books_search(issn="13457977", count=1, p=2)
        self.assertEqual((past["status"], past["total"], past["count"]), ("ok", 1, 0))

    # MEDIUM: another client cannot push a retry past the budget
    def test_budget_with_second_client(self):
        t = [0.0]
        clock = lambda: t[0]  # noqa: E731
        a_sleeps = []
        b = cr.CiNiiClient(appid="", sleep=lambda s: t.__setitem__(0, t[0] + s), clock=clock, stderr=self.err)

        def a_sleep(s):
            a_sleeps.append(s)
            t[0] += s
            if s == 90:
                b.search("y")              # B sends just when A's wait ends
        a = cr.CiNiiClient(appid="", sleep=a_sleep, clock=clock, stderr=self.err)
        self.route("/opensearch/all", (429, {"Retry-After": "90"}, "busy"),
                   ECHO("research_articles_zero.json"), ECHO("research_articles_zero.json"))
        res = a.search("x", raw=True)
        self.assertEqual(res["status"], "rate_limited")
        self.assertEqual(a_sleeps, [90.0])
        self.assertLessEqual(sum(a_sleeps), 90.0)
        self.assertEqual(len(self.calls), 2)          # A once, B once; A did not retry
        self.assertEqual(res["raw"], "busy")

    # MEDIUM: Retry-After parsing
    def test_retry_after_parsing(self):
        self.route("/opensearch/all", (429, {"Retry-After": "9" * 5000}, ""))
        res = self.client().search("x")
        self.assertEqual((res["status"], res["retry_after"], res["retry_at"]), ("rate_limited", None, "unknown"))
        self.routes.clear(); self.calls.clear()
        self.route("/opensearch/all", (429, {"Retry-After": "²"}, ""), ECHO("research_articles_zero.json"))
        self.assertEqual(self.client().search("x")["status"], "zero")
        self.assertEqual(self.sleeps, [5.0])                      # invalid syntax → ordinary backoff
        self.routes.clear()
        self.route("/opensearch/all", (503, {"Retry-After": "1000000001"}, ""))
        res = self.client().search("x")
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["retry_after"], 1000000001.0)        # representable date kept
        self.assertNotEqual(res["retry_at"], "unknown")
        self.assertIsNone(cr.parse_retry_after("٣"))         # non-ASCII digit
        self.assertIsNone(cr.parse_retry_after("1_0"))

    # MEDIUM: redaction keeps the schema; caller links lose appid
    def test_redaction_keeps_schema(self):
        self.route("/opensearch/all", (403, {}, "Refused"))
        for placeholder in ("status", "error"):
            res = self.client(appid=placeholder).search("x")
            self.assertEqual(res["status"], "error")
            self.assertIn("error", res)
            self.assertIn("http_status", res)
            self.assertNotIn("***", list(res))

    def test_caller_link_loses_appid(self):
        self.route("/crid/", (403, {}, ""))
        summary = {"source_id": "123", "links": [{"role": "permalink",
                                                  "url": f"https://cir.nii.ac.jp/crid/123?appid={APPID}&l=en"}]}
        res = self.client(appid=APPID).record("123", summary=summary)
        urls = [l["url"] for l in res["item"]["links"]]
        self.assertTrue(all("appid" not in u for u in urls), urls)
        self.assertIn("https://cir.nii.ac.jp/crid/123?l=en", urls)

    # MEDIUM: extra is validated after merging
    def test_extra_merged_validation(self):
        self.route("/opensearch/", ECHO("research_articles_zero.json"))
        c = self.client()
        for extra in ({"isFullTitle": "true"}, {"count": "1_0"}, {"start": "²"}, {"ncid": "BN03966690"}):
            self.assertEqual(c.search("x", type="articles", extra=extra)["status"], "error", extra)
        self.assertEqual(c.search("x", ncid="BN03966690")["status"], "error")
        self.assertEqual(self.calls, [])
        self.assertEqual(c.search("x", type="articles", extra={"format": "json", "count": "10"})["status"], "zero")
        self.assertEqual((self.qs()["format"], self.qs()["count"]), ("json", "10"))
        self.assertEqual(c.search("x", type="articles", extra={"format": "rss"})["status"], "error")

    # MEDIUM: a failed fallback search keeps its own status and deadline
    def test_fallback_search_deadline(self):
        self.route("/crid/", CHALLENGE)
        self.route("/opensearch/all", (429, {"Retry-After": "120"}, ""))
        res = self.client().record("123", title="x")
        self.assertEqual(res["status"], "unavailable")              # the detail status
        fs = res["fallback_search"]
        self.assertEqual((fs["status"], fs["retry_after"], fs["matched"]), ("rate_limited", 120.0, False))
        self.assertIn("retry_at", fs)
        self.assertNotIn("found no hit", res["note"])
        self.assertIn("could not check", res["note"])

    def test_failed_ncid_fallback_keeps_deadline(self):
        hit = cr.CiNiiClient.normalise_research_hit({
            "@id": "https://cir.nii.ac.jp/crid/123", "dc:identifier": [{"@type": "cir:NCID", "@value": "BN03966690"}]})
        self.route("/crid/", CHALLENGE)
        self.route("/ncid/", (503, {"Retry-After": "300"}, ""))
        fb = self.client().record("123", summary=hit)["fallback"]
        self.assertEqual((fb["status"], fb["retry_after"], fb["item"]), ("unavailable", 300.0, None))

    # LOW: failure contract
    def test_book_failure_has_item_none(self):
        self.route("/ncid/", (403, {}, ""))
        res = self.client().book("BN03966690")
        self.assertIn("item", res)
        self.assertIsNone(res["item"])

    def test_truncated_error_body_keeps_status(self):
        import http.client

        class CutOff(io.BytesIO):
            def read(self, *unused):
                raise http.client.IncompleteRead(b"part", 5)
        err = HTTPError("https://cir.nii.ac.jp/opensearch/all", 503, "x", {"Retry-After": "120"}, CutOff())
        self.route("/opensearch/all", err)
        res = self.client().search("x", raw=True)
        self.assertEqual((res["status"], res["retry_after"], res["raw"]), ("unavailable", 120.0, "part"))
        self.assertIn("cut off", res["error"])


class TestIdFormats(Base):
    """IDs can end in a check character X (regression found live after fix r2)."""

    def test_holder_row_with_fa_id_ending_in_x(self):
        # Real holder answer for BN03966690 (2026-11-20), trimmed to the FA02289X row.
        self.route("/opensearch/holder", OK(sample("research_holder_BN03966690_FA02289X.json")))
        res = self.client().holders("BN03966690")
        self.assertEqual(res["status"], "ok")
        row = res["items"][0]
        self.assertEqual((row["library_id"], row["name"]), ("FA02289X", "九州大学 理系図書館"))
        self.assertEqual(row["identifiers"], [{"type": "FANO", "value": "FA02289X"}])

    def test_all_sample_ids_accepted(self):
        import re
        pats = {"crid": r"https://cir\.nii\.ac\.jp/crid/[0-9]+",
                "ncid": r"https://ci\.nii\.ac\.jp/ncid/[A-Z]{2}[0-9]{7}[0-9X]",
                "library": r"https://ci\.nii\.ac\.jp/library/FA[0-9]{5}[0-9X]"}
        seen = set()
        for f in SAMPLES.glob("*.json"):
            for m in re.finditer(r"https://cir?\.nii\.ac\.jp/(crid|ncid|library)/[0-9A-Za-z]+", f.read_text("utf-8")):
                seen.add(m.group(1))
                self.assertRegex(m.group(0), "^" + pats[m.group(1)] + "$", f.name)
        self.assertEqual(seen, {"crid", "ncid", "library"})
        # the patterns the client uses are the same ones
        check = cr.CiNiiClient._channel("cir.nii.ac.jp", "/opensearch/library", "library")
        body = {"@graph": [{"@id": "https://cir.nii.ac.jp/opensearch/library?name=x",
                            "opensearch:totalResults": 2,
                            "items": [{"@id": "https://ci.nii.ac.jp/library/FA02181X"},
                                      {"@id": "https://ci.nii.ac.jp/library/FA001007"}]}]}
        self.assertEqual(len(check(body)[1]), 2)


class TestReviewR3(Base):
    """Adversarial tests from code review r3. Each one failed on commit 9dd81b6."""

    # HIGH: caller-supplied metadata (including 'source') is sanitized before it is copied
    def test_caller_source_url_is_masked(self):
        hit = cr.CiNiiClient.normalise_research_hit(json.loads(sample("research_articles_title.json"))["items"][0])
        hit["source"] = f"https://cir.nii.ac.jp/opensearch/articles?title=x&appid={APPID}&format=json"
        hit["status"] = f"seen with appid={APPID}"
        self.route("/crid/", CHALLENGE)
        res = self.client(appid=APPID).record(hit["source_id"], summary=hit)
        dumped = json.dumps(res, ensure_ascii=False)
        self.assertNotIn(APPID, dumped)
        self.assertIn("appid=***", res["item"]["source"])
        self.assertEqual(res["status"], "unavailable")          # our own enum value is untouched
        self.assertEqual(res["item"]["status"], "unavailable")

    # MEDIUM: full-width digits typed by a user are accepted and sent as ASCII
    def test_unicode_decimal_paging(self):
        self.route("/opensearch/articles", ECHO("research_articles_title.json"))
        c = self.client()
        self.assertEqual(c.search("歴史", type="articles", count="２", start="３")["status"], "ok")
        self.assertEqual((self.qs()["count"], self.qs()["start"]), ("2", "3"))
        self.assertIn("count=2&", self.calls[-1].full_url + "&")
        c.search("歴史", type="articles", extra={"count": "２"})
        self.assertEqual(self.qs()["count"], "2")
        n = len(self.calls)
        for bad in ("1_0", "²", "-1", "9" * 5000, "２０１"):
            self.assertEqual(c.search("x", type="articles", count=bad)["status"], "error", bad)
        self.assertEqual(len(self.calls), n)
        self.routes.clear()
        self.route("/books/opensearch/search", OK(sample("books_search_p1.json")))
        c.books_search("日本儒學年表", count="２", p="１")
        self.assertEqual((self.qs()["count"], self.qs()["p"]), ("2", "1"))

    # LOW: blank paging values and blank reserved names are errors; defaults only when omitted
    def test_blank_parameters_rejected(self):
        self.route("/opensearch/all", ECHO("research_articles_zero.json"))
        c = self.client(appid=APPID)
        for kwargs in ({"start": ""}, {"count": ""}, {"start": None}, {"count": "  "},
                       {"extra": {"appid": ""}}, {"extra": {"format": ""}}, {"extra": {"count": None}},
                       {"extra": {"start": ""}}):
            self.assertEqual(c.search("x", **kwargs)["status"], "error", kwargs)
        self.assertEqual(self.calls, [])
        self.assertEqual(c.search("x")["status"], "zero")         # omitted → defaults
        self.assertEqual((self.qs()["start"], self.qs()["count"]), ("1", "20"))
        self.assertEqual(c.search("x", title="", extra={"creator": ""})["status"], "zero")  # blank filters dropped
        self.assertNotIn("title", self.qs())


class TestSkillImport(unittest.TestCase):
    """The SKILL.md Python example must work in the same interpreter as ndl-search."""

    def test_example_imports_with_ndl_search(self):
        import re
        import subprocess
        repo = ROOT.parent
        if not (repo / "ndl-search" / "scripts" / "ndl_search.py").exists():
            self.skipTest("ndl-search is not next to cinii-research")
        block = re.search(r"```python\n(.*?)```", (ROOT / "SKILL.md").read_text("utf-8"), re.S).group(1)
        imports = [l for l in block.splitlines() if l.startswith(("import ", "sys.path", "from "))]
        self.assertIn('sys.path.insert(0, "cinii-research/scripts")', "\n".join(imports))
        self.assertIn("from cinii_research import CiNiiClient, identifier, follow_links", imports)
        ndl = ['sys.path.insert(0, "ndl-search/scripts")', "import ndl_search"]
        check = ["assert cinii_research_ok", "print('both imported')"]
        for order in (imports + ndl, ["import sys"] + ndl + imports):
            code = "\n".join(order + ["import cinii_research as cr, ndl_search",
                                       "cinii_research_ok = callable(CiNiiClient) and hasattr(ndl_search, '__file__')"]
                             + check)
            done = subprocess.run([sys.executable, "-I", "-B", "-c", code], cwd=str(repo),
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("both imported", done.stdout)


if __name__ == "__main__":
    unittest.main()
