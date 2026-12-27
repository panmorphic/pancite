"""Research workflows, independent of MCP transport and client implementation."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, Literal
from urllib.parse import quote

from .checking import Progress, ReferenceChecker, task_run
from .citations import CitationFormat, format_citation
from .config import Settings
from .http import HTTP, ProviderError
from .identifiers import Identifier, normalize_doi, parse_identifier
from .models import (
    AccessLocation,
    AccessResult,
    BatchItem,
    BatchResult,
    CitationResult,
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
)
from .providers import registry
from .providers.academic import EuropePMC
from .providers.base import Page, Provider
from .records import deduplicate, merge, minimal, note_missing_abstract, same_work
from .references import same_title

logger = logging.getLogger(__name__)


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


class ResearchService:
    def __init__(self, settings: Settings | None = None, http: HTTP | None = None):
        self.settings = settings or Settings.from_env()
        self.http = http or HTTP(self.settings)
        self.providers = registry(self.http, self.settings)
        self.checker = ReferenceChecker(self)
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

    async def metrics(self, identifier: str, providers: list[str] | None = None) -> MetricsResult:
        resolved = await self.resolve(identifier, providers)
        return MetricsResult(
            paper=resolved.paper, metrics=resolved.paper.metrics, issues=resolved.issues
        )

    async def graph(
        self,
        identifier: str,
        direction: Literal["citations", "references"],
        provider: str | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> GraphResult:
        if direction not in {"citations", "references"}:
            raise ValueError("direction must be citations or references.")
        if not 1 <= limit <= 50 or offset < 0 or offset > 10000 or offset % limit:
            raise ValueError("limit must be 1–50; offset must be 0–10,000 and a multiple of limit.")
        parsed = parse_identifier(identifier)
        if provider is None:
            first = "crossref" if direction == "references" else "opencitations"
            selected = [
                p
                for p in self.select([first, "europe_pmc", "semantic_scholar", "openalex"])
                if p.available and parsed and parsed.kind in p.kinds
            ]
            kinds: tuple[str, ...] = (
                "doi",
                "arxiv",
                "pmid",
                "pmcid",
                "openalex",
                "semantic_scholar",
            )
        else:
            selected = self.select([provider])
            if limit > selected[0].max_limit:
                raise ValueError(f"{provider} supports limit up to {selected[0].max_limit}.")
            if direction not in selected[0].capabilities:
                raise ValueError(f"{provider} does not support {direction}.")
            kinds = selected[0].kinds
        if parsed is None or parsed.kind not in kinds or not selected:
            raise ValueError(f"Use an identifier of one of these kinds: {', '.join(kinds)}.")
        issues: list[ProviderIssue] = []
        for source in selected:
            outcome = await self.attempt(
                source, partial(source.graph, parsed, direction, limit, offset)
            )
            if isinstance(outcome, ProviderIssue):
                issues.append(outcome)
                continue
            return GraphResult(
                identifier=parsed.canonical,
                direction=direction,
                provider=source.id,
                papers=outcome.papers,
                returned=len(outcome.papers),
                next_offset=outcome.next_offset,
                warnings=[
                    "One page of one source's graph, not the total citation count. Name this "
                    "provider when you ask for the next page.",
                    *(f"{i.provider} [{i.code}]: {i.message}" for i in issues),
                ],
            )
        worst = next((i for i in issues if i.code != "not_found"), issues[0])
        raise ProviderError(
            worst.provider,
            worst.code,
            "; ".join(f"{i.provider}: {i.message}" for i in issues),
            worst.retry_after,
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
