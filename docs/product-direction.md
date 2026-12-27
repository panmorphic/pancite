# Product direction

PanCite exists so that a reference in a proposal, a patent or a paper can be trusted without
checking it by hand: a source it returns exists, a field it exports is right or marked as unknown,
and a wrong reference is caught.

That sets the order of work:

1. **Correct before broad.** A wrong verdict is worse than a missing source. Changes to the
   comparison are measured with `scripts/benchmark_check.py`: broken references caught, and correct
   references left alone.
2. **Unknown is an answer.** When a record lacks a field or a source fails, the result says so.
3. **No model in the loop.** Verdicts and exports are deterministic.
4. **Any agent.** Everything works over plain MCP and from a shell. Extensions add comfort.

## Where the line runs

PanCite owns what needs a source: search, records, exports and the verdict on a reference.
[PanWrite](panwrite.md) and other writing tools own the bibliography file, the keys in the
manuscript, what a citation is used for, and every edit. PanCite never writes to a project.

## Not covered yet

- **Patent search.** Patents are found by number. The patent offices' search interfaces need an
  account of their own.
- **Books without a DOI**, theses and reports: often `not_found`.
- **Web pages and market data:** reported as `unsupported`. PanCite fetches no arbitrary URL.
- **Claim support.** Whether a work says what a sentence claims needs the full text and a reader.
