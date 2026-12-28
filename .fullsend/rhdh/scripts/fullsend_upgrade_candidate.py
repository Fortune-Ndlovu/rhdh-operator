#!/usr/bin/env python3
"""Extract and constrain a Fullsend candidate before running it or publishing it."""

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path


HEADER = re.compile(r"^diff --git a/([A-Za-z0-9_./-]+) b/([A-Za-z0-9_./-]+)$")
ALLOWED = ("internal/controller/", "pkg/")
FORBIDDEN = re.compile(r"^(?:new file mode |deleted file mode |old mode |new mode |"
                       r"similarity index |rename from |rename to |copy from |copy to |"
                       r"GIT binary patch|Binary files )")
DISABLED_TEST = re.compile(r"^\+(?!\+).*\b(?:Skip|FIt|FDescribe|PIt|PDescribe)\s*\(")
REMOVED_TEST = re.compile(r"^-(?!-).*\b(?:It|Describe|When|Context)\s*\(")


def check_patch(text, repo):
    if not isinstance(text, str) or not text or len(text.encode("utf-8")) > 1024 * 1024:
        raise ValueError("patch is empty or too large")
    root = Path(repo).resolve()
    paths = set()
    for line in text.splitlines():
        if FORBIDDEN.match(line) or DISABLED_TEST.match(line) or REMOVED_TEST.match(line):
            raise ValueError("patch changes file types or disables/removes tests")
        if line.startswith("diff --git "):
            match = HEADER.fullmatch(line)
            if not match or match.group(1) != match.group(2):
                raise ValueError("invalid or renamed patch path")
            path = match.group(1)
            parts = Path(path).parts
            if (not path.startswith(ALLOWED) or not path.endswith(".go") or path.endswith("_test.go")
                    or any(part in (".", "..") for part in parts) or path in paths):
                raise ValueError("patch path is outside the allowed scope")
            candidate = root / path
            if (not candidate.is_file() or candidate.is_symlink()
                    or not candidate.resolve().is_relative_to(root)
                    or any(parent.is_symlink() for parent in candidate.parents if parent != root)):
                raise ValueError("patch path is not an existing regular file")
            paths.add(path)
    if not paths:
        raise ValueError("patch contains no allowed files")
    return sorted(paths)


def find_candidate(artifact):
    # The composite action's output base contains one Fullsend run directory.
    runs = [path for path in Path(artifact).iterdir() if path.is_dir() and not path.is_symlink()]
    if len(runs) != 1:
        raise ValueError("expected exactly one Fullsend run directory")
    selection = runs[0] / "validated-output.json"
    if not selection.is_file() or selection.is_symlink():
        raise ValueError("Fullsend did not record its validated output")
    record = json.loads(selection.read_text(encoding="utf-8"))
    if (not isinstance(record, dict) or set(record) != {"output"}
            or not isinstance(record["output"], str)
            or not re.fullmatch(r"iteration-[1-9][0-9]*/output", record["output"])):
        raise ValueError("invalid validated output record")
    output = runs[0] / record["output"]
    result_path = output / "agent-result.json"
    if (output.parent.is_symlink() or output.is_symlink()
            or result_path.is_symlink() or not result_path.is_file()):
        raise ValueError("validated diagnosis is not a regular output file")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError("diagnosis must be a JSON object")
    if result.get("classification") != "operator_regression":
        return None, result
    patch = result_path.parent / "candidate.patch"
    if not patch.is_file() or patch.is_symlink():
        return None, result
    return patch, result


def check_git_paths(repo, patch, allowed_paths):
    output = subprocess.check_output(["git", "-C", repo, "apply", "--numstat", "-z", "--", patch])
    entries = output.split(b"\0")
    if entries[-1] != b"":
        raise ValueError("invalid git numstat output")
    parsed = []
    for entry in entries[:-1]:
        fields = entry.decode("utf-8").split("\t", 2)
        if len(fields) != 3 or not fields[0].isdigit() or not fields[1].isdigit() or not fields[2]:
            raise ValueError("binary, renamed, or invalid patch entry")
        parsed.append(fields[2])
    if sorted(parsed) != allowed_paths:
        raise ValueError("patch contains paths not present in its validated headers")


def check_result(result, jira):
    validator_path = Path(__file__).resolve().with_name("validate-operator-upgrade.py")
    spec = importlib.util.spec_from_file_location("upgrade_result_validator", validator_path)
    validator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validator)
    validator.validate(result)
    if result["jira_status"] != jira.get("status"):
        raise ValueError("Jira status differs from the runner's search result")
    public_keys = {issue["key"] for issue in jira.get("public_candidates", [])}
    if not set(result["related_jira"]).issubset(public_keys):
        raise ValueError("a related Jira issue was not found by anonymous search")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["extract", "check"])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--artifact")
    parser.add_argument("--patch", required=True)
    parser.add_argument("--result")
    parser.add_argument("--jira")
    args = parser.parse_args()
    if args.operation == "extract":
        if not args.artifact or not args.result or not args.jira:
            raise ValueError("extract requires --artifact, --result and --jira")
        source, result = find_candidate(args.artifact)
        check_result(result, json.loads(Path(args.jira).read_text(encoding="utf-8")))
        if source is None:
            print("No eligible patch; hand off the diagnosis")
            return 2
        patch_text = source.read_text(encoding="utf-8")
        paths = check_patch(patch_text, args.repo)
        shutil.copyfile(source, args.patch)
        Path(args.result).write_text(json.dumps(result), encoding="utf-8")
    else:
        paths = check_patch(Path(args.patch).read_text(encoding="utf-8"), args.repo)
    check_git_paths(args.repo, args.patch, paths)
    subprocess.run(["git", "-C", args.repo, "apply", "--check", "--", args.patch], check=True)
    print("Candidate patch is in scope and applies cleanly")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"Candidate rejected: {exc}", file=sys.stderr)
        sys.exit(1)
