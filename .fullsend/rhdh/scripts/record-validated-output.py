#!/usr/bin/env python3
"""Record the runner's selected output before later workflow steps extract it."""

import json
import os
import re
import sys
from pathlib import Path


def main():
    # Fullsend runs trusted post-scripts in the run directory. This variable is
    # set by its validation loop, not supplied by the sandbox's agent output.
    run = Path.cwd().resolve()
    selected = Path(os.environ["FULLSEND_VALIDATED_ITERATION_DIR"])
    if not selected.is_absolute():
        raise ValueError("validated output must be an absolute runner path")
    relative = selected.relative_to(run).as_posix()
    if not re.fullmatch(r"iteration-[1-9][0-9]*/output", relative):
        raise ValueError("validated output is outside an iteration output directory")
    result = selected / "agent-result.json"
    if (selected.parent.is_symlink() or selected.is_symlink()
            or result.is_symlink() or not result.is_file()):
        raise ValueError("validated diagnosis is not a regular output file")
    # Never replace an existing record, including one supplied as a symlink.
    with (run / "validated-output.json").open("x", encoding="utf-8") as stream:
        json.dump({"output": relative}, stream)
        stream.write("\n")
    print("Recorded Fullsend's validated output")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError) as exc:
        print(f"Validated output not recorded: {exc}", file=sys.stderr)
        sys.exit(1)
