"""Reading references and comparing them with a source record."""

import httpx2 as httpx
import pytest

from pancite.config import Settings
from pancite.http import HTTP
from pancite.identifiers import parse_identifier
from pancite.models import Author, Paper
from pancite.providers import registry
from pancite.references import Reference, compare, read_references, same_title
from pancite.service import ResearchService

RECORD = {
    "DOI": "10.1093/bioinformatics/btp616",
    "type": "journal-article",
    "title": ["<tt>edgeR</tt>\n      : a Bioconductor package"],
    "subtitle": ["for differential expression"],
    "author": [
        {"given": "Mark D.", "family": "Robinson"},
        {"given": "Davis J.", "family": "McCarthy"},
        {"given": "Gordon K.", "family": "Müller"},
    ],
    "container-title": ["Bioinformatics"],
    "published": {"date-parts": [[2009, 11, 11]]},
    "published-print": {"date-parts": [[2010, 1, 1]]},
    "published-online": {"date-parts": [[2009, 11, 11]]},
    "volume": "26",
    "issue": "1",
    "page": "139-140",
}
ENTRY = """@article{edger,
  title = {{edgeR}: a {Bioconductor} package for differential expression},
  author = {Robinson, Mark D and McCarthy, D. J. and Mueller, Gordon K},
  journal = {Bioinformatics (Oxford, England)}, volume = {26}, number = {1},
  pages = {139--40}, year = {2010}, doi = {10.1093/bioinformatics/btp616}
}"""


def record(**changes):
    return registry(None, Settings())["crossref"].parse(RECORD | changes)


def service_for(handler):
    settings = Settings(retries=0)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ResearchService(settings, HTTP(settings, client))


def test_a_record_keeps_the_subtitle_and_the_year_of_the_issue():
    paper = record()
    assert paper.title == "edgeR: a Bioconductor package: for differential expression"
    assert (paper.year, paper.online_date) == (2010, "2009-11-11")
    chapter = record(
        type="book-chapter", **{"container-title": ["Lecture Notes in Computer Science", "A Book"]}
    )
    assert (chapter.venue, chapter.series) == ("A Book", "Lecture Notes in Computer Science")


@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        ("McCarthy, D. J.", "Smith, John", "authors"),
        ("McCarthy, D. J.", "McCarthy, Zoe", "authors"),
        ("McCarthy, D. J. and ", "", "authors"),
        ("{2010}", "{2013}", "year"),
        ("Bioinformatics (Oxford, England)", "Bioinformatics and Biology Insights", "venue"),
        ("volume = {26}", "volume = {27}", "volume"),
        ("number = {1}", "number = {2}", "issue"),
        ("139--40", "239--240", "pages"),
        ("differential expression", "differential methylation", "title"),
    ],
)
def test_one_wrong_field_is_the_one_reported(old, new, field):
    paper = record()
    fields, differences = compare(read_references("bibtex", ENTRY)[0], paper)
    assert set(fields.values()) == {"match"} and len(fields) == 7
    changed = ENTRY.replace(old, new)
    assert changed != ENTRY
    fields, differences = compare(read_references("bibtex", changed)[0], paper)
    assert [d.field for d in differences] == [field]
    assert [name for name, state in fields.items() if state == "differs"] == [field]


@pytest.mark.parametrize(
    ("claimed", "venue", "kind", "expected"),
    [
        ("Nat Commun", "Nature Communications", "journal-article", "match"),
        ("Nature", "Nature Communications", "journal-article", "differs"),
        ("Science", "Science Advances", "journal-article", "differs"),
        ("Science", "Science of the Total Environment", "journal-article", "differs"),
        ("NATURE", "Nature Communications", "journal-article", "differs"),
        ("IEEE Transactions on Computers", "IEEE Transactions on Robotics", "journal-article", "differs"),
        ("PNAS", "Proceedings of the National Academy of Sciences", "journal-article", "match"),
        ("IEEE TPDS", "IEEE Transactions on Parallel and Distributed Systems", "journal-article", "match"),
        ("Proc Natl Acad Sci U S A", "Proceedings of the National Academy of Sciences", "journal-article", "match"),
        ("Surg Oncol Clin N Am", "Surgical Oncology Clinics of North America", "journal-article", "match"),
        ("Int J Environ Res", "International Journal of Environmental Research and Public Health", "journal-article", "differs"),
        ("PLoS One", "PLOS Computational Biology", "journal-article", "differs"),
        ("Neurology", "Neuroradiology", "journal-article", "differs"),
        ("Laeknabladid", "Læknablaðið", "journal-article", "match"),
        ("CVPR", "2016 IEEE Conference on Computer Vision and Pattern Recognition", "proceedings-article", "match"),
        ("NeurIPS", "Advances in Neural Information Processing Systems 30", "proceedings-article", "match"),
        ("SOSP", "International Conference on Machine Learning", "proceedings-article", "unknown"),
        ("NeurIPS", "arXiv", "preprint", "unknown"),
        ("arXiv preprint arXiv:1706.03762", None, "preprint", "match"),
    ],
)  # fmt: skip
def test_venue_spellings(claimed, venue, kind, expected):
    paper = Paper(id="x", title="T", venue=venue, type=kind)
    assert compare(Reference(venue=claimed), paper)[0] == {"venue": expected}


@pytest.mark.parametrize(
    ("claimed", "source", "expected"),
    [
        (Author(name="J Cohen", family="Cohen", given="J"), Author(name="Cohen Jon", family="Jon", given="Cohen"), "match"),
        (Author(name="A Vaswani", family="Vaswani", given="A."), Author(name="Ashish Vaswani"), "match"),
        (Author(name="S van der Walt", family="van der Walt", given="S"), Author(name="Stéfan Walt", family="Walt", given="Stéfan"), "match"),
        (Author(name="B Vaswani", family="Vaswani", given="B."), Author(name="Ashish Vaswani"), "differs"),
    ],
)  # fmt: skip
def test_name_spellings(claimed, source, expected):
    paper = Paper(id="x", title="T", authors=[source])
    assert compare(Reference(authors=[claimed]), paper)[0] == {"authors": expected}


def test_titles_agree_across_markup_and_section_labels_only():
    assert same_title(r"Role of TGF-β in T cells", "Role of TGF-beta in T-cells")
    assert same_title(
        "Graphene: Plasmons in moiré superlattices", "Plasmons in moire superlattices"
    )
    assert same_title("RETRACTED: A study of things", "A study of things")
    assert not same_title("Hermes", "Hermes: a tiered buffering system")
    assert not same_title("Deep learning", "Deep learning for physics")


def test_every_format_states_the_same_claims():
    ris = "TY  - JOUR\nTI  - Deep learning\nAU  - LeCun, Yann\nPY  - 2015/05\nJO  - Nature\nSP  - 436\nEP  - 444\nDO  - 10.1038/nature14539\nER  -\n"
    csl = '[{"title":"Deep learning","author":[{"family":"LeCun","given":"Yann"}],"issued":{"date-parts":[["2015",5]]},"container-title":"Nature","page":"436-444","DOI":"10.1038/nature14539"}]'
    bib = "@article{k,title={Deep learning},author={Yann LeCun},date={2015-05-28},journaltitle={Nature},pages={436-444},doi={https://doi.org/10.1038/nature14539}}"
    read = [read_references(f, t)[0] for f, t in (("ris", ris), ("csl-json", csl), ("bibtex", bib))]
    for ref in read:
        assert ref.identifier == "doi:10.1038/nature14539"
        assert (ref.title, ref.year, ref.venue) == ("Deep learning", 2015, "Nature")
        assert (ref.authors[0].family, ref.authors[0].given) == ("LeCun", "Yann")
        assert ref.pages == "436-444"


def test_a_broken_entry_does_not_hide_the_others():
    found = read_references(
        "text",
        "% my notes\n@string{n = {Nature}}\n@comment{x}\n@article{a, title={Open, year={2020}\n"
        "@article{b, title={B}, journal=n, eprint={1706.03762}}\n@book{c, title={C}, crossref={a}}",
    )
    assert [(r.key, bool(r.problem)) for r in found] == [("a", True), ("b", False), ("c", False)]
    assert (found[1].venue, found[1].identifier) == ("Nature", "arxiv:1706.03762")
    with pytest.raises(ValueError, match="No bibtex reference"):
        read_references("bibtex", "nothing here")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("U.S. Patent No. 10,452,538 B2", "patent:US10452538B2"),
        ("WO 2012/054726 A1", "patent:WO2012054726A1"),
        ("https://patents.google.com/patent/EP1000000B1/en", "patent:EP1000000B1"),
        ("10.48550/arXiv.1706.03762", "arxiv:1706.03762"),
        ("10452538", None),
    ],
)
def test_patent_and_arxiv_doi_identifiers(text, expected):
    found = parse_identifier(text)
    assert (found.canonical if found else None) == expected


async def test_formatted_references_are_found_and_compared():
    def handler(request):
        return httpx.Response(
            200, json={"message": {"items": [RECORD], "total-results": 1}, "data": []}
        )

    good = "M. D. Robinson, D. J. McCarthy, G. K. Müller, “edgeR: a Bioconductor package for differential expression,” Bioinformatics, 26, 2010."
    result = await service_for(handler).checker.verify(good)
    assert (result.status, result.identifier) == ("verified", "doi:10.1093/bioinformatics/btp616")
    late = await service_for(handler).checker.verify(good.replace("2010", "2014"))
    assert late.status == "mismatch" and late.differences[0].field == "year"


TEXT = (
    "Robinson MD, McCarthy DJ, Müller GK. Structural biology. edgeR: a Bioconductor package for "
    "differential expression. Bioinformatics. 2010;26(1):139-140."
)


@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        ("Robinson MD", "Robinson MD, Zzyx Q", "authors"),
        ("McCarthy DJ, ", "", "authors"),
        ("2010;", "2013;", "year"),
        ("Bioinformatics.", "Curr Opin Lipidol.", "venue"),
        ("26(1)", "27(1)", "volume"),
        ("26(1)", "27", "volume"),
        ("139-140", "239-240", "pages"),
        ("differential expression", "differential methylation", "title"),
    ],
)
def test_one_wrong_field_of_a_formatted_reference_is_the_one_reported(old, new, field):
    ((ref,), (wrong,)) = (read_references("text", t) for t in (TEXT, TEXT.replace(old, new)))
    assert compare(ref, record())[1] == []
    assert [d.field for d in compare(wrong, record())[1]] == [field]


async def test_a_paper_and_its_poster_are_not_told_apart_by_guessing():
    poster = RECORD | {"DOI": "10.1093/poster", "volume": "9", "page": "7-8"}

    def handler(request):
        works = [RECORD, poster] if request.url.host == "api.crossref.org" else []
        return httpx.Response(200 if works else 404, json={"message": {"items": works}})

    title_only = ENTRY.replace(", doi = {10.1093/bioinformatics/btp616}", "")
    for part in ("volume = {26}, number = {1},", "pages = {139--40},"):
        title_only = title_only.replace(part, "")
    checker = service_for(handler).checker
    result = await checker.verify(title_only)
    assert result.status == "ambiguous" and len(result.candidates) == 2
    result = await checker.verify(title_only.replace("year =", "pages = {139--40}, year ="))
    assert (result.status, result.paper.id) == ("verified", record().id)


async def test_a_bibliography_reports_every_entry_in_its_own_terms():
    retraction = {
        "DOI": "10.1/notice", "type": "retraction", "source": "retraction-watch",
        "updated": {"date-parts": [[2011, 2, 6]]},
    }  # fmt: skip

    def handler(request):
        url = str(request.url)
        if "doi.org/api" in url:
            return httpx.Response(404 if "fake" in url else 200, json={})
        if "retracted" in url:
            return httpx.Response(
                200,
                json={"message": RECORD | {"DOI": "10.1234/retracted", "updated-by": [retraction]}},
            )
        if "btp616" in url:
            return httpx.Response(200, json={"message": RECORD})
        if "10.1234%2Fdown" in url:
            return httpx.Response(503)
        if "query.bibliographic" in url:
            return httpx.Response(200, json={"message": {"items": [], "total-results": 0}})
        if "sparql.dblp.org" in url:
            return httpx.Response(200, json={"results": {"bindings": []}})
        if "export.arxiv.org" in url:
            return httpx.Response(200, content=b'<feed xmlns="http://www.w3.org/2005/Atom"/>')
        return httpx.Response(404)

    def variant(key, doi):
        return ENTRY.replace("edger,", key + ",").replace("10.1093/bioinformatics/btp616", doi)

    text = "\n".join(
        [
            ENTRY,
            variant("again", "10.1093/bioinformatics/btp616"),
            variant("gone", "10.1234/retracted"),
            variant("fake", "10.1234/fake"),
            variant("foreign", "10.1234/foreign"),
            variant("down", "10.1234/down"),
            "@online{web, title={A market report}, url={https://example.com/r}}",
        ]
    )
    result = await service_for(handler).checker.bibliography(read_references("bibtex", text))
    assert {item.key: item.status for item in result.items} == {
        "edger": "verified",
        "again": "verified",
        "gone": "retracted",
        "fake": "not_found",
        "foreign": "unavailable",
        "down": "unavailable",
        "web": "unsupported",
    }
    items = {item.key: item for item in result.items}
    assert items["again"].duplicate_of == "edger"
    assert items["gone"].notices[0].date == "2011-02-06"
    assert "not a registered DOI" in items["fake"].issues[0].message
    assert "doi:10.1234/foreign exists" in items["foreign"].explanation


async def test_a_wrong_doi_is_answered_with_the_right_one():
    def handler(request):
        url = str(request.url)
        if "query.bibliographic" in url:
            return httpx.Response(200, json={"message": {"items": [RECORD], "total-results": 1}})
        return httpx.Response(404)

    wrong = ENTRY.replace("btp616", "btp999")
    result = await service_for(handler).checker.verify(wrong)
    assert result.status == "mismatch"
    assert result.differences[0].field == "identifier"
    assert result.differences[0].source == "doi:10.1093/bioinformatics/btp616"
    assert "doi = {10.1093/bioinformatics/btp616}" in result.correction
    assert result.correction.startswith("@article{edger,")


async def test_a_patent_is_read_from_its_own_page():
    page = (
        '<html><head><link rel="canonical" href="https://patents.google.com/patent/US10452538B2/en">'
        '<meta name="DC.title" content="Task scores &amp; NUMA \n  ">'
        '<meta name="DC.date" content="2015-01-21" scheme="dateSubmitted">'
        '<meta name="DC.date" content="2019-10-22" scheme="issue">'
        '<meta name="DC.contributor" content="Vivek Goyal" scheme="inventor">'
        '<meta name="DC.contributor" content="Red Hat Inc" scheme="assignee"></head>'
    )
    entry = "@patent{p, title={Task scores {\\&} NUMA}, author={Goyal, Vivek}, number={10,452,538}, nationality={United States}, year={2019}}"
    service = service_for(lambda request: httpx.Response(200, text=page))
    result = await service.checker.verify(entry)
    assert (result.status, result.identifier) == ("verified", "patent:US10452538B2")
    exported = (await service.citation("US 10,452,538 B2")).citation
    assert exported.startswith("@patent{") and "holder = {Red Hat Inc}" in exported
    other = await service.checker.verify("patent:US9999999B1")
    assert other.status == "unavailable"  # The page answered for another number.


async def test_dblp_is_asked_once_for_all_titles_and_finds_papers_without_a_doi():
    queries = []

    def handler(request):
        if request.url.host != "sparql.dblp.org":
            return httpx.Response(404)
        queries.append(request.content)
        row = {
            "pub": "https://dblp.org/rec/conf/nips/SculleyHGDPECYC15",
            "title": "Hidden Technical Debt in Machine Learning Systems.",
            "type": "http://purl.org/net/nknouf/ns/bibtex#Inproceedings",
            "year": "2015",
            "venue": "NIPS",
            "pages": "2503-2511",
        }
        people = [{"n": "2", "author": "Gary Holt 0001"}, {"n": "1", "author": "D. Sculley"}]
        rows = [{k: {"value": v} for k, v in (row | person).items()} for person in people]
        return httpx.Response(200, json={"results": {"bindings": rows}})

    entry = "@inproceedings{%s, title={%s}, author={Sculley, D. and Holt, Gary}, booktitle={Advances in Neural Information Processing Systems}, year={2015}}"
    text = entry % ("debt", "Hidden technical debt in machine learning systems")
    text += "\n" + entry % ("other", "Another paper that nobody wrote")
    result = await service_for(handler).checker.bibliography(read_references("bibtex", text))
    assert [item.status for item in result.items] == ["verified", "unavailable"]
    assert result.items[0].identifier == "dblp:conf/nips/SculleyHGDPECYC15"
    assert set(result.items[0].fields.values()) == {"match"}
    assert len(queries) == 1
