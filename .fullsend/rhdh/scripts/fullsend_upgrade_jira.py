#!/usr/bin/env python3
"""Jira helpers for the nightly operator failure pilot."""

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request


SEARCH_URL = "https://redhat.atlassian.net/rest/api/3/search/jql"
ISSUE_URL = "https://redhat.atlassian.net/rest/api/3/issue"
VERSIONS_URL = "https://redhat.atlassian.net/rest/api/3/project/RHDHBUGS/versions"
KEY = re.compile(r"^(?:RHDHBUGS|RHIDP)-[1-9][0-9]*$")


def _request(url, payload=None, headers=None, method=None, opener=urllib.request.urlopen):
    encoded = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        url,
        data=encoded,
        headers=headers or {},
        method=method or ("POST" if encoded is not None else "GET"),
    )
    with opener(request, timeout=20) as response:
        return json.load(response)


def _auth_headers(token, email):
    credential = (
        "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        if email else "Bearer " + token
    )
    return {
        "Authorization": credential,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def _query_text(value):
    cleaned = re.sub(r"[^A-Za-z0-9._=-]+", " ", str(value)).strip()
    return " ".join(cleaned.split())[:120]


def _fingerprint(context):
    required = ["repository", "suite", "from_branch", "to_branch", "failure_signature"]
    if any(not isinstance(context.get(field), str) or not context[field].strip() for field in required):
        raise ValueError("missing Jira context field")
    source = "|".join(context[field].strip() for field in required)
    digest = hashlib.sha256(source.encode()).hexdigest()[:20]
    return f"FULLSEND_FINGERPRINT={digest}"


def _search_query(context):
    suite = "upgrade" if context.get("suite") == "upgrade" else "nightly"
    branch_pair = f"{_query_text(context.get('from_branch', ''))} => {_query_text(context.get('to_branch', ''))}"
    return (
        "project in (RHDHBUGS, RHIDP) "
        "AND statusCategory != Done "
        f'AND text ~ "operator" AND text ~ "{suite}" AND text ~ "{_query_text(branch_pair)}" '
        "ORDER BY updated DESC"
    )


def search(token, email, opener=urllib.request.urlopen, context=None):
    if not token:
        return {"status": "unavailable", "reason": "Jira credentials not configured"}
    query = _search_query(context or {})
    try:
        body = _request(
            SEARCH_URL,
            {"jql": query, "maxResults": 1, "fields": ["id"]},
            _auth_headers(token, email),
            "POST",
            opener,
        )
        if not isinstance(body.get("issues"), list):
            raise ValueError("missing issues")
        return {
            "status": "candidates_found" if body["issues"] else "no_candidates",
            "reason": "Keyword search only; a human must check relevance.",
        }
    except (OSError, ValueError, urllib.error.URLError):
        return {"status": "unavailable", "reason": "Jira search failed"}


def public_candidates(opener=urllib.request.urlopen, context=None):
    """Only anonymous results may leave this runner; authenticated data stays private."""
    query = _search_query(context or {})
    try:
        issues = _request(
            SEARCH_URL,
            {"jql": query, "maxResults": 20, "fields": ["summary"]},
            {"Accept": "application/json", "Content-Type": "application/json"},
            "POST",
            opener,
        )["issues"]
        if not isinstance(issues, list):
            raise ValueError("invalid issue list")
        result = []
        for issue in issues:
            if not isinstance(issue, dict) or not isinstance(issue.get("fields"), dict):
                continue
            key = issue.get("key")
            summary = issue["fields"].get("summary")
            if (
                isinstance(key, str) and KEY.fullmatch(key) and isinstance(summary, str)
                and 1 <= len(summary.strip()) <= 300
                and not any(ord(char) < 32 for char in summary)
            ):
                result.append({"key": key, "summary": summary})
        return result
    except (OSError, KeyError, ValueError, TypeError, urllib.error.URLError):
        return []


def _context_lines(context):
    source, target = context["from_branch"], context["to_branch"]
    upgrade = context["suite"] == "upgrade"
    return [
        f"Repository: {context['repository']}",
        "Workflow: Nightly checks" + (" (Upgrade)" if upgrade else ""),
        f"Job: E2E Upgrade: {source} => {target}" if upgrade else f"Job: Nightly Tests on {target}",
        f"Step: Run E2E tests (RHDH Operator Upgrade path: {source} => {target})" if upgrade else "Step: Run E2E tests",
        f"Branch pair: {source} => {target}",
        f"Failure signature: {context['failure_signature']}",
    ]


def _description_lines(value):
    if isinstance(value, str):
        return value.splitlines()
    if not isinstance(value, dict):
        return []
    if value.get("type") == "paragraph":
        return ["".join(item.get("text", "") for item in value.get("content", []) if isinstance(item, dict))]
    return [line for item in value.get("content", []) for line in _description_lines(item)]


def _fingerprint_label(marker):
    return "fullsend-fingerprint-" + marker.split("=", 1)[1]


def _first_existing_issue(token, email, marker, context, opener=urllib.request.urlopen):
    prefix = "project in (RHDHBUGS, RHIDP) AND statusCategory != Done "
    queries = [prefix + f'AND labels = "{_fingerprint_label(marker)}"',
               prefix + f'AND text ~ "{marker}"']
    signature = _query_text(context.get("failure_signature", ""))
    if signature:
        branch_pair = _query_text(f"{context.get('from_branch', '')} => {context.get('to_branch', '')}")
        queries.append(
            prefix +
            f'AND text ~ "{_query_text(context.get("suite", ""))}" '
            f'AND text ~ "{branch_pair}" '
            f'AND text ~ "{signature}" ORDER BY updated DESC'
        )

    required = set(_context_lines(context))
    for jql in queries:
        matches, candidates, page_token, seen_tokens = set(), False, None, set()
        for _ in range(10):
            payload = {"jql": jql, "maxResults": 50, "fields": ["summary", "description", "labels"]}
            if page_token:
                payload["nextPageToken"] = page_token
            body = _request(SEARCH_URL, payload, _auth_headers(token, email), "POST", opener)
            issues = body.get("issues")
            if not isinstance(issues, list):
                raise ValueError("invalid Jira candidate response")
            candidates = candidates or bool(issues)
            for issue in issues:
                fields = issue.get("fields", {})
                key = issue.get("key", "")
                lines = set(_description_lines(fields.get("description")))
                if isinstance(key, str) and KEY.fullmatch(key) and required.issubset(lines):
                    matches.add(key)
            page_token = body.get("nextPageToken")
            if not page_token:
                if body.get("isLast") is False or len(issues) >= 50:
                    raise ValueError("incomplete Jira candidate response")
                break
            if page_token in seen_tokens:
                raise ValueError("repeated Jira page token")
            seen_tokens.add(page_token)
        else:
            raise ValueError("too many Jira candidates; human review required")
        if len(matches) == 1:
            return matches.pop()
        if matches or candidates:
            raise ValueError("Jira candidates need human verification")
    return None


def _choose_affects_version(token, email, context, opener=urllib.request.urlopen):
    preferred = os.environ.get("FULLSEND_RHDHBUGS_AFFECTS_VERSION", "").strip()
    versions = _request(VERSIONS_URL, None, _auth_headers(token, email), "GET", opener)
    if not isinstance(versions, list):
        return None
    active = [item for item in versions if isinstance(item, dict) and not item.get("released") and not item.get("archived")]
    if not active:
        return None
    if preferred:
        for item in active:
            if str(item.get("name", "")).strip().lower() == preferred.lower() and str(item.get("id", "")).isdigit():
                return item["id"]
    branch = context.get("to_branch", "")
    match = re.fullmatch(r"release-(\d+\.\d+)", branch)
    if match:
        prefix = match.group(1)
        for item in active:
            name = str(item.get("name", ""))
            if name.startswith(prefix + ".") and str(item.get("id", "")).isdigit():
                return item["id"]
    for item in active:
        if str(item.get("id", "")).isdigit():
            return item["id"]
    return None


def _adf_description(lines):
    content = []
    for line in lines:
        if not line.strip():
            continue
        content.append({
            "type": "paragraph",
            "content": [{"type": "text", "text": line[:1000]}],
        })
    return {"type": "doc", "version": 1, "content": content}


def _create_bug(token, email, context, marker, opener=urllib.request.urlopen):
    suite_label = "Nightly checks (Upgrade)" if context["suite"] == "upgrade" else "Nightly checks"
    summary = f"{suite_label} failure: {context['from_branch']} => {context['to_branch']}"
    run_url = context.get("run_url", "")
    job_url = context.get("job_url", "")
    description = _adf_description([
        "Automated Fullsend pilot report for nightly operator failure.",
        *_context_lines(context),
        f"Failed run: {run_url}",
        f"Failed job: {job_url}",
        marker,
    ])
    fields = {
        "project": {"key": "RHDHBUGS"},
        "issuetype": {"name": "Bug"},
        "summary": summary[:255],
        "description": description,
        "labels": ["fullsend-nightly-upgrade", _fingerprint_label(marker)],
    }
    version_id = _choose_affects_version(token, email, context, opener)
    if version_id:
        fields["versions"] = [{"id": str(version_id)}]
    created = _request(
        ISSUE_URL,
        {"fields": fields},
        _auth_headers(token, email),
        "POST",
        opener,
    )
    key = created.get("key")
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueError("Jira create did not return a valid issue key")
    return key


def ensure_issue(token, email, context, opener=urllib.request.urlopen):
    if not token:
        return {"status": "unavailable", "reason": "Jira credentials not configured"}
    try:
        marker = _fingerprint(context)
        key = context.get("existing_issue_key")
        if key:
            if not isinstance(key, str) or not KEY.fullmatch(key):
                raise ValueError("invalid existing issue association")
            issue = _request(f"{ISSUE_URL}/{key}?fields=description,status", headers=_auth_headers(token, email),
                             method="GET", opener=opener)
            fields = issue.get("fields", {})
            if (not set(_context_lines(context)).issubset(set(_description_lines(fields.get("description"))))
                    or fields.get("status", {}).get("statusCategory", {}).get("key") not in {"new", "indeterminate"}):
                raise ValueError("existing issue no longer matches an open failure")
        else:
            key = _first_existing_issue(token, email, marker, context, opener)
        status = "existing" if key else "created"
        if not key:
            key = _create_bug(token, email, context, marker, opener)
        # Even an authenticated match must be public before its identity leaves
        # the trusted runner. Do not disclose response URLs or private keys.
        public = _request(f"{ISSUE_URL}/{key}?fields=key", headers={"Accept": "application/json"},
                          method="GET", opener=opener)
        if public.get("key") != key:
            raise ValueError("issue is not anonymously visible")
        return {"status": status, "issue_key": key, "marker": marker}
    except (OSError, ValueError, KeyError, TypeError, urllib.error.HTTPError, urllib.error.URLError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
        return {"status": "unavailable", "reason": "Jira lookup, matching, creation or public visibility check failed; maintainer review required"}


def _load_context_from_env():
    return {
        "repository": os.environ.get("GITHUB_REPOSITORY", ""),
        "suite": os.environ.get("FAILURE_SUITE", "upgrade"),
        "from_branch": os.environ.get("UPGRADE_FROM_BRANCH", ""),
        "to_branch": os.environ.get("UPGRADE_TO_BRANCH", ""),
        "failure_signature": "nightly operator failure",
    }


def _search_command(output_path):
    context = _load_context_from_env()
    result = search(os.environ.get("FULLSEND_JIRA_TOKEN", ""), os.environ.get("FULLSEND_JIRA_EMAIL", ""), context=context)
    # Anonymous results are public. Do not copy authenticated issue data here.
    result["public_candidates"] = public_candidates(context=context)
    with open(output_path, "w", encoding="utf-8") as stream:
        json.dump(result, stream)
    os.chmod(output_path, 0o600)


def _ensure_command(context_path, output_path):
    with open(context_path, encoding="utf-8") as stream:
        context = json.load(stream)
    result = ensure_issue(os.environ.get("FULLSEND_JIRA_TOKEN", ""),
                          os.environ.get("FULLSEND_JIRA_EMAIL", ""),
                          context)
    with open(output_path, "w", encoding="utf-8") as stream:
        json.dump(result, stream)
    os.chmod(output_path, 0o600)
    return 0 if result.get("status") in {"existing", "created"} else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["search", "ensure"])
    parser.add_argument("output_path")
    parser.add_argument("--context")
    args = parser.parse_args()
    if args.operation == "search":
        _search_command(args.output_path)
    else:
        if not args.context:
            raise ValueError("ensure requires --context")
        sys.exit(_ensure_command(args.context, args.output_path))
