#!/usr/bin/env python3
"""Validate an error signature and bind it to Ginkgo's failure report."""

import argparse
import json
import re
import sys
from pathlib import Path


def validate_signature(signature):
    if (not isinstance(signature, str) or not 12 <= len(signature.strip()) <= 300
            or any(ord(char) < 32 for char in signature)):
        raise ValueError("a single-line error signature of 12-300 characters is required")
    if (re.match(r"\s*\[(?:FAIL|FAILED|PANICKED|TIMEDOUT|ABORTED)\]", signature)
            or signature.strip() == "Operator upgrade with existing instances"
            or re.match(r"\s*(?:SUCCESS!|Summarizing|Ran \d+ of|Timed out after)", signature)):
        raise ValueError("suite/status headings are not error signatures")


def reproduced_spec(signature, report, original_log):
    if not isinstance(report, list) or len(report) != 1:
        raise ValueError("expected one Ginkgo suite report")
    suite = report[0]
    if suite.get("SuiteSucceeded") is not False or suite.get("SuiteHasProgrammaticFocus"):
        raise ValueError("baseline suite did not fail normally")
    failed = [spec for spec in suite.get("SpecReports", [])
              if spec.get("State") in {"failed", "panicked", "timedout", "aborted", "interrupted"}]
    if len(failed) != 1:
        raise ValueError("baseline needs exactly one identifiable failed spec")
    spec = failed[0]
    leaf = spec.get("LeafNodeText", "")
    if (signature not in spec.get("Failure", {}).get("Message", "")
            or not isinstance(leaf, str) or len(leaf.strip()) < 12 or leaf not in original_log):
        raise ValueError("baseline failure message/spec differs from the original job")
    return spec


def check_candidate(baseline_spec, report):
    if not isinstance(report, list) or len(report) != 1:
        raise ValueError("expected one candidate Ginkgo suite report")
    suite = report[0]
    specs = suite.get("SpecReports", [])
    if (suite.get("SuiteSucceeded") is not True or suite.get("SuiteHasProgrammaticFocus")
            or suite.get("SpecialSuiteFailureReasons")
            or any(spec.get("State") not in {"passed", "skipped"} for spec in specs)):
        raise ValueError("candidate did not pass normally")
    matching = [spec for spec in specs if spec.get("LeafNodeText") == baseline_spec["LeafNodeText"]
                and spec.get("ContainerHierarchyTexts") == baseline_spec.get("ContainerHierarchyTexts")]
    if len(matching) != 1 or matching[0].get("State") != "passed" or matching[0].get("NumAttempts") != 1:
        raise ValueError("the reproduced spec did not pass on its first candidate attempt")


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("result")
        parser.add_argument("--baseline")
        parser.add_argument("--original-log")
        parser.add_argument("--candidate")
        args = parser.parse_args()
        result = json.loads(Path(args.result).read_text(encoding="utf-8"))
        validate_signature(result["failure_signature"])
        if args.baseline:
            spec = reproduced_spec(result["failure_signature"], json.loads(Path(args.baseline).read_text()),
                                   Path(args.original_log).read_text())
            if args.candidate:
                check_candidate(spec, json.loads(Path(args.candidate).read_text()))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Failure evidence rejected: {exc}", file=sys.stderr)
        sys.exit(1)
