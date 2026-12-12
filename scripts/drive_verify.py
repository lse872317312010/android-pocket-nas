#!/usr/bin/env python3
"""Compare a local original, its receipt and a full read-only SFTP readback."""

import argparse
import json
import os
from pathlib import Path
import stat
import sys

from drive_commit import copy_digest
from drive_names import confirmed_name, validate_upload_name
from drive_reader import DriveReader, validate_attempt


def identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def verify(source, remote_root, attempt, *, config=None, timeout=300):
    validate_attempt(attempt)
    validate_upload_name(source.name)
    before = source.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Choose a regular local file")

    def open_original(path, flags):
        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    with open(source, "rb", opener=open_original) as stream:
        if identity(os.fstat(stream.fileno())) != identity(before):
            raise ValueError("Local source changed before verification")
        digest = copy_digest(stream)
        reader = DriveReader(remote_root, config, timeout)
        name = confirmed_name(reader.receipt(attempt), source, digest)
        reader.verify_file(name, before.st_size, digest)
        if (identity(os.fstat(stream.fileno())) != identity(before)
                or identity(source.lstat()) != identity(before)):
            raise ValueError("Local source changed during verification")

    return {"attempt": attempt, "name": name, "size_bytes": before.st_size,
            "sha256": digest, "contents_verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="unchanged local original")
    parser.add_argument("remote_root", help="read-only rclone root with files/ and receipts/")
    parser.add_argument("attempt", help="original upload ID")
    parser.add_argument("--config", type=Path, help="private rclone configuration")
    parser.add_argument("--timeout", type=float, default=300, help="total seconds for remote reads")
    args = parser.parse_args()
    try:
        result = verify(args.source, args.remote_root, args.attempt,
                        config=args.config, timeout=args.timeout)
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
