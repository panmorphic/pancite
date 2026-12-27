"""Research workflows, independent of MCP transport and client implementation."""

import asyncio
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from difflib import SequenceMatcher
from functools import partial
from typing import Any, Literal
from urllib.parse import quote

from .citations import CitationFormat, bibtex, format_citation
from .config import Settings
from .http import HTTP, ProviderError
from .identifiers import Identifier, normalize_doi, parse_identifier, title_key
from .models import (
    AccessLocation,
    AccessResult,
    Author,
    BatchItem,
    BatchResult,
    BibliographyResult,
    CitationResult,
    Difference,
    GraphResult,
    ImpactEntry,
    ImpactItem,
    ImpactResult,
    MetricsResult,
    Paper,
    ProviderIssue,
    ProvidersResult,
    Resolution,
    SearchResult,
    VerificationResult,
)
from .providers import registry
from .providers.academic import EuropePMC
from .providers.base import Page, Provider
from .references import (
    PREPRINTS,
    Reference,
    compare,
    fold,
    guess_title,
    means,
    read_references,
    same_title,
)

logger = logging.getLogger(__name__)
Progress = Callable[[int, int], Awaitable[None]]


# Sources with citation-impact lookups, in fallback order.
IMPACT_PROVIDERS = ("semantic_scholar", "openalex")


def impact_differences(entry: ImpactEntry, paper: Paper) -> list[str]:
    """Where a record disagrees with the supplied title or year (one year of slack for preprints)."""
    differences = []
    if entry.title and not same_title(entry.title, paper.title):
        differences.append(f"Title differs: supplied {entry.title!r}; source {paper.title!r}.")
    if entry.year is not None and paper.year is not None and abs(entry.year - paper.year) > 1:
        differences.append(f"Year differs: supplied {entry.year}; source {paper.year}.")
    return differences


def same_work(left: Paper, right: Paper) -> bool:
    if (
        left.type != "other"
        and right.type != "other"
        and (left.type in PREPRINTS) != (right.type in PREPRINTS)
    ):
        return False
    # Conflicting persistent identifiers must never collapse just because titles match.
    shared = left.identifiers.keys() & right.identifiers.keys()
    if any(
        left.identifiers[key] != right.identifiers[key]
        for key in shared
        if key in {"doi", "arxiv", "pmid", "pmcid"}
    ):
        return False
    if any(left.identifiers[key] == right.identifiers[key] for key in shared):
        return True
    # With no shared identifier, require title, known year, and first-author agreement.
    if not left.authors or not right.authors or left.year is None or left.year != right.year:
        return False
    left_author = left.authors[0].family or left.authors[0].name
    right_author = right.authors[0].family or right.authors[0].name
    return (
        len(title_key(left.title)) >= 20
        and title_key(left.title) == title_key(right.title)
        and title_key(left_author) == title_key(right_author)
    )


def merge(left: Paper, right: Paper) -> Paper:
    result = left.model_copy(deep=True)
    result.identifiers.update(right.identifiers)
    for kind in right.identifiers:
        field = f"identifiers.{kind}"
        result.field_sources[field] = list(
            dict.fromkeys(result.field_sources.get(field, []) + right.field_sources.get(field, []))
        )
    if result.title == "[Title unavailable]" and right.title != "[Title unavailable]":
        result.title = right.title
        result.field_sources["title"] = right.field_sources.get("title", [])
    for field in (
        "year",
        "publication_date",
        "online_date",
        "venue",
        "series",
        "publisher",
        "place",
        "edition",
        "version",
        "isbn",
        "issn",
        "volume",
        "issue",
        "pages",
        "abstract",
        "url",
    ):
        current, incoming = getattr(result, field), getattr(right, field)
        if current is None and incoming is not None:
            setattr(result, field, incoming)
            result.field_sources[field] = right.field_sources.get(field, [])
        elif (
            current is not None
            and incoming is not None
            and current != incoming
            and field in {"year", "venue"}
        ):
            result.warnings.append(
                f"Sources disagree on {field}: retained {current!r}; another reports {incoming!r}."
            )
    if not result.authors or (
        not result.authors_complete and right.authors_complete and right.authors
    ):
        result.authors = right.authors
        result.authors_complete = right.authors_complete
        result.field_sources["authors"] = right.field_sources.get("authors", [])
    if result.type == "other" and right.type != "other":
        result.type = right.type
        result.field_sources["type"] = right.field_sources.get("type", [])
    if not result.editors:
        result.editors = right.editors
    result.venue_aliases = list(dict.fromkeys(result.venue_aliases + right.venue_aliases))
    announced = {(n.type, n.identifier) for n in result.notices}
    result.notices += [n for n in right.notices if (n.type, n.identifier) not in announced]
    if right.is_retracted is not None:
        result.is_retracted = bool(result.is_retracted or right.is_retracted)
    if title_key(left.title) != title_key(right.title):
        result.warnings.append(f"Source titles differ; retained {left.title!r}.")
    result.sources += [
        s
        for s in right.sources
        if (s.provider, s.record_id) not in {(x.provider, x.record_id) for x in result.sources}
    ]
    result.metrics += [
        m
        for m in right.metrics
        if (m.provider, m.scope) not in {(x.provider, x.scope) for x in result.metrics}
    ]
    result.access += [
        a
        for a in right.access
        if (a.provider, a.url) not in {(x.provider, x.url) for x in result.access}
    ]
    result.warnings = list(dict.fromkeys(result.warnings + right.warnings))
    for kind in (
        "doi",
        "arxiv",
        "pmid",
        "pmcid",
        "openalex",
        "semantic_scholar",
        "scholar",
        "scopus",
        "wos",
    ):
        if kind in result.identifiers:
            result.id = f"{kind}:{result.identifiers[kind]}"
            break
    return result


def note_missing_abstract(paper: Paper) -> None:
    if paper.abstract:
        paper.abstract_missing_reason = None
        return
    paper.abstract = None
    providers = ", ".join(dict.fromkeys(s.provider for s in paper.sources)) or "the source"
    paper.abstract_missing_reason = (
        f"No abstract in the record from {providers}. "
        "Do not infer findings or claims from the title or venue."
    )


MINIMAL_IDS = ("doi", "arxiv", "pmid")


def minimal(paper: Paper) -> Paper:
    """Identity fields only: enough to choose a record, then resolve it for the rest."""
    ids = {k: v for k, v in paper.identifiers.items() if k in MINIMAL_IDS}
    return Paper(
        id=paper.id,
        title=paper.title,
        identifiers=ids,
        authors=[Author(name=a.name) for a in paper.authors[:3]],
        authors_complete=paper.authors_complete and len(paper.authors) <= 3,
        year=paper.year,
        venue=paper.venue,
        abstract=paper.abstract,
        abstract_missing_reason=paper.abstract_missing_reason,
        is_retracted=paper.is_retracted,
        warnings=paper.warnings,
    )


def deduplicate(papers: list[Paper]) -> list[Paper]:
    merged: list[Paper] = []
    for paper in papers:
        for i, existing in enumerate(merged):
            if same_work(existing, paper):
                merged[i] = merge(existing, paper)
                break
        else:
            merged.append(paper)
    return merged


# Set while a call runs as an MCP task: the work has no caller waiting on it, so the per-operation
# budget is lifted. Each HTTP request keeps its own timeout, and the task's TTL still bounds it.
task_run: ContextVar[bool] = ContextVar("pancite_task_run", default=False)


class ResearchService:
    def __init__(self, settings: Settings | None = None, http: HTTP | None = None):
        self.settings = settings or Settings.from_env()
        self.http = http or HTTP(self.settings)
        self.providers = registry(self.http, self.settings)
        unknown = set(self.settings.default_providers) - self.providers.keys()
        if unknown or not self.settings.default_providers:
            raise ValueError(
                "PANCITE_DEFAULT_PROVIDERS must contain known provider IDs: "
                + ", ".join(self.providers)
            )

    async def close(self) -> None:
        await self.http.close()

    def list_providers(self) -> ProvidersResult:
        return ProvidersResult(
            providers=[p.info() for p in self.providers.values()],
            policy="Defaults use public APIs without keys. Commercial and metered APIs run only when selected explicitly or named in PANCITE_DEFAULT_PROVIDERS. 'available' means credentials are configured, not that live access was tested. Defaults favor publisher and biomedical metadata; for computer-science queries select dblp and arxiv, adding semantic_scholar when a key is set.",
        )

    def operation_budget(self) -> float | None:
        return None if task_run.get() else self.settings.operation_timeout

    def select(self, names: list[str] | None) -> list[Provider]:
        selected = list(
            dict.fromkeys(names if names is not None else self.settings.default_providers)
        )
        if not selected:
            raise ValueError("Select at least one provider.")
        unknown = set(selected) - self.providers.keys()
        if unknown:
            raise ValueError("Unknown provider(s): " + ", ".join(sorted(unknown)))
        return [self.providers[name] for name in selected]

    async def attempt(
        self, provider: Provider, operation: Callable[[], Awaitable[Any]]
    ) -> Any | ProviderIssue:
        try:
            provider.require()
            async with asyncio.timeout(self.operation_budget()):
                return await operation()
        except ProviderError as exc:
            return exc.issue
        except TimeoutError:
            return ProviderIssue(
                provider=provider.id,
                code="timeout",
                message="Provider exceeded the operation time budget.",
            )
        except Exception as exc:
            # Never expose upstream bodies or exception URLs: they can contain credentials.
            logger.warning("Provider %s failed normalization (%s)", provider.id, type(exc).__name__)
            return ProviderIssue(
                provider=provider.id,
                code="invalid_response",
                message="Provider returned an unexpected response shape.",
            )

    async def search(
        self,
        query: str,
        providers: list[str] | None = None,
        limit: int = 10,
        offset: int = 0,
        year_from: int | None = None,
        year_to: int | None = None,
        open_access_only: bool = False,
        include_abstract: bool = False,
        cursor: str | None = None,
        detail: Literal["minimal", "compact", "full"] = "compact",
        limit_total: int | None = None,
    ) -> SearchResult:
        query = query.strip()
        if not query or len(query) > 2000:
            raise ValueError("Query must contain 1–2,000 characters.")
        if not 1 <= limit <= 50 or offset < 0 or offset > 10000 or offset % limit:
            raise ValueError("limit must be 1–50; offset must be 0–10,000 and a multiple of limit.")
        if year_from and year_to and year_from > year_to:
            raise ValueError("year_from must not be later than year_to.")
        if limit_total is not None and not 1 <= limit_total <= 150:
            raise ValueError("limit_total must be 1–150.")
        selected = self.select(providers)
        if cursor is not None and (
            offset != 0
            or len(selected) != 1
            or not isinstance(selected[0], EuropePMC)
            or not 1 <= len(cursor) <= 4000
        ):
            raise ValueError(
                "cursor requires only europe_pmc, offset=0, and a 1–4,000 character token from next_cursors."
            )
        for provider in selected:
            if limit > provider.max_limit:
                raise ValueError(f"{provider.id} supports limit up to {provider.max_limit}.")
        operations = [
            partial(p.search_cursor, query, limit, cursor)
            if cursor is not None and isinstance(p, EuropePMC)
            else partial(p.search, query, limit, offset)
            for p in selected
        ]
        outcomes = await asyncio.gather(
            *(self.attempt(p, operation) for p, operation in zip(selected, operations, strict=True))
        )
        issues = [outcome for outcome in outcomes if isinstance(outcome, ProviderIssue)]
        pages = [
            (p.id, outcome)
            for p, outcome in zip(selected, outcomes, strict=True)
            if isinstance(outcome, Page)
        ]
        if not pages:
            raise ValueError(
                "All selected providers failed: "
                + "; ".join(f"{i.provider} [{i.code}]: {i.message}" for i in issues)
            )
        # Round-robin provider ranks: do not compare incompatible provider relevance scores.
        ordered = [
            page.papers[i] for i in range(limit) for _, page in pages if i < len(page.papers)
        ]
        papers = deduplicate(ordered)
        if year_from:
            papers = [p for p in papers if p.year is not None and p.year >= year_from]
        if year_to:
            papers = [p for p in papers if p.year is not None and p.year <= year_to]
        if open_access_only:
            papers = [p for p in papers if any(a.is_open for a in p.access)]
        result_warnings = [
            "limit applies per provider. Results use provider-rank interleaving and conservative deduplication; this is not an exhaustive systematic review."
        ]
        if limit_total is not None and len(papers) > limit_total:
            result_warnings.append(
                f"limit_total kept the first {limit_total} of {len(papers)} interleaved records. "
                "next_offsets advance past the whole fetched page, so dropped records are not returned again."
            )
            papers = papers[:limit_total]
        if include_abstract:
            for paper in papers:
                note_missing_abstract(paper)
        else:
            result_warnings.append(
                "Abstracts omitted because include_abstract=false; abstract: null here says nothing about the paper."
            )
            for paper in papers:
                paper.abstract = None
                paper.field_sources.pop("abstract", None)
        if detail != "full":
            # Per-field provenance is a fifth of a search page; sources still name every provider.
            for paper in papers:
                paper.field_sources = {}
        if detail == "minimal":
            papers = [minimal(paper) for paper in papers]
        if year_from or year_to or open_access_only:
            result_warnings.append(
                "Filters apply to the fetched page. Unknown year or open-access status is excluded; page further for more matches."
            )
        return SearchResult(
            query=query,
            papers=papers,
            providers=[p.id for p in selected],
            issues=issues,
            returned=len(papers),
            next_offsets={
                name: page.next_offset
                for name, page in pages
                if page.next_offset is not None and page.next_offset <= 10000
            },
            next_cursors={name: page.next_cursor for name, page in pages if page.next_cursor},
            warnings=result_warnings,
        )

    async def resolve(self, text: str, providers: list[str] | None = None) -> Resolution:
        try:
            async with asyncio.timeout(self.operation_budget()):
                return await self._resolve(text, providers)
        except TimeoutError:
            raise ProviderError(
                "resolve", "timeout", "Identifier resolution exceeded the operation time budget."
            ) from None

    async def _resolve(self, text: str, providers: list[str] | None = None) -> Resolution:
        identifier = parse_identifier(text)
        if identifier is None:
            raise ValueError(
                "Use a DOI, arXiv ID, PMID:…, PMCID, OpenAlex W…, s2:…, scholar:…, scopus:… or WOS:… identifier. Use search-papers for titles."
            )
        if providers is not None:
            selected = self.select(providers)
        elif identifier.kind == "doi":
            selected = [self.providers[name] for name in ("crossref", "datacite", "europe_pmc")]
        elif identifier.kind == "arxiv":
            # arXiv deposits every paper with DataCite, with family and given names apart and no
            # three-second pacing; its own API answers for the newest papers.
            selected = [self.providers["datacite"], self.providers["arxiv"]]
        else:
            scholar_default = (
                "searchapi"
                if self.providers.get("searchapi") and self.providers["searchapi"].available
                else "serpapi"
            )
            defaults = {
                "pmid": "europe_pmc",
                "pmcid": "europe_pmc",
                "europe_pmc": "europe_pmc",
                "openalex": "openalex",
                "semantic_scholar": "semantic_scholar",
                "scholar": scholar_default,
                "scopus": "scopus",
                "wos": "wos",
                "patent": "google_patents",
                "dblp": "dblp",
            }
            selected = [self.providers[defaults[identifier.kind]]]
        issues = []
        result = None
        for provider in selected:
            lookup = identifier
            if identifier.kind == "arxiv" and provider.id == "datacite":
                lookup = Identifier("doi", f"10.48550/arxiv.{identifier.value.lower()}")
            if lookup.kind not in provider.kinds:
                issues.append(
                    ProviderIssue(
                        provider=provider.id,
                        code="unsupported_identifier",
                        message=f"Cannot resolve {identifier.kind} identifiers.",
                    )
                )
                continue
            outcome = await self.attempt(provider, partial(provider.resolve, lookup))
            if isinstance(outcome, ProviderIssue):
                issues.append(outcome)
                continue
            # A lookup endpoint is not enough: verify that its result contains the requested ID.
            actual = outcome.identifiers.get(identifier.kind)
            expected = identifier.value
            if identifier.kind == "patent" and re.fullmatch(expected + r"[A-Z]\d?", actual or ""):
                expected = actual or expected  # The office's kind code was left out.
            if identifier.kind == "semantic_scholar" and expected.lower().startswith("corpusid:"):
                corpus_id = outcome.identifiers.get("semantic_scholar_corpus")
                actual = f"CorpusId:{corpus_id}" if corpus_id else None
            if actual is None or actual.casefold() != expected.casefold():
                issues.append(
                    ProviderIssue(
                        provider=provider.id,
                        code="identifier_mismatch",
                        message="Lookup returned a different or missing identifier; record was rejected.",
                    )
                )
                continue
            outcome.identifiers.setdefault(identifier.kind, identifier.value)
            if result is None:
                result = outcome
            elif same_work(result, outcome):
                result = merge(result, outcome)
            else:
                issues.append(
                    ProviderIssue(
                        provider=provider.id,
                        code="identifier_conflict",
                        message="Sources supplied conflicting identifiers; records were not merged.",
                    )
                )
            if providers is None:
                break
        if result is None:
            codes = {i.code for i in issues}
            if "not_found" in codes and identifier.kind == "doi" and providers is None:
                await self._explain_missing_doi(identifier.value, codes == {"not_found"})
            if codes and codes <= {"not_found"}:
                raise ProviderError(
                    "resolve",
                    "not_found",
                    f"{identifier.canonical} was not found by providers: "
                    + ", ".join(i.provider for i in issues)
                    + ". Check the identifier, or use search-papers with the title to find candidates.",
                )
            raise ProviderError(
                "resolve",
                "unavailable",
                "; ".join(f"{i.provider} [{i.code}]: {i.message}" for i in issues)
                or "No provider can resolve this identifier.",
            )
        note_missing_abstract(result)
        return Resolution(identifier=identifier.canonical, paper=result, issues=issues)

    async def _explain_missing_doi(self, doi: str, all_answered: bool) -> None:
        """Ask the DOI system itself: a DOI no source describes is either unregistered or foreign."""
        try:
            await self.http.json(
                "doi.org", f"https://doi.org/api/handles/{quote(doi)}", params={"type": "URL"}
            )
        except ProviderError as exc:
            if exc.issue.code == "not_found":
                raise ProviderError(
                    "doi.org",
                    "not_found",
                    f"doi:{doi} is not a registered DOI: it has a typing error or never existed "
                    "(checked at doi.org, crossref, datacite, europe_pmc). "
                    "Use search-papers with the title to find the work.",
                ) from None
            return
        if not all_answered:
            return
        raise ProviderError(
            "doi.org",
            "registered_elsewhere",
            f"doi:{doi} exists, but its agency is neither Crossref nor DataCite, so no source here "
            f"has its metadata. Open https://doi.org/{doi} to check it.",
        )

    async def citation(
        self, identifier: str, format: CitationFormat = "bibtex", providers: list[str] | None = None
    ) -> CitationResult:
        resolved = await self.resolve(identifier, providers)
        result = format_citation(resolved.paper, format)
        result.warnings += [f"{i.provider} [{i.code}]: {i.message}" for i in resolved.issues]
        return result

    async def verify(
        self,
        citation: str,
        expected_title: str | None = None,
        expected_year: int | None = None,
        providers: list[str] | None = None,
        format: str = "text",
    ) -> VerificationResult:
        """Check one reference in any readable form, or a bare title."""
        citation = citation.strip()
        found = read_references(format, citation)
        if len(found) != 1 and format == "text" and not citation.startswith("@"):
            found = read_references(format, " ".join(citation.split()))
        if len(found) != 1:
            raise ValueError(
                f"Verify one reference per call, not {len(found)}; use check-bibliography for more."
            )
        ref = found[0]
        if ref.problem:
            raise ValueError(ref.problem)
        if format == "text" and ref.text is not None:
            ref.key = None
            if expected_title or (ref.identifier is None and not re.search(r"\d{4}", ref.text)):
                # Not a formatted reference but a title, or an identifier with words around it.
                ref.title, ref.text = expected_title or ref.text, None
        ref.title = expected_title or ref.title
        ref.year = expected_year or ref.year
        return await self.check(ref, providers)

    async def check(
        self,
        ref: Reference,
        providers: list[str] | None = None,
        fetched: dict[str, list[Paper]] | None = None,
    ) -> VerificationResult:
        """Find the work a reference means and compare every field it states with the record."""

        def result(status: Any, explanation: str, **values: Any) -> VerificationResult:
            values.setdefault("identifier", ref.identifier)
            return VerificationResult(status=status, key=ref.key, explanation=explanation, **values)

        if ref.problem:
            return result("unreadable", ref.problem)
        wrong: list[Difference] = []
        issues: list[ProviderIssue] = []
        if ref.identifier:
            try:
                resolved = await self.resolve(ref.identifier, providers)
            except ProviderError as exc:
                if exc.issue.code != "not_found":
                    return result("unavailable", exc.issue.message, issues=[exc.issue])
                if not ref.title and ref.text is None:
                    return result("not_found", exc.issue.message, issues=[exc.issue])
                issues.append(exc.issue)
                wrong.append(Difference(field="identifier", claimed=ref.identifier, source=None))
            else:
                paper = resolved.paper
                fields, differences = compare(ref, paper)
                verdict = self._judge(ref, paper, fields, differences)
                verdict.issues = resolved.issues
                if fields.get("title") == "differs" and fields.get("authors") != "match":
                    # The identifier belongs to another work; look for the one that was meant.
                    found, _, _ = await self._find(ref, providers)
                    verdict.candidates = [p for p in found if p.id != paper.id][:3]
                    verdict.correction = None
                    verdict.explanation = (
                        f"{ref.identifier} is a different work. "
                        + ("Compare the candidates." if verdict.candidates else "")
                    ).strip()
                return verdict
        elif ref.bad_identifier:
            wrong.append(Difference(field="identifier", claimed=ref.bad_identifier, source=None))
        if not ref.title and ref.text is None:
            return result("unsupported", "The reference has neither an identifier nor a title.")
        if ref.web and not wrong:
            return result("unsupported", "A web page. Open the link to check it.")
        candidates, asked, failed = await self._find(ref, providers, fetched)
        issues += failed
        judged = [(self._judge(ref, p, *compare(ref, p)), p) for p in candidates]
        same = [(v, p) for v, p in judged if v.fields.get("title") == "match"]
        known = [(v, p) for v, p in same if means(ref, p, v.fields)]
        if known:
            # Prefer the record that agrees most, and a published work over its preprint.
            verdict, paper = min(
                known, key=lambda vp: (len(vp[0].differences), vp[1].type in PREPRINTS)
            )
            verdict.issues = issues
            differing = {d.field for d in verdict.differences}
            if not wrong and {"year", "venue"} <= differing:
                return result(
                    "ambiguous",
                    f"{paper.id} has this title and these authors, but another year and venue: it may "
                    "be another version of the work, such as a reprint. Compare the candidates.",
                    fields=verdict.fields,
                    differences=verdict.differences,
                    candidates=[p for _, p in known][:5],
                    issues=issues,
                )
            if wrong:
                for difference in wrong:
                    difference.source = paper.id
                verdict.differences = wrong + verdict.differences
                verdict.fields = {"identifier": "differs", **verdict.fields}
                if verdict.status == "verified":
                    verdict.status, verdict.match = "mismatch", None
                verdict.correction = bibtex(paper, ref.key)
                verdict.explanation = (
                    f"{wrong[0].claimed} leads to no record; the work itself is {paper.id}."
                )
            elif verdict.status == "verified":
                verdict.explanation = (
                    f"Found by title as {paper.id}; the reference itself has no identifier. "
                    + verdict.explanation
                )
            return verdict
        nearest = [p for _, p in same] or candidates[:3]
        if same:
            return result(
                "ambiguous",
                "Works with this title exist, but "
                + (
                    "none by these authors."
                    if ref.authors or ref.text
                    else "a title alone does not identify one."
                )
                + " Compare the candidates.",
                candidates=nearest[:5],
                differences=wrong + same[0][0].differences,
                issues=issues,
            )
        if ref.url and not wrong and not ref.venue and ref.text is None:
            return result(
                "unsupported",
                "A web page or document outside the scholarly sources. Open the link to check it.",
                issues=issues,
            )
        silent = ", ".join(sorted({i.provider for i in failed}))
        if not asked or providers is None and not {"crossref", "dblp"} <= set(asked):
            return result(
                "unavailable",
                f"Not found, but {silent} did not answer, so nothing follows from it. Try again later.",
                candidates=nearest,
                issues=issues,
            )
        return result(
            "not_found",
            ("The identifier leads to no record, and n" if wrong else "N")
            + f"o work with this title was found in {', '.join(asked)}"
            + (f" ({silent} did not answer)" if silent else "")
            + ". Books, theses, reports and older papers without a DOI can be missing there; check "
            "this one by hand.",
            candidates=nearest,
            differences=wrong,
            issues=issues,
        )

    @staticmethod
    def _judge(
        ref: Reference, paper: Paper, fields: dict[str, Any], differences: list[Difference]
    ) -> VerificationResult:
        unknown = [name for name, state in fields.items() if state == "unknown"]
        matched = [name for name, state in fields.items() if state == "match"]
        parts = {
            "Match": matched,
            "Differ": [d.field for d in differences],
            "Not in the record or not comparable": unknown,
        }
        explanation = (
            f"{paper.id} exists. "
            + "".join(f"{label}: {', '.join(names)}. " for label, names in parts.items() if names)
            + ("" if fields else "Nothing but the identifier was compared. ")
            + "Whether the work supports a claim is not checked."
        )
        if paper.is_retracted:
            explanation = "RETRACTED. " + explanation
        return VerificationResult(
            status="retracted" if paper.is_retracted else "mismatch" if differences else "verified",
            key=ref.key,
            match=None if differences else "metadata" if matched else "identifier",
            identifier=paper.id
            if ref.identifier is None or "patent" in paper.identifiers
            else ref.identifier,
            fields=fields,
            differences=differences,
            notices=paper.notices,
            correction=bibtex(paper, ref.key) if differences else None,
            paper=paper,
            explanation=explanation,
        )

    async def _fetch_titles(self, references: list[Reference]) -> dict[str, list[Paper]]:
        """Records of the references without an identifier, by source, from the sources that look
        up many titles at once. It spares most of them a Crossref search of several seconds."""
        titles = [
            title
            for ref in references
            if not (ref.identifier or ref.problem or ref.web)
            and (title := ref.title or guess_title(ref.text or ""))
        ]
        found: dict[str, list[Paper]] = {}

        async def ask(provider: Provider) -> None:
            size = provider.titles_per_query
            for start in range(0, len(titles), size):
                outcome = await self.attempt(
                    provider, partial(provider.by_title, titles[start : start + size])
                )
                if isinstance(outcome, ProviderIssue):
                    return
                found[provider.id] = found.get(provider.id, []) + outcome

        await asyncio.gather(*(ask(p) for p in self.providers.values() if p.titles_per_query > 1))
        return found

    async def _find(
        self,
        ref: Reference,
        providers: list[str] | None,
        fetched: dict[str, list[Paper]] | None = None,
    ) -> tuple[list[Paper], list[str], list[ProviderIssue]]:
        """Records that may be the referenced work, the sources that answered, and the failures.

        Crossref reads a whole reference. The other sources are asked for the title, and only when
        Crossref has no record that fits: reposts under a famous title are common there.
        """
        title = ref.title or guess_title(ref.text or "")
        lead = ref.authors[0].family or ref.authors[0].name if ref.authors else ""
        whole = ref.text or " ".join(filter(None, [title, lead, str(ref.year or "")]))
        if providers is not None:
            waves = [self.select(providers)]
        else:
            others = ["dblp", "arxiv", "europe_pmc", "datacite"]
            if self.settings.semantic_scholar_api_key:
                others.append("semantic_scholar")
            waves = [[self.providers["crossref"]], [self.providers[name] for name in others]]

        async def ask(provider: Provider) -> list[Paper]:
            if provider.id == "crossref":
                return (await provider.search(whole[:1000], 5, 0)).papers
            return await provider.by_title([title])

        def fits(paper: Paper) -> bool:
            fields = compare(ref, paper)[0]
            settled = "differs" not in (fields.get("authors"), fields.get("year"))
            # A preprint does not settle a reference that names a journal or a conference.
            published = paper.type not in PREPRINTS or fields.get("venue") != "unknown"
            return means(ref, paper, fields) and settled and published

        papers = [
            paper
            for found in (fetched or {}).values()
            for paper in found
            if same_title(paper.title, title)
        ]
        # DBLP answers for exact titles, so its first answer is complete; Europe PMC's is a page.
        asked = ["dblp"] if "dblp" in (fetched or {}) else []
        issues: list[ProviderIssue] = []
        for wave in waves:
            if any(map(fits, papers)):
                break
            wave = [provider for provider in wave if provider.id not in asked]
            outcomes = await asyncio.gather(*(self.attempt(p, partial(ask, p)) for p in wave))
            for provider, outcome in zip(wave, outcomes, strict=True):
                if isinstance(outcome, ProviderIssue):
                    issues.append(outcome)
                else:
                    asked.append(provider.id)
                    papers += outcome
        for index, paper in enumerate(papers):
            # These name the work; the DOI's own record knows retractions and full details.
            doi = paper.identifiers.get("doi")
            named = {"dblp", "europe_pmc"} & paper.identifiers.keys()
            if doi and named and fits(paper):
                try:
                    record = (await self.resolve(doi)).paper
                    # Sources may spell one title differently; the match found above stands.
                    papers[index] = record if fits(record) else merge(paper, record)
                except ProviderError as exc:
                    issues.append(exc.issue)
        papers = list({paper.id: paper for paper in papers}.values())
        wanted = fold(title)
        papers.sort(
            key=lambda p: SequenceMatcher(None, wanted, fold(p.title)).ratio(), reverse=True
        )
        return papers, asked, issues

    async def bibliography(
        self,
        references: list[Reference],
        providers: list[str] | None = None,
        progress: Progress | None = None,
    ) -> BibliographyResult:
        """Check every reference. One that fails is reported in its place, never as a failed run.

        Requests wait their turn at each source, so the budget covers the whole call instead of
        one operation; a reference it does not reach is unavailable, and a second call finds the
        others in the cache.
        """
        gate = asyncio.Semaphore(8)
        finished = 0
        budget = None if task_run.get() else self.settings.check_timeout
        deadline = budget and asyncio.get_running_loop().time() + budget
        queued = task_run.set(True)
        fetched: dict[str, list[Paper]] = {}

        async def item(ref: Reference) -> VerificationResult:
            nonlocal finished
            try:
                async with asyncio.timeout_at(deadline), gate:
                    result = await self.check(ref, providers, fetched)
            except TimeoutError:
                result = VerificationResult(
                    status="unavailable",
                    key=ref.key,
                    explanation="Not reached in the time of this call. Check this entry again.",
                )
            except (ValueError, ProviderError) as exc:
                result = VerificationResult(status="unavailable", key=ref.key, explanation=str(exc))
            finished += 1
            if progress:
                await progress(finished, len(references))
            return result

        try:
            if providers is None:
                fetched = await self._fetch_titles(references)
            items = await asyncio.gather(*map(item, references))
        finally:
            task_run.reset(queued)
        first: dict[str, str] = {}
        for result in items:
            if result.paper and result.key:
                earlier = first.setdefault(result.paper.id, result.key)
                result.duplicate_of = earlier if earlier != result.key else None
        return BibliographyResult(
            items=items, counts=dict(Counter(result.status for result in items))
        )

    async def metrics(self, identifier: str, providers: list[str] | None = None) -> MetricsResult:
        resolved = await self.resolve(identifier, providers)
        return MetricsResult(
            paper=resolved.paper, metrics=resolved.paper.metrics, issues=resolved.issues
        )

    async def graph(
        self,
        identifier: str,
        direction: Literal["citations", "references"],
        provider: str = "semantic_scholar",
        limit: int = 10,
        offset: int = 0,
    ) -> GraphResult:
        if direction not in {"citations", "references"}:
            raise ValueError("direction must be citations or references.")
        if not 1 <= limit <= 50 or offset < 0 or offset > 10000 or offset % limit:
            raise ValueError("limit must be 1–50; offset must be 0–10,000 and a multiple of limit.")
        selected = self.select([provider])[0]
        if limit > selected.max_limit:
            raise ValueError(f"{provider} supports limit up to {selected.max_limit}.")
        if direction not in selected.capabilities:
            raise ValueError(f"{provider} does not support {direction}.")
        parsed = parse_identifier(identifier)
        if not parsed or parsed.kind not in selected.kinds:
            raise ValueError(
                f"Use an identifier supported by {provider}: {', '.join(selected.kinds)}."
            )
        outcome = await self.attempt(
            selected, lambda: selected.graph(parsed, direction, limit, offset)
        )
        if isinstance(outcome, ProviderIssue):
            raise ProviderError(
                outcome.provider, outcome.code, outcome.message, outcome.retry_after
            )
        return GraphResult(
            identifier=parsed.canonical,
            direction=direction,
            provider=provider,
            papers=outcome.papers,
            returned=len(outcome.papers),
            next_offset=outcome.next_offset,
            warnings=[
                "This page is a sample of the provider's graph, not the paper's total citation count."
            ],
        )

    async def open_access(
        self, identifier: str, providers: list[str] | None = None
    ) -> AccessResult:
        resolved = await self.resolve(identifier, providers)
        issues = list(resolved.issues)
        locations = [a for a in resolved.paper.access if a.is_open]
        doi = resolved.paper.identifiers.get("doi")
        if doi and self.settings.unpaywall_email:
            try:
                async with asyncio.timeout(self.operation_budget()):
                    data = await self.http.json(
                        "unpaywall",
                        f"https://api.unpaywall.org/v2/{quote(doi, safe='')}",
                        params={"email": self.settings.unpaywall_email},
                    )
                if normalize_doi(data.get("doi")) != doi:
                    raise ProviderError(
                        "unpaywall", "identifier_mismatch", "Unpaywall returned a different DOI."
                    )
                for loc in data.get("oa_locations", []):
                    url = (
                        loc.get("url_for_pdf") or loc.get("url") or loc.get("url_for_landing_page")
                    )
                    if url:
                        locations.append(
                            AccessLocation(
                                url=url,
                                provider="unpaywall",
                                is_open=True,
                                version=loc.get("version"),
                                license=loc.get("license"),
                            )
                        )
            except ProviderError as exc:
                issues.append(exc.issue)
            except (TimeoutError, ValueError, TypeError, KeyError):
                issues.append(
                    ProviderIssue(
                        provider="unpaywall",
                        code="unavailable",
                        message="Could not retrieve open-access locations.",
                    )
                )
        elif doi and providers is None:
            # Free biomedical OA enrichment for DOI-first workflows.
            provider = self.providers["europe_pmc"]
            outcome = await self.attempt(provider, lambda: provider.resolve(Identifier("doi", doi)))
            if isinstance(outcome, Paper) and outcome.identifiers.get("doi") == doi:
                locations += [a for a in outcome.access if a.is_open]
            elif isinstance(outcome, ProviderIssue):
                issues.append(outcome)
        unique = {(a.provider, a.url): a for a in locations}
        return AccessResult(paper=resolved.paper, locations=list(unique.values()), issues=issues)

    async def batch(
        self,
        identifiers: list[str],
        format: CitationFormat = "bibtex",
        providers: list[str] | None = None,
        progress: Progress | None = None,
    ) -> BatchResult:
        if not 1 <= len(identifiers) <= 20:
            raise ValueError("Provide 1–20 identifiers per batch.")
        gate = asyncio.Semaphore(3)
        finished = 0

        async def item(identifier: str) -> BatchItem:
            nonlocal finished
            async with gate:
                try:
                    result = BatchItem(
                        identifier=identifier,
                        citation=await self.citation(identifier, format, providers),
                    )
                except (ValueError, ProviderError) as exc:
                    result = BatchItem(identifier=identifier, error=str(exc))
                finished += 1
                if progress:
                    await progress(finished, len(identifiers))
                return result

        items = await asyncio.gather(*(item(identifier) for identifier in identifiers))
        completed = sum(i.citation is not None for i in items)
        return BatchResult(items=items, completed=completed, failed=len(items) - completed)

    async def impact(
        self,
        entries: list[ImpactEntry],
        providers: list[str] | None = None,
        progress: Progress | None = None,
    ) -> ImpactResult:
        if not 1 <= len(entries) <= 25:
            raise ValueError("Provide 1–25 papers per call.")
        names = list(dict.fromkeys(providers or IMPACT_PROVIDERS))
        if unsupported := [name for name in names if name not in IMPACT_PROVIDERS]:
            raise ValueError(
                "Citation impact supports semantic_scholar and openalex, not "
                + ", ".join(unsupported)
                + "."
            )
        selected = self.select(names)
        gate = asyncio.Semaphore(3)
        finished = 0

        async def item(entry: ImpactEntry) -> ImpactItem:
            nonlocal finished
            async with gate:
                result = await self._impact(entry, selected)
                finished += 1
                if progress:
                    await progress(finished, len(entries))
                return result

        items = await asyncio.gather(*(item(entry) for entry in entries))
        statuses = [i.status for i in items]
        return ImpactResult(
            items=items,
            matched=statuses.count("matched"),
            ambiguous=statuses.count("ambiguous"),
            not_found=statuses.count("not_found"),
            unavailable=statuses.count("unavailable"),
        )

    async def _impact(self, entry: ImpactEntry, selected: list[Provider]) -> ImpactItem:
        warnings: list[str] = []
        identifier = parse_identifier(entry.identifier) if entry.identifier else None
        if entry.identifier and identifier is None:
            if not entry.title:
                return ImpactItem(
                    key=entry.key, status="not_found", warnings=["Unrecognized identifier."]
                )
            warnings.append("Unrecognized identifier; matched by title instead.")
        issues: list[ProviderIssue] = []
        candidate: ImpactItem | None = None
        answered = False
        for provider in selected:
            lookup = identifier if identifier and identifier.kind in provider.kinds else None
            if identifier and lookup is None and not entry.title:
                issues.append(
                    ProviderIssue(
                        provider=provider.id,
                        code="unsupported_identifier",
                        message=f"Cannot look up {identifier.kind} identifiers.",
                    )
                )
                continue
            outcome = await self.attempt(
                provider, partial(provider.impact, lookup, None if lookup else entry.title)
            )
            if isinstance(outcome, ProviderIssue):
                issues.append(outcome)
                answered = answered or outcome.code == "not_found"
                continue
            paper, influential = outcome
            differences = impact_differences(entry, paper)
            metric = next((m for m in paper.metrics if m.provider == provider.id), None)
            found = ImpactItem(
                key=entry.key,
                status="ambiguous" if differences and lookup is None else "matched",
                provider=provider.id,
                identifier=paper.id,
                title=paper.title,
                year=paper.year,
                citation_count=metric.count if metric else None,
                influential_citation_count=influential,
                observed_at=metric.observed_at if metric else None,
                paper=paper.model_copy(
                    update={
                        "abstract": None,
                        "abstract_missing_reason": "Abstract omitted from impact results; "
                        "resolve-paper returns it.",
                    }
                ),
                issues=issues,
                warnings=warnings + differences + paper.warnings,
            )
            if found.status == "matched":
                return found
            candidate = candidate or found
        if candidate:
            return candidate.model_copy(update={"issues": issues})
        return ImpactItem(
            key=entry.key,
            status="not_found" if answered else "unavailable",
            issues=issues,
            warnings=warnings,
        )
