#!/usr/bin/env python3
"""Search Jira without copying potentially private issue data into public CI logs."""

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request


JQL = 'project in (RHDHBUGS, RHIDP) AND text ~ "operator" AND text ~ "upgrade" ORDER BY updated DESC'
KEY = re.compile(r"^(?:RHDHBUGS|RHIDP)-[1-9][0-9]*$")


def search(token, email, opener=urllib.request.urlopen):
    if not token:
        return {"status": "unavailable", "reason": "Jira credentials not configured"}
    credential = ("Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
                  if email else "Bearer " + token)
    request = urllib.request.Request(
        "https://redhat.atlassian.net/rest/api/3/search/jql",
        data=json.dumps({"jql": JQL, "maxResults": 1, "fields": ["id"]}).encode(),
        headers={"Authorization": credential, "Accept": "application/json",
                 "Content-Type": "application/json"}, method="POST")
    try:
        with opener(request, timeout=20) as response:
            body = json.load(response)
        if not isinstance(body.get("issues"), list):
            raise ValueError("missing issues")
        return {"status": "candidates_found" if body["issues"] else "no_candidates",
                "reason": "Broad keyword search only; a human must check relevance."}
    except (OSError, ValueError, urllib.error.URLError):
        return {"status": "unavailable", "reason": "Jira search failed"}


def public_candidates(opener=urllib.request.urlopen):
    """Only anonymous results may leave this runner; authenticated data stays private."""
    request = urllib.request.Request(
        "https://redhat.atlassian.net/rest/api/3/search/jql",
        data=json.dumps({"jql": JQL, "maxResults": 20, "fields": ["summary"]}).encode(),
        headers={"Accept": "application/json", "Content-Type": "application/json"}, method="POST")
    try:
        with opener(request, timeout=20) as response:
            issues = json.load(response)["issues"]
        if not isinstance(issues, list):
            raise ValueError("invalid issue list")
        result = []
        for issue in issues:
            if not isinstance(issue, dict) or not isinstance(issue.get("fields"), dict):
                continue
            key = issue.get("key")
            summary = issue["fields"].get("summary")
            if (isinstance(key, str) and KEY.fullmatch(key) and isinstance(summary, str)
                    and 1 <= len(summary.strip()) <= 300 and not any(ord(c) < 32 for c in summary)):
                result.append({"key": key, "summary": summary})
        return result
    except (OSError, KeyError, ValueError, TypeError, urllib.error.URLError):
        return []


if __name__ == "__main__":
    result = search(os.environ.get("FULLSEND_JIRA_TOKEN", ""),
                    os.environ.get("FULLSEND_JIRA_EMAIL", ""))
    # Anonymous results are public. Do not copy authenticated issue data here.
    result["public_candidates"] = public_candidates()
    path = sys.argv[1]
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(result, stream)
    os.chmod(path, 0o600)
