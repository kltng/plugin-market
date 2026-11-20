"""Offline tests for ndl_search.py. No network: urllib.request.urlopen is replaced.

The XML fixtures are trimmed copies of real NDL answers recorded on 2026-11-20 JST.
"""

import contextlib
import email.message
import email.utils
import io
import json
import sys
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import ndl_search  # noqa: E402
from scripts.ndl_search import NDLSearch  # noqa: E402

# ── fixtures (trimmed real answers, 2026-11-20 JST) ──────────────

OPENSEARCH = """<rss xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:openSearch="http://a9.com/-/spec/opensearchrss/1.0/" xmlns:dcndl="http://ndl.go.jp/dcndl/terms/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" version="2.0">
  <channel>
    <title>ndl-dl 儒学年表 - 国立国会図書館サーチ OpenSearch</title>
    <openSearch:totalResults>3</openSearch:totalResults>
    <openSearch:startIndex>1</openSearch:startIndex>
    <openSearch:itemsPerPage>2</openSearch:itemsPerPage>
    <item>
      <title>宋元明清儒学年表</title>
      <link>https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864</link>
      <category>図書</category>
      <guid isPermaLink="true">https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864</guid>
      <dc:title>宋元明清儒学年表</dc:title>
      <dcndl:titleTranscription>ソウ ゲン ミン シン ジュガク ネンピョウ</dcndl:titleTranscription>
      <dc:creator>今関, 寿麿, 1884-1970</dc:creator>
      <dcndl:creatorTranscription>イマゼキ, トシマロ, 1884-1970</dcndl:creatorTranscription>
      <dc:publisher>今関寿麿</dc:publisher>
      <dc:date xsi:type="dcterms:W3CDTF">1919</dc:date>
      <dcterms:issued>大正8</dcterms:issued>
      <dc:identifier xsi:type="dcndl:NDLBibID">000000572864</dc:identifier>
      <dc:identifier xsi:type="dcndl:JPNO">43025433</dc:identifier>
      <dc:subject xsi:type="dcndl:NDC">125</dc:subject>
      <rdfs:seeAlso rdf:resource="https://www.library.pref.iwate.jp/opac/advanced-search"/>
      <rdfs:seeAlso rdf:resource="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864"/>
      <rdfs:seeAlso rdf:resource="https://dl.ndl.go.jp/pid/957484"/>
    </item>
    <item>
      <title>近世儒学年表</title>
      <link>https://ndlsearch.ndl.go.jp/books/R100000136-I1970023484892095916</link>
      <guid isPermaLink="true">https://ndlsearch.ndl.go.jp/books/R100000136-I1970023484892095916</guid>
      <dc:title>近世儒学年表</dc:title>
      <dc:creator>大江, 文城</dc:creator>
      <dcterms:issued>[製作年不明]</dcterms:issued>
      <dc:identifier xsi:type="dcndl:NIIBibID">BA76667123</dc:identifier>
      <rdfs:seeAlso rdf:resource="https://cir.nii.ac.jp/crid/1970023484892095916"/>
    </item>
  </channel>
</rss>"""

OPENSEARCH_ZERO = """<rss xmlns:openSearch="http://a9.com/-/spec/opensearchrss/1.0/" version="2.0"><channel>
<title>儒学年表ZZQXW - 国立国会図書館サーチ OpenSearch</title>
<openSearch:totalResults>0</openSearch:totalResults><openSearch:startIndex>1</openSearch:startIndex>
<openSearch:itemsPerPage>1</openSearch:itemsPerPage></channel></rss>"""

ERROR_429 = """<?xml version="1.0" encoding="UTF-8"?>
<error>
  <code>429</code>
  <message>Too Many Requests/同時アクセス数の上限に達したため、リクエストの制限を行っています。</message>
</error>"""

RDF_OPEN = ('<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:dcndl="http://ndl.go.jp/dcndl/terms/" '
            'xmlns:foaf="http://xmlns.com/foaf/0.1/">')

RECORD_V3 = RDF_OPEN + """
<dcndl:BibAdminResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864">
  <dcndl:bibRecordCategory>R100000002</dcndl:bibRecordCategory>
  <dcndl:rights rdf:resource="https://creativecommons.org/licenses/by/4.0/" rdfs:label="CC BY（表示）"/>
  <dcterms:provenance><rdf:Description rdf:about="https://ndlsearch.ndl.go.jp">
    <foaf:name xml:lang="ja">国立国会図書館蔵書</foaf:name>
    <foaf:name xml:lang="en">National Diet Library Catalog</foaf:name>
  </rdf:Description></dcterms:provenance>
</dcndl:BibAdminResource>
<dcndl:BibResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864#material">
  <dcterms:identifier rdf:datatype="http://ndl.go.jp/dcndl/terms/JPNO">43025433</dcterms:identifier>
  <dcterms:identifier rdf:datatype="http://ndl.go.jp/dcndl/terms/NDLBibID">000000572864</dcterms:identifier>
  <dcterms:title>宋元明清儒学年表</dcterms:title>
  <dc:title><rdf:Description><rdf:value>宋元明清儒学年表</rdf:value>
    <dcndl:transcription>ソウ ゲン ミン シン ジュガク ネンピョウ</dcndl:transcription></rdf:Description></dc:title>
  <dcterms:creator><foaf:Agent><foaf:name>今関, 寿麿, 1884-1970</foaf:name>
    <dcndl:transcription>イマゼキ, トシマロ, 1884-1970</dcndl:transcription>
    <rdfs:seeAlso rdf:resource="http://id.ndl.go.jp/auth/entity/00100859"/></foaf:Agent></dcterms:creator>
  <dcterms:publisher><foaf:Agent><foaf:name>今関寿麿</foaf:name></foaf:Agent></dcterms:publisher>
  <dcterms:date>大正8</dcterms:date>
  <dcterms:issued rdf:datatype="http://purl.org/dc/terms/W3CDTF">1919</dcterms:issued>
  <dc:subject rdf:datatype="http://ndl.go.jp/dcndl/terms/NDC">125</dc:subject>
</dcndl:BibResource>
<dcndl:Item rdf:about="https://ndlsearch.ndl.go.jp/books/R100000001-I0311159156#item">
  <dcndl:holdingAgent><foaf:Agent><foaf:name xml:lang="ja">岩手県立図書館</foaf:name>
    <dcterms:identifier rdf:datatype="http://ndl.go.jp/dcndl/terms/NDLLibCode">0311</dcterms:identifier>
  </foaf:Agent></dcndl:holdingAgent>
  <rdfs:seeAlso rdf:resource="https://www.library.pref.iwate.jp/opac/advanced-search"/>
  <dcndl:callNumber>１２５／イ２／１</dcndl:callNumber>
  <dcndl:availability>帯出禁止</dcndl:availability>
  <dcterms:description>配置場所 : 自動化書庫</dcterms:description>
</dcndl:Item>
<dcndl:Item rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864#item">
  <dcndl:holdingAgent><foaf:Agent><foaf:name xml:lang="ja">国立国会図書館</foaf:name>
    <dcterms:identifier rdf:datatype="http://ndl.go.jp/dcndl/terms/NDLLibCode">0000</dcterms:identifier>
  </foaf:Agent></dcndl:holdingAgent>
  <rdfs:seeAlso rdf:resource="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864"/>
  <rdfs:seeAlso rdf:resource="http://id.ndl.go.jp/bib/000000572864"/>
  <dcndl:callNumber>370-107</dcndl:callNumber>
</dcndl:Item>
<dcndl:Item rdf:about="https://ndlsearch.ndl.go.jp/books/R100000039-I957484#item">
  <rdfs:seeAlso rdf:resource="https://dl.ndl.go.jp/pid/957484"/>
  <rdfs:seeAlso rdf:resource="https://doi.org/10.11501/957484"/>
  <dcndl:collection><rdf:Description rdf:about="https://dl.ndl.go.jp/collections/A00001">
    <rdf:value>国立国会図書館デジタルコレクション &gt; デジタル化資料 &gt; 図書</rdf:value></rdf:Description></dcndl:collection>
  <dcterms:accessRights>インターネット公開</dcterms:accessRights>
  <dcndl:rights rdf:resource="https://creativecommons.org/publicdomain/mark/1.0/" rdfs:label="PDM"/>
</dcndl:Item>
<dcndl:Item rdf:about="https://ndlsearch.ndl.go.jp/books/R100000147-I900040335#item">
  <rdfs:seeAlso rdf:resource="https://okuraken-lib.opac.jp/opac/Ndl/hlist?rgtn=900040335"/>
</dcndl:Item>
</rdf:RDF>"""

# dcndl (v2): two BibResource blocks with the same about, no provenance / rights.
RECORD_V2 = RDF_OPEN + """
<dcndl:BibAdminResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864">
  <dcndl:bibRecordCategory>R100000002</dcndl:bibRecordCategory>
</dcndl:BibAdminResource>
<dcndl:BibResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864#material">
  <dcterms:identifier rdf:datatype="http://ndl.go.jp/dcndl/terms/JPNO">43025433</dcterms:identifier>
  <dcterms:title>宋元明清儒学年表</dcterms:title>
  <dcterms:creator><foaf:Agent rdf:about="http://id.ndl.go.jp/auth/entity/00100859">
    <foaf:name>今関, 寿麿, 1884-1970</foaf:name></foaf:Agent></dcterms:creator>
  <dcterms:issued rdf:datatype="http://purl.org/dc/terms/W3CDTF">1919</dcterms:issued>
</dcndl:BibResource>
<dcndl:BibResource rdf:about="https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864#material">
  <dcndl:record rdf:resource="https://ndlsearch.ndl.go.jp/books/R100000001-I0311159156#item"/>
</dcndl:BibResource>
<dcndl:Item rdf:about="https://ndlsearch.ndl.go.jp/books/R100000001-I0311159156#item">
  <dcndl:holdingAgent><foaf:Agent><foaf:name>岩手県立図書館</foaf:name></foaf:Agent></dcndl:holdingAgent>
  <dcndl:callNumber>１２５／イ２／１</dcndl:callNumber>
</dcndl:Item>
</rdf:RDF>"""


def sru_answer(records, total, next_pos="2", facets=True, packing="xml"):
    recs = ""
    for n, r in enumerate(records, 1):
        data = r if packing == "xml" else r.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        recs += (f"<record><recordSchema>info:srw/schema/1/dc-v1.1</recordSchema>"
                 f"<recordPacking>{packing}</recordPacking><recordData>{data}</recordData>"
                 f"<recordPosition>{n}</recordPosition></record>")
    nxt = f"<nextRecordPosition>{next_pos}</nextRecordPosition>" if next_pos is not None else ""
    fac = ("<extraResponseData><facets><lst name=\"REPOSITORY_NO\"><int name=\"R100000002\">3</int></lst>"
           "<lst name=\"LIBRARY\"><int name=\"国立国会図書館\">3</int><int name=\"岩手県立図書館\">1</int></lst>"
           "</facets></extraResponseData>") if facets else ""
    return (f'<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/"><version>1.2</version>'
            f"<numberOfRecords>{total}</numberOfRecords>{nxt}{fac}<records>{recs}</records>"
            f"</searchRetrieveResponse>")


SRU_NO_RECORD = """<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <diagnostics>
    <diagnostic xmlns="http://www.loc.gov/zing/srw/diagnostic/">
      <uri>info:srw/diagnostic/1/1</uri>
      <details>An error occurred</details>
      <message>Record does not exist</message>
    </diagnostic>
  </diagnostics>
</searchRetrieveResponse>"""

SRU_BAD_QUERY = SRU_NO_RECORD.replace("Record does not exist", "illegal query syntax")

MANIFEST = json.dumps({
    "@context": "http://iiif.io/api/presentation/2/context.json", "@type": "sc:Manifest",
    "@id": "https://dl.ndl.go.jp/api/iiif/969133/manifest.json", "label": "日本儒学年表",
    "attribution": "国立国会図書館 National Diet Library, JAPAN",
    "license": "https://dl.ndl.go.jp/ja/help_iiif",
    "metadata": [{"label": "Persistent ID", "value": "info:ndljp/pid/969133"}],
    "sequences": [{"canvases": [{"@id": "c1"}, {"@id": "c2"}, {"@id": "c3"}]}]}, ensure_ascii=False)
MANIFEST_404 = '{"itemId":"info:ndljp/pid/957484","checkResult":"NG"}'


# ── fake transport ──────────────────────────────────────────────

class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, status: int, headers: email.message.Message):
        super().__init__(body)
        self.status = status
        self.headers = headers

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _headers(d):
    m = email.message.Message()
    for k, v in (d or {}).items():
        m[k] = v
    return m


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class Base(unittest.TestCase):
    def setUp(self):
        self._orig = urllib.request.urlopen
        self.calls = []        # list of Request objects
        self.queue = []        # list of (status, headers, body) or Exception

        def fake(req, timeout=None, context=None):
            self.calls.append(req)
            item = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
            if isinstance(item, Exception):
                raise item
            status, headers, body = item
            body = body.encode("utf-8") if isinstance(body, str) else body
            if status >= 400:
                raise HTTPError(req.full_url, status, "err", _headers(headers), io.BytesIO(body))
            return FakeResponse(body, status, _headers(headers))

        urllib.request.urlopen = fake
        self.clock = Clock()
        self.api = NDLSearch(min_interval=0, sleep=self.clock.sleep, clock=self.clock.now)

    def tearDown(self):
        urllib.request.urlopen = self._orig

    def respond(self, *items):
        self.queue = list(items)

    def qs(self, n=0):
        p = urllib.parse.urlparse(self.calls[n].full_url)
        return {k: v[0] for k, v in urllib.parse.parse_qs(p.query).items()}


# ── URL building ────────────────────────────────────────────────

class URLTest(Base):
    def test_opensearch_url_is_utf8_and_skips_empty(self):
        self.respond((200, {}, OPENSEARCH))
        self.api.search(title="儒學年表", publisher="斯文会", cnt=2)
        url = self.calls[0].full_url
        self.assertTrue(url.startswith("https://ndlsearch.ndl.go.jp/api/opensearch?"))
        self.assertIn("title=%E5%84%92%E5%AD%B8%E5%B9%B4%E8%A1%A8", url)
        self.assertNotIn("creator=", url)
        self.assertEqual(self.qs()["cnt"], "2")
        self.assertEqual(self.qs()["idx"], "1")

    def test_user_agent_is_descriptive(self):
        self.respond((200, {}, OPENSEARCH))
        self.api.search(any="儒学")
        ua = self.calls[0].get_header("User-agent")
        self.assertIn("humanities-skills/ndl-search/", ua)
        self.assertIn("github.com/kltng/humanities-skills", ua)

    def test_cql_quotes_and_escapes(self):
        self.assertEqual(NDLSearch.cql(title="儒学年表", from_="1900", until="1950"),
                         'title="儒学年表" AND from="1900" AND until="1950"')
        self.assertEqual(NDLSearch.cql(title='a "b"'), 'title="a \\"b\\""')
        with self.assertRaises(ValueError):
            NDLSearch.cql(title=None)

    def test_sru_url_asks_for_xml_packing(self):
        self.respond((200, {}, sru_answer([RECORD_V3], 1, "0")))
        self.api.record("https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864")
        q = self.qs()
        self.assertEqual(q["operation"], "searchRetrieve")
        self.assertEqual(q["recordPacking"], "xml")
        self.assertEqual(q["recordSchema"], "dcndl_v3")
        self.assertEqual(q["query"], 'itemno="R100000002-I000000572864"')
        self.assertNotIn("onlyBib", q)

    def test_record_lookups(self):
        self.respond((200, {}, sru_answer([RECORD_V3], 1, "0")))
        self.api.record(jpno="43025433")
        self.api.record(isbn="978-4-8447-0236-8")
        self.assertEqual(self.qs(0)["query"], 'jpno="43025433"')
        self.assertEqual(self.qs(1)["query"], 'isbn="9784844702368"')
        with self.assertRaises(ValueError):
            self.api.record("not a token")
        with self.assertRaises(ValueError):
            self.api.record()

    def test_search_needs_a_field(self):
        with self.assertRaises(ValueError):
            self.api.search(dpid="ndl-dl")
        self.assertEqual(self.calls, [])

    def test_requests_are_spaced(self):
        api = NDLSearch(min_interval=2.0, sleep=self.clock.sleep, clock=self.clock.now)
        self.respond((200, {}, OPENSEARCH))
        api.search(any="a")
        api.search(any="b")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.clock.sleeps, [2.0])


# ── paging ─────────────────────────────────────────────────────

class PagingTest(Base):
    def test_position_window(self):
        with self.assertRaises(ValueError):
            self.api.search(any="日本", idx=501)
        with self.assertRaises(ValueError):
            self.api.search(any="日本", idx=0)
        self.assertEqual(self.calls, [])
        self.respond((200, {}, OPENSEARCH))
        env = self.api.search(any="日本", idx=491, cnt=50)
        self.assertEqual(self.qs()["cnt"], "10")
        self.assertIn("count reduced to 10", env["note"])

    def test_opensearch_next_start(self):
        self.respond((200, {}, OPENSEARCH))
        env = self.api.search(title="儒学年表", cnt=2)
        self.assertEqual((env["total"], env["start"], env["count"], env["next_start"]), (3, 1, 2, 3))

    def test_sru_last_page_without_next_position(self):
        self.respond((200, {}, sru_answer([RECORD_V3], 3, next_pos=None)))
        env = self.api.sru('title="儒学年表"', start=3, maximum=1)
        self.assertEqual(env["status"], "ok")
        self.assertIsNone(env["next_start"])
        self.respond((200, {}, sru_answer([RECORD_V3], 3, next_pos="0")))
        self.assertIsNone(self.api.sru('title="x"', start=3, maximum=1)["next_start"])

    def test_sru_all_follows_pages_and_stops(self):
        self.respond((200, {}, sru_answer([RECORD_V3], 2, "2")),
                     (200, {}, sru_answer([RECORD_V2], 2, next_pos=None)))
        env = self.api.sru_all('title="儒学年表"', page_size=1)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.qs(1)["startRecord"], "2")
        self.assertEqual(env["count"], 2)
        self.assertIsNone(env["next_start"])


# ── parsing ────────────────────────────────────────────────────

class ParseTest(Base):
    def test_opensearch_items(self):
        self.respond((200, {}, OPENSEARCH))
        env = self.api.search(title="儒学年表", dpid="ndl-dl", cnt=2)
        self.assertEqual(env["status"], "ok")
        a, b = env["items"]
        self.assertEqual(a["source_id"], "R100000002-I000000572864")
        self.assertEqual(a["title_reading"], "ソウ ゲン ミン シン ジュガク ネンピョウ")
        self.assertEqual(a["date"], "1919")
        ids = {d["type"]: d["value"] for d in a["identifiers"]}
        self.assertEqual(ids["NDLBibID"], "000000572864")     # leading zeros kept
        self.assertEqual(ids["JPNO"], "43025433")
        self.assertEqual(ids["NDC"], "125")
        roles = [(l["role"], l["url"]) for l in a["links"]]
        self.assertEqual(roles.count(("permalink", "https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864")), 1)
        self.assertIn(("viewer", "https://dl.ndl.go.jp/pid/957484"), roles)
        self.assertNotIn("iiif_manifest", [r for r, _ in roles])   # never claimed without a check
        self.assertEqual(a["digital_copies"][0]["pid"], "957484")
        self.assertIsNone(a["holdings"])
        self.assertEqual(a["provider"]["repository_no"], "R100000002")
        self.assertTrue(a["provider"]["ndl_made"])
        self.assertEqual(b["provider"]["name"], "CiNii Research")
        self.assertIn("application", b["provider"]["metadata_terms"])
        self.assertEqual({d["type"]: d["value"] for d in b["identifiers"]}["NIIBibID"], "BA76667123")

    def test_opensearch_zero(self):
        self.respond((200, {}, OPENSEARCH_ZERO))
        env = self.api.search(title="儒学年表ZZQXW")
        self.assertEqual((env["status"], env["total"], env["count"], env["items"]), ("zero", 0, 0, []))

    def test_sru_v3_keeps_provider_holder_and_copy_apart(self):
        self.respond((200, {}, sru_answer([RECORD_V3], 3, "2")))
        env = self.api.sru('title="儒学年表"', maximum=1)
        it = env["items"][0]
        self.assertEqual(it["title"], "宋元明清儒学年表")
        self.assertEqual(it["date"], "1919")
        self.assertEqual(it["date_display"], "大正8")
        pv = it["provider"]
        self.assertEqual(pv["repository_no"], "R100000002")
        self.assertEqual(pv["from"], "dcndl:bibRecordCategory")
        self.assertEqual(pv["name"], "国立国会図書館蔵書")
        self.assertEqual(pv["record_rights"]["uri"], "https://creativecommons.org/licenses/by/4.0/")
        libs = [(h["library"], h["library_code"], h["call_number"]) for h in it["holdings"]]
        self.assertIn(("岩手県立図書館", "0311", "１２５／イ２／１"), libs)
        self.assertIn(("国立国会図書館", "0000", "370-107"), libs)
        iwate = next(h for h in it["holdings"] if h["library"] == "岩手県立図書館")
        self.assertEqual(iwate["availability"], "帯出禁止")
        self.assertEqual(iwate["links"], [{"role": "opac", "url": "https://www.library.pref.iwate.jp/opac/advanced-search"}])
        okura = next(h for h in it["holdings"] if h["repository_no"] == "R100000147")
        self.assertIsNone(okura["library"])
        self.assertEqual(okura["links"][0]["role"], "source_record")
        self.assertEqual(len(it["digital_copies"]), 1)
        dc = it["digital_copies"][0]
        self.assertEqual((dc["pid"], dc["doi"], dc["access_rights"]), ("957484", "10.11501/957484", "インターネット公開"))
        self.assertEqual(dc["rights"]["label"], "PDM")
        self.assertNotIn("957484", [h["item_id"] for h in it["holdings"]])
        self.assertEqual(env["facets"]["LIBRARY"]["岩手県立図書館"], 1)
        self.assertIn("whole result set", env["facets_note"])
        self.assertEqual(env["next_start"], 2)

    def test_sru_v2_split_bibresource(self):
        self.respond((200, {}, sru_answer([RECORD_V2], 1, "0")))
        it = self.api.sru('jpno="43025433"', schema="dcndl")["items"][0]
        self.assertEqual(it["creators"], ["今関, 寿麿, 1884-1970"])
        self.assertIn({"role": "authority", "url": "http://id.ndl.go.jp/auth/entity/00100859"}, it["links"])
        self.assertIsNone(it["provider"]["record_rights"])
        self.assertEqual(it["holdings"][0]["library"], "岩手県立図書館")

    def test_sru_string_packing(self):
        self.respond((200, {}, sru_answer([RECORD_V3], 1, "0", packing="string")))
        it = self.api.sru('title="儒学年表"')["items"][0]
        self.assertEqual(it["title"], "宋元明清儒学年表")

    def test_sru_zero_is_a_diagnostic(self):
        self.respond((200, {}, SRU_NO_RECORD))
        env = self.api.sru('title="儒学年表ZZQXW"')
        self.assertEqual((env["status"], env["total"], env["items"]), ("zero", 0, []))

    def test_sru_other_diagnostic_is_error(self):
        self.respond((200, {}, SRU_BAD_QUERY))
        env = self.api.sru("title=")
        self.assertEqual(env["status"], "error")
        self.assertIn("illegal query syntax", env["error"])

    def test_raw_only_on_request(self):
        self.respond((200, {}, OPENSEARCH))
        self.assertNotIn("raw", self.api.search(any="x"))
        self.assertEqual(self.api.search(any="x", raw=True)["raw"], OPENSEARCH)

    def test_not_xml_is_error(self):
        self.respond((200, {}, "<html><body>maintenance</body>"))
        env = self.api.search(any="x")
        self.assertEqual(env["status"], "error")


# ── failures and retries ───────────────────────────────────────

class RetryTest(Base):
    def test_429_without_retry_after_backs_off_then_gives_up(self):
        self.respond((429, {}, ERROR_429))
        env = self.api.search(any="日本")
        self.assertEqual(env["status"], "rate_limited")
        self.assertEqual(len(self.calls), 4)                   # first try + 3 retries
        self.assertEqual(self.clock.sleeps, [5.0, 15.0, 45.0])
        self.assertIn("concurrent-access limit", env["error"])
        self.assertIsNone(env["total"])
        self.assertEqual(env["items"], [])

    def test_429_then_success(self):
        self.respond((429, {"Retry-After": "2"}, ERROR_429), (200, {}, OPENSEARCH))
        env = self.api.search(any="日本")
        self.assertEqual(env["status"], "ok")
        self.assertEqual(self.clock.sleeps, [2.0])

    def test_retry_after_http_date(self):
        when = email.utils.formatdate(self.clock.t + 7, usegmt=True)
        self.respond((429, {"Retry-After": when}, ERROR_429), (200, {}, OPENSEARCH))
        self.api.search(any="日本")
        self.assertAlmostEqual(self.clock.sleeps[0], 7.0, delta=1.0)

    def test_retry_after_beyond_budget_is_reported_not_waited(self):
        self.respond((429, {"Retry-After": "120"}, ERROR_429))
        env = self.api.search(any="日本")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual(env["status"], "rate_limited")
        self.assertIn("UTC", env["retry_after"])
        self.assertIn(env["retry_after"], env["error"])

    def test_503_beyond_budget_is_unavailable(self):
        self.respond((503, {"Retry-After": "600"}, "busy"))
        env = self.api.search(any="日本")
        self.assertEqual(env["status"], "unavailable")
        self.assertEqual(len(self.calls), 1)

    def test_invalid_retry_after_is_ignored(self):
        self.respond((429, {"Retry-After": "soon"}, ERROR_429), (200, {}, OPENSEARCH))
        self.api.search(any="日本")
        self.assertEqual(self.clock.sleeps, [5.0])

    def test_empty_200(self):
        self.respond((200, {}, ""))
        env = self.api.search(any="日本")
        self.assertEqual(env["status"], "unavailable")
        self.assertIn("cause unknown", env["error"])

    def test_202_firewall_challenge_is_not_retried(self):
        self.respond((202, {"x-amzn-waf-action": "challenge"}, ""))
        env = self.api.sru('title="x"')
        self.assertEqual(env["status"], "unavailable")
        self.assertIn("firewall", env["error"])
        self.assertEqual(len(self.calls), 1)

    def test_http_500_is_error(self):
        self.respond((500, {}, "oops"))
        env = self.api.search(any="日本")
        self.assertEqual((env["status"], env["http_status"]), ("error", 500))
        self.assertEqual(len(self.calls), 1)

    def test_network_error(self):
        self.respond(URLError("timed out"))
        env = self.api.search(any="日本")
        self.assertEqual(env["status"], "error")
        self.assertIn("network error", env["error"])


# ── manifests ──────────────────────────────────────────────────

class ManifestTest(Base):
    def test_valid_manifest(self):
        self.respond((200, {}, MANIFEST))
        env = self.api.manifest("https://dl.ndl.go.jp/pid/969133")
        self.assertEqual(self.calls[0].full_url, "https://dl.ndl.go.jp/api/iiif/969133/manifest.json")
        self.assertEqual((env["status"], env["title"], env["canvas_count"]), ("ok", "日本儒学年表", 3))
        self.assertEqual(env["attribution"], "国立国会図書館 National Diet Library, JAPAN")
        self.assertIn({"role": "iiif_manifest", "url": "https://dl.ndl.go.jp/api/iiif/969133/manifest.json"},
                      env["links"])

    def test_404_keeps_viewer(self):
        self.respond((404, {}, MANIFEST_404))
        env = self.api.manifest("957484")
        self.assertEqual(env["status"], "unavailable")
        self.assertEqual(env["viewer"], "https://dl.ndl.go.jp/pid/957484")
        self.assertNotIn("iiif_manifest", [l["role"] for l in env["links"]])
        self.assertNotIn("title", env)
        self.assertEqual(len(self.calls), 1)

    def test_json_that_is_not_a_manifest(self):
        self.respond((200, {}, '{"checkResult": "OK"}'))
        env = self.api.manifest("969133")
        self.assertEqual(env["status"], "unavailable")
        self.assertNotIn("canvas_count", env)

    def test_check_manifest_v3(self):
        info = NDLSearch.check_manifest({"type": "Manifest", "label": {"ja": ["題"]}, "items": [{}, {}],
                                         "requiredStatement": {"label": {"en": ["Attribution"]},
                                                               "value": {"en": ["NDL"]}}})
        self.assertEqual((info["title"], info["canvas_count"], info["attribution"]), ("題", 2, "Attribution: NDL"))
        self.assertIsNone(NDLSearch.check_manifest({"@type": "sc:Manifest"}))
        self.assertIsNone(NDLSearch.check_manifest([]))

    def test_bad_pid(self):
        with self.assertRaises(ValueError):
            self.api.manifest("abc")


# ── providers ──────────────────────────────────────────────────

class ProviderTest(Base):
    def test_unknown_number(self):
        pv = self.api.provider("R100000001")
        self.assertIsNone(pv["name"])
        self.assertIn("not in NDL's API provider table", pv["metadata_terms"])

    def test_number_with_mixed_terms(self):
        pv = self.api.provider("R100000039")
        self.assertIn("depends on the data provider", pv["metadata_terms"])
        self.assertGreater(len(pv["candidates"]), 1)

    def test_record_rights_kept(self):
        pv = self.api.provider("R100000002", "https://creativecommons.org/licenses/by/4.0/", "CC BY（表示）",
                               "国立国会図書館蔵書")
        self.assertEqual(pv["name"], "国立国会図書館蔵書")
        self.assertTrue(pv["ndl_made"])
        self.assertEqual(pv["record_rights"]["label"], "CC BY（表示）")

    def test_find_by_dpid(self):
        rows = self.api.find_provider("ciniir")
        self.assertEqual(rows[0]["repository_no"], "R100000136")


# ── command line ───────────────────────────────────────────────

class CLITest(Base):
    def run_cli(self, *args):
        out = io.StringIO()
        orig = ndl_search.NDLSearch.__init__.__defaults__
        # same fake clock for the CLI's own client
        ndl_search.NDLSearch.__init__.__defaults__ = (0, 30.0, NDLSearch.USER_AGENT, self.clock.sleep, self.clock.now)
        try:
            with contextlib.redirect_stdout(out):
                code = ndl_search._main(list(args))
        finally:
            ndl_search.NDLSearch.__init__.__defaults__ = orig
        return code, out.getvalue()

    def test_json_on_failure(self):
        self.respond((429, {}, ERROR_429))
        code, out = self.run_cli("search", "日本", "--json")
        env = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(env["status"], "rate_limited")
        self.assertIn("error", env)
        self.assertEqual(env["items"], [])

    def test_text_output(self):
        self.respond((200, {}, OPENSEARCH))
        code, out = self.run_cli("search", "--title", "儒学年表")
        self.assertEqual(code, 0)
        self.assertIn("3 found; showing 1-2; next page starts at 3", out)
        self.assertIn("宋元明清儒学年表", out)
        self.assertIn("viewer: https://dl.ndl.go.jp/pid/957484", out)

    def test_record_text_shows_holdings(self):
        self.respond((200, {}, sru_answer([RECORD_V3], 1, "0")))
        code, out = self.run_cli("record", "R100000002-I000000572864")
        self.assertEqual(code, 0)
        self.assertIn("岩手県立図書館 | code 0311", out)
        self.assertIn("facets (whole result set, not one copy)", out)

    def test_bad_input_gives_json_error(self):
        code, out = self.run_cli("search", "--idx", "600", "日本", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "error")
        self.assertEqual(self.calls, [])

    def test_provider_offline(self):
        code, out = self.run_cli("provider", "R100000136")
        self.assertEqual(code, 0)
        self.assertIn("CiNii Research", out)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
