#!/usr/bin/env python3
"""Check the operator-only patch scope and evidence from the unchanged E2E suite."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


def validate_patch(patch, repo):
    patch = Path(patch).resolve()
    text = patch.read_text(encoding="utf-8")
    if not text or len(text.encode("utf-8")) > 1024 * 1024:
        raise ValueError("patch is empty or too large")
    root, paths = Path(repo).resolve(), set()
    forbidden = re.compile(r"^(?:new file mode |deleted file mode |old mode |new mode |"
                           r"similarity index |rename from |rename to |copy from |copy to |"
                           r"GIT binary patch|Binary files )")
    for line in text.splitlines():
        if (forbidden.match(line) or re.match(r'^\+(?!\+).*\b(?:Skip|FIt|FDescribe|PIt|PDescribe)\s*\(', line)
                or re.match(r'^-(?!-).*\b(?:It|Describe|When|Context)\s*\(', line)):
            raise ValueError("patch changes file types or disables/removes tests")
        if not line.startswith("diff --git "):
            continue
        match = re.fullmatch(r"diff --git a/([A-Za-z0-9_./-]+) b/([A-Za-z0-9_./-]+)", line)
        if not match or match[1] != match[2]:
            raise ValueError("invalid or renamed patch path")
        path = match[1]
        if (not path.startswith(("internal/controller/", "pkg/")) or not path.endswith(".go")
                or path.endswith("_test.go") or any(p in (".", "..") for p in path.split("/")) or path in paths):
            raise ValueError("patch path is outside the allowed scope")
        candidate = root / path
        if (not candidate.is_file() or not candidate.resolve().is_relative_to(root)
                or any(p.is_symlink() for p in (candidate, *candidate.parents) if p != root)):
            raise ValueError("patch path is not an existing regular file")
        paths.add(path)
    entries = subprocess.check_output(["git", "-C", str(root), "apply", "--numstat", "-z", "--", str(patch)]).split(b"\0")
    parsed = [entry.decode("utf-8").split("\t", 2) for entry in entries[:-1]]
    if (not paths or entries[-1] != b"" or any(len(p) != 3 or not p[0].isdigit() or not p[1].isdigit() for p in parsed)
            or sorted(p[2] for p in parsed) != sorted(paths)):
        raise ValueError("patch contains binary or unlisted paths")
    subprocess.run(["git", "-C", str(root), "apply", "--check", "--", str(patch)], check=True)


def original_failure(log):
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", log)
    text = re.sub(r"(?m)^\d{4}-\d{2}-\d{2}T[\d:.]+Z[ \t]?", "", text)
    summaries = list(re.finditer(r"^Summarizing ([1-9][0-9]*) Failures?:[ \t]*$", text, re.MULTILINE))
    results = list(re.finditer(
        r"^(FAIL!|SUCCESS!) -- [0-9]+ Passed \| ([0-9]+) Failed \| [0-9]+ Pending"
        r"(?: \| [0-9]+ Skipped)?[ \t]*$", text, re.MULTILINE
    ))
    if (not summaries or not results or results[-1].group(1) != "FAIL!"
            or summaries[-1].end() > results[-1].start()
            or summaries[-1].group(1) != results[-1].group(2)):
        raise ValueError("Original E2E job has no reliable failure count")
    summary = summaries[-1]
    count = int(summary.group(1))
    if count != 1:
        raise ValueError(f"Original E2E job has {count} failed specs; exactly one is supported")
    failures = re.findall(r"^ *\[FAIL\] (.+)$", text[summary.end():results[-1].start()], re.MULTILINE)
    if len(failures) != 1 or " [It] " not in failures[0]:
        raise ValueError("Expected one failure inside a Ginkgo [It] test")
    title = failures[0]

    # Ginkgo prints the error in the detailed report, before the final summary.
    # Exclude retry timelines and output from other specs and earlier suites.
    details = text[:summary.start()].rsplit("Running Suite:", 1)[-1]
    blocks = [block for block in re.split(r"(?m)^-{30}$", details)
              if re.search(r"(?m)^.*\[FAILED\] \[[0-9.]+ seconds\]\n" + re.escape(title) + r"$", block)]
    if len(blocks) != 1:
        raise ValueError("Missing or ambiguous Ginkgo failure details")
    report = blocks[0].rsplit("<< Timeline", 1)[-1]
    messages = re.findall(r"^  \[FAILED\] (?!in \[)(.*?)^  In \[It\] at:", report, re.MULTILINE | re.DOTALL)
    if len(messages) != 1:
        raise ValueError("Expected one error message from the failed [It] test")
    return title, messages[0]


def validate_signature(signature):
    if (not isinstance(signature, str) or not 12 <= len(signature.strip()) <= 300
            or any(ord(char) < 32 for char in signature)):
        raise ValueError("a single-line error signature of 12-300 characters is required")
    if (re.match(r"\s*\[(?:FAIL|FAILED|PANICKED|TIMEDOUT|ABORTED)\]", signature)
            or signature.strip() == "Operator upgrade with existing instances"
            or re.match(r"\s*(?:SUCCESS!|Summarizing|Ran \d+ of|Timed out after)", signature)):
        raise ValueError("suite/status headings are not error signatures")


def reproduced_spec(signature, report, title):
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
    containers = spec.get("ContainerHierarchyTexts")
    if (not isinstance(containers, list) or not containers or not all(isinstance(c, str) for c in containers)
            or signature not in spec.get("Failure", {}).get("Message", "")
            or not isinstance(leaf, str) or len(leaf.strip()) < 12
            or " ".join([*containers, "[It]", leaf]) != title):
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
        parser.add_argument("result", nargs="?")
        parser.add_argument("--preflight-log")
        parser.add_argument("--baseline")
        parser.add_argument("--original-log")
        parser.add_argument("--candidate")
        parser.add_argument("--patch")
        parser.add_argument("--repo")
        args = parser.parse_args()
        if args.patch:
            if not args.repo or args.result or args.preflight_log or args.baseline or args.original_log or args.candidate:
                parser.error("--patch requires --repo and cannot be combined with failure evidence")
            validate_patch(args.patch, args.repo)
            print("Candidate changes only existing operator Go files and applies cleanly")
            sys.exit(0)
        if args.preflight_log:
            if args.result or args.baseline or args.original_log or args.candidate:
                parser.error("--preflight-log cannot be combined with result validation")
            try:
                original_failure(Path(args.preflight_log).read_text(encoding="utf-8"))
            except ValueError as exc:
                print(f"{exc}. Hand off for human triage.")
                sys.exit(2)
            print("Original E2E job has one identifiable failed spec")
            sys.exit(0)
        if not args.result or not args.original_log or (args.candidate and not args.baseline):
            parser.error("result and --original-log are required; --candidate requires --baseline")
        signature = json.loads(Path(args.result).read_text(encoding="utf-8"))["failure_signature"]
        validate_signature(signature)
        title, message = original_failure(Path(args.original_log).read_text(encoding="utf-8"))
        if signature not in message:
            raise ValueError("signature missing from the original failure message")
        if args.baseline:
            spec = reproduced_spec(signature, json.loads(Path(args.baseline).read_text()), title)
            if args.candidate:
                check_candidate(spec, json.loads(Path(args.candidate).read_text()))
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"Failure evidence rejected: {exc}", file=sys.stderr)
        sys.exit(1)
