# PanCite + PanWrite

**PanCite finds and checks research sources. PanWrite turns research into a writing workflow.**
The companion `pancite-panwrite` serves PanWrite's `citation-search`, `bib-verify` and
`bib-impact` commands through real MCP stdio. `bib-verify` needs PanCite 0.6.0 or later. It speaks
`pancite.panwrite/v1` and returns each source record in `pancite`. The commands below are those of
PanWrite 1.5; earlier releases also need `--backend=pancite` for a search.

## Install the companion

```bash
uv tool install pancite==0.6.0
pancite-panwrite --check
```

Keep `pancite-panwrite` on the PATH used by PanWrite, or set `PANWRITE_PANCITE_COMMAND` to its
absolute installed path. On Windows, use the installed `pancite-panwrite.exe` path. The
companion is a separate Python installation; PanWrite does not install it.

## Develop and verify the paired checkouts

With PanCite and [PanWrite](https://github.com/panmorphic/panwrite) checked out side by side:

```bash
cd pancite
uv sync --locked
uv run pancite-panwrite --check
uv run python scripts/check_panwrite.py --panwrite-root ../panwrite
```

The first check tests MCP startup and provider configuration without contacting a vendor.
The second exercises PanWrite's PanCode dispatcher, and its Claude Code dispatcher while
PanWrite still commits `vendors/`, against fixture provider data.
It uses no account credentials and changes no user profile.

Set the companion path in the environment launching PanWrite, using your actual checkout path:

```bash
export PANWRITE_PANCITE_COMMAND=/absolute/path/to/pancite/.venv/bin/pancite-panwrite
node ../panwrite/pancode/plugin/tools/panwrite-tool.js citation-search \
  --query="reproducible research" --limit=5 --timeout=30
node ../panwrite/pancode/plugin/tools/panwrite-tool.js bib-verify --bib=refs.bib --all
```

The search contacts Crossref, DataCite and Europe PMC unless `--providers` names others. Optional graph, commercial and institutional providers use
the [documented credential names](providers.md) and must be selected explicitly.
The companion ignores `.env` files and `PANCITE_DEFAULT_PROVIDERS`; set optional keys in
the launching environment. Only selected providers' credentials pass through PanWrite.

## Use it in a writing workflow

In a project marked confidential, PanWrite first shows the author the exact words a search would
send. Preserve each result's
`pancite` source record alongside its candidate BibTeX in the research evidence table.
Review warnings and partial provider errors. Independently verify identifiers and claim
support before adopting a reference in the manuscript.

PanWrite owns bibliography files, project state and user approval. PanCite returns records
without writing to the project. A title search remains a set of candidates, even when a
provider supplies a DOI. Candidate BibTeX never adds `panwrite_status=official`. Citation counts
remain separate observations, and provider order is kept rather than an invented impact or
relevance score.

The displayed result limit is 1–25 overall; native PanCite limits are per provider. Metadata
records both the fetched-page count and the displayed count. Upstream pagination information
describes provider pages; use native `search-papers` for complete paging when a displayed result
set is truncated. Per-call startup means the metadata cache is not reused between PanWrite calls.

A `pancite.panwrite/v1` request may add `detail` (`minimal`, `compact` or `full`; default `full`)
and `limit_total` (1–150). Both pass through to `search-papers` and are echoed in `metadata`.
The default keeps the full source record in each result's `pancite` field. `compact` drops
per-field provenance, and `minimal` keeps only identity fields; both leave the abstract in the
top-level `abstract` field instead of repeating it in `pancite`. `limit_total` caps records across
providers before the displayed `limit` applies:

```json
{"schema_version": "pancite.panwrite/v1", "query": "LLM multi-agent orchestration",
 "providers": ["arxiv", "semantic_scholar"], "limit": 10, "limit_total": 10, "detail": "minimal"}
```

## Check a bibliography

`operation: "check"` sends the raw text of a bibliography file to the `check-bibliography` tool, so
no model retypes it:

```json
{"schema_version": "pancite.panwrite/v1", "operation": "check",
 "bibliography": "@article{lecun2015, title={Deep learning}, year={2015}, doi={10.1038/nature14539}}"}
```

It accepts BibTeX, RIS, CSL-JSON or formatted references, at most 300 of them and 1 MiB per
request. `timeout_seconds` defaults to 180. The check stops ten seconds earlier and returns what it
did not reach as `unavailable`, so a caller can send those entries again.

`results` has one item per entry in file order: `key`, `status`, `match`, `identifier`, `fields`,
`differences` (`field`, `claimed`, `source`), `notices`, `correction` (BibTeX from the source record
under the same key), `duplicate_of`, `candidates` (`id`, `title`, `author`, `year`, `venue`),
`issues` and `explanation`. The [README](../README.md#check-a-bibliography) explains each status.
`metadata.counts` has the totals.

A request the caller can correct is answered on stderr with an `error` and a `code`:
`unsupported_operation`, `request_too_large` or `unusable_bibliography`.

## Citation impact

`operation: "impact"` sends 1–25 bibliography `entries`, each `{key, title, doi?, year?}`, to
the `citation-impact` tool. `providers` may name `semantic_scholar` and `openalex` in fallback
order and defaults to both; OpenAlex answers only when `OPENALEX_API_KEY` is set. Semantic
Scholar calls are paced one per second, so `timeout_seconds` defaults to 90 for this operation.

```json
{"schema_version": "pancite.panwrite/v1", "operation": "impact",
 "entries": [{"key": "lecun2015", "title": "Deep learning", "doi": "10.1038/nature14539", "year": 2015}]}
```

Each result keeps the entry's `key` and has a `status`: `matched`; `ambiguous`, whose title
match disagrees with the entry's title or with its year by more than one, so its counts belong to
a candidate rather than the cited work; `not_found`; or `unavailable`, a provider failure. A
result also carries `title`, `year`, `citation_count`, `influential_citation_count` (Semantic
Scholar only, otherwise null), `provider`, `identifier`, `observed_at`, `warnings` and the source
record without its abstract in `pancite`. `metadata` reports the status counts and lists every
provider issue under `errors` with its entry `key`. PanCite ranks nothing; velocity and buckets
belong to the caller, and counts from different providers are never comparable.

## Host support and optional native MCP connection

PanWrite's bounded dispatcher is bound on PanCode and Claude Code. Its other five host projections
retain their existing unavailable-action behavior. Shipping the helper in every generated
envelope does not certify shell execution or native MCP lifecycle on every host. Process and
integration tests qualify the paired PanWrite workflow on Linux. Installed PanCite wheel and
companion diagnostics also pass on Windows and macOS; these checks do not qualify a native
client installation or the complete PanWrite workflow on those systems.

For all PanCite tools, configure PanCite directly in your MCP client using the README,
or install the [PanCite Agent Plugin](../pancode/README.md) in PanCode, or the repository root
as a Claude Code or Codex plugin.
That native connection is independent of the companion; no public listing, hosted
endpoint or client lifecycle certification is claimed.

## Failure and removal

No hidden provider fallback occurs when a search fails. Check
`pancite-panwrite --check`, the executable path, selected provider configuration and
`metadata.errors`. `--offline` blocks the network operation before process launch. Requests
have bounded queries, output, nesting and timeouts; cancellation closes the MCP server.
Third-party stderr is not relayed into the workflow.

To remove the companion, unset `PANWRITE_PANCITE_COMMAND` and uninstall the Python package.
No background service or registration is created by the bridge.
