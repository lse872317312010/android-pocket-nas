"""Portable filename, request and receipt checks for the drive clients and worker."""

import hashlib
import json
import os
import re


def validate_upload_name(name):
    """A published basename must also round-trip through a UTF-8 receipt."""
    if (not isinstance(name, str) or not name or name in (".", "..") or
            "/" in name or "\\" in name or name.startswith(".drive-commit-") or
            any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise ValueError("invalid destination filename")
    # POSIX fsencode may accept surrogate escapes for undecodable filenames.
    # Publishing those bytes would leave the worker unable to write its receipt.
    try:
        encoded = name.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("destination filename must be valid UTF-8") from None
    if len(encoded) > 255 or len(os.fsencode(name)) > 255:
        raise ValueError("destination filename too long")


def decode_record(raw):
    """Decode UTF-8 without silently taking the last of two conflicting fields."""
    def unique_fields(pairs):
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError("duplicate field in drive record")
            fields[key] = value
        return fields

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except RecursionError:
        raise ValueError("drive record nested too deeply") from None


def validate_record(record):
    if not isinstance(record, dict) or set(record) != {"name", "sha256"}:
        raise ValueError("record must contain exactly name and sha256")
    name = record["name"]
    validate_upload_name(name)
    digest = record["sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ValueError("invalid SHA-256")
    return name, digest.lower()


def numbered_name(requested, number):
    marker = f" ({number})"
    suffix = requested.suffix
    name = requested.stem + marker + suffix
    if len(os.fsencode(name)) <= 255:
        return name

    # Bind the short name to the entire requested basename, including its suffix.
    digest = hashlib.sha256(os.fsencode(requested.name)).hexdigest()
    compact = "copy-" + digest + marker
    if len(os.fsencode(compact + suffix)) <= 255:
        return compact + suffix
    return compact


def copy_number(requested, candidate):
    if len(os.fsencode(candidate)) > 255:
        return None
    # A pathlib suffix can itself contain a marker. Verify each possible split.
    for match in re.finditer(r" \(([1-9][0-9]*)\)", candidate):
        number = int(match[1])
        if numbered_name(requested, number) == candidate:
            return number
    return None


def confirmed_name(record, source, expected):
    """Match a success receipt to the original upload, including collision names."""
    chosen, confirmed = validate_record(record)
    if confirmed != expected:
        raise ValueError("Receipt digest does not match upload")
    if chosen != source.name and copy_number(source, chosen) is None:
        raise ValueError("Unexpected destination filename in receipt")
    return chosen
