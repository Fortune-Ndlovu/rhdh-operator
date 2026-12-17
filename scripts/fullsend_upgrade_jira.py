#!/usr/bin/env python3
"""Search Jira without copying potentially private issue data into public CI logs."""

import base64
import json
import os
import sys
import urllib.error
import urllib.request


JQL = 'project in (RHDHBUGS, RHIDP) AND text ~ "operator" AND text ~ "upgrade" ORDER BY updated DESC'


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


if __name__ == "__main__":
    result = search(os.environ.get("FULLSEND_JIRA_TOKEN", ""),
                    os.environ.get("FULLSEND_JIRA_EMAIL", ""))
    # The file contains only the coarse result, never credentials or Jira issue data.
    path = sys.argv[1]
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(result, stream)
    os.chmod(path, 0o600)
