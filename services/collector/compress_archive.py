"""Gzip the raw JSONL archive in place as it ages.

The archive is the one thing here that only grows: the collector writes about 345 MB a
day and nothing ever removed it, so 98 GB of disk was down to 29 GB free and roughly
three months of runway. Deleting history is the wrong answer, because the whole point of
it is training on months of traffic. Compressing is close to free instead: these files
are one JSON object per line with the same keys repeated a million times, which gzip
takes down by about 21x (277 MB -> 13 MB measured on 2026-12-04).

Readers do not need to know. jsonl_io.iter_records opens either form, and retrain's
recent_days() takes whichever of the two exists for a day.

Deliberately careful about three things:
  * Today's file is never touched. The collector holds it open for append, and
    rewriting a file underneath an open handle loses whatever it writes next.
  * The original is removed only after the .gz has been read back and its records
    counted. A compressor that eats an archive it failed to write is worse than no
    compressor, and the archive is unrecoverable: it is a live capture, not a mirror.
  * Compression is per-day and resumable. An interrupted run leaves either the original
    or a verified .gz, never a half-written file that looks finished, because the .gz is
    built under a temporary name and renamed into place.

Run:
    python compress_archive.py                 # everything older than 2 days
    python compress_archive.py --dry-run       # say what would happen, touch nothing
    python compress_archive.py --older-than 7  # keep the last week uncompressed
"""
import argparse
import gzip
import os
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List, Tuple

import config

# route-shape is kilobytes a day and is read by a plain glob, so it is left alone.
STREAMS = ("arrival-times", "positions")


def _count_lines_gz(path: Path) -> int:
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
        return sum(1 for _ in fh)


def _count_lines(path: Path) -> int:
    with open(path, encoding="utf-8", errors="replace") as fh:
        return sum(1 for _ in fh)


def candidates(root: Path, older_than_days: int) -> List[Path]:
    """Plain .jsonl files old enough to compress, oldest first.

    Age is taken from the filename (the day the data is for), not mtime: mtime moves if a
    file is ever touched, while the name is what the collector's daily rotation means.
    """
    cutoff = date.today() - timedelta(days=older_than_days)
    out: List[Path] = []
    for stream in STREAMS:
        d = root / stream
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.jsonl")):
            try:
                day = datetime.strptime(f.stem, "%Y-%m-%d").date()
            except ValueError:
                continue  # not a daily file, leave it be
            if day <= cutoff:
                out.append(f)
    return out


def compress(path: Path, level: int = 6) -> Tuple[int, int]:
    """Compress one file and verify it before removing the original. Returns (raw, gz)."""
    tmp = path.with_suffix(path.suffix + ".gz.partial")
    final = path.with_suffix(path.suffix + ".gz")
    raw_lines = _count_lines(path)
    try:
        with open(path, "rb") as src, gzip.open(tmp, "wb", compresslevel=level) as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
        gz_lines = _count_lines_gz(tmp)
        if gz_lines != raw_lines:
            raise ValueError(f"{path.name}: {raw_lines:,} lines in, {gz_lines:,} out")
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)   # never leave a partial behind
        raise
    raw_size, gz_size = path.stat().st_size, final.stat().st_size
    path.unlink()                      # only now, with a verified .gz on disk
    return raw_size, gz_size


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--older-than", type=int, default=2, metavar="DAYS",
                    help="compress days at least this old (default: 2, so today and "
                         "yesterday stay plain)")
    ap.add_argument("--level", type=int, default=6, help="gzip level 1-9 (default: 6)")
    ap.add_argument("--dry-run", action="store_true", help="report, change nothing")
    args = ap.parse_args()

    if args.older_than < 1:
        sys.exit("--older-than must be at least 1: today's file is still being written")

    root = Path(config.DATA_DIR)
    files = candidates(root, args.older_than)
    if not files:
        print(f"nothing to compress in {root} (older than {args.older_than} day(s))")
        return

    total_raw = sum(f.stat().st_size for f in files)
    print(f"{len(files)} file(s), {total_raw / 2**30:.2f} GiB, older than "
          f"{args.older_than} day(s), in {root}")
    if args.dry_run:
        for f in files[:5]:
            print(f"  would compress {f.relative_to(root)} ({f.stat().st_size / 2**20:.0f} MiB)")
        if len(files) > 5:
            print(f"  ... and {len(files) - 5} more")
        return

    done_raw = done_gz = 0
    for i, f in enumerate(files, 1):
        try:
            raw, gz = compress(f, args.level)
        except Exception as e:                      # noqa: BLE001 (one bad day must not stop the rest)
            print(f"  ! {f.name}: {e}", file=sys.stderr, flush=True)
            continue
        done_raw += raw
        done_gz += gz
        print(f"  [{i}/{len(files)}] {f.relative_to(root)}  "
              f"{raw / 2**20:.0f} -> {gz / 2**20:.1f} MiB  ({raw / max(gz, 1):.1f}x)", flush=True)

    if done_raw:
        print(f"reclaimed {(done_raw - done_gz) / 2**30:.2f} GiB "
              f"({done_raw / 2**30:.2f} -> {done_gz / 2**30:.2f} GiB, "
              f"{done_raw / max(done_gz, 1):.1f}x overall)")


if __name__ == "__main__":
    main()
