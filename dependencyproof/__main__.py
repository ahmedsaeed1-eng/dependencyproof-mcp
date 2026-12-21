"""Read a single structured review request from stdin; no implicit file access."""

import argparse
import json
import sys
from .core import review, InputError, strict_json, MAX_BYTES


def main():
    parser = argparse.ArgumentParser(
        description="DependencyProof: verify explicit offline dependency evidence from JSON stdin."
    )
    parser.add_argument(
        "--fail-on-contradiction",
        action="store_true",
        help="Exit 1 when supplied claims or observations contradict evidence.",
    )
    parser.add_argument(
        "--compact", action="store_true", help="Emit the same JSON report on one line."
    )
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise InputError("CLI request exceeds 256 KiB")
        request = strict_json(raw.decode("utf-8"))
        if (
            not isinstance(request, dict)
            or not {"manifest", "format"} <= request.keys()
            or set(request)
            - {"manifest", "format", "imports", "metadata", "claims", "local_modules"}
        ):
            raise InputError("Invalid review request keys")
        result = review(**request)
        if args.compact:
            print(json.dumps(result, separators=(",", ":"), ensure_ascii=True))
        else:
            print(json.dumps(result, indent=2, ensure_ascii=True))
        return int(
            args.fail_on_contradiction
            and any(
                f["status"] == "contradicted"
                for f in result["claims"] + result["findings"]
            )
        )
    except (InputError, UnicodeError) as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
