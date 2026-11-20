"""Offline tests for ndl_search.py. No network: urllib.request.urlopen is replaced.

Fixtures:
- REAL: files in ../references/samples/ and ./fixtures/ are real NDL answers recorded on
  2026-11-20 JST (file names give the request). fixtures/*_dcndl_string.xml and
  fixtures/*_dpid-ARinternet_*.xml were recorded by the spec reviewer;
  fixtures/*_dcndl_v3_string.xml, *_R100000092-I2324_418254_* and *_isbn-400430105X_* by
  the code reviewer (rounds 1 and 2).
- SYNTHETIC: strings defined in this file. They copy the shape of real answers but are
  made up for a test; each one says so.
"""

import contextlib
import email.message
import email.utils
import http.client
import io
import json
import re
import sys
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.error import HTTPError, URLError

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(SKILL))

from scripts import ndl_search  # noqa: E402
from scripts.ndl_search import NDLSearch  # noqa: E402

SAMPLES = SKILL / "references" / "samples"


def real(name: str) -> str:
    p = SAMPLES / name
    if not p.exists():
        p = HERE / "fixtures" / name
    return p.read_text(encoding="utf-8")


# REAL answers (2026-11-20 JST)
OS_REAL = real("2026-11-20_opensearch_title-jugaku-nenpyo_publisher-shibunkai.xml")
OS_ZERO_REAL = real("2026-11-20_opensearch_zero-results.xml")
SRU_V3_REAL = real("2026-11-20_sru_itemno-R100000002-I000000583552_dcndl_v3.xml")
SRU_V3_STRING_REAL = real("2026-11-20_sru_itemno-R100000002-I000000583552_dcndl_v3_string.xml")
SRU_V2_STRING_REAL = real("2026-11-20_sru_title-jugaku-nenpyo_dcndl_string.xml")
SRU_ZERO_REAL = real("2026-11-20_sru_zero-results.xml")
ERROR_429_REAL = real("2026-11-20_http429_rate-limited.xml")
MANIFEST_REAL = real("2026-11-20_iiif_manifest_969133.json")
OS_ARPUB_REAL = real("2026-11-20_opensearch_dpid-ARinternet_title-jugaku-nenpyo_cnt-2.xml")
SRU_KYUSHU_REAL = real("2026-11-20_sru_itemno-R100000092-I2324_418254_dcndl_v3.xml")
SRU_XISBN_REAL = real("2026-11-20_sru_isbn-400430105X_dcndl_v3.xml")
SRU_1000732_REAL = real("2026-11-20_sru_itemno-R100000039-I1000732_dcndl.xml")   # spec reviewer's capture

# SYNTHETIC: an OpenSearch item with an item number that has an "_" part. The ID
# R100000092-I2324_418254 was seen live (code review, 2026-11-20); the rest is made up.
OS_SUFFIX_SYNTH = """<rss xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:openSearch="http://a9.com/-/spec/opensearchrss/1.0/" version="2.0"><channel>
<openSearch:totalResults>8856</openSearch:totalResults><openSearch:startIndex>1</openSearch:startIndex>
<item><title>愛謂編　上</title><link>https://ndlsearch.ndl.go.jp/books/R100000092-I2324_418254</link>
<guid isPermaLink="true">https://ndlsearch.ndl.go.jp/books/R100000092-I2324_418254</guid><dc:title>愛謂編　上</dc:title></item>
</channel></rss>"""

RDF_OPEN = ('<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:dcndl="http://ndl.go.jp/dcndl/terms/" '
            'xmlns:foaf="http://xmlns.com/foaf/0.1/">')

# SYNTHETIC dcndl (v2) record: two BibResource blocks with the same about. Each block
# carries a different identifier, so both halves must be read.
RECORD_V2_SYNTH = RDF_OPEN + """
<dcndl:BibAdminResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864">
  <dcndl:bibRecordCategory>R100000002</dcndl:bibRecordCategory>
</dcndl:BibAdminResource>
<dcndl:BibResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864#material">
  <dcterms:identifier rdf:datatype="http://ndl.go.jp/dcndl/terms/JPNO">43025433</dcterms:identifier>
  <dcterms:title>宋元明清儒学年表</dcterms:title>
  <dcterms:creator><foaf:Agent rdf:about="http://id.ndl.go.jp/auth/entity/00100859">
    <foaf:name>今関, 寿麿, 1884-1970</foaf:name></foaf:Agent></dcterms:creator>
</dcndl:BibResource>
<dcndl:BibResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864#material">
  <dcterms:identifier rdf:datatype="http://ndl.go.jp/dcndl/terms/NDLBibID">000000572864</dcterms:identifier>
  <dcterms:issued rdf:datatype="http://purl.org/dc/terms/W3CDTF">1919</dcterms:issued>
</dcndl:BibResource>
<dcndl:Item rdf:about="https://ndlsearch.ndl.go.jp/books/R100000001-I0311159156#item">
  <dcndl:holdingAgent><foaf:Agent><foaf:name>岩手県立図書館</foaf:name></foaf:Agent></dcndl:holdingAgent>
  <dcndl:callNumber>１２５／イ２／１</dcndl:callNumber>
</dcndl:Item>
</rdf:RDF>"""

# SYNTHETIC v3 record: one item carries BOTH a holding agent and a PID link; another
# record has no bibRecordCategory and only an English provenance name.
RECORD_MIXED_SYNTH = RDF_OPEN + """
<dcndl:BibAdminResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000039-I000001">
  <dcterms:provenance><rdf:Description><foaf:name xml:lang="en">Some Collection</foaf:name></rdf:Description></dcterms:provenance>
</dcndl:BibAdminResource>
<dcndl:BibResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000039-I000001#material">
  <dcterms:title>試験</dcterms:title>
</dcndl:BibResource>
<dcndl:Item rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000001#item">
  <dcndl:holdingAgent><foaf:Agent><foaf:name xml:lang="ja">国立国会図書館</foaf:name>
    <dcterms:identifier rdf:datatype="http://ndl.go.jp/dcndl/terms/NDLLibCode">0000</dcterms:identifier></foaf:Agent></dcndl:holdingAgent>
  <rdfs:seeAlso rdf:resource="https://dl.ndl.go.jp/pid/1234567"/>
  <dcndl:callNumber>A-1</dcndl:callNumber>
</dcndl:Item>
</rdf:RDF>"""


def sru_answer(records, total, next_pos="2", facets=True, packing="xml"):
    """SYNTHETIC SRU envelope around the given rdf:RDF strings."""
    recs = ""
    for n, r in enumerate(records, 1):
        data = r if packing == "xml" else r.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        recs += (f"<record><recordSchema>info:srw/schema/1/dc-v1.1</recordSchema>"
                 f"<recordPacking>{packing}</recordPacking><recordData>{data}</recordData>"
                 f"<recordPosition>{n}</recordPosition></record>")
    nxt = f"<nextRecordPosition>{next_pos}</nextRecordPosition>" if next_pos is not None else ""
    fac = ("<extraResponseData><facets><lst name=\"REPOSITORY_NO\"><int name=\"R100000002\">3</int></lst>"
           "</facets></extraResponseData>") if facets else ""
    return (f'<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/"><version>1.2</version>'
            f"<numberOfRecords>{total}</numberOfRecords>{nxt}{fac}<records>{recs}</records>"
            f"</searchRetrieveResponse>")


def rdf_with_token(token):
    """SYNTHETIC minimal v3 record with a given item number."""
    return RDF_OPEN + (f'<dcndl:BibAdminResource rdf:about="https://ndlsearch.ndl.go.jp/books/{token}">'
                       f'<dcndl:bibRecordCategory>{token.split("-")[0]}</dcndl:bibRecordCategory>'
                       f'</dcndl:BibAdminResource><dcndl:BibResource rdf:about="https://ndlsearch.ndl.go.jp/books/'
                       f'{token}#material"><dcterms:title>{token}</dcterms:title></dcndl:BibResource></rdf:RDF>')


# ── fake transport ──────────────────────────────────────────────

class FakeResponse(io.BytesIO):
    def __init__(self, body, status, headers, incomplete=False):
        super().__init__(body)
        self.status = status
        self.headers = headers
        self._incomplete = incomplete

    def read(self, *a):
        data = super().read(*a)
        if self._incomplete:
            raise http.client.IncompleteRead(data, 12)
        return data

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TruncatedHTTPError(HTTPError):
    def read(self, *a):
        raise http.client.IncompleteRead(b"partial 503 b", 12)


def _headers(d):
    m = email.message.Message()
    for k, v in (d or {}).items():
        m[k] = v
    return m


class HookLock:
    """Wraps the module lock. After the outermost release it runs a hook once, in the
    same thread: this is the moment another caller would get the lock."""

    def __init__(self):
        self._lock = threading.RLock()
        self._depth = 0
        self.hook = None

    def __enter__(self):
        self._lock.acquire()
        self._depth += 1
        return self

    def __exit__(self, *exc):
        self._depth -= 1
        outer = self._depth == 0
        self._lock.release()
        if outer and self.hook:
            h, self.hook = self.hook, None
            h()
        return False


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class Base(unittest.TestCase):
    def setUp(self):
        ndl_search._reset_shared()
        self._orig = urllib.request.urlopen
        self.calls = []
        self.queue = []

        def fake(req, timeout=None, context=None):
            self.calls.append(req)
            item = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
            if isinstance(item, Exception):
                raise item
            status, headers, body = item[:3]
            flag = item[3] if len(item) > 3 else None
            body = body.encode("utf-8") if isinstance(body, str) else body
            if status >= 400:
                cls = TruncatedHTTPError if flag == "truncated" else HTTPError
                raise cls(req.full_url, status, "err", _headers(headers), io.BytesIO(body))
            return FakeResponse(body, status, _headers(headers), incomplete=(flag == "truncated"))

        urllib.request.urlopen = fake
        self.clock = Clock()
        self.api = NDLSearch(min_interval=0, sleep=self.clock.sleep, clock=self.clock.now)

    def tearDown(self):
        urllib.request.urlopen = self._orig
        ndl_search._reset_shared()

    def respond(self, *items):
        self.queue = list(items)

    def qs(self, n=0):
        p = urllib.parse.urlparse(self.calls[n].full_url)
        return {k: v[0] for k, v in urllib.parse.parse_qs(p.query).items()}


# ── URL building and input validation ──────────────────────────

class Round2Test(Base):
    """Findings of the round 2 code review."""

    def test_hold_published_before_lock_release_terminal(self):      # r2 finding 1
        lock = HookLock()
        orig = ndl_search._LOCK
        ndl_search._LOCK = lock
        try:
            a = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)
            b = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)
            self.respond((429, {}, ERROR_429_REAL))
            b_result = []

            def arm_after_fourth(req, timeout=None, _orig=urllib.request.urlopen):
                if len(self.calls) == 3:            # this is A's 4th (final) request
                    lock.hook = lambda: b_result.append(b.search(any="日本"))
                return _orig(req)
            urllib.request.urlopen = arm_after_fourth
            env = a.search(any="日本")
            self.assertEqual(env["status"], "rate_limited")
            self.assertEqual(len(self.calls), 4)                # B sent nothing
            self.assertEqual(b_result[0]["status"], "rate_limited")
            self.assertIn("No request was sent", b_result[0]["error"])
            self.assertIn("our choice", b_result[0]["error"])
        finally:
            ndl_search._LOCK = orig

    def test_hold_published_during_retry_wait(self):                 # r2 finding 1
        lock = HookLock()
        orig = ndl_search._LOCK
        ndl_search._LOCK = lock
        times = []
        try:
            a = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)
            b = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)
            self.respond((429, {"Retry-After": "30"}, ERROR_429_REAL), (200, {}, OS_REAL), (200, {}, OS_REAL))

            def timed(req, timeout=None, _orig=urllib.request.urlopen):
                times.append(self.clock.t)
                if len(times) == 1:
                    lock.hook = lambda: b.search(any="日本")
                return _orig(req)
            urllib.request.urlopen = timed
            self.assertEqual(a.search(any="日本")["status"], "ok")
            self.assertEqual(len(times), 3)
            self.assertGreaterEqual(times[1] - times[0], 30.0)   # B waited for A's Retry-After
            self.assertGreaterEqual(times[2] - times[1], 2.0)    # A's retry kept the spacing
        finally:
            ndl_search._LOCK = orig

    def test_budget_with_second_client(self):                        # r2 finding 2
        a_sleeps = []
        b = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)

        def a_sleep(s):
            a_sleeps.append(s)
            self.clock.sleep(s)
            if s == 90:
                b.search(any="y")                  # B sends just when A's wait ends
        a = NDLSearch(min_interval=2.0, sleep=a_sleep, clock=self.clock.now)
        self.respond((429, {"Retry-After": "90"}, "busy"), (200, {}, OS_REAL), (200, {}, OS_REAL))
        env = a.search(any="x", raw=True)
        self.assertEqual(env["status"], "rate_limited")
        self.assertEqual(a_sleeps, [90.0])
        self.assertEqual(len(self.calls), 2)      # A once, B once; A did not retry past its budget
        self.assertEqual(env["raw"], "busy")

    def test_official_url_forms(self):                               # r2 finding 3
        self.assertEqual(ndl_search.parse_item_number(
            "https://ndlsearch.ndl.go.jp/en/books/R100000002-I000000583552"), "R100000002-I000000583552")
        self.respond((200, {}, SRU_V3_REAL))
        self.api.record("https://ndlsearch.ndl.go.jp/en/books/R100000002-I000000583552")
        self.assertEqual(self.qs()["query"], 'itemno = "R100000002-I000000583552"')
        for v in ("https://dl.ndl.go.jp/pid/969133/1/15", "https://dl.ndl.go.jp/pid/969133/1",
                  "https://dl.ndl.go.jp/ja/pid/969133/1/15"):
            self.assertEqual(ndl_search.parse_pid(v), "969133", v)
        for bad in ("https://example.org/en/books/R100000002-I000000583552",
                    "https://ndlsearch.ndl.go.jp/fr/books/R100000002-I000000583552",
                    "https://ndlsearch.ndl.go.jp/en/books/R100000002-I0000x!",
                    "https://example.org/pid/969133/1/15",
                    "https://dl.ndl.go.jp/pid/969133/1/15/3",
                    "https://dl.ndl.go.jp/pid/969133/a"):
            self.assertIsNone(ndl_search.parse_item_number(bad) if "books" in bad else ndl_search.parse_pid(bad), bad)

    def test_per_item_rights_and_access_kept(self):                  # r2 finding 4
        self.respond((200, {}, SRU_KYUSHU_REAL))
        it = self.api.record("R100000092-I2324_418254")["items"][0]
        src = it["source_records"][0]
        self.assertEqual([r["text"] for r in src["rights_statements"]],
                         ["本資料の二次利用には事前の利用申請が必要です",
                          "Advance application is required to reuse the material",
                          "https://www.lib.kyushu-u.ac.jp/ja/services/visitors/copyright-guidance",
                          "https://www.lib.kyushu-u.ac.jp/en/services/visitors/copyright-guidance"])
        self.assertEqual(it["provider"]["effective_terms"]["basis"], "record_rights")   # metadata: CC0
        self.respond((200, {}, SRU_XISBN_REAL))
        it = self.api.record(isbn="400430105X")["items"][0]
        dc = next(d for d in it["digital_copies"] if d["pid"] == "13145345")
        self.assertEqual(dc["access_rights"], ["国立国会図書館内限定公開", "図書館・個人送信対象外"])
        self.assertEqual(dc["call_numbers"], ["FA25-E174"])
        self.respond((200, {}, SRU_V3_REAL))
        dc = self.api.record("R100000002-I000000583552")["items"][0]["digital_copies"][0]
        self.assertEqual(dc["call_numbers"], ["R121.3-Sh21ウ"])
        self.assertEqual(dc["rights_statements"], [{"text": "pdm"}])

    def test_per_item_rights_in_text(self):                          # r2 finding 4
        self.respond((200, {}, SRU_KYUSHU_REAL))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ndl_search._print_env(self.api.record("R100000092-I2324_418254"), True)
        self.assertIn("rights statement: Advance application is required to reuse the material", out.getvalue())
        self.respond((200, {}, SRU_XISBN_REAL))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ndl_search._print_env(self.api.record(isbn="400430105X"), True)
        self.assertIn("国立国会図書館内限定公開; 図書館・個人送信対象外", out.getvalue())
        self.assertIn("call no. FA25-E174", out.getvalue())

    def test_restored_opensearch_next_start(self):                   # r2 finding 5
        self.respond((200, {}, OS_ARPUB_REAL))
        env = self.api.search(title="儒学年表", dpid="ARinternet", cnt=2)
        self.assertEqual((env["total"], env["count"], env["next_start"]), (3, 2, 3))

    def test_restored_opensearch_readings(self):                     # r2 finding 5
        self.respond((200, {}, OS_REAL))
        a = self.api.search(title="儒学年表", publisher="斯文会", cnt=2)["items"][0]
        self.assertEqual(a["title_reading"], "ニホン ジュガク ネンピョウ")
        self.assertEqual(a["creator_readings"], ["シブンカイ"])

    def test_restored_opensearch_ndc(self):                          # r2 finding 5
        self.respond((200, {}, OS_REAL))
        a = self.api.search(title="儒学年表", publisher="斯文会", cnt=2)["items"][0]
        self.assertIn({"type": "NDC", "value": "121"}, a["identifiers"])

    def test_restored_copy_access_rights(self):                      # r2 finding 5
        self.respond((200, {}, SRU_V3_REAL))
        dc = self.api.record("R100000002-I000000583552")["items"][0]["digital_copies"][0]
        self.assertEqual(dc["access_rights"], ["インターネット公開"])


class FinalReviewTest(Base):
    """Findings of the final release review."""

    def test_spacing_longer_than_budget(self):                       # final finding 1
        api = NDLSearch(min_interval=120, sleep=self.clock.sleep, clock=self.clock.now)
        self.respond((200, {}, OS_REAL))
        self.assertEqual(api.search(title="儒学年表")["status"], "ok")
        env = api.search(title="儒学年表", idx=3)
        self.assertEqual((env["status"], env["limited_by"], env["start"]), ("rate_limited", "client", 3))
        self.assertAlmostEqual(env["retry_after"], 120.0, delta=0.01)
        self.assertIn("No request was sent", env["error"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.clock.sleeps, [])

    def test_wait_budget_smaller_than_spacing(self):                 # final finding 1
        api = NDLSearch(min_interval=2.0, wait_budget=1, sleep=self.clock.sleep, clock=self.clock.now)
        self.respond((200, {}, SRU_V3_REAL))
        self.assertEqual(api.record("R100000002-I000000583552")["status"], "ok")
        env = api.record("R100000002-I000000583552")
        self.assertEqual((env["status"], env.get("limited_by")), ("rate_limited", "client"))
        self.assertEqual(len(self.calls), 1)

    def test_material_access_rights_kept(self):                      # final finding 2
        self.respond((200, {}, SRU_1000732_REAL))
        it = self.api.record("R100000039-I1000732")["items"][0]
        rec = [{"value": "インターネット公開", "source": "dcndl:BibResource (record level)"}]
        self.assertEqual(it["material_access_rights"], rec)
        dc = it["digital_copies"][0]
        self.assertEqual((dc["pid"], dc["material_access_rights"]), ("1000732", rec))
        out = io.StringIO()
        self.respond((200, {}, SRU_1000732_REAL))
        with contextlib.redirect_stdout(out):
            ndl_search._print_env(self.api.record("R100000039-I1000732"), True)
        self.assertIn("access (record level): インターネット公開", out.getvalue())

    def test_example_imports_alongside_cinii(self):                  # final finding 3
        import subprocess
        cinii = SKILL.parent / "cinii-research" / "scripts"
        if not (cinii / "cinii_research.py").exists():
            self.skipTest("cinii-research is not next to ndl-search")
        head = ExampleTest.example(self).split("api = NDLSearch()")[0]
        for first in ("cinii", "ndl"):
            prog = ("import sys\n"
                    f"sys.path.insert(0, {str(cinii)!r})\n"
                    + ("import cinii_research\n" if first == "cinii" else "")
                    + head
                    + ("import cinii_research\n" if first == "ndl" else "")
                    + "assert NDLSearch.__module__ == 'ndl_search'\n"
                    + "assert hasattr(cinii_research, 'CiNiiClient')\n")
            r = subprocess.run([sys.executable, "-B", "-c", prog], cwd=str(SKILL.parent),
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{first} first: {r.stderr[-400:]}")


class URLTest(Base):
    def test_opensearch_url_is_utf8_and_skips_empty(self):
        self.respond((200, {}, OS_REAL))
        self.api.search(title="儒學年表", publisher="斯文会", cnt=2)
        url = self.calls[0].full_url
        self.assertTrue(url.startswith("https://ndlsearch.ndl.go.jp/api/opensearch?"))
        self.assertIn("title=%E5%84%92%E5%AD%B8%E5%B9%B4%E8%A1%A8", url)
        self.assertNotIn("creator=", url)
        self.assertEqual((self.qs()["cnt"], self.qs()["idx"]), ("2", "1"))

    def test_user_agent_is_descriptive(self):
        self.respond((200, {}, OS_REAL))
        self.api.search(any="儒学")
        ua = self.calls[0].get_header("User-agent")
        self.assertIn("humanities-skills/ndl-search/", ua)
        self.assertIn("github.com/kltng/humanities-skills", ua)

    def test_cql_quotes_escapes_and_whitelists(self):
        self.assertEqual(NDLSearch.cql(title="儒学年表", from_="1900", until="1950"),
                         'title = "儒学年表" AND from = "1900" AND until = "1950"')
        self.assertEqual(NDLSearch.cql(title='a "b"'), 'title = "a \\"b\\""')
        with self.assertRaises(ValueError):
            NDLSearch.cql(title=None)
        with self.assertRaises(ValueError):                 # finding 16: unknown index name
            NDLSearch.cql(**{'title="x" OR anywhere': "y"})

    def test_sru_url_asks_for_xml_packing(self):
        self.respond((200, {}, SRU_V3_REAL))
        self.api.record("https://ndlsearch.ndl.go.jp/books/R100000002-I000000583552")
        q = self.qs()
        self.assertEqual((q["operation"], q["recordPacking"], q["recordSchema"]),
                         ("searchRetrieve", "xml", "dcndl_v3"))
        self.assertEqual(q["query"], 'itemno = "R100000002-I000000583552"')
        self.assertNotIn("onlyBib", q)

    def test_record_lookups(self):
        self.respond((200, {}, SRU_V3_REAL))
        self.api.record(jpno="43036177")
        self.api.record(isbn="978-4-8447-0236-8")
        self.assertEqual(self.qs(0)["query"], 'jpno = "43036177"')
        self.assertEqual(self.qs(1)["query"], 'isbn = "9784844702368"')

    def test_item_number_keeps_suffix_roundtrip(self):          # finding 1
        self.respond((200, {}, OS_SUFFIX_SYNTH))
        env = self.api.search(any="儒学", cnt=1)
        tok = env["items"][0]["source_id"]
        self.assertEqual(tok, "R100000092-I2324_418254")
        self.respond((200, {}, sru_answer([rdf_with_token(tok)], 1, "0")))
        self.api.record(tok)
        self.assertEqual(self.qs(1)["query"], 'itemno = "R100000092-I2324_418254"')
        self.assertEqual(ndl_search.parse_item_number("R100000146-I106433_BB00083761"),
                         "R100000146-I106433_BB00083761")

    def test_bad_inputs_never_reach_the_network(self):           # findings 1, 16
        bad = [lambda: self.api.record("junkR100000146-I106433_BB00083761!"),
               lambda: self.api.record("https://example.org/books/R100000002-I000000583552"),
               lambda: self.api.record("not a token"),
               lambda: self.api.record(),
               lambda: self.api.record(jpno="x"),
               lambda: self.api.record(isbn="---"),
               lambda: self.api.sru(""),
               lambda: self.api.sru("   "),
               lambda: self.api.search(any="   "),
               lambda: self.api.search(dpid="ndl-dl"),
               lambda: self.api.search(title="x", from_="19xx"),
               lambda: self.api.manifest("https://example.org/?x=dl.ndl.go.jp/pid/969133"),
               lambda: self.api.manifest("abc"),
               lambda: self.api.sru("title=x", schema="dc")]            # finding 6: dc removed
        for f in bad:
            with self.assertRaises(ValueError):
                f()
        self.assertEqual(self.calls, [])

    def test_pid_forms(self):
        for v in ("969133", "info:ndljp/pid/969133", "https://dl.ndl.go.jp/pid/969133",
                  "https://www.dl.ndl.go.jp/pid/969133/"):
            self.assertEqual(ndl_search.parse_pid(v), "969133")


# ── transport: lock, spacing, retries, truncation, cooldown ────

class TransportTest(Base):
    def test_one_request_at_a_time_across_threads_and_clients(self):   # finding 9
        state = {"now": 0, "peak": 0}
        lock = threading.Lock()

        def slow(req, timeout=None, context=None):
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
            time.sleep(0.05)
            with lock:
                state["now"] -= 1
            return FakeResponse(OS_REAL.encode(), 200, _headers({}))

        urllib.request.urlopen = slow
        for same in (True, False):
            ndl_search._reset_shared()
            state.update(now=0, peak=0)
            a = NDLSearch(min_interval=0)
            b = a if same else NDLSearch(min_interval=0)
            barrier = threading.Barrier(2)
            out = []

            def go(c):
                barrier.wait(timeout=2)
                out.append(c.search(any="x")["status"])

            ts = [threading.Thread(target=go, args=(c,)) for c in (a, b)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(out, ["ok", "ok"])
            self.assertEqual(state["peak"], 1, f"same client={same}")

    def test_spacing_shared_by_two_clients(self):
        a = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)
        b = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)
        self.respond((200, {}, OS_REAL))
        a.search(any="a")
        b.search(any="b")
        self.assertEqual(self.clock.sleeps, [2.0])

    def test_429_without_retry_after_backs_off_then_gives_up(self):
        self.respond((429, {}, ERROR_429_REAL))
        env = self.api.search(any="日本", idx=7)
        self.assertEqual(env["status"], "rate_limited")
        self.assertEqual(len(self.calls), 4)                   # first try + 3 retries
        self.assertEqual(self.clock.sleeps, [5.0, 15.0, 45.0])
        self.assertIn("concurrent-access limit", env["error"])
        self.assertEqual(env["start"], 7)                      # finding 15
        self.assertIsNone(env["retry_after"])
        self.assertEqual(env["retry_at"], "unknown")

    def test_429_then_success(self):
        self.respond((429, {"Retry-After": "2"}, ERROR_429_REAL), (200, {}, OS_REAL))
        self.assertEqual(self.api.search(any="日本")["status"], "ok")
        self.assertEqual(self.clock.sleeps, [2.0])

    def test_retry_after_http_date(self):
        when = email.utils.formatdate(time.time() + 7, usegmt=True)
        self.respond((429, {"Retry-After": when}, ERROR_429_REAL), (200, {}, OS_REAL))
        self.api.search(any="日本")
        self.assertAlmostEqual(self.clock.sleeps[0], 7.0, delta=1.5)

    def test_budget_includes_spacing(self):                     # finding 10
        api = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)
        self.respond((429, {"Retry-After": "0"}, "x"), (429, {"Retry-After": "90"}, "x"), (200, {}, OS_REAL))
        env = api.search(any="日本")
        self.assertEqual(env["status"], "rate_limited")
        self.assertEqual(len(self.calls), 2)
        self.assertLessEqual(sum(self.clock.sleeps), 90.0)
        self.assertEqual(env["retry_after"], 90.0)

    def test_huge_retry_after_does_not_crash(self):             # finding 10
        self.respond((503, {"Retry-After": "9" * 500}, "server text"))
        env = self.api.search(any="日本", raw=True)
        self.assertEqual(env["status"], "unavailable")         # C2: 503 → unavailable
        self.assertEqual(env["retry_at"], "unknown")
        self.assertIsNone(env["retry_after"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(env["raw"], "server text")

    def test_fractional_retry_after_is_invalid(self):           # finding 10
        self.respond((429, {"Retry-After": "1.5"}, ERROR_429_REAL), (200, {}, OS_REAL))
        self.api.search(any="日本")
        self.assertEqual(self.clock.sleeps, [5.0])
        self.assertIsNone(ndl_search.parse_retry_after("1.5"))
        self.assertIsNone(ndl_search.parse_retry_after("１２"))   # not ASCII digits

    def test_retry_after_beyond_budget_is_reported_not_waited(self):
        self.respond((429, {"Retry-After": "120"}, ERROR_429_REAL))
        env = self.api.search(any="日本")
        self.assertEqual((len(self.calls), self.clock.sleeps, env["status"]), (1, [], "rate_limited"))
        self.assertEqual(env["retry_after"], 120.0)
        self.assertIn(env["retry_at"], env["error"])

    def test_cooldown_blocks_follow_up_requests(self):           # finding 11
        self.respond((429, {"Retry-After": "120"}, ERROR_429_REAL), (200, {}, SRU_V3_REAL))
        self.api.search(any="日本")
        env = self.api.record("R100000002-I000000583552")
        self.assertEqual(env["status"], "rate_limited")
        self.assertIn("No request was sent", env["error"])
        self.assertEqual(len(self.calls), 1)
        self.clock.t += 121
        self.assertEqual(self.api.record("R100000002-I000000583552")["status"], "ok")
        self.assertEqual(len(self.calls), 2)

    def test_503_beyond_budget_is_unavailable(self):
        self.respond((503, {"Retry-After": "600"}, "busy"))
        env = self.api.search(any="日本")
        self.assertEqual((env["status"], len(self.calls)), ("unavailable", 1))

    def test_truncated_200_and_503(self):                       # finding 12
        self.respond((200, {}, "<rss>partial", "truncated"))
        env = self.api.search(any="日本", raw=True)
        self.assertEqual((env["status"], env["http_status"]), ("error", 200))
        self.assertIn("truncated", env["error"])
        self.assertEqual(env["raw"], "<rss>partial")
        ndl_search._reset_shared()
        self.respond((503, {}, "", "truncated"))
        env = self.api.search(any="日本", raw=True)
        self.assertEqual((env["status"], env["http_status"]), ("error", 503))
        self.assertEqual(env["raw"], "partial 503 b")

    def test_empty_200(self):
        self.respond((200, {}, ""))
        env = self.api.search(any="日本")
        self.assertEqual(env["status"], "unavailable")
        self.assertIn("cause unknown", env["error"])

    def test_202_firewall_challenge_is_not_retried(self):
        self.respond((202, {"x-amzn-waf-action": "challenge"}, ""))
        env = self.api.sru('title="x"')
        self.assertEqual((env["status"], len(self.calls)), ("unavailable", 1))
        self.assertIn("firewall", env["error"])

    def test_http_500_and_network_error(self):
        self.respond((500, {}, "oops"))
        env = self.api.search(any="日本")
        self.assertEqual((env["status"], env["http_status"], len(self.calls)), ("error", 500, 1))
        self.respond(URLError("timed out"))
        env = self.api.search(any="日本")
        self.assertEqual(env["status"], "error")
        self.assertIn("network error", env["error"])


# ── parsing and answer validation ──────────────────────────────

class ParseTest(Base):
    def test_opensearch_real(self):
        self.respond((200, {}, OS_REAL))
        env = self.api.search(title="儒学年表", publisher="斯文会", cnt=2)
        self.assertEqual((env["status"], env["total"], env["count"], env["next_start"]), ("ok", 2, 2, None))
        a, b = env["items"]
        self.assertEqual((a["source_id"], b["source_id"]), ("R100000002-I000000583552", "R100000002-I000000904179"))
        ids = {d["type"]: d["value"] for d in a["identifiers"]}
        self.assertEqual((ids["NDLBibID"], ids["JPNO"]), ("000000583552", "43036177"))   # leading zeros kept
        self.assertIn({"role": "viewer", "url": "https://dl.ndl.go.jp/pid/969133"}, a["links"])
        self.assertNotIn("iiif_manifest", [l["role"] for l in a["links"]])
        self.assertEqual([d["pid"] for d in a["digital_copies"]], ["969133"])
        self.assertIsNone(a["holdings"])
        self.assertEqual(a["provider"]["evidence"], "item number in the permalink")

    def test_opensearch_zero_real(self):
        self.respond((200, {}, OS_ZERO_REAL))
        env = self.api.search(title="儒学年表ZZQXW")
        self.assertEqual((env["status"], env["total"], env["items"]), ("zero", 0, []))

    def test_unexpected_200_bodies_are_errors(self):             # finding 2
        cases = [("sru", "<html><body>Sorry</body></html>"),
                 ("search", "<html><body>Sorry</body></html>"),
                 ("sru", "<rss><channel/></rss>"),
                 ("search", "<rss><channel/></rss>"),
                 ("sru", sru_answer(['<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/>'], 1)),
                 ("sru", SRU_ZERO_REAL.replace("Record does not exist", "illegal query syntax")
                  .replace("<diagnostics>", "<numberOfRecords>0</numberOfRecords><diagnostics>")),
                 ("sru", SRU_ZERO_REAL.replace("Record does not exist", "Index does not exist")),
                 ("sru", sru_answer([], 3)),
                 ("search", "{}")]
        for method, body in cases:
            self.respond((200, {}, body))
            env = getattr(self.api, method)("hello", raw=True)
            self.assertEqual(env["status"], "error", f"{method}: {body[:60]}")
            self.assertEqual(env["raw"], body)

    def test_unrecognised_record_shape(self):                    # finding 6
        dc = ('<srw_dc:dc xmlns:srw_dc="info:srw/schema/1/dc-schema" xmlns:dc="http://purl.org/dc/elements/1.1/">'
              '<dc:title>x</dc:title></srw_dc:dc>')                 # SYNTHETIC simple-DC record
        self.respond((200, {}, sru_answer([dc], 1, "0")))
        env = self.api.sru('title="x"', schema="dcndl")
        self.assertEqual(env["status"], "error")
        self.assertIn("unrecognised record shape", env["error"])

    def test_sru_zero_real(self):
        self.respond((200, {}, SRU_ZERO_REAL))
        env = self.api.sru('title="儒学年表ZZQXW"')
        self.assertEqual((env["status"], env["total"], env["items"]), ("zero", 0, []))

    def test_sru_v3_real_holdings_sources_and_copy(self):         # findings 3, 4, 20
        self.respond((200, {}, SRU_V3_REAL))
        env = self.api.record("R100000002-I000000583552")
        it = env["items"][0]
        self.assertEqual(it["source_id"], "R100000002-I000000583552")
        self.assertEqual([h["library"] for h in it["holdings"]],
                         ["東京都立中央図書館", "神奈川県立図書館", "大阪府立中央図書館", "福岡県立図書館", "国立国会図書館"])
        self.assertEqual(it["holdings_summary"], {"entries": 5, "distinct_libraries": 5, "other_source_records": 2})
        ndl = next(h for h in it["holdings"] if h["library_code"] == "0000")
        self.assertEqual(ndl["call_numbers"], ["R121.3-Sh21ウ"])
        self.assertEqual(ndl["local_call_numbers"], ["510-19イ", "YD5-H-R121.3-Sh21ウ"])
        tokyo = it["holdings"][0]
        self.assertEqual((tokyo["library_code"], tokyo["availability"]), ("1311", "閲可/個否/協否"))
        self.assertIsNone(it["holdings"][2]["availability"])     # Osaka sends none
        self.assertEqual([s["item_id"] for s in it["source_records"]],
                         ["R100000136-I1970867909861418798", "R100000146-I106433_BB00083761"])
        for s in it["source_records"]:
            self.assertIn({"type": "NIIBibID", "value": "BN03966690"}, s["identifiers"])
        dc = it["digital_copies"]
        self.assertEqual([d["pid"] for d in dc], ["969133"])
        self.assertEqual(dc[0]["rights"], {"uri": "https://creativecommons.org/publicdomain/mark/1.0/", "label": "PDM"})
        self.assertEqual(dc[0]["item_id"], "R100000039-I969133")
        all_items = [h["item_id"] for h in it["holdings"]] + [s["item_id"] for s in it["source_records"]]
        self.assertNotIn("R100000039-I969133", all_items)
        self.assertEqual(set(env["facets"]), {"REPOSITORY_NO", "NDC", "ISSUED_DATE", "LIBRARY"})

    def test_only_bib_means_holdings_not_requested(self):          # finding 3
        self.respond((200, {}, SRU_V3_REAL))
        it = self.api.sru('title="x"', only_bib=True)["items"][0]
        self.assertIsNone(it["holdings"])
        self.assertIsNone(it["source_records"])
        self.assertIn("not requested", it["holdings_note"])
        self.assertEqual(self.qs()["onlyBib"], "true")

    def test_mixed_item_keeps_holding_and_copy(self):             # findings 3, 8
        self.respond((200, {}, sru_answer([RECORD_MIXED_SYNTH], 1, "0")))
        it = self.api.sru('title="x"')["items"][0]
        self.assertEqual([h["library"] for h in it["holdings"]], ["国立国会図書館"])
        self.assertEqual([d["pid"] for d in it["digital_copies"]], ["1234567"])
        pv = it["provider"]
        self.assertEqual(pv["evidence"], "item number in the record URI")
        self.assertEqual(pv["provenance_name"], "Some Collection")

    def test_string_packing_keeps_facets(self):                  # finding 5
        self.respond((200, {}, SRU_V3_REAL))
        xml_env = self.api.sru('title="x"')
        self.respond((200, {}, SRU_V3_STRING_REAL))
        str_env = self.api.sru('title="x"')
        self.assertEqual(str_env["facets"], xml_env["facets"])
        self.assertEqual(str_env["items"][0]["title"], xml_env["items"][0]["title"])
        self.respond((200, {}, SRU_V2_STRING_REAL))
        v2 = self.api.sru('title="儒學年表"', schema="dcndl")
        self.assertEqual(set(v2["facets"]), {"REPOSITORY_NO", "NDC", "ISSUED_DATE", "LIBRARY"})
        self.assertEqual(v2["facets"]["REPOSITORY_NO"]["R100000136"], 6)

    def test_sru_v2_both_halves(self):                          # finding 20
        self.respond((200, {}, sru_answer([RECORD_V2_SYNTH], 1, "0")))
        it = self.api.sru('jpno="43025433"', schema="dcndl")["items"][0]
        ids = {d["type"]: d["value"] for d in it["identifiers"]}
        self.assertEqual((ids["JPNO"], ids["NDLBibID"]), ("43025433", "000000572864"))
        self.assertEqual(it["date"], "1919")                      # from the second block
        self.assertIn({"role": "authority", "url": "http://id.ndl.go.jp/auth/entity/00100859"}, it["links"])
        self.assertEqual(it["holdings"][0]["call_numbers"], ["１２５／イ２／１"])

    def test_raw_only_on_request(self):
        self.respond((200, {}, OS_REAL))
        self.assertNotIn("raw", self.api.search(any="x"))
        self.assertEqual(self.api.search(any="x", raw=True)["raw"], OS_REAL)


# ── paging ─────────────────────────────────────────────────────

class PagingTest(Base):
    def test_position_window(self):
        with self.assertRaises(ValueError):
            self.api.search(any="日本", idx=501)
        with self.assertRaises(ValueError):
            self.api.search(any="日本", idx=0)
        self.assertEqual(self.calls, [])
        self.respond((200, {}, OS_REAL))
        env = self.api.search(any="日本", idx=491, cnt=50)
        self.assertEqual(self.qs()["cnt"], "10")
        self.assertIn("count reduced to 10", env["note"])

    def test_sru_last_page_without_next_position(self):
        self.respond((200, {}, sru_answer([rdf_with_token("R100000002-I3")], 3, next_pos=None)))
        env = self.api.sru('title="儒学年表"', start=3, maximum=1)
        self.assertEqual((env["status"], env["next_start"]), ("ok", None))
        self.respond((200, {}, sru_answer([rdf_with_token("R100000002-I3")], 3, next_pos="0")))
        self.assertIsNone(self.api.sru('title="x"', start=3, maximum=1)["next_start"])

    def test_sru_all_distinct_pages(self):                       # finding 20
        self.respond((200, {}, sru_answer([rdf_with_token("R100000002-I1")], 2, "2")),
                     (200, {}, sru_answer([rdf_with_token("R100000002-I2")], 2, next_pos=None)))
        env = self.api.sru_all('title="儒学年表"', page_size=1)
        self.assertEqual(self.qs(1)["startRecord"], "2")
        self.assertEqual([i["source_id"] for i in env["items"]], ["R100000002-I1", "R100000002-I2"])
        self.assertEqual((env["count"], env["next_start"], len(self.calls)), (2, None, 2))

    def test_sru_all_requires_forward_progress(self):            # finding 14
        self.respond((200, {}, sru_answer([rdf_with_token("R100000002-I1")], 3, next_pos="1")))
        env = self.api.sru_all("q", page_size=1, limit=5)
        self.assertEqual((len(self.calls), env["count"]), (1, 1))
        self.respond((200, {}, sru_answer([rdf_with_token("R100000002-I1")], 3, next_pos="2")),
                     (200, {}, sru_answer([rdf_with_token("R100000002-I2")], 3, next_pos="2")))
        ndl_search._reset_shared()
        self.calls.clear()
        env = self.api.sru_all("q", page_size=1, limit=5)
        self.assertEqual((len(self.calls), env["count"], env["next_start"]), (2, 2, None))

    def test_sru_all_empty_later_page(self):                    # finding 14
        self.respond((200, {}, sru_answer([rdf_with_token("R100000002-I1")], 2, "2")), (200, {}, SRU_ZERO_REAL))
        env = self.api.sru_all("q", page_size=1)
        self.assertEqual((env["status"], env["count"], env["next_start"]), ("ok", 1, None))
        self.assertIn("no records", env["note"])

    def test_sru_all_partial_on_failed_page(self):               # finding 14
        self.respond((200, {}, sru_answer([rdf_with_token("R100000002-I1")], 2, "2")),
                     (503, {"Retry-After": "99"}, "busy"))
        env = self.api.sru_all("q", page_size=1)
        self.assertTrue(env["partial"])
        self.assertEqual((env["page_status"], env["http_status"], env["failed_page_start"], env["count"]),
                         ("unavailable", 503, 2, 1))
        self.assertEqual(env["retry_after"], 99.0)


# ── manifests ──────────────────────────────────────────────────

class ManifestTest(Base):
    def test_real_manifest(self):
        self.respond((200, {}, MANIFEST_REAL))
        env = self.api.manifest("https://dl.ndl.go.jp/pid/969133")
        self.assertEqual(self.calls[0].full_url, "https://dl.ndl.go.jp/api/iiif/969133/manifest.json")
        self.assertEqual((env["status"], env["title"], env["canvas_count"]), ("ok", "日本儒学年表", 232))
        self.assertEqual(env["attribution"], "国立国会図書館 National Diet Library, JAPAN")
        self.assertEqual(env["persistent_id"], "info:ndljp/pid/969133")
        self.assertIn({"role": "iiif_manifest", "url": "https://dl.ndl.go.jp/api/iiif/969133/manifest.json"},
                      env["links"])

    def test_404_keeps_viewer(self):
        self.respond((404, {}, '{"itemId":"info:ndljp/pid/957484","checkResult":"NG"}'))
        env = self.api.manifest("957484")
        self.assertEqual((env["status"], env["http_status"]), ("unavailable", 404))
        self.assertEqual(env["viewer"], "https://dl.ndl.go.jp/pid/957484")
        self.assertNotIn("iiif_manifest", [l["role"] for l in env["links"]])
        self.assertNotIn("title", env)

    def test_malformed_manifests_are_rejected(self):              # finding 13 (SYNTHETIC JSON)
        bad = ['{"type":"Manifest","items":[null,"bad",1]}',
               '{"@type":"sc:Manifest","sequences":{"a":1}}',
               '{"@type":"sc:Manifest","sequences":[{"canvases":[{}]}]}',
               '{"type":"Manifest","items":[]}',
               '{"checkResult":"OK"}', "[]", "not json"]
        for body in bad:
            self.respond((200, {}, body))
            env = self.api.manifest("969133", raw=True)
            self.assertEqual(env["status"], "unavailable", body)
            self.assertNotIn("iiif_manifest", [l["role"] for l in env["links"]])
            self.assertEqual(env["raw"], body)

    def test_odd_optional_fields_do_not_crash(self):              # finding 13 (SYNTHETIC JSON)
        body = json.dumps({"type": "Manifest", "label": {"ja": ["題"]},
                           "items": [{"type": "Canvas"}, {"type": "Canvas"}],
                           "requiredStatement": "x", "metadata": [{"label": {"@value": []}}, "junk"]})
        self.respond((200, {}, body))
        env = self.api.manifest("969133")
        self.assertEqual((env["status"], env["title"], env["canvas_count"]), ("ok", "題", 2))
        self.assertNotIn("attribution", env)
        info = NDLSearch.check_manifest({"type": "Manifest", "items": [{"type": "Canvas"}],
                                         "requiredStatement": {"label": {"en": ["Attribution"]},
                                                               "value": {"en": ["NDL"]}}})
        self.assertEqual(info["attribution"], "Attribution: NDL")


# ── providers and terms ────────────────────────────────────────

class ProviderTest(Base):
    def test_footnotes_kept(self):                               # finding 7
        def notes(key):
            return {n["note"]: n["text"] for r in self.api.find_provider(key) for n in r["note_texts"]}
        self.assertIn("dcterms:abstract", notes("jstage")["2"])
        self.assertIn("CC BYもしくはCC0", notes("u-kobe-s")["7"])
        self.assertIn("明示された利用条件が優先", notes("u-tokyo")["5"])
        self.assertIn("ADEAC", notes("adeac")["4"])
        self.assertIn("CC BY", notes("iss-ndl-opac")["1"])
        pv = self.api.provider("R000000016")
        self.assertEqual(pv["effective_terms"]["notes"][0]["url"],
                         "https://ndlsearch.ndl.go.jp/help/api/provider#cite-2")
        self.assertIn("provider-table note", pv["effective_terms"]["text"])

    def test_effective_terms_precedence(self):                   # finding 8
        cc0 = "https://creativecommons.org/publicdomain/zero/1.0/"
        for code in ("R100000102", "R100000039", "R100000001"):
            pv = self.api.provider(code, rights_uri=cc0)
            self.assertEqual(pv["effective_terms"]["basis"], "record_rights", code)
            self.assertIn(cc0, pv["effective_terms"]["text"])
        self.assertEqual(self.api.provider("R100000102", rights_uri=cc0)["table_terms"]["text"][:8], "CC BY-SA")
        self.assertEqual(self.api.provider("R100000039")["effective_terms"]["basis"], "candidates")
        self.assertEqual(self.api.provider("R100000001")["effective_terms"]["basis"], "unknown")
        pv = self.api.provider("R100000136")
        self.assertEqual((pv["effective_terms"]["basis"], pv["name"]), ("provider_table", "CiNii Research"))

    def test_ambiguous_repository_gets_no_single_name(self):     # finding 8
        rdf = RDF_OPEN + """<dcndl:BibAdminResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I9">
          <dcndl:bibRecordCategory>R100000002</dcndl:bibRecordCategory></dcndl:BibAdminResource>
          <dcndl:BibResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I9#material"><dcterms:title>t</dcterms:title></dcndl:BibResource>
          <dcndl:Item rdf:about="https://ndlsearch.ndl.go.jp/books/R100000039-I5#item">
            <rdfs:seeAlso rdf:resource="https://example.org/rec/5"/></dcndl:Item></rdf:RDF>"""  # SYNTHETIC
        self.respond((200, {}, sru_answer([rdf], 1, "0")))
        src = self.api.sru('title="t"')["items"][0]["source_records"][0]
        self.assertIsNone(src["repository_name"])
        self.assertEqual(src["repository_candidates"], 4)


# ── command line and the documented example ────────────────────

class CLITest(Base):
    def run_cli(self, *args):
        out = io.StringIO()
        orig = ndl_search.NDLSearch.__init__.__defaults__
        ndl_search.NDLSearch.__init__.__defaults__ = (0, 30.0, NDLSearch.USER_AGENT, self.clock.sleep,
                                                      self.clock.now, ndl_search.MAX_RETRIES, ndl_search.WAIT_BUDGET)
        try:
            with contextlib.redirect_stdout(out):
                code = ndl_search._main(list(args))
        finally:
            ndl_search.NDLSearch.__init__.__defaults__ = orig
        return code, out.getvalue()

    def test_json_on_failure(self):
        self.respond((429, {}, ERROR_429_REAL))
        code, out = self.run_cli("search", "日本", "--json")
        env = json.loads(out)
        self.assertEqual((code, env["status"], env["items"], env["start"]), (1, "rate_limited", [], 1))

    def test_text_output(self):
        self.respond((200, {}, OS_REAL))
        code, out = self.run_cli("search", "--title", "儒学年表")
        self.assertEqual(code, 0)
        self.assertIn("2 found; showing 1-2", out)
        self.assertIn("item number: R100000002-I000000583552", out)
        self.assertIn("viewer: https://dl.ndl.go.jp/pid/969133", out)

    def test_record_text(self):
        self.respond((200, {}, SRU_V3_REAL))
        code, out = self.run_cli("record", "R100000002-I000000583552")
        self.assertEqual(code, 0)
        self.assertIn("holdings: 5 entries, 5 distinct libraries", out)
        self.assertIn("local call no. 510-19イ", out)
        self.assertIn("other source records (not named holdings): 2", out)
        self.assertIn("[item rights: PDM]", out)

    def test_only_bib_text(self):
        self.respond((200, {}, SRU_V3_REAL))
        code, out = self.run_cli("sru", 'title="x"', "--only-bib")
        self.assertIn("holdings: not requested", out)
        self.assertNotIn("holdings: 0", out)

    def test_manifest_raw_text_mode(self):                        # finding 15
        self.respond((503, {"Retry-After": "600"}, "terminal 503 body"))
        code, out = self.run_cli("manifest", "969133", "--raw")
        self.assertEqual(code, 1)
        self.assertIn("terminal 503 body", out)

    def test_provider_cli(self):                                  # findings 7, 15
        code, out = self.run_cli("provider", "jstage")
        self.assertEqual(code, 0)
        self.assertIn("note (2)", out)
        code, out = self.run_cli("provider", "unknown", "--json")
        res = json.loads(out)
        self.assertEqual((code, res["status"], res["rows"]), (1, "error", []))
        self.assertIn("error", res)
        self.assertEqual(self.calls, [])

    def test_bad_input_gives_json_error(self):
        code, out = self.run_cli("search", "--idx", "600", "日本", "--json")
        self.assertEqual((code, json.loads(out)["status"]), (1, "error"))
        self.assertEqual(self.calls, [])


class ExampleTest(Base):
    """Run the Python example from SKILL.md against fake answers."""

    def example(self):
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        block = text.split("## Example Code", 1)[1]
        return re.search(r"```python\n(.*?)```", block, re.S).group(1)

    def run_example(self):
        code = self.example().replace('sys.path.insert(0, "ndl-search/scripts")', "pass")
        sys.modules["ndl_search"] = ndl_search          # the example's `import ndl_search` → this module
        orig = ndl_search.NDLSearch.__init__.__defaults__
        ndl_search.NDLSearch.__init__.__defaults__ = (0, 30.0, NDLSearch.USER_AGENT, self.clock.sleep,
                                                      self.clock.now, ndl_search.MAX_RETRIES, ndl_search.WAIT_BUDGET)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                try:
                    exec(compile(code, "SKILL.md example", "exec"), {"__name__": "example"})
                    stopped = None
                except SystemExit as e:
                    stopped = e.code
        finally:
            ndl_search.NDLSearch.__init__.__defaults__ = orig
        return stopped, out.getvalue()

    def test_stops_after_terminal_429(self):                      # finding 11
        self.respond((429, {"Retry-After": "120"}, ERROR_429_REAL))
        stopped, out = self.run_example()
        self.assertEqual(stopped, 1)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("rate_limited", out)

    def test_stops_when_record_fails(self):                       # finding 11
        self.respond((200, {}, OS_REAL), (503, {"Retry-After": "600"}, "busy"))
        stopped, out = self.run_example()
        self.assertEqual((stopped, len(self.calls)), (1, 2))

    def test_full_run(self):
        self.respond((200, {}, OS_REAL), (200, {}, SRU_V3_REAL), (200, {}, MANIFEST_REAL))
        stopped, out = self.run_example()
        self.assertIsNone(stopped)
        self.assertEqual(len(self.calls), 3)
        self.assertIn("東京都立中央図書館 1311", out)
        self.assertIn("manifest: ok 日本儒学年表 232", out)


if __name__ == "__main__":
    unittest.main()
