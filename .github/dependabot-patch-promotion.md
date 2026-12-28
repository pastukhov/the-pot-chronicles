# Trustworthy patch promotion (disabled by default)

This proposal is inert unless the owner explicitly approves the token scopes
and sets the repository Actions variable `DEPENDABOT_PATCH_AUTOMERGE` to
`enabled`. Do not enable it until the main branch protection still requires
strict up-to-date CI and trusted Codex status, bound to GitHub Actions app
15368, with enforcement for administrators and mandatory PRs.

Only official Dependabot bot PRs from the same repo pip branch can qualify.
The exact signed commit must contain one matching dependency metadata record,
and the immutable base/head diff must replace precisely one version floor
in scripts/requirements.txt with a stable patch of the same major/minor.
No groups, lock drift, major/minor, prerelease, workflow, storage, Docker,
or ambiguous changes. PR text and labels are not evidence. A genuine
authenticated clean Codex review and successful exact-head/base CI are checked
again immediately before normal SHA-matched squash merge. No --admin/bypass
or persistent auto-merge request. Existing branch protection is not changed.

The trusted workflow_run job uses a pinned checkout of the default-branch SHA,
not PR code or artifacts. Its token scopes are contents:write (REST ordinary
PR merge), actions:write (workflow_dispatch and run verification),
pull-requests:read, issues:read and statuses:read. No new secret, service,
or repo-wide write default. A denied protected merge fails closed.

A GITHUB_TOKEN merge suppresses ordinary push workflows. Dispatch the existing
Pages workflow with expected_main_sha and verify the exact main SHA's build
and deploy jobs, then dispatch the existing trusted gate's equivalent base
refresh. These dispatches are an exception to GITHUB_TOKEN recursion
suppression. Both dispatch targets refuse the wrong main revision. Existing
exact runs are reused; a rerun after an interrupted merge can recover the
deployment only if the current squash commit has the expected parent and
the real merged Dependabot PR is authenticated as merged by GitHub Actions.
Dispatch API does not provide an atomic idempotency key: a very early crash
may repeat a dispatch before its prior run is visible; both runs are scoped
to the same immutable main SHA and existing Pages concurrency applies. No
stale SHA is intentionally deployed. If authorization, dispatch, or exact
build/deploy evidence fails, report failure and do not claim deployment.

Codex may not automatically review bot-authored PRs: current evidence is from
manually requested reviews. Until an authentic review exists, nothing merges.
A real workflow-token only patch canary and deployment verification are
required after explicit owner approval; the unit tests are not proof of those
permissions or production activation.

Reference:
- https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request
- https://docs.github.com/en/actions/concepts/security/github_token
