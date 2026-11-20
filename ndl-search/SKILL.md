---
name: ndl-search
description: Search NDL Search (国立国会図書館サーチ), the National Diet Library of Japan's union search of its own catalogue and many partner databases (public and university libraries, CiNii, digital archives; 118 provider rows in NDL's API table on 2026-11-20), through its free public OpenSearch and SRU APIs, no key needed. Use when the user wants Japanese books, old Japanese or Chinese printed books, or Japanese editions by title, author, publisher, ISBN, NDC class or date; needs an NDL bibliographic ID, JP number (全国書誌番号) or ISBN from a record; wants to know which Japanese libraries hold a copy (call numbers, availability); wants the digitised copy in NDL Digital Collections (dl.ndl.go.jp, PID, IIIF manifest); or needs the reuse terms of a record (NDL's own vs a partner's). Also for kana readings of titles and names, and for 學/学 old and new character forms.
version: 1.0.0
license: MIT
creator: AI
author: Kwok-leong Tang
contributors:
  - Claude (AI Assistant)
---

# NDL Search (国立国会図書館サーチ)

## Overview

NDL Search is run by the National Diet Library, Japan (NDL). One search covers the NDL's own catalogue and many partner databases (NDL's API provider table had 118 rows on 2026-11-20; some rows are NDL's own sub-collections). The API is free and needs no key. It has two search doors:

1. **OpenSearch** — simple field search. The answer is RSS (a kind of XML). Good for finding records.
2. **SRU** — a library search standard. You write the query in **CQL** (a small query language: `title = "儒学年表" AND from = "1900"`). The answer is the full record in **DC-NDL** (NDL's metadata format), including **which libraries hold a copy** and **digitised copies**.

A third service, **NDL Digital Collections** (dl.ndl.go.jp), shows scans. A digitised book has a **PID** (persistent ID, a number such as `969133`). Some PIDs have a **IIIF manifest**: a JSON file that image viewers (Mirador, Universal Viewer) can open.

Each statement below says whether we saw it live (dated, JST) or only read it in NDL's documents. `references/api_reference.md` marks every endpoint, field and filter this way.

## When to Use

- Find a Japanese book, an old Japanese/Chinese print, or a Japanese edition of a text: by keyword, title, author, publisher, ISBN, NDC class, or year range.
- Get identifiers from a record: NDL bib ID (`000000583552`), JP number (`43036177`), ISBN, CiNii NCID (`NIIBibID`).
- See which Japanese libraries hold a copy, with call numbers and (when given) availability.
- Find the scan in NDL Digital Collections and check whether it has a IIIF manifest.
- Tell NDL's own records from partner records, to know the reuse terms.

For Japanese university libraries (CiNii Books holdings by NCID) use `cinii-research`. For Chinese biographical data use `cbdb-local`.

## Read this first (things you will not guess)

**Be gentle: one request at a time.** NDL's API help §17-4 says: "We restrict the number of concurrent accesses to prevent server overload. When we receive a large amounts of requests from a particular IP address on a continuous basis, we might block access to the website." The Japanese help adds that no number can be given and asks users to avoid overlapping requests ("多重アクセスが生じないようご対応をお願いいたします"). On 2026-11-20 about one request in five got **HTTP 429** ("同時アクセス数の上限に達した…", concurrent-access limit), even with 2.5 s between our requests. The 429s had **no `Retry-After` header**. Sometimes it cleared in 15 s; twice it lasted over a minute. Never send requests in parallel.

**Only positions 1–500.** Neither door gives records after position 500 (NDL spec; seen live for OpenSearch: `idx=501` returned zero items). Narrow the search (add a year range, publisher, `ndc`) instead of paging.

**Use SRU for holdings, not OpenSearch.** OpenSearch lists catalogue links but does not say which library each link belongs to. SRU with `recordSchema=dcndl_v3&recordPacking=xml` gives one `dcndl:Item` per copy: library name, library code, call number(s), and availability when the library sends it.

**Keep these apart:**
- **Provider** of a record (who made the metadata): the record's repository number, e.g. `R100000002` = NDL catalogue, `R100000136` = CiNii Research. It decides the metadata reuse terms.
- **Holding library** of a copy: `dcndl:Item/dcndl:holdingAgent` (e.g. 東京都立中央図書館, code `1311`).
- **Other source records**: `dcndl:Item` entries with no holding library (a CiNii record, another catalogue). They are not named holdings.
- **Digitised copy**: a PID in NDL Digital Collections.
The SRU **facets** (`REPOSITORY_NO`, `LIBRARY`…) count the whole result set. They never tell you the provider or holder of one record.

**SRU zero results look like an error.** No `numberOfRecords`; instead `<diagnostics>…<message>Record does not exist</message>`. Only that message means zero results; any other diagnostic is a real error.

**Old and new character forms (學/学).** `title=儒學年表` and `title=儒学年表` returned the same 15 records in the same order (full comparison, 2026-11-20). We tested only this pair; do not assume every variant is merged. If a search finds nothing, try the other form.

**Kana readings are searchable** (2026-11-20). Titles and names have readings (`dcndl:titleTranscription`, `dcndl:creatorTranscription`, katakana). `title=ジュガク ネンピョウ` found 17 records, `title=儒学年表` 15: readings match too, so the sets differ a little.

**Keep IDs as text, and whole.** `000000572864` loses its zeros as a number. An item number can end with an `_` part, e.g. `R100000092-I2324_418254`; keep all of it.

**A PID is not a IIIF promise.** PID 969133 has a manifest (232 canvases). PID 957484 is "インターネット公開" (open on the internet) but its manifest URL gave 404 (spec reviewer's check, 2026-11-20). Check with the `manifest` command. Image reuse follows the item's own terms.

## Using this in a workshop (many people, one network)

NDL counts concurrent requests, probably by network address. Twenty laptops on one Wi-Fi, each "one request at a time", can still be twenty requests at the same moment.

1. **One person runs the live chain** (Steps 1–3 below) on the projector, and shares the answers.
2. Everybody else works from the **saved answers** in `ndl-search/references/samples/` (real NDL responses recorded on 2026-11-20 JST: the search, the SRU record with holdings, the IIIF manifest, a zero result and a 429). They have the same fields as a live answer.
3. If participants must send their own requests: **stagger the starts** (for example, table by table, a minute apart), one request per person, and no loops.
4. When you get a 429: if there is a `Retry-After` header, wait at least that long. If there is none, wait about a minute. Do not retry at the same moment as your neighbours.
5. **After two or three 429s in a row, stop live requests for the group** and switch everyone to the saved answers.

## Quick Start: plain web requests (no Python)

Any tool that can fetch a URL can do this. Send a descriptive User-Agent if your tool allows it (NDL answered without one too, but it is polite). `-i` shows the status line and headers so you can tell a 429 from zero results. Run one command at a time. Saved copies of all three answers are in `ndl-search/references/samples/`.

**Step 1 — search (OpenSearch).**
```bash
curl -sS -i -G --max-time 30 -A 'humanities-skills/ndl-search/1.0.0 (+https://github.com/kltng/humanities-skills)' \
  'https://ndlsearch.ndl.go.jp/api/opensearch' \
  --data-urlencode 'title=儒学年表' --data-urlencode 'publisher=斯文会' --data-urlencode 'cnt=2'
```
Ready-encoded, for a tool that only takes a URL:
`https://ndlsearch.ndl.go.jp/api/opensearch?title=%E5%84%92%E5%AD%A6%E5%B9%B4%E8%A1%A8&publisher=%E6%96%AF%E6%96%87%E4%BC%9A&cnt=2`

Read: `<openSearch:totalResults>` (2 on 2026-11-20). The **first** `<item>` was: `<dc:title>` 日本儒学年表, `<guid>` `https://ndlsearch.ndl.go.jp/books/R100000002-I000000583552` (the end, `R100000002-I000000583552`, is the **item number**), `<dc:identifier xsi:type="dcndl:JPNO">` 43036177, and `<rdfs:seeAlso rdf:resource="https://dl.ndl.go.jp/pid/969133"/>` (a scan). The second item is another 1922 edition (`R100000002-I000000904179`, JPNO 53008244, PID 1913738).

**Step 2 — full record with holdings (SRU), using the item number.**
```bash
curl -sS -i -G --max-time 30 -A 'humanities-skills/ndl-search/1.0.0 (+https://github.com/kltng/humanities-skills)' \
  'https://ndlsearch.ndl.go.jp/api/sru' \
  --data-urlencode 'operation=searchRetrieve' \
  --data-urlencode 'query=itemno="R100000002-I000000583552"' \
  --data-urlencode 'recordSchema=dcndl_v3' --data-urlencode 'recordPacking=xml' \
  --data-urlencode 'maximumRecords=1'
```
Ready-encoded: `https://ndlsearch.ndl.go.jp/api/sru?operation=searchRetrieve&query=itemno%3D%22R100000002-I000000583552%22&recordSchema=dcndl_v3&recordPacking=xml&maximumRecords=1`

Read:
- Provider: `dcndl:BibAdminResource/dcndl:bibRecordCategory` = `R100000002`, `dcterms:provenance/…/foaf:name` = 国立国会図書館蔵書, `dcndl:rights` = CC BY 4.0.
- Holdings: each `<dcndl:Item>` that has a `<dcndl:holdingAgent>`: `foaf:name` (5 on 2026-11-20: 東京都立中央図書館, 神奈川県立図書館, 大阪府立中央図書館, 福岡県立図書館, 国立国会図書館), library code, `dcndl:callNumber` (NDL also gave two `dcndl:localCallNumber`s), `dcndl:availability` (only some libraries send it), and `rdfs:seeAlso` = that library's catalogue.
- Two more `<dcndl:Item>`s had no holding library: a CiNii Research record and a ディープライブラリー record, both with `NIIBibID` BN03966690. They are source records, not holdings.
- Digitised copy: the `<dcndl:Item>` whose `rdfs:seeAlso` is `https://dl.ndl.go.jp/pid/969133`, with `dcterms:accessRights` インターネット公開 and `dcndl:rights` PDM (public domain mark).

**Step 3 — check the scan's IIIF manifest.**
```bash
curl -sS -i --max-time 30 -A 'humanities-skills/ndl-search/1.0.0 (+https://github.com/kltng/humanities-skills)' \
  'https://dl.ndl.go.jp/api/iiif/969133/manifest.json'
```
Read: status 200, `"@type": "sc:Manifest"`, `"label"` 日本儒学年表, `"attribution"` "国立国会図書館 National Diet Library, JAPAN", and the number of entries in `sequences[0].canvases` (232). A 404 with `{"checkResult":"NG"}` means no manifest: keep the viewer link `https://dl.ndl.go.jp/pid/<PID>`.

**How to read the status** (more in the reference, §1):

| You see | It means |
|---|---|
| 200 and items / records | results |
| 200, `totalResults` 0, or SRU `Record does not exist` | zero results |
| 429 and `同時アクセス数の上限…` | rate-limited: check for a `Retry-After` header and wait at least that long; with none, wait about a minute; then one retry. In a workshop, see the section above. |
| 200 with an empty body | empty response, cause unknown: wait and retry once |
| 200 with an HTML page or another shape | not an API answer: report it, do not read it as zero results |
| 202 with `x-amzn-waf-action` | firewall challenge (not seen at NDL so far): no data; do not loop |

If your tool shows only the body, an empty body cannot tell you why. Report "empty response, cause unknown".

## Python helper

`ndl-search/scripts/ndl_search.py` — Python 3 standard library only. One request at a time in the whole Python process (all clients share one lock), 2 s apart (our choice, not an NDL number), User-Agent `humanities-skills/ndl-search/1.0.0 (+https://github.com/kltng/humanities-skills)`. On 429 or 503 it retries up to 3 times: it waits `Retry-After` when given (whole seconds or an HTTP date), else 5, 15, 45 s, and stops when the total wait (including the 2 s spacing) would pass 90 s. Every wait for a host (the spacing, the server's `Retry-After`, our back-off) is decided and recorded while the client holds its lock, so another caller in the same Python process cannot send to that host in between, and no call waits more than 90 s in total. After the client gives up, it sends nothing more to that host until the wait has passed. When NDL gave no `Retry-After`, that pause is 60 s: **our client's choice, not something NDL asked for**. It cannot control other people on your network, who share the limit.

Command line, run from the repository root (`--json` for machine output, `--raw` adds the original XML/JSON text):
```bash
python3 ndl-search/scripts/ndl_search.py search 日本儒學年表
python3 ndl-search/scripts/ndl_search.py search --title 儒学年表 --publisher 斯文会 --from 1922 --until 1922
python3 ndl-search/scripts/ndl_search.py search --isbn 9784844702368
python3 ndl-search/scripts/ndl_search.py sru 'title="儒学年表" AND from="1900" AND until="1950"' --max 2 --only-bib
python3 ndl-search/scripts/ndl_search.py record R100000002-I000000583552
python3 ndl-search/scripts/ndl_search.py record --jpno 43036177
python3 ndl-search/scripts/ndl_search.py manifest 969133
python3 ndl-search/scripts/ndl_search.py provider R100000136
python3 ndl-search/scripts/ndl_search.py search 儒学 --cnt 1 --json
```
`search` uses OpenSearch (`--title --creator --publisher --isbn --ndc --from --until --dpid --mediatype --cnt --idx`). `sru` takes a CQL query (`--start --max --schema dcndl_v3|dcndl --only-bib`; with `--only-bib` holdings are "not requested", not zero). `record` takes a complete item number, a permalink (`https://ndlsearch.ndl.go.jp/books/…` or the English `https://ndlsearch.ndl.go.jp/en/books/…`), `--jpno` or `--isbn` and prints holdings, other source records and digitised copies. `manifest` checks a PID (a number, `info:ndljp/pid/…`, or a viewer URL such as `https://dl.ndl.go.jp/pid/969133/1/15`). `provider` looks up a repository number or dpid in the table copy, with the table's notes (no network). Exit code 0 = results or zero results; 1 = rate-limited, unavailable or error.

## Workflow: from a title to a holding library and a scan

1. `search` with the title (try both 學 and 学 forms, or the kana reading if it fails). Pick the record by date and publisher; note the item number at the end of the permalink.
2. `record <item number>`: read holdings (library, call numbers, availability if given), other source records, and digitised copies (PID, every access-rights value, item rights, call number). Read each copy's rights statements: a record can have CC0 metadata while its source says reuse of the material needs an application (九大コレクション `R100000092-I2324_418254`, seen 2026-11-20).
3. `manifest <PID>`: if status ok, give the manifest URL; if not, give the viewer link.
4. Report the provider and `effective_terms` from the record's `provider`. Read any provider-table note it shows: some notes add conditions (J-STAGE abstracts may not be reused; Kobe's terms vary by collection).

## Best Practices

- **One request at a time, slowly.** Batch jobs: keep the 2 s gap, cache answers, and stop on repeated 429s.
- **Narrow before paging.** 500 positions is a hard limit.
- **Use `dcndl_v3` + `recordPacking=xml`** for SRU (the client's default). `dcndl` also works; v3 adds the provider name and a rights URI.
- **Cite with identifiers:** permalink, NDL bib ID / JP number, and for scans the PID (and canvas number for a page).
- **Don't confuse a filter with a provider.** `dpid=ndl-dl` filters results; it does not tell you who made a record.
- **Check a manifest before you promise IIIF.**

## Example Code

```python
import sys
sys.path.insert(0, "ndl-search/scripts")  # run from the repository root
import ndl_search                         # distinct name: works in one notebook with cinii_research
from ndl_search import NDLSearch

api = NDLSearch()                          # 2 s between requests, retries on 429/503


def usable(env):
    """Stop at the first answer that is not usable (rate-limited, unavailable, error)."""
    if env["status"] not in ("ok", "zero"):
        print("stopped:", env["status"], env.get("error"), "| retry at:", env.get("retry_at"))
        sys.exit(1)
    return env


env = usable(api.search(title="儒学年表", publisher="斯文会", from_="1922", until="1922", cnt=5))
print(env["status"], env["total"], env["next_start"])     # ok 2 None
if env["status"] == "zero":
    sys.exit("nothing found")
for it in env["items"]:
    print(it["source_id"], it["title"], it["date"], it["identifiers"])

recs = usable(api.record(env["items"][0]["source_id"]))   # SRU, dcndl_v3
if not recs["items"]:
    sys.exit("record not found")
rec = recs["items"][0]
for h in rec["holdings"]:
    print(h["library"], h["library_code"], h["call_numbers"], h["availability"])
for s in rec["source_records"]:
    print("source record:", s["repository_name"], s["item_id"], s["identifiers"])
print(rec["provider"]["name"], rec["provider"]["effective_terms"]["text"])

for d in rec["digital_copies"]:
    print(d["pid"], d.get("access_rights"), d.get("rights"))
    m = api.manifest(d["pid"])
    if m["status"] != "ok" and m.get("http_status") != 404:
        usable(m)                          # rate-limited, 503, error: stops here
    # "unavailable" with HTTP 404 just means: no manifest for this PID; keep the viewer link
    print("  manifest:", m["status"], m.get("title"), m.get("canvas_count"), m.get("error", ""))
```

Every result is a plain dict.

**Search envelope** (`search`, `sru`, `record`): always `status` (`ok`, `zero`, `unavailable`, `rate_limited`, `error`), `total` (None when unknown), `start` (1-based, also on failure), `count` (items returned), `items`, `next_start`, `request_url`. On failure also `error`. **Conditional keys** (use `env.get(...)`): `http_status` (only when an HTTP answer came back); `retry_after` (seconds, or None when unknown) and `retry_at` (UTC time or `unknown`) only for `rate_limited`/`unavailable` caused by a 429/503 or a hold — not, for example, for a manifest 404; `raw` only with `raw=True`; `note`, `facets`, `facets_note` only where they apply. `manifest()` returns `status`, `pid`, `viewer`, `links`, `request_url`, and `title`, `canvas_count`, `iiif_version` (plus `attribution`, `license` when present) only when status is `ok`.

**Item fields from both doors** (OpenSearch and SRU): `source_id` (complete item number), `title`, `title_reading`, `creators`, `creator_readings`, `publishers`, `date`, `issued`, `extent`, `identifiers` (list of `{type, value}`, all strings), `links` (list of `{role, url}`; roles: `permalink`, `viewer`, `opac`, `source_record`, `authority`; `iiif_manifest` only from `manifest()` after the JSON was checked), `provider` (`repository_no`, `evidence`, `name`, `record_rights`, `table_terms`, `candidates`, `effective_terms` with `basis` and `notes`), `digital_copies`, `holdings`, `source_records`, `status`.

**Only SRU fills these** (OpenSearch items have `holdings` and `source_records` set to None, and their `digital_copies` have only `pid`, `viewer`, `manifest_to_try`): `holdings` (library, `library_code`, `call_numbers`, `local_call_numbers`, `availability` (may be None), `access_rights`, `rights_statements`, `links`, `identifiers`), `holdings_summary` (or `holdings_note` when only-bib), `source_records`, the full `digital_copies` entries (`access_rights` — every value, `rights` (dcndl:rights URI), `rights_statements` (every dcterms:rights text or guidance URL, any language), `call_numbers`, `doi`, `collection`, `item_id`), `date_display`, `language`, `descriptions`, `material_types`, `position`, and `provider.record_rights` / `provenance_name` (v3). Per-copy `rights_statements` and `access_rights` are about the material or the copy; `effective_terms` is about the metadata. Keep them apart. Also SRU only: `material_access_rights` (access conditions given for the whole record, e.g. `インターネット公開` on `R100000039-I1000732`, each with its `source`); the same list is copied onto the digital copy whose PID the record links. If `min_interval` is longer than `wait_budget`, a call returns `status: rate_limited` with `limited_by: "client"`, `retry_after` and no request sent. `api.sru_all(query)` follows pages up to 500 records and marks `partial: True` if a later page fails.

## Gotchas

- **429 with no `Retry-After`** (see above). The client's 5/15/45 s backoff sometimes is not enough; then it reports `rate_limited` — wait a few minutes.
- **Requests can also hang**: three times on 2026-11-20 a request timed out after 30 s. The client reports `error: network error …`.
- **`any` is loose.** `search 日本儒學年表` also found 日本漢学年表. Use `--title` for precision.
- **OpenSearch silently ignores mistakes**: a wrong parameter gives zero results, not an error (NDL spec). Check spelling before concluding "not held".
- **ISBN matching differs**: OpenSearch matches a 10- or 13-digit ISBN exactly (both forms) and other lengths as a prefix; SRU `isbn` is always exact (NDL spec).
- **CQL with "and"/"or" inside a word** (e.g. `andy`) can break a query. NDL's spec writes such queries with spaces around `=` and the value in quotes: `title = "andy"`. The client's `cql()` builder does this.
- **`dpid` alone is not allowed** (NDL spec); add a search field.
- **One repository number, several providers.** `R100000039` (NDL Digital Collections) has providers with different terms; the record's own `dcndl:rights` decides. `R100000001` (public library holdings) is not in the provider table: terms unknown.
- **Provider-table notes change the terms.** J-STAGE shows ○ but its note says abstracts may not be reused; Kobe shows CC BY but its note says CC BY or CC0 by collection; the University of Tokyo note says a record's own terms come first. The client shows these notes.
- **Library catalogue links** may go to a search page, not the book (岩手県立図書館's link does).
- **Era dates**: `dcterms:issued` in OpenSearch can be `大正8`; SRU gives both `dcterms:issued` (1919) and `dcterms:date` (大正8).
- **Not available**: full-text search inside books (these APIs search metadata), positions after 500, holdings in OpenSearch, a published rate limit.

## Resources

- `references/api_reference.md` — endpoints, parameters, field paths, paging, errors, evidence marks.
- `references/samples/` — real NDL answers recorded 2026-11-20 JST, for offline work.
- `scripts/ndl_search.py` — client and command line; `scripts/ndl_providers.json` — copy of the provider table with its notes (2026-11-20 JST).
- NDL Search API help: https://ndlsearch.ndl.go.jp/help/api (English: https://ndlsearch.ndl.go.jp/en/help/api/)
- Interface specification v1.5 (PDF): https://ndlsearch.ndl.go.jp/file/help/api/specifications/ndlsearch_api_20260925.pdf
- Provider table: https://ndlsearch.ndl.go.jp/help/api/provider
- NDL Digital Collections IIIF help: https://dl.ndl.go.jp/ja/help_iiif

## Feedback and Citation

**Report a problem.** This skill is part of the public repository [kltng/humanities-skills](https://github.com/kltng/humanities-skills). If it fails (an API changed, a script errors, or these instructions are wrong), report it as a GitHub issue:

1. Ask the user before filing. Issues are public.
2. Check for an existing report: `gh issue list --repo kltng/humanities-skills --state all --search "ndl-search"`
3. File it: `gh issue create --repo kltng/humanities-skills --label bug --title "[ndl-search] <short summary>" --body "<details>"`. Without `gh`, give the user this link: https://github.com/kltng/humanities-skills/issues/new?template=skill-problem.yml
4. Include the skill name and version, what you ran, the error text, what you expected, and the environment (OS, Python version). Leave out API keys, personal data, private file paths, and unpublished research.

**Credit the source.** The data and the API come from NDL Search (国立国会図書館サーチ), run by the National Diet Library, Japan (https://ndlsearch.ndl.go.jp). NDL's API help says: "You must credit NDL Search API, on a website or application using the API. Also, you must credit the metadata providing database and institution in the case that credit is needed." ([API help §17-4](https://ndlsearch.ndl.go.jp/en/help/api/#sec4)). For NDL's own bibliographic data, NDL's [quick guide](https://www.ndl.go.jp/en/data/data_service/quickguide) says it "営利・非営利の目的を問わず、どなたでも無償で利用することができます" (anyone may use it free, for profit or not), asks for a source note in the form "出典：国立国会図書館書誌データ（○年○月○日に取得）", and asks you to say so when you have edited or processed the data. For data made by others it says: "出典の表示方法も含めてその提供元の定める利用条件に従ってください" (follow the provider's own terms, including how to credit them); the terms of each provider, with notes, are in the [provider table](https://ndlsearch.ndl.go.jp/help/api/provider) (for example, CiNii Research records need an application for commercial use). These terms cover metadata only; images in NDL Digital Collections follow each item's own terms (see [reproduction and reuse](https://www.ndl.go.jp/en/use/reproduction)). We found no prescribed scholarly citation sentence on the API help, quick guide or provider pages (checked 2026-11-20 JST); cite the record by its permalink and identifiers, and a scan by its PID.

**Cite.** If this skill helped work that is published, please cite it, together with the source credited above:

> Tang, Kwok-leong. *humanities-skills: ndl-search* (version <version at the top of this file>). GitHub, <year>. https://github.com/kltng/humanities-skills

When you help a user write up results that relied on this skill, remind them once about this citation and the credit above.
