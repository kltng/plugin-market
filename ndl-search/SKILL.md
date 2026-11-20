---
name: ndl-search
description: Search NDL Search (国立国会図書館サーチ), the National Diet Library of Japan's union search of its own catalogue and about 120 partner databases (public and university libraries, CiNii, digital archives), through its free public OpenSearch and SRU APIs, no key needed. Use when the user wants Japanese books, old Japanese or Chinese printed books, or Japanese editions by title, author, publisher, ISBN, NDC class or date; needs an NDL bibliographic ID, JP number (全国書誌番号) or ISBN from a record; wants to know which Japanese libraries hold a copy (call numbers, availability); wants the digitised copy in NDL Digital Collections (dl.ndl.go.jp, PID, IIIF manifest); or needs the reuse terms of a record (NDL's own vs a partner's). Also for kana readings of titles and names, and for 學/学 old and new character forms.
version: 1.0.0
license: MIT
creator: AI
author: Kwok-leong Tang
contributors:
  - Claude (AI Assistant)
---

# NDL Search (国立国会図書館サーチ)

## Overview

NDL Search is run by the National Diet Library, Japan (NDL). One search covers the NDL's own catalogue and about 120 partner databases. The API is free and needs no key. It has two search doors:

1. **OpenSearch** — simple field search. The answer is RSS (a kind of XML). Good for finding records.
2. **SRU** — a library search standard. You write the query in **CQL** (a small query language: `title="儒学年表" AND from="1900"`). The answer is the full record in **DC-NDL** (NDL's metadata format), including **which libraries hold a copy** and **digitised copies**.

A third service, **NDL Digital Collections** (dl.ndl.go.jp), shows scans. A digitised book has a **PID** (persistent ID, a number such as `969133`). Some PIDs have a **IIIF manifest**: a JSON file that image viewers (Mirador, Universal Viewer) can open.

Everything below was checked live on **2026-11-20 JST** unless it says "documented only". See `references/api_reference.md` for every endpoint, field and evidence mark.

## When to Use

- Find a Japanese book, an old Japanese/Chinese print, or a Japanese edition of a text: by keyword, title, author, publisher, ISBN, NDC class, or year range.
- Get identifiers from a record: NDL bib ID (`000000583552`), JP number (`43036177`), ISBN, CiNii NCID (`NIIBibID`).
- See which Japanese libraries hold a copy, with call numbers and availability.
- Find the scan in NDL Digital Collections and check whether it has a IIIF manifest.
- Tell NDL's own records from partner records, to know the reuse terms.

For Japanese university libraries (CiNii Books holdings by NCID) use `cinii-research`. For Chinese biographical data use `cbdb-local`.

## Read this first (things you will not guess)

**Be gentle: one request at a time.** NDL limits concurrent requests and does not publish the limit. On 2026-11-20 about one request in five got **HTTP 429** ("同時アクセス数の上限に達した…", concurrent-access limit), even with 2.5 s between our requests. The 429 had **no `Retry-After` header**. Sometimes it cleared in 15 s; twice it lasted over a minute (the client gave up after waiting 5 + 15 + 45 s). Never send requests in parallel. Wait between requests (the client waits 2 s; that is our choice, not an NDL number). If you get 429: wait, then try again once.

**Only positions 1–500.** Neither door gives records after position 500. `idx=501` returns zero items. Narrow the search (add a year range, publisher, `ndc`) instead of paging.

**Use SRU for holdings, not OpenSearch.** OpenSearch lists catalogue links but does not say which library each link belongs to. SRU with `recordSchema=dcndl_v3&recordPacking=xml` gives one `dcndl:Item` per copy with the library name, library code, call number and availability.

**Three different things — keep them apart:**
- **Provider** of a record (who made the metadata): the record's repository number, e.g. `R100000002` = NDL catalogue, `R100000136` = CiNii Research. It decides the reuse terms.
- **Holding library** of a copy: `dcndl:Item/dcndl:holdingAgent` (e.g. 岩手県立図書館, code `0311`).
- **Digitised copy**: a PID in NDL Digital Collections.
The SRU **facets** (`REPOSITORY_NO`, `LIBRARY`…) count the whole result set. They never tell you the provider or holder of one record.

**SRU zero results look like an error.** No `numberOfRecords`; instead `<diagnostics>…<message>Record does not exist</message>`. That means zero results.

**Old and new character forms (學/学).** `title=儒學年表` and `title=儒学年表` returned the same 15 records in the same order (full comparison, 2026-11-20). We tested only this pair; do not assume every variant is merged. If a search finds nothing, try the other form.

**Kana readings are searchable.** (checked 2026-11-20) Titles and names have readings (`dcndl:titleTranscription`, `dcndl:creatorTranscription`, katakana). `title=ジュガク ネンピョウ` found 17 records, `title=儒学年表` 15: readings match too, so the sets differ a little.

**Keep IDs as text.** `000000572864` loses its zeros as a number.

**A PID is not a IIIF promise.** PID 969133 has a manifest (232 canvases). PID 957484 is "インターネット公開" (open on the internet) but its manifest URL gives 404. Check with the `manifest` command. Image reuse follows the item's own terms.

## Quick Start: plain web requests (no Python)

Any tool that can fetch a URL can do this. Send a descriptive User-Agent if your tool allows it (NDL answered without one too, but it is polite). `-i` shows the status line and headers so you can tell a 429 from zero results. Run one command at a time.

**Step 1 — search (OpenSearch).**
```bash
curl -sS -i -G --max-time 30 -A 'humanities-skills/ndl-search/1.0.0 (+https://github.com/kltng/humanities-skills)' \
  'https://ndlsearch.ndl.go.jp/api/opensearch' \
  --data-urlencode 'title=儒学年表' --data-urlencode 'publisher=斯文会' --data-urlencode 'cnt=2'
```
Ready-encoded, for a tool that only takes a URL:
`https://ndlsearch.ndl.go.jp/api/opensearch?title=%E5%84%92%E5%AD%A6%E5%B9%B4%E8%A1%A8&publisher=%E6%96%AF%E6%96%87%E4%BC%9A&cnt=2`

Read: `<openSearch:totalResults>` (2 on 2026-11-20). In each `<item>`: `<dc:title>` 日本儒学年表, `<guid>` `https://ndlsearch.ndl.go.jp/books/R100000002-I000000583552` (the end, `R100000002-I000000583552`, is the **item number**), `<dc:identifier xsi:type="dcndl:JPNO">` 43036177, and `<rdfs:seeAlso rdf:resource="https://dl.ndl.go.jp/pid/969133"/>` (a scan).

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
- Holdings: each `<dcndl:Item>` with `<dcndl:holdingAgent>`: `foaf:name` (東京都立中央図書館, 神奈川県立図書館, 大阪府立中央図書館, 福岡県立図書館, 国立国会図書館), library code, `dcndl:callNumber`, `dcndl:availability`, and `rdfs:seeAlso` = that library's catalogue.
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
| 429 and `同時アクセス数の上限…` | rate-limited: wait 15–60 s, then one retry |
| 200 with an empty body | empty response, cause unknown: wait and retry once |
| 202 with `x-amzn-waf-action` | firewall challenge (not seen at NDL so far): no data; do not loop |

If your tool shows only the body, an empty body cannot tell you why. Report "empty response, cause unknown".

## Python helper

`ndl-search/scripts/ndl_search.py` — Python 3 standard library only. Strictly one request at a time, 2 s apart, User-Agent `humanities-skills/ndl-search/1.0.0 (+https://github.com/kltng/humanities-skills)`. On 429 or 503 it retries up to 3 times: it waits `Retry-After` when given, else 5, 15, 45 s, and stops when the total wait would pass 90 s. It cannot control other users on your network, who share the limit.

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
`search` uses OpenSearch (`--title --creator --publisher --isbn --ndc --from --until --dpid --mediatype --cnt --idx`). `sru` takes a CQL query (`--start --max --schema --only-bib`). `record` takes an item number, a permalink, `--jpno` or `--isbn` and prints holdings and digitised copies. `manifest` checks a PID. `provider` looks up a repository number or dpid in the table copy (no network). Exit code 0 = results or zero results; 1 = rate-limited, unavailable or error.

## Workflow: from a title to a holding library and a scan

1. `search` with the title (try both 學 and 学 forms, or the kana reading if it fails). Pick the record by date and publisher; note the item number at the end of the permalink.
2. `record <item number>`: read holdings (library, call number, availability) and digitised copies (PID, access rights, item rights).
3. `manifest <PID>`: if status ok, give the manifest URL; if not, give the viewer link.
4. Report the provider and the metadata terms (from `provider` in the record). NDL's own records (`R100000002`) are CC BY-compatible. Partner records follow the partner's terms.

## Best Practices

- **One request at a time, slowly.** Batch jobs: keep the 2 s gap, cache answers, and stop on repeated 429s.
- **Narrow before paging.** 500 positions is a hard limit.
- **Prefer `dcndl_v3` + `recordPacking=xml`** for SRU. `string` packing hides the record as escaped text.
- **Cite with identifiers:** permalink, NDL bib ID / JP number, and for scans the PID (and canvas number for a page).
- **Don't confuse a filter with a provider.** `dpid=ndl-dl` filters results; it does not tell you who made a record.
- **Check a manifest before you promise IIIF.**

## Example Code

```python
import sys
sys.path.insert(0, "ndl-search")          # run from the repository root
from scripts.ndl_search import NDLSearch

api = NDLSearch()                          # 2 s between requests, retries on 429/503

env = api.search(title="儒学年表", publisher="斯文会", from_="1922", until="1922", cnt=5)
print(env["status"], env["total"], env["next_start"])     # 'ok' 2 None
for it in env["items"]:
    print(it["source_id"], it["title"], it["date"], it["identifiers"])

rec = api.record("R100000002-I000000583552")["items"][0]   # SRU, dcndl_v3
for h in rec["holdings"]:
    print(h["library"], h["library_code"], h["call_number"], h["availability"])
for d in rec["digital_copies"]:
    print(d["pid"], d["access_rights"], d.get("rights"))
print(rec["provider"]["name"], rec["provider"]["metadata_terms"])

m = api.manifest("969133")
print(m["status"], m.get("title"), m.get("canvas_count"))

q = NDLSearch.cql(title="儒学年表", from_="1900", until="1950")   # 'title="儒学年表" AND from="1900" AND until="1950"'
allrecs = api.sru_all(q, page_size=50, only_bib=True)              # follows nextRecordPosition, max 500
```

Every result is a plain dict. Search envelope: `status` (`ok`, `zero`, `unavailable`, `rate_limited`, `error`), `total` (None when unknown), `start` (1-based), `count` (items returned), `items`, `next_start`, `error` and `retry_after` on failure, `raw` only with `raw=True`. Each item: `source_id` (item number), `title`, `title_reading`, `creators`, `creator_readings`, `date`, `identifiers` (list of `{type, value}`, all strings), `links` (list of `{role, url}`; roles: `permalink`, `viewer`, `opac`, `source_record`, `authority`; `iiif_manifest` only from `manifest()` after the JSON was checked), `provider`, `holdings` (None from OpenSearch), `digital_copies`, `status`.

## Gotchas

- **429 with no `Retry-After`** (see above). The client's 5/15/45 s backoff sometimes is not enough; then it reports `rate_limited` — wait a few minutes.
- **Requests can also hang**: twice on 2026-11-20 a request timed out after 30 s. The client reports `error: network error …`.
- **`any` is loose.** `search 日本儒學年表` also found 日本漢学年表. Use `--title` for precision.
- **OpenSearch silently ignores mistakes**: a wrong parameter gives zero results, not an error (NDL spec). Check spelling before concluding "not held".
- **`dpid` alone is not allowed** (NDL spec); add a search field.
- **One repository number, several providers.** `R100000039` (NDL Digital Collections) has providers with different terms; the record's own `dcndl:rights` decides. `R100000001` (public library holdings) is not in the provider table: terms unknown.
- **Item entries without a library name** (e.g. `R100000147-I…`, or a CiNii Research link): records in a partner catalogue, not a named holding. The client lists them as "other source records"; the source is known only from the provider table (大倉精神文化研究所, CiNii Research…).
- **Library catalogue links** may go to a search page, not the book (岩手県立図書館's link does).
- **Era dates**: `dcterms:issued` in OpenSearch can be `大正8`; SRU gives both `dcterms:issued` (1919) and `dcterms:date` (大正8).
- **Not available**: full-text search inside books (these APIs search metadata), positions after 500, holdings in OpenSearch, a published rate limit.

## Resources

- `references/api_reference.md` — endpoints, parameters, field paths, paging, errors, evidence marks.
- `scripts/ndl_search.py` — client and command line; `scripts/ndl_providers.json` — copy of the provider table (2026-11-20 JST).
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

**Credit the source.** The data and the API come from NDL Search (国立国会図書館サーチ), run by the National Diet Library, Japan (https://ndlsearch.ndl.go.jp). NDL's API help says: "You must credit NDL Search API, on a website or application using the API. Also, you must credit the metadata providing database and institution in the case that credit is needed." ([API help §17-4](https://ndlsearch.ndl.go.jp/en/help/api/#sec4)). For NDL's own bibliographic data, NDL's [quick guide](https://www.ndl.go.jp/en/data/data_service/quickguide) says it "営利・非営利の目的を問わず、どなたでも無償で利用することができます" (anyone may use it free, for profit or not), asks for a source note in the form "出典：国立国会図書館書誌データ（○年○月○日に取得）", and asks you to say so when you have edited or processed the data. For data made by others it says: "出典の表示方法も含めてその提供元の定める利用条件に従ってください" (follow the provider's own terms, including how to credit them); the terms of each provider are in the [provider table](https://ndlsearch.ndl.go.jp/help/api/provider) (for example, CiNii Research records need an application for commercial use). These terms cover metadata only; images in NDL Digital Collections follow each item's own terms (see [reproduction and reuse](https://www.ndl.go.jp/en/use/reproduction)). NDL prescribes no citation sentence for scholarly papers (checked 2026-11-20 JST); cite the record by its permalink and identifiers, and a scan by its PID.

**Cite.** If this skill helped work that is published, please cite it, together with the source credited above:

> Tang, Kwok-leong. *humanities-skills: ndl-search* (version <version at the top of this file>). GitHub, <year>. https://github.com/kltng/humanities-skills

When you help a user write up results that relied on this skill, remind them once about this citation and the credit above.
