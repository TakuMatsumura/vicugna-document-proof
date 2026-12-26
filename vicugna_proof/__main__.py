"""One UTF-8 JSON request on stdin, one result or an error on stderr."""

import argparse
import json
import sys

from . import __version__
from .engine import MAX_RESPONSE_BYTES, check

MAX_REQUEST_BYTES = 2 * 1024 * 1024


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def _reject_number(value):
    # Contract 1.0 requests only contain strings, objects and arrays.
    raise ValueError("unexpected number")


def main():
    parser = argparse.ArgumentParser(prog="vicugna-proof")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("command", choices=["check"])
    parser.add_argument("--stdin", action="store_true", required=True)
    parser.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="REF=PATH",
        help="grant a field check read access to one local file",
    )
    args = parser.parse_args()
    grants = {}
    for spec in args.input:
        ref, _, path = spec.partition("=")
        if not ref or not path or ref in grants:
            parser.error("expected unique --input REF=PATH")
        grants[ref] = path
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise ValueError("input limit")
        request = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_reject_number,
            parse_float=_reject_number,
            parse_int=_reject_number,
        )
        response, code = check(request, grants=grants)
    except (ValueError, RecursionError):
        print("invalid-request", file=sys.stderr)
        return 2
    try:
        encoded = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode()
        if len(encoded) > MAX_RESPONSE_BYTES:
            print("response-limit", file=sys.stderr)
            return 3
        sys.stdout.buffer.write(encoded + b"\n")
        sys.stdout.buffer.flush()
    except (OSError, ValueError):
        print("output-error", file=sys.stderr)
        return 3
    return code


if __name__ == "__main__":
    sys.exit(main())
