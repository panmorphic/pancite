# Setup and troubleshooting

## The command waits without printing a search result

`pancite` is an MCP stdio server. Your client sends protocol messages to it;
it is not a search shell. Use `pancite check FILE` to check a bibliography, `--list-providers` for a local
configuration check, or `pancite-panwrite --check` to test a complete MCP client/server handshake without API calls.

## The client starts an old release

Compare `pancite --version` with the version pinned in the client's configuration, and restart the
client's server connection after changing it.

## A client cannot find uv or the companion executable

Desktop clients may have a different PATH from your terminal. Give the client an
absolute executable path. For PanWrite, `PANWRITE_PANCITE_COMMAND` must be an absolute path
or the default installed `pancite-panwrite` command; it cannot contain shell arguments.
Keep paths as separate JSON arguments, including paths containing spaces.

## A configured key appears unavailable

Keys belong in the server process environment, or in an explicitly selected `.env`
file for the standalone server. Existing process variables take precedence. The
bridge and prepared native plugin ignore `.env` files. `list-providers` reports
configuration only; an available adapter can still lack quota or institutional access.

## Search returns some results and errors

Inspect `issues` in native PanCite or `metadata.errors` in PanWrite. Partial failures
are expected when one source throttles or is unavailable. Anonymous Semantic Scholar
may return HTTP 429; select another suitable public source or use your own key.
An outage is not evidence that a reference does not exist. Retry after the indicated
cooldown, with fewer sources or a narrower query when appropriate.

## Search finds fewer papers than the limit

Native limits are per provider and filters apply to the fetched page. Year and OA
filters exclude records with unknown values. Deduplication reduces displayed counts.
Use the returned per-provider offset or Europe PMC cursor with the same query and
limit. PanWrite caps the displayed total and records truncation; use the native tool
for exhaustive page review.

## A correct reference is reported as a mismatch

Compare `claimed` and `source` in `differences`. Sources do make mistakes, and some differ by
convention: a proceedings paper later reprinted in a journal, or a chapter cited by its series.
Open the DOI, trust the work itself, and keep your entry when it is right.

## A real work is not found

The free sources miss many books, theses and reports, and papers of small venues without a DOI.
Add the DOI if the work has one. `unavailable` is different: a source failed, and the same check
may succeed later.

## Checking a bibliography is slow

Entries without a DOI need a Crossref title search of several seconds, one at a time. Add the
missing DOIs, or set `PANCITE_CONTACT_EMAIL`, which raises Crossref's limit.

## PanWrite reports that the action is unavailable

Use the prepared PanWrite checkout and a host with its bounded dispatcher binding.
PanCode and Claude Code currently have that binding. The companion does not remove
blockers on other hosts. Native PanCite MCP tools may still be configured directly
in those clients, independently of the PanWrite workflow's availability contract.

## Preparing an issue

Include package/Python/client versions, transport, provider IDs, a public minimal
query or identifier, and sanitized error codes. Remove keys, tokens, private
manuscript text and environment files. The [issue form](../.github/ISSUE_TEMPLATE/bug.yml)
collects these details. Do not paste full client logs without reviewing them.
