#!/usr/bin/env python3
"""Validate the diagnosis output without trusting arbitrary agent fields."""

import json
import re
import sys
from pathlib import Path

from fullsend_upgrade_failure import validate_signature


def validate(result):
    if not isinstance(result, dict) or set(result) != {
        "classification", "summary", "evidence", "jira_status", "related_jira", "failure_signature"
    }:
        raise ValueError("unexpected or missing diagnosis fields")
    if result["classification"] not in {
        "operator_regression", "test_bug", "image", "infrastructure", "needs_human"
    }:
        raise ValueError("invalid classification")
    if result["jira_status"] not in {"unavailable", "candidates_found", "no_candidates"}:
        raise ValueError("invalid Jira status")
    keys = result["related_jira"]
    if (not isinstance(keys, list) or len(keys) > 3
            or any(not isinstance(key, str) or not re.fullmatch(r"(?:RHDHBUGS|RHIDP)-[1-9][0-9]*", key)
                   for key in keys) or len(set(keys)) != len(keys)):
        raise ValueError("invalid related Jira keys")
    signature = result["failure_signature"]
    if (not isinstance(signature, str) or len(signature) > 300
            or any(ord(char) < 32 for char in signature)):
        raise ValueError("invalid failure signature")
    if result["classification"] in {"operator_regression", "test_bug"} and len(signature.strip()) < 12:
        raise ValueError("fixable classification needs a distinctive failure signature")
    if signature:
        validate_signature(signature)
    if not isinstance(result["summary"], str) or not 1 <= len(result["summary"].strip()) <= 4096:
        raise ValueError("invalid summary")
    evidence = result["evidence"]
    if (not isinstance(evidence, list) or not 1 <= len(evidence) <= 20
            or any(not isinstance(item, str) or not 1 <= len(item.strip()) <= 2048 for item in evidence)):
        raise ValueError("invalid evidence")


if __name__ == "__main__":
    try:
        validate(json.loads(Path("output/agent-result.json").read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as exc:
        print(f"Invalid operator upgrade diagnosis: {exc}", file=sys.stderr)
        sys.exit(1)
