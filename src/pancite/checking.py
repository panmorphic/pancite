"""Checking references: find the work each one means, then judge every field it states."""

import asyncio
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from difflib import SequenceMatcher
from functools import partial
from typing import TYPE_CHECKING, Any

from .citations import bibtex
from .http import ProviderError
from .models import BibliographyResult, Difference, Paper, ProviderIssue, VerificationResult
from .providers.base import Provider
from .records import merge, same_work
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

if TYPE_CHECKING:
    from .service import ResearchService

Progress = Callable[[int, int], Awaitable[None]]
# Set while a call runs as an MCP task: the work has no caller waiting on it, so the per-operation
# budget is lifted. Each HTTP request keeps its own timeout, and the task's TTL still bounds it.
task_run: ContextVar[bool] = ContextVar("pancite_task_run", default=False)


class ReferenceChecker:
    def __init__(self, service: "ResearchService"):
        self.service = service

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
                resolved = await self.service.resolve(ref.identifier, providers)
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
            def rank(choice: tuple[VerificationResult, Paper]) -> tuple[int, bool, int]:
                states = list(choice[0].fields.values())
                return (
                    len(choice[0].differences),
                    choice[1].type in PREPRINTS,
                    -states.count("match"),
                )

            known.sort(key=rank)
            verdict, paper = known[0]
            rivals = [
                p for v, p in known if rank((v, p)) == rank(known[0]) and not same_work(p, paper)
            ]
            if rivals and not wrong:
                return result(
                    "ambiguous",
                    "Several works fit this reference equally well, such as a paper and its poster. "
                    "Add pages or the identifier of the one you mean.",
                    fields=verdict.fields,
                    candidates=[paper, *rivals][:5],
                    issues=issues,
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
        if ref.url and not wrong and not ref.venue:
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
                outcome = await self.service.attempt(
                    provider, partial(provider.by_title, titles[start : start + size])
                )
                if isinstance(outcome, ProviderIssue):
                    return
                found[provider.id] = found.get(provider.id, []) + outcome

        await asyncio.gather(
            *(ask(p) for p in self.service.providers.values() if p.titles_per_query > 1)
        )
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
            waves = [self.service.select(providers)]
        else:
            others = ["dblp", "arxiv", "europe_pmc", "datacite"]
            if self.service.settings.semantic_scholar_api_key:
                others.append("semantic_scholar")
            waves = [
                [self.service.providers["crossref"]],
                [self.service.providers[name] for name in others],
            ]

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
            outcomes = await asyncio.gather(
                *(self.service.attempt(p, partial(ask, p)) for p in wave)
            )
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
                    record = (await self.service.resolve(doi)).paper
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
        budget = None if task_run.get() else self.service.settings.check_timeout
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
