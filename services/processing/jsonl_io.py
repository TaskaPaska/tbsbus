"""Tolerant reader for the raw JSONL archive.

Why this exists: atlas loses power occasionally, and ext4 updates a file's length before
it writes the data, so a cut leaves a line that is a run of NUL bytes followed by whatever
did reach the disk. The data in that hole was never written and cannot be recovered.

What that cost us: on 2026-11-29 the weekly retrain died 26 seconds in on a bare
`json.loads(line)` over two such lines in 2026-11-22.jsonl, so that week's retrain simply
never happened, and the same window would have failed on every later attempt too. One
unreadable line out of 63,063 should cost one line, not the run.

Two things are deliberate:
  * Bad lines are *counted and reported*, never swallowed in silence. Skipping corruption
    quietly would trade a loud failure for an invisible one, which is worse.
  * A non-empty file that yields no valid records at all raises. That is not a power cut;
    it means the wrong file was passed, so failing beats training on nothing.

Decoding uses errors="replace" so that malformed bytes surface as a rejected line here
rather than as a UnicodeDecodeError thrown from the middle of the file iterator.

Files may be plain .jsonl or gzipped .jsonl.gz, and callers do not need to care which:
the archive is compressed in place as it ages (compress_archive.py), and this reader
picks the opener from the suffix. The tolerance above still applies to a .gz, except
that a truncated member raises here rather than yielding a half line, because gzip
checks its own integrity.
"""
import gzip
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator


def _open_text(path: Path):
    """Open .jsonl or .jsonl.gz as text, decoding leniently either way."""
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return open(path, encoding="utf-8", errors="replace")


def iter_records(paths: Iterable[Path], label: str = "jsonl") -> Iterator[Dict[str, Any]]:
    """Yield one parsed record per line across `paths`, skipping unparseable lines.

    `label` only names the stream in warnings ("arrival-times", "positions") so a report
    says which archive the damage is in.
    """
    total_bad = 0
    total_ok = 0
    for path in paths:
        path = Path(path)
        bad = ok = 0
        with _open_text(path) as fh:
            for line in fh:
                if not line.strip():
                    continue  # a trailing newline is not corruption
                try:
                    rec = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    bad += 1
                    continue
                ok += 1
                yield rec
        if bad:
            print(f"  ! {label}: skipped {bad:,} unreadable line(s) in {path.name} "
                  f"({ok:,} good), likely a power cut while writing", file=sys.stderr, flush=True)
        if ok == 0 and bad > 0:
            raise ValueError(
                f"{path}: {bad} line(s) and not one readable record, refusing to continue. "
                f"Check this is really a {label} JSONL file."
            )
        total_bad += bad
        total_ok += ok

    if total_bad:
        pct = 100.0 * total_bad / max(total_ok + total_bad, 1)
        print(f"  ! {label}: {total_bad:,} line(s) lost to corruption across all files "
              f"({pct:.3f}% of {total_ok + total_bad:,}).", file=sys.stderr, flush=True)
