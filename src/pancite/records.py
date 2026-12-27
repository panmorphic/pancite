"""When two sources describe one work, and how their records combine."""

from .models import Author, Paper
from .references import PREPRINTS, fold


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
        len(fold(left.title)) >= 17
        and fold(left.title) == fold(right.title)
        and fold(left_author) == fold(right_author)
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
    if fold(left.title) != fold(right.title):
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
