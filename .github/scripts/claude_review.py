#!/usr/bin/env python3
"""DeepSeek-powered PR reviewer — posts a review comment and approves/requests-changes."""

import os
import sys
import json
import textwrap
import urllib.request
import urllib.error

DEEPSEEK_API_KEY = os.environ["DEEPSEEK_API_KEY"]
GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]
GITHUB_REPOSITORY = os.environ["GITHUB_REPOSITORY"]
PR_NUMBER = os.environ["PR_NUMBER"]
PR_DIFF = os.environ.get("PR_DIFF", "")
PR_TITLE = os.environ.get("PR_TITLE", "")
PR_BODY = os.environ.get("PR_BODY", "")

DEEPSEEK_API_URL = "https://api.deepseek.com/v1/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"


def call_deepseek(prompt: str) -> str:
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "max_tokens": 2048,
        "messages": [{"role": "user", "content": prompt}],
    }).encode()

    req = urllib.request.Request(
        DEEPSEEK_API_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req) as res:
        return json.loads(res.read())["choices"][0]["message"]["content"]


def gh_api(method: str, path: str, body: dict | None = None):
    url = f"https://api.github.com{path}"
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as e:
        print(f"GitHub API error {e.code}: {e.read().decode()}", file=sys.stderr)
        raise


def main():
    if not PR_DIFF.strip():
        print("No diff to review.")
        return

    prompt = textwrap.dedent(f"""
        You are a thorough but constructive code reviewer. Review the following Pull Request.

        ## PR Title
        {PR_TITLE}

        ## PR Description
        {PR_BODY or "(no description)"}

        ## Diff
        ```diff
        {PR_DIFF[:12000]}
        ```

        Provide a structured review with these sections:
        1. **Summary** — what this PR does in 1-2 sentences
        2. **Strengths** — good things about this change
        3. **Issues** — bugs, security concerns, or logic errors (label each: CRITICAL / MAJOR / MINOR)
        4. **Suggestions** — style, readability, or optional improvements
        5. **Verdict** — one of: APPROVE / REQUEST_CHANGES / COMMENT
           - APPROVE: no issues or only MINOR suggestions
           - REQUEST_CHANGES: has CRITICAL or MAJOR issues
           - COMMENT: neutral observations only

        End your response with exactly one line:
        VERDICT: <APPROVE|REQUEST_CHANGES|COMMENT>
    """).strip()

    print("Calling DeepSeek for review...")
    review_text = call_deepseek(prompt)
    print(review_text)

    # Parse verdict
    verdict = "COMMENT"
    for line in reversed(review_text.splitlines()):
        if line.startswith("VERDICT:"):
            verdict = line.split(":", 1)[1].strip()
            break

    event_map = {
        "APPROVE": "APPROVE",
        "REQUEST_CHANGES": "REQUEST_CHANGES",
        "COMMENT": "COMMENT",
    }
    github_event = event_map.get(verdict, "COMMENT")

    body = f"## DeepSeek AI Review\n\n{review_text}\n\n---\n*Reviewed by [DeepSeek](https://deepseek.com) · `{DEEPSEEK_MODEL}`*"

    print(f"\nPosting review with event: {github_event}")
    gh_api(
        "POST",
        f"/repos/{GITHUB_REPOSITORY}/pulls/{PR_NUMBER}/reviews",
        {"body": body, "event": github_event},
    )
    print("Review posted successfully.")

    if github_event == "REQUEST_CHANGES":
        sys.exit(1)


if __name__ == "__main__":
    main()
