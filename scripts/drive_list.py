#!/usr/bin/env python3
"""Find upload attempt IDs using a read-only view, without fetching file contents."""

import argparse
import json
from pathlib import Path
import re
import sys

from drive_names import validate_record
from drive_reader import DriveReader, validate_attempt


def list_uploads(remote_root, *, config=None, timeout=60, limit=25, after=None):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Choose a page size from 1 to 100")
    if after is not None:
        validate_attempt(after)
    reader = DriveReader(remote_root, config, timeout)
    sizes = reader.sizes("receipts")
    # The worker exposes each completed record under a fresh UUID. Neither
    # temporary names nor arbitrary directory entries can become remote reads.
    attempts = sorted(name[:-5] for name in sizes
                      if re.fullmatch(r"[0-9a-f]{32}\.json", name)
                      and (after is None or name[:-5] > after))
    page = attempts[:limit]
    published = reader.sizes("files") if page else {}
    entries = []
    skipped = []
    for attempt in page:
        try:
            record = reader.receipt(attempt, listed_size=sizes[attempt + ".json"])
            if (isinstance(record, dict) and set(record) == {"error"}
                    and isinstance(record["error"], str)):
                skipped.append({"attempt": attempt, "reason": "rejected"})
                continue
            name, digest = validate_record(record)
        except ValueError:
            skipped.append({"attempt": attempt, "reason": "invalid_receipt"})
            continue
        if name not in published:
            skipped.append({"attempt": attempt, "reason": "missing_file"})
            continue
        entries.append({"attempt": attempt, "name": name, "size_bytes": published[name],
                        "expected_sha256": digest})
    # Advance even if every record on the page was rejected. A transport
    # error propagates instead, so no cursor is emitted for an incomplete read.
    return {"files": entries, "skipped": skipped, "contents_verified": False,
            "next_after": page[-1] if len(attempts) > limit else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("remote_root", help="rclone root with read-only files/ and receipts/")
    parser.add_argument("--config", type=Path, help="private rclone configuration")
    parser.add_argument("--timeout", type=float, default=60, help="total seconds for remote reads")
    parser.add_argument("--limit", type=int, default=25, help="receipt reads per page, 1 to 100")
    parser.add_argument("--after", help="resume after this upload attempt ID, in lexical order")
    args = parser.parse_args()
    try:
        page = list_uploads(args.remote_root, config=args.config, timeout=args.timeout,
                            limit=args.limit, after=args.after)
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(page, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
