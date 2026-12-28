#!/usr/bin/env python3
"""Retain validation diagnostics with common credential forms removed."""

import os
import re
import sys
from pathlib import Path


def sanitize(text):
    text = re.sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
                  "[REDACTED PRIVATE KEY]", text, flags=re.DOTALL)
    text = re.sub(r"(?i)\b(?:Bearer|Basic)\s+[^\s\"'\\,;]+", "[REDACTED AUTH]", text)
    text = re.sub(r"\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|ATATT[A-Za-z0-9_-]+|AKIA[A-Z0-9]{16})\b",
                  "[REDACTED TOKEN]", text)
    text = re.sub(r"(?i)([\w-]*(?:token|password|secret|api[_-]?key)[\w-]*[\"']?\s*[:=]\s*)"
                  r"(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)", r"\1[REDACTED]", text)
    text = re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1[REDACTED]@", text)
    return text


def collect(source, destination):
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("upgrade-baseline.log", "upgrade-candidate.log", "upgrade-baseline.json", "upgrade-candidate.json"):
        path = source / name
        if path.is_file() and not path.is_symlink():
            output = destination / name
            output.write_text(sanitize(path.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
            os.chmod(output, 0o600)


if __name__ == "__main__":
    collect(Path(sys.argv[1]), Path(sys.argv[2]))
