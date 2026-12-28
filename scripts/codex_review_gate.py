"""Publish a trusted exact-head commit status from base-branch code only."""
import json
import os
import re
import subprocess
import time

BOT = 199175422  # chatgpt-codex-connector[bot]
HEADER = '<!-- codex-pull-request-review-summary -->'
PREFIX = '<!-- codex-review-state:v1 '


def status(comments, sha):
    summaries = []
    for comment in comments:
        user = comment.get('user') or {}
        if user.get('id') != BOT or user.get('type') != 'Bot':
            continue
        lines = (comment.get('body') or '').splitlines()
        if not lines or lines[0] != HEADER:
            continue
        if len(lines) < 2 or not lines[1].startswith(PREFIX) or not lines[1].endswith(' -->'):
            return 'blocked'
        try:
            state = json.loads(lines[1][len(PREFIX):-4])['code_review']
        except (KeyError, ValueError, TypeError):
            return 'blocked'
        if not isinstance(state, dict):
            return 'blocked'
        if state.get('commit_sha') == sha:
            summaries.append(state)
    if not summaries:
        return 'waiting'
    if len(summaries) != 1:
        return 'blocked'
    review, = summaries
    if review.get('status') in ('failed', 'cancelled', 'canceled', 'error'):
        return 'blocked'
    if review.get('status') != 'completed':
        return 'waiting'
    return 'passed' if (review.get('has_unresolved_findings') is False
                        and review.get('has_any_findings') is False) else 'blocked'


def wait(repo, number, sha, attempts=60):
    endpoint = f'repos/{repo}/issues/{number}/comments?per_page=100'
    print(f'Waiting for Codex on PR #{number}, revision {sha}', flush=True)
    for _ in range(attempts):
        try:
            pages = api_pages(endpoint)
            result = status((item for page in pages for item in page), sha)
        except (OSError, subprocess.SubprocessError, ValueError):
            print('Unable to read review, retrying.', flush=True)
        else:
            if result == 'passed':
                print('Codex review completed without unresolved findings.')
                return 0
            if result == 'blocked':
                print('::error::Check Codex findings, review status and summary format.')
                return 1
        time.sleep(15)
    print('::error::No completed Codex review for this revision. Request @codex review on the PR.')
    return 1


CONTEXT = 'Codex review (trusted)'
EXPECTED_CI = {
    '.github/workflows/pr.yml': ('Verify pull request', {'Site build and scripts'}),
}



def api_json(endpoint):
    return json.loads(subprocess.check_output(['gh', 'api', endpoint], timeout=30))


def decode_pages(raw):
    # gh versions without --slurp emit successive JSON documents.
    decoder = json.JSONDecoder()
    documents = []
    remaining = raw.lstrip()
    while remaining:
        item, end = decoder.raw_decode(remaining)
        documents.append(item)
        remaining = remaining[end:].lstrip()
    return documents


def api_pages(endpoint):
    return decode_pages(subprocess.check_output(
        ['gh', 'api', '--paginate', endpoint], timeout=30).decode('utf-8'))


def association(run, repo, number, sha, base):
    expected = EXPECTED_CI.get(run.get('path'))
    if (expected is None or run.get('name') != expected[0]
            or run.get('event') != 'pull_request' or run.get('head_sha') != sha
            or (run.get('head_repository') or {}).get('full_name', '').lower() != repo.lower()):
        return False
    matches = [p for p in (run.get('pull_requests') or [])
               if p.get('number') == number
               and p.get('head', {}).get('sha') == sha
               and p.get('base', {}).get('sha') == base
               and p.get('base', {}).get('ref') == 'main'
               and (p.get('base', {}).get('repo') or {}).get('url', '').lower()
                   == f'https://api.github.com/repos/{repo}'.lower()]
    return len(matches) == 1


def ci_passed(repo, number, sha, base):
    # Check all required workflows on this exact PR head/base, including the
    # latest rerun and every expected job (workflow success can mask skips).
    for path, (_, expected_jobs) in EXPECTED_CI.items():
        filename = path.rsplit('/', 1)[1]
        endpoint = (f'repos/{repo}/actions/workflows/{filename}/runs'
                    f'?event=pull_request&head_sha={sha}&per_page=100')
        runs = [r for page in api_pages(endpoint) for r in page['workflow_runs']
                if association(r, repo, number, sha, base)]
        if not runs:
            return False
        run = max(runs, key=lambda r: (r['id'], r.get('run_attempt', 0)))
        if run.get('status') != 'completed' or run.get('conclusion') != 'success':
            return False
        jobs = [j for page in api_pages(
            f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100")
                for j in page['jobs']]
        for name in expected_jobs:
            matching = [j for j in jobs if j.get('name') == name]
            if len(matching) != 1 or matching[0].get('status') != 'completed'                     or matching[0].get('conclusion') != 'success':
                return False
    return True


def current_head(repo, number, sha, base):
    pr = api_json(f'repos/{repo}/pulls/{number}')
    return (pr['state'] == 'open'
            and pr['head']['sha'] == sha
            and pr['base']['sha'] == base
            and pr['base']['ref'] == 'main')


def publish(repo, sha, state, description):
    payload = {'state': state, 'context': CONTEXT, 'description': description}
    server = os.getenv('GITHUB_SERVER_URL')
    run = os.getenv('GITHUB_RUN_ID')
    if server and run:
        payload['target_url'] = f'{server}/{repo}/actions/runs/{run}'
    subprocess.run(
        ['gh', 'api', '--method', 'POST', f'repos/{repo}/statuses/{sha}', '--input', '-'],
        input=json.dumps(payload), text=True, check=True, timeout=30)


def verify(repo, number, sha, base):
    # Revisions come from authenticated GitHub API data, never PR files.
    if not all(re.fullmatch(r'[0-9a-f]{40}', value) for value in (sha, base)):
        raise ValueError('Invalid event revision')
    if not current_head(repo, number, sha, base):
        return 1
    publish(repo, sha, 'pending', 'Waiting for clean Codex review')
    try:
        if not ci_passed(repo, number, sha, base):
            publish(repo, sha, 'failure', 'Required exact-head CI did not pass')
            return 1
        if wait(repo, number, sha) != 0:
            publish(repo, sha, 'failure', 'Codex review did not pass')
            return 1
        # The PR may have changed while polling; never report success for a
        # stale revision or outdated trusted base.
        if not current_head(repo, number, sha, base):
            publish(repo, sha, 'failure', 'PR head or base changed')
            return 1
        if not ci_passed(repo, number, sha, base):
            publish(repo, sha, 'failure', 'Required exact-head CI changed')
            return 1
        publish(repo, sha, 'success', 'Clean Codex review and exact-head CI')
        return 0
    except Exception:
        publish(repo, sha, 'failure', 'Unable to verify Codex review')
        raise


def verify_summary_change(repo, number, base):
    # issue_comment runs the installed main workflow; resolve the current PR
    # directly from GitHub rather than using a SHA in the comment.
    pr = api_json(f'repos/{repo}/pulls/{number}')
    if pr['state'] != 'open' or pr['base']['ref'] != 'main' or pr['base']['sha'] != base:
        return 1
    return verify(repo, number, pr['head']['sha'], base)


def verify_ci_completion(repo, run_id, base):
    # workflow_run is the privileged default-branch workflow. Re-read the
    # run, never accept an artifact or a PR-supplied run/commit mapping.
    run = api_json(f'repos/{repo}/actions/runs/{run_id}')
    prs = run.get('pull_requests') or []
    if run.get('status') != 'completed' or len(prs) != 1:
        return 1
    pr = prs[0]
    number, sha = pr['number'], run.get('head_sha')
    if not association(run, repo, number, sha, base):
        return 1
    return verify(repo, number, sha, base)


if __name__ == '__main__':
    repo, base = os.environ['GITHUB_REPOSITORY'], os.environ['PR_BASE']
    if os.environ.get('GITHUB_EVENT_NAME') == 'issue_comment':
        raise SystemExit(verify_summary_change(repo, int(os.environ['PR_NUMBER']), base))
    if os.environ.get('GITHUB_EVENT_NAME') == 'workflow_run':
        raise SystemExit(verify_ci_completion(repo, int(os.environ['CI_RUN_ID']), base))
    raise SystemExit('Unsupported event')
