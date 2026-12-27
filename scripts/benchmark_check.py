"""Measure how reliably check-bibliography tells right references from broken ones, live.

The references come from PubMed's own curation, so they are independent of the publisher records
PanCite checks against. Each one is checked as it stands, then with one field broken at a time.

    uv run python scripts/benchmark_check.py [references per topic]
"""

import asyncio
import dataclasses
import sys
from collections import Counter

from pancite.checking import task_run
from pancite.config import Settings
from pancite.identifiers import Identifier
from pancite.models import Author, Paper
from pancite.references import Reference
from pancite.service import ResearchService

TOPICS = ("graphene 2015", "deep learning 2019", "clinical trial 1999", "genome 2010")


def reference(paper: Paper) -> Reference:
    return Reference(
        key=paper.id,
        identifier=Identifier("doi", paper.identifiers["doi"]).canonical,
        title=paper.title,
        authors=paper.authors,
        year=paper.year,
        venue=paper.venue,
        volume=paper.volume,
        pages=paper.pages,
    )


def broken(ref: Reference, other: Reference) -> dict[str, Reference]:
    """The reference with one field wrong, for each field it states."""
    words = (ref.title or "").split()
    invented = Author(name="Quentin Zzyx", family="Zzyx", given="Quentin")
    changes: dict[str, dict[str, object]] = {
        "title": {"title": " ".join([*words[:2], "novel", *words[3:]])},
        "author added": {"authors": [*ref.authors, invented]},
        "author replaced": {"authors": [invented, *ref.authors[1:]]},
        "year": {"year": (ref.year or 0) + 3},
    }
    if other.venue != ref.venue:
        changes["venue"] = {"venue": other.venue}
    if (ref.volume or "").isdigit():
        changes["volume"] = {"volume": str(int(ref.volume or 0) + 1)}
    if (first := (ref.pages or "").split("-")[0]).isdigit():
        changes["pages"] = {"pages": str(int(first) + 400)}
    return {name: dataclasses.replace(ref, **change) for name, change in changes.items()}  # type: ignore[arg-type]


async def main(count: int) -> None:
    task_run.set(True)
    service = ResearchService(Settings(cache_ttl=3600, cache_size=4096))
    pubmed = service.providers["europe_pmc"]
    references = []
    for topic in TOPICS:
        words, year = topic.rsplit(" ", 1)
        query = f'TITLE:"{words}" AND PUB_YEAR:{year} AND SRC:MED AND HAS_DOI:y'
        references += [reference(p) for p in (await pubmed.search(query, count, 0)).papers]
    right = await service.checker.bibliography(references)
    print(f"{len(references)} correct references: {right.counts}")
    for item in right.items:
        for difference in item.differences:
            print(f"  {item.key} {difference.field}: {difference.claimed} / {difference.source}")
    cases = [
        (name, changed)
        for i, ref in enumerate(references)
        for name, changed in broken(ref, references[(i + count) % len(references)]).items()
    ]
    checked = await service.checker.bibliography([changed for _, changed in cases])
    total = Counter(name for name, _ in cases)
    caught = Counter(
        name for (name, _), item in zip(cases, checked.items, strict=True) if item.differences
    )
    print(f"{len(cases)} broken references, caught {sum(caught.values())}")
    for name, number in total.items():
        print(f"  {name:16} {caught[name]}/{number}")
    await service.close()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 10))
