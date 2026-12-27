"""`pancite check refs.bib`: check a bibliography file from a shell, a build or a pre-submission hook."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .checking import task_run
from .config import Settings
from .files import FORMATS
from .models import BibliographyResult, VerificationResult
from .references import Reference, read_references
from .service import ResearchService

GOOD = ("verified", "unsupported")


def describe(item: VerificationResult) -> str:
    lines = [f"{item.status.upper():12} {item.key or item.identifier or '?'}"]
    if item.duplicate_of:
        lines.append(f"same work as {item.duplicate_of}")
    for difference in item.differences:
        lines.append(f"{difference.field}: {difference.claimed}")
        lines.append(f"{'':{len(difference.field)}}  source: {difference.source or 'none'}")
    for notice in item.notices:
        parts = [notice.type.replace("_", " "), notice.identifier, notice.date, notice.source]
        lines.append(", ".join(filter(None, parts)))
    if item.status not in {"verified", "mismatch"} or not item.differences:
        lines.append(item.explanation)
    lines += [f"candidate: {p.id} {p.title} ({p.year})" for p in item.candidates[:3]]
    if item.correction:
        lines.append("source-backed entry:")
        lines += item.correction.splitlines()
    return "\n             ".join(lines)


async def _run(references: list[Reference]) -> BibliographyResult:
    service = ResearchService(Settings.from_env())
    task_run.set(True)  # A shell waits; no host gives up on the call.

    async def progress(done: int, total: int) -> None:
        if sys.stderr.isatty():
            print(f"\r{done}/{total}", end="" if done < total else "\n", file=sys.stderr)

    try:
        return await service.checker.bibliography(references, progress=progress)
    finally:
        await service.close()


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="pancite check",
        description="Check every reference of a file against scholarly sources. Exit code 0: every "
        "reference is verified or outside these sources; 1: at least one needs attention; 2: the "
        "file could not be read.",
    )
    parser.add_argument("file", type=Path, help=".bib, .ris, CSL .json, or text with one per line")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    parser.add_argument("--all", action="store_true", help="list verified references too")
    args = parser.parse_args(arguments)
    try:
        text = args.file.read_text(encoding="utf-8-sig")
        references = read_references(FORMATS.get(args.file.suffix.lower(), "text"), text)
    except (OSError, ValueError) as exc:
        print(f"pancite check: {exc}", file=sys.stderr)
        return 2
    result = asyncio.run(_run(references))
    if args.json:
        print(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2))
    else:
        for item in result.items:
            clean = item.status == "verified" and "unknown" not in item.fields.values()
            if args.all or not clean or item.notices or item.duplicate_of:
                print(describe(item))
        print(", ".join(f"{count} {status}" for status, count in sorted(result.counts.items())))
    return 0 if all(item.status in GOOD for item in result.items) else 1
