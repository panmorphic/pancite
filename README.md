# PanCite MCP

<img src="https://raw.githubusercontent.com/panmorphic/pancite/v0.6.0/assets/pancite.svg" alt="PanCite" width="88" height="88" align="right">

**Finds scholarly sources, checks references field by field, and exports citations from the record.**

PanCite is an MCP server for the assistant you already use, and a command for your shell. It asks
Crossref, DataCite, Europe PMC, arXiv, DBLP and Google Patents, needs no API key, and never lets a
language model fill in a bibliographic field.

- **Check a bibliography.** Every entry is looked up and its title, authors, year, venue, volume,
  issue and pages are compared with the source. Retracted works, unregistered DOIs, duplicates and
  invented references are named.
- **Export what the source says.** BibTeX, RIS and CSL-JSON are built from the retrieved record.
  A missing field stays missing and is reported.
- **Search** several indexes at once, follow citations and references, find open-access copies.

[Check a bibliography](#check-a-bibliography) · [Install](#install) · [Tools](#tools) ·
[Sources](https://github.com/panmorphic/pancite/blob/v0.6.0/docs/providers.md) · [Confidential work](https://github.com/panmorphic/pancite/blob/v0.6.0/docs/data-handling.md) ·
[PanWrite](https://github.com/panmorphic/pancite/blob/v0.6.0/docs/panwrite.md) · [Troubleshooting](https://github.com/panmorphic/pancite/blob/v0.6.0/docs/troubleshooting.md)

## Check a bibliography

In a shell, with [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer:

```bash
uvx --from pancite==0.6.0 pancite check refs.bib
```

```text
MISMATCH     lecun2015
             year: 2014
                   source: 2015
             source-backed entry:
             @article{lecun2015,
               ...
RETRACTED    mehra2020
             retraction, 10.1016/s0140-6736(20)31324-6, 2020-06-05, Retraction Watch via Crossref
             ...
NOT_FOUND    zhang2023
             identifier: doi:10.1109/tpds.2023.9999999
                         source: none
             The identifier leads to no record, and no work with this title was found in dblp, crossref, ...
1 mismatch, 1 not_found, 1 retracted, 1 verified
```

It reads `.bib`, `.ris`, CSL-JSON, and text with one formatted reference per line. Check the `.bib`
file when there is one: formatted text does not say which part is what, so more errors pass.
`--json` prints the full result and `--all` lists verified entries too. The exit code is 0 when
nothing needs attention, 1 when something does and 2 when the file cannot be read, so it fits a
build or a pre-submission hook.

In an assistant, ask: *Check refs.bib with PanCite and tell me what to fix.* The
`check-bibliography` tool takes the file itself from clients with the MCP files extension, such as
PanCode, and its text from all others. A model that retypes a bibliography can hide the error you
are looking for; without the extension, let the assistant run the command.

| Status | Meaning |
|---|---|
| `verified` | The work exists and no stated field disagrees. A field the record cannot confirm is `unknown` in `fields` |
| `mismatch` | At least one field disagrees. `differences` has both values, `correction` the entry built from the source |
| `retracted` | A source reports a retraction, withdrawal or removal; `notices` has the notice and its date |
| `ambiguous` | Several works fit, or the title exists under other authors; `candidates` lists them |
| `not_found` | No source has it. It may be invented, or a book, thesis or report without a DOI |
| `unavailable` | A source failed. This says nothing about the reference; check it again |
| `unsupported` | A web page or document outside these sources. Open the link |
| `unreadable` | The entry has a syntax error |

An entry with a DOI takes a fraction of a second. One without a DOI may need a title search at
Crossref, which takes several seconds and runs one at a time; set `PANCITE_CONTACT_EMAIL` for
Crossref's faster lane. A call checks at most 300 entries.

**What it does not say.** No status means that a work supports the sentence citing it. Sources make
mistakes, so a correction is a proposal for you to accept. A missing retraction notice does not
prove that a work stands.

`scripts/benchmark_check.py` measures this against references curated by PubMed, first as they are
and then with one field broken at a time.

## Install

For an MCP client with an `mcpServers` configuration:

```json
{
  "mcpServers": {
    "pancite": {
      "command": "uvx",
      "args": ["--from", "pancite==0.6.0", "pancite", "--no-env-file"]
    }
  }
}
```

If the client cannot find `uvx`, use its absolute path. `uv tool install pancite==0.6.0` installs
`pancite` and the PanWrite companion `pancite-panwrite` permanently. `pancite --transport
streamable-http --port 8000` serves local HTTP clients at `http://127.0.0.1:8000/mcp`; it binds to
loopback only and has no authentication.

Claude Code and Codex install PanCite straight from this repository:

```bash
claude plugin marketplace add panmorphic/pancite && claude plugin install pancite@pancite
codex plugin marketplace add panmorphic/pancite && codex plugin add pancite@pancite
```

PanCode installs the [Agent Plugin](https://github.com/panmorphic/pancite/blob/master/pancode/README.md)
from its hub:

```bash
pancode hub install plugin:pancite
pancode mcp trust pancite
pancode mcp trust pancite --surface   # prints the digest; repeat with --hash <digest>
```

## Tools

| Tool | Purpose |
|---|---|
| `check-bibliography` | Check up to 300 references and report every field that disagrees with its source |
| `verify-citation` | The same check for one reference: an identifier, a BibTeX entry, a formatted reference or a title |
| `get-citation`, `batch-citations` | Export one work, or up to 20, as `bibtex`, `ris` or `csl-json` |
| `search-papers` | Search several sources at once, with deduplication and paging per source |
| `resolve-paper` | The full record of one identifier, optionally merged from several sources |
| `related-papers` | Page through the works that cite a work, or that it cites |
| `citation-impact`, `paper-metrics` | Citation counts per source with the time of observation |
| `find-open-access` | Reported legal open-access copies, with Unpaywall when configured |
| `find-scholar-id` | Google Scholar candidates through a paid API |
| `enhance-citation` | Normalize BibTeX formatting without touching the facts |
| `list-providers` | Sources, access and configuration, without contacting them |

```json
{"citation": "10.1038/nature14539", "expected_title": "Deep learning", "expected_year": 2015}
```

```json
{"query": "burst buffers", "providers": ["dblp", "arxiv"], "limit": 5, "detail": "minimal"}
```

**Identifiers:** a DOI, `arxiv:1706.03762`, `PMID:26017442`, `PMC12345`, `patent:US10452538B2`,
`dblp:conf/nips/VaswaniSPUJGKP17`, `openalex:W2919115771`, `s2:<paperId>`, `s2:CorpusId:<number>`,
`scholar:<clusterId>`, `scopus:<id>` and `WOS:<recordId>`. Patent numbers may be written as in "U.S. Patent No.
10,452,538 B2". Links to doi.org, arXiv, PubMed, Google Patents and large publishers are read for
their identifier; other URLs are never fetched. A DOI that no source describes is looked up at
doi.org, which tells an unregistered DOI from one of another agency.

**Search** returns up to `limit` records per source, interleaved in each source's own order;
`limit_total` caps them all. Page one source at a time with its `next_offsets` value and the same
limit, or with `next_cursors` for Europe PMC. Year and open-access filters apply to the fetched
page. `detail` is `compact` by default, `minimal` for small context windows and `full` for the
origin of every field. Abstracts come with `include_abstract: true`.

**Prompts and skills:** `literature-review` and `bibliography-audit` are MCP prompts. Clients with
the MCP skills extension also get them, and `evidence-policy`, as skills. Clients with the MCP Tasks
extension get a task to poll for long calls; tasks live in memory for an hour.

## Sources

| Provider | Coverage | Access |
|---|---|---|
| `crossref` | Publisher metadata, reference lists, retraction and correction notices | Free; searched by default |
| `datacite` | Datasets, software, preprints | Free; searched by default |
| `europe_pmc` | Biomedicine: PubMed and PMC, with retraction notices | Free; searched by default |
| `arxiv` | Preprints | Free; one request per three seconds |
| `dblp` | Computer science, including papers without a DOI | Free; one request per ten seconds |
| `opencitations` | Which works cite a DOI | Free |
| `google_patents` | Patents and applications, by number only | Free |
| `semantic_scholar` | Citation graph | Free, often throttled; optional `SEMANTIC_SCHOLAR_API_KEY` |
| `openalex` | Multidisciplinary graph | `OPENALEX_API_KEY` |
| `serpapi`, `searchapi` | Google Scholar through a vendor | Paid; `SERPAPI_API_KEY`, `SEARCHAPI_API_KEY` |
| `scopus` | Elsevier's index | Institutional; `SCOPUS_API_KEY`, optional `SCOPUS_INSTTOKEN` |
| `wos` | Web of Science Starter | Institutional; `WOS_API_KEY` |

Paid and metered sources are asked only when a call names them or
`PANCITE_DEFAULT_PROVIDERS` lists them; setting a key is not enough. The paid and institutional
adapters are tested against recorded responses, not live accounts. Details are in
[providers](https://github.com/panmorphic/pancite/blob/v0.6.0/docs/providers.md).

A search query goes to every selected source. Do not put an unpublished idea into one;
[confidential work](https://github.com/panmorphic/pancite/blob/v0.6.0/docs/data-handling.md) says what leaves the machine.

## Configuration

PanCite reads the process environment: pass variables in your client's `env` block, or name a file
with `--env-file PATH`. A `.env` in the working directory is never read on its own.

| Variable | Default | Meaning |
|---|---|---|
| `PANCITE_CONTACT_EMAIL` | none | Sent to Crossref for higher limits |
| `UNPAYWALL_EMAIL` | none | Turns on Unpaywall in `find-open-access` |
| `PANCITE_DEFAULT_PROVIDERS` | `crossref,datacite,europe_pmc` | Sources searched when a call names none |
| `PANCITE_TIMEOUT` | `12` | Seconds for one HTTP request |
| `PANCITE_OPERATION_TIMEOUT` | `40` | Seconds for one operation at a source |
| `PANCITE_CHECK_TIMEOUT` | `100` | Seconds for one `check-bibliography` call; entries not reached are `unavailable` |
| `PANCITE_RETRIES` | `1` | Retries after a connection failure or a 5xx answer; 429 is retried up to three times |
| `PANCITE_CONCURRENCY` | `6` | Simultaneous requests |
| `PANCITE_CACHE_TTL` | `300` | Seconds a response stays in the memory cache; `0` disables it |
| `PANCITE_CACHE_SIZE` | `256` | Cached responses; `0` disables the cache |

A source that fails twice in a row is left alone for 30 seconds, so an outage does not hold up a
long bibliography.

## Development

```bash
git clone https://github.com/panmorphic/pancite.git && cd pancite
uv sync --locked
uv run ruff check src tests scripts && uv run ruff format --check src tests scripts
uv run mypy src/pancite
uv run python scripts/prepare_release.py --check
uv run pytest -q
```

The tests use recorded responses and local processes and block the network. Two scripts are live
and use free sources only: `scripts/smoke_public.py` and `scripts/benchmark_check.py`.
[CONTRIBUTING](https://github.com/panmorphic/pancite/blob/master/CONTRIBUTING.md) has the
architecture.

## Citing

To cite PanCite in your work, use GitHub's **Cite this repository** button on [the repository page](https://github.com/panmorphic/pancite). It gives APA and BibTeX entries from the repository's `CITATION.cff`.

## License

PanCite is source-available under the [Panmorphic License 1.0](https://github.com/panmorphic/pancite/blob/master/LICENSE), the Apache License 2.0 with additional conditions.
It is free for individuals, for organizations with fewer than 100 people and less than 1,000,000 US dollars in yearly revenue,
and for noncommercial research and teaching. Other use needs a separate license, and nobody may sell it.

Copyright 2026 Anthony Kougkas; see [NOTICE](https://github.com/panmorphic/pancite/blob/master/NOTICE). Provider content, API access and redistribution remain subject to each source's terms.

Part of Panmorphic. Questions: contact@pancode.dev

<!-- mcp-name: io.github.panmorphic/pancite -->
