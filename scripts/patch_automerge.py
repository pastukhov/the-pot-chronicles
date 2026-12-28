"""Trusted, opt-in patch-only Dependabot policy. Never executes PR content."""
import base64
import json
import os
import re
import subprocess
import time
from urllib.parse import quote

import codex_review_gate as gate

BOT_ID = 49699333
MANIFEST = 'scripts/requirements.txt'
DEPLOY_PATH = '.github/workflows/hugo.yml'
DEPLOY_NAME = 'Deploy Hugo site to Pages'
DEPLOY_JOBS = {'build', 'deploy'}
REQUIRED = {'Site build and scripts', gate.CONTEXT}
REVIEW_PATH = '.github/workflows/codex-review.yml'
REVIEW_NAME = 'Trusted Codex review'
SHA_PATTERN = r'[0-9a-f]{40}'
VERSION_PATTERN = r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'


def canonical(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def is_sha(value):
    return isinstance(value, str) and re.fullmatch(SHA_PATTERN, value) is not None


def bot_identity(user):
    return ((user or {}).get('id') == BOT_ID
            and user.get('login') == 'dependabot[bot]'
            and user.get('type') == 'Bot')


def signed_dependency(commit, sha):
    """Read only the GitHub-verified commit's own metadata, not PR body."""
    if commit.get('sha') != sha:
        return None
    author = commit.get('author') or {}
    if author.get('id') != BOT_ID or author.get('login') != 'dependabot[bot]':
        return None
    verification = (commit.get('commit') or {}).get('verification') or {}
    if verification.get('verified') is not True or verification.get('reason') != 'valid':
        return None
    message = commit['commit'].get('message', '')
    # Dependabot emits this single-dependency metadata in its signed commit.
    if message.count('updated-dependencies:') != 1:
        return None
    metadata = re.search(
        r'^updated-dependencies:\n- dependency-name: ([A-Za-z0-9_.-]+)\n'
        r'  dependency-version: (' + VERSION_PATTERN + r')\n'
        r'  dependency-type: direct:production\n'
        r'(?:  update-type: version-update:semver-patch\n)?'
        r'\.\.\.\n\nSigned-off-by: dependabot\[bot\] <support@github\.com>\s*$',
        message, re.MULTILINE)
    if metadata is None:
        return None
    return canonical(metadata.group(1)), metadata.group(2)


def requirement(line):
    return re.fullmatch(r'([A-Za-z0-9_.-]+)(>=|==)(' + VERSION_PATTERN + r')', line)


def patch_delta(old, new):
    # One line replacement only. Refuse reorder, comments, line insertions,
    # lock-file drift, extras, markers, pre-release versions and grouped updates.
    old_lines, new_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
    if len(old_lines) != len(new_lines):
        return None
    changes = [(a, b) for a, b in zip(old_lines, new_lines) if a != b]
    if len(changes) != 1:
        return None
    a, b = changes[0]
    if a.endswith('\n') != b.endswith('\n'):
        return None
    before, after = requirement(a.rstrip('\n')), requirement(b.rstrip('\n'))
    if not before or not after or before.group(1, 2) != after.group(1, 2):
        return None
    v1, v2 = (tuple(map(int, match.group(3).split('.'))) for match in (before, after))
    if v1[:2] != v2[:2] or v1[0] == 0 or v2[2] <= v1[2]:
        return None
    return canonical(before.group(1)), after.group(3)


def file_at(repo, path, sha):
    data = gate.api_json(f'repos/{repo}/contents/{quote(path)}?ref={sha}')
    if data.get('type') != 'file' or data.get('encoding') != 'base64' or data.get('path') != path:
        raise ValueError('Unexpected manifest response')
    return base64.b64decode(data['content']).decode('utf-8')


def immutable_patch(repo, pr, base, sha):
    if pr.get('commits') != 1 or pr.get('changed_files') != 1:
        return False
    comparison = gate.api_json(f'repos/{repo}/compare/{base}...{sha}')
    files = comparison.get('files') or []
    if (comparison.get('behind_by') != 0 or comparison.get('ahead_by') != 1
            or comparison.get('total_commits') != 1
            or comparison.get('merge_base_commit', {}).get('sha') != base
            or len(files) != 1 or files[0].get('filename') != MANIFEST
            or files[0].get('status') != 'modified'
            or files[0].get('additions') != 1 or files[0].get('deletions') != 1):
        return False
    commit = gate.api_json(f'repos/{repo}/commits/{sha}')
    metadata = signed_dependency(commit, sha)
    if not metadata:
        return False
    delta = patch_delta(file_at(repo, MANIFEST, base), file_at(repo, MANIFEST, sha))
    return delta is not None and delta == metadata


def pr_origin(pr, repo, base, *, open_pr=True):
    head = pr.get('head') or {}
    source = (head.get('repo') or {}).get('full_name', '')
    target = pr.get('base') or {}
    return (pr.get('state') == ('open' if open_pr else 'closed')
            and pr.get('draft') is False and bot_identity(pr.get('user'))
            and source.lower() == repo.lower()
            and isinstance(head.get('ref'), str) and head['ref'].startswith('dependabot/pip/')
            and is_sha(head.get('sha')) and target.get('ref') == 'main'
            and (target.get('repo') or {}).get('full_name', '').lower() == repo.lower()
            and (not open_pr or target.get('sha') == base))


def review_threads_clean(repo, number):
    owner, name = repo.split('/')
    cursor = None
    while True:
        query = ('query($owner:String!,$name:String!,$number:Int!,$cursor:String){'
                 'repository(owner:$owner,name:$name){pullRequest(number:$number){'
                 'reviewThreads(first:100,after:$cursor){nodes{isResolved}'
                 'pageInfo{hasNextPage endCursor}}}}}')
        args = ['gh', 'api', 'graphql', '-f', f'query={query}', '-f', f'owner={owner}',
                '-f', f'name={name}', '-F', f'number={number}']
        if cursor:
            args += ['-f', f'cursor={cursor}']
        data = json.loads(subprocess.check_output(args, timeout=30))
        threads = data['data']['repository']['pullRequest']['reviewThreads']
        if any(node.get('isResolved') is not True for node in threads['nodes']):
            return False
        page = threads['pageInfo']
        if not page['hasNextPage']:
            return True
        cursor = page['endCursor']


def trusted_status(repo, sha, url):
    data = gate.api_json(f'repos/{repo}/commits/{sha}/status')
    statuses = [s for s in data['statuses'] if s.get('context') == gate.CONTEXT]
    return (len(statuses) == 1 and statuses[0].get('state') == 'success'
            and statuses[0].get('target_url') == url
            and statuses[0].get('description') == 'Clean Codex review and exact-head CI')


def protected_main(repo):
    branch = gate.api_json(f'repos/{repo}/branches/main')
    protection = branch.get('protection') or {}
    required = protection.get('required_status_checks') or {}
    checks = required.get('checks') or []
    contexts = {s['context'] for s in checks if s.get('app_id') == 15368}
    if (branch.get('protected') is not True or protection.get('enabled') is not True
            or required.get('enforcement_level') != 'everyone'
            or not REQUIRED <= contexts):
        raise RuntimeError('Expected app-bound branch protection unavailable')
    return branch['commit']['sha']


def eligible(repo, pr, base, url):
    if not pr_origin(pr, repo, base) or pr.get('mergeable_state') != 'clean':
        return False
    number, sha = pr['number'], pr['head']['sha']
    if not trusted_status(repo, sha, url) or not immutable_patch(repo, pr, base, sha):
        return False
    pages = gate.api_pages(f'repos/{repo}/issues/{number}/comments?per_page=100')
    if gate.status((item for page in pages for item in page), sha) != 'passed':
        return False
    return review_threads_clean(repo, number) and gate.ci_passed(repo, number, sha, base)


def write_api(endpoint, payload, method='POST'):
    result = subprocess.run(
        ['gh', 'api', '--method', method, endpoint, '--input', '-'],
        input=json.dumps(payload), text=True, capture_output=True, check=True, timeout=30)
    return json.loads(result.stdout) if result.stdout.strip() else {}


def matching_runs(repo, sha, path, name):
    filename = path.rsplit('/', 1)[1]
    endpoint = f'repos/{repo}/actions/workflows/{filename}/runs?head_sha={sha}&per_page=100'
    return [run for page in gate.api_pages(endpoint) for run in page['workflow_runs']
            if run.get('path') == path and run.get('name') == name
            and run.get('head_sha') == sha and run.get('head_branch') == 'main'
            and run.get('event') in ('push', 'workflow_dispatch')]


def ensure_workflow(repo, sha, path, name, jobs_required, *, attempts=30, delay=10):
    """Recoverable exact-SHA workflow: no duplicate request when a run exists."""
    if protected_main(repo) != sha:
        raise RuntimeError('Main changed before deployment; refusing stale dispatch')
    runs = matching_runs(repo, sha, path, name)
    if not runs:
        # GITHUB_TOKEN merge suppresses ordinary push workflows. Dispatch is
        # an explicit exception. Expected SHA is checked in the deploy workflow.
        if protected_main(repo) != sha:
            raise RuntimeError('Main changed before deployment dispatch')
        filename = path.rsplit('/', 1)[1]
        write_api(f'repos/{repo}/actions/workflows/{filename}/dispatches',
                  {'ref': 'main', 'inputs': {'expected_main_sha': sha}})
    for _ in range(attempts):
        runs = matching_runs(repo, sha, path, name)
        if runs:
            run = max(runs, key=lambda item: item['id'])
            if run.get('status') == 'completed':
                if run.get('conclusion') != 'success':
                    raise RuntimeError(f'Exact Pages deployment {run["id"]} failed')
                jobs = [job for page in gate.api_pages(
                    f'repos/{repo}/actions/runs/{run["id"]}/jobs?filter=latest&per_page=100')
                    for job in page['jobs']]
                for job_name in jobs_required:
                    found = [j for j in jobs if j.get('name') == job_name]
                    if len(found) != 1 or found[0].get('conclusion') != 'success':
                        raise RuntimeError(f'Exact deployment missing successful {job_name}')
                print(f'Exact {name} verified: {run["html_url"]}')
                return
        time.sleep(delay)
    raise RuntimeError(f'Exact {name} did not finish for {sha}; rerun the gate-triggered job')


def ensure_deployed(repo, sha):
    # The token merge suppresses both push-driven workflows. Preserve Pages
    # first, then refresh statuses of other open PRs using the installed gate.
    ensure_workflow(repo, sha, DEPLOY_PATH, DEPLOY_NAME, DEPLOY_JOBS)
    ensure_workflow(repo, sha, REVIEW_PATH, REVIEW_NAME,
                    {'Verify Codex review from trusted base'})


def merge_patch(repo, pr, base, url):
    number, sha = pr['number'], pr['head']['sha']
    if protected_main(repo) != base:
        raise RuntimeError('Main changed before protected merge')
    live = gate.api_json(f'repos/{repo}/pulls/{number}')
    if live.get('head', {}).get('sha') != sha or not eligible(repo, live, base, url):
        raise RuntimeError('PR changed or lost an eligibility proof')
    if protected_main(repo) != base:
        raise RuntimeError('Main changed before protected merge')
    result = write_api(f'repos/{repo}/pulls/{number}/merge',
                       {'sha': sha, 'merge_method': 'squash',
                        'commit_title': f'chore(deps): promote verified patch (#{number})',
                        'commit_message': f'Verified Dependabot head: {sha}'}, method='PUT')
    merged_sha = result.get('sha')
    if result.get('merged') is not True or not is_sha(merged_sha):
        raise RuntimeError('Protected merge not confirmed')
    live = gate.api_json(f'repos/{repo}/pulls/{number}')
    if live.get('merged') is not True or live.get('merge_commit_sha') != merged_sha:
        raise RuntimeError('Merge receipt could not be verified')
    print(f'Merged exact patch PR #{number}; main revision {merged_sha}')
    ensure_deployed(repo, merged_sha)


def trusted_review_run(repo, run_id):
    run = gate.api_json(f'repos/{repo}/actions/runs/{run_id}')
    if (run.get('id') != run_id or run.get('name') != REVIEW_NAME
            or run.get('path') != REVIEW_PATH or run.get('head_branch') != 'main'
            or (run.get('head_repository') or {}).get('full_name', '').lower() != repo.lower()
            or run.get('event') not in ('workflow_run', 'issue_comment', 'push', 'workflow_dispatch')
            or run.get('status') != 'completed' or run.get('conclusion') != 'success'
            or not is_sha(run.get('head_sha'))):
        raise RuntimeError('Not a completed successful trusted gate run')
    return run


def recover_deployment(repo, actual_main, base, url):
    # Rerun after interruption between merge and dispatch. The immutable
    # squash parent and authenticated merged-by bot tie recovery to this gate.
    commit = gate.api_json(f'repos/{repo}/commits/{actual_main}')
    if [p['sha'] for p in commit.get('parents', [])] != [base]:
        return False
    closed = [pr for page in gate.api_pages(
        f'repos/{repo}/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=100')
        for pr in page if pr.get('merge_commit_sha') == actual_main]
    if len(closed) != 1:
        return False
    pr = gate.api_json(f'repos/{repo}/pulls/{closed[0]["number"]}')
    merged_by = pr.get('merged_by') or {}
    sha = (pr.get('head') or {}).get('sha')
    if (pr.get('merged') is not True or not pr_origin(pr, repo, base, open_pr=False)
            or merged_by.get('id') != 41898282 or merged_by.get('login') != 'github-actions[bot]'
            or not trusted_status(repo, sha, url) or not immutable_patch(repo, pr, base, sha)):
        return False
    ensure_deployed(repo, actual_main)
    return True


def run(repo, run_id):
    source = trusted_review_run(repo, run_id)
    base, url = source['head_sha'], source['html_url']
    actual = protected_main(repo)
    if actual != base:
        if recover_deployment(repo, actual, base, url):
            return
        print('Trusted gate base is stale; no merge')
        return
    pulls = [gate.api_json(f'repos/{repo}/pulls/{pr["number"]}')
             for page in gate.api_pages(f'repos/{repo}/pulls?state=open&base=main&per_page=100')
             for pr in page if bot_identity(pr.get('user'))]
    candidates = [pr for pr in pulls if eligible(repo, pr, base, url)]
    if len(candidates) != 1:
        print(f'No unique eligible patch PR for trusted run ({len(candidates)})')
        return
    merge_patch(repo, candidates[0], base, url)


if __name__ == '__main__':
    run(os.environ['GITHUB_REPOSITORY'], int(os.environ['REVIEW_RUN_ID']))
