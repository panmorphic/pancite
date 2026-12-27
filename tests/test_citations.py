import json

import bibtexparser
import pytest

from pancite.citations import enhance, format_citation
from pancite.config import Settings
from pancite.models import Author, Paper
from pancite.providers import registry


def test_bibtex_escapes_metadata_and_preserves_authors(records):
    paper = registry(None, Settings())["crossref"].parse(records["crossref"])
    paper.title = "GPU & AI: 50% of {data}_sets #1 $2"
    result = format_citation(paper)
    database = bibtexparser.loads(result.citation)
    assert len(database.entries) == 1
    entry = database.entries[0]
    assert entry["author"] == "Lovelace, Ada"
    assert r"\&" in entry["title"] and r"\%" in entry["title"] and r"\_" in entry["title"]
    assert entry["doi"] == "10.1234/example"
    assert entry["journal"] == "Research Journal"
    assert result == format_citation(paper)


def test_partial_author_list_is_not_presented_as_complete(records):
    paper = registry(None, Settings())["scopus"].parse(records["scopus"])
    result = format_citation(paper)
    assert " and others" in result.citation
    assert any("incomplete" in warning for warning in result.warnings)


def test_missing_fields_are_omitted_not_invented():
    paper = Paper(id="doi:10.1234/test", title="A measured result")
    result = format_citation(paper)
    assert "year =" not in result.citation and "author =" not in result.citation
    assert len(result.warnings) == 2
    paper.title = "[Title unavailable]"
    with pytest.raises(ValueError, match="source-supplied title"):
        format_citation(paper)


def test_csl_structured_names_and_corporate_names():
    paper = Paper(
        id="test",
        title="Work",
        authors=[
            Author(name="World Health Organization"),
            Author(name="Ada Lovelace", given="Ada", family="Lovelace"),
        ],
        year=2024,
        type="dataset",
    )
    csl = json.loads(format_citation(paper, "csl-json").citation)
    assert csl["author"] == [
        {"literal": "World Health Organization"},
        {"family": "Lovelace", "given": "Ada"},
    ]
    assert csl["type"] == "dataset"
    assert csl["issued"] == {"date-parts": [[2024]]}


def test_ris_prevents_metadata_record_injection():
    paper = Paper(id="test", title="Title\nER  -\nTY  - JOUR", year=2024)
    result = format_citation(paper, "ris").citation
    assert len([line for line in result.splitlines() if line.startswith("TY  -")]) == 1
    assert len([line for line in result.splitlines() if line.startswith("ER  -")]) == 1


def test_enhance_preserves_bibliographic_fields():
    text = "@article{key, title={GPU methods}, author={Lovelace, Ada}, year={2024}, note={Keep me}}"
    result = enhance(text)
    before = bibtexparser.loads(text).entries[0]
    after = bibtexparser.loads(result.bibtex).entries[0]
    assert after == before
    assert "keywords" not in after
    with pytest.raises(ValueError, match="Supported templates"):
        enhance(text, "infer awards")


@pytest.mark.parametrize(
    "text",
    [
        "not bibtex",
        "@article{broken, title={Unclosed}",
        "@article{a,title={One}}\n@article{a,title={Two}}",
    ],
)
def test_invalid_or_duplicate_bibtex_is_rejected(text):
    with pytest.raises(ValueError):
        enhance(text)


def test_a_record_without_authors_never_claims_a_complete_author_list():
    paper = Paper(id="doi:10.58505/cwbo6951", title="Review 2", authors=[], authors_complete=True)
    assert paper.authors_complete is False
    assert Paper(id="x", title="t").authors_complete is False


@pytest.mark.parametrize(
    ("kind", "entry"),
    [
        ("monograph", "book"),
        ("standard", "techreport"),
        ("posted-content", "misc"),
        ("conferencepaper", "inproceedings"),
        ("patent", "patent"),
    ],
)
def test_source_types_export_as_the_matching_bibtex_entry(kind, entry):
    paper = Paper(id="x", title="T", type=kind)
    assert format_citation(paper).citation.startswith(f"@{entry}{{")


def test_links_stay_usable_and_teams_are_not_split_into_names():
    paper = Paper(
        id="doi:10.1007/978-3_9",
        title="T",
        identifiers={"doi": "10.1007/978-3_9"},
        url="https://doi.org/10.1007/978-3_9",
        authors=[
            Author(name="The pandas development team", organization=True),
            Author(name="Tom B. Brown"),
            Author(name="J B", family="B", given="J", suffix="Jr."),
        ],
        is_retracted=True,
    )
    result = format_citation(paper)
    assert "doi = {10.1007/978-3_9}" in result.citation
    assert "url = {https://doi.org/10.1007/978-3_9}" in result.citation
    assert (
        "author = {{The pandas development team} and Tom B. Brown and B, Jr., J}" in result.citation
    )
    assert "note = {Retracted}" in result.citation
    assert result.warnings[0].startswith("RETRACTED")
