"""Offline regression fixtures; no GitHub write or network is performed."""
import unittest
from unittest.mock import patch

import patch_automerge as promotion

REPO = 'pastukhov/the-pot-chronicles'
BASE = '1' * 40
HEAD = '2' * 40
MERGED = '3' * 40
URL = f'https://github.com/{REPO}/actions/runs/99'
BOT = {'id': 49699333, 'login': 'dependabot[bot]', 'type': 'Bot'}
PR = {'number': 8, 'state': 'open', 'draft': False, 'user': BOT,
      'head': {'sha': HEAD, 'ref': 'dependabot/pip/scripts/pyyaml-gte-6.0.5',
               'repo': {'full_name': REPO}},
      'base': {'sha': BASE, 'ref': 'main', 'repo': {'full_name': REPO}},
      'mergeable_state': 'clean', 'commits': 1, 'changed_files': 1}
MANIFEST_OLD = 'requests>=2.31.0\nPyYAML>=6.0.2\n'
MANIFEST_NEW = 'requests>=2.31.0\nPyYAML>=6.0.5\n'
COMMIT = {'sha': HEAD, 'author': BOT,
          'commit': {'verification': {'verified': True, 'reason': 'valid'},
                     'message': 'build(deps): update pyyaml\n\n---\nupdated-dependencies:\n'
                     '- dependency-name: pyyaml\n  dependency-version: 6.0.5\n'
                     '  dependency-type: direct:production\n...\n\n'
                     'Signed-off-by: dependabot[bot] <support@github.com>'}}


class PatchPolicyTests(unittest.TestCase):
    def test_only_single_stable_patch_floor(self):
        self.assertEqual(promotion.patch_delta(MANIFEST_OLD, MANIFEST_NEW), ('pyyaml', '6.0.5'))
        self.assertIsNone(promotion.patch_delta(MANIFEST_OLD, MANIFEST_NEW.replace('6.0.5', '7.0.0')))
        self.assertIsNone(promotion.patch_delta(MANIFEST_OLD, MANIFEST_NEW.replace('6.0.5', '6.1.0')))
        self.assertIsNone(promotion.patch_delta(MANIFEST_OLD, MANIFEST_NEW.replace('6.0.5', '6.0.5rc1')))
        self.assertIsNone(promotion.patch_delta(MANIFEST_OLD, MANIFEST_NEW.replace('2.31.0', '2.31.1')))
        self.assertIsNone(promotion.patch_delta(MANIFEST_OLD, MANIFEST_NEW.replace('>=', '==')))
        self.assertIsNone(promotion.patch_delta('foo>=0.1.0\n', 'foo>=0.1.1\n'))

    def test_official_signed_metadata(self):
        self.assertEqual(promotion.signed_dependency(COMMIT, HEAD), ('pyyaml', '6.0.5'))
        self.assertIsNone(promotion.signed_dependency(COMMIT, BASE))
        self.assertIsNone(promotion.signed_dependency(dict(COMMIT, author={'id': 1}), HEAD))
        changed = dict(COMMIT['commit'], verification={'verified': False, 'reason': 'unsigned'})
        self.assertIsNone(promotion.signed_dependency(dict(COMMIT, commit=changed), HEAD))
        changed = dict(COMMIT['commit'], message=COMMIT['commit']['message'].replace(
            '  dependency-version:', '- dependency-name: another\n  dependency-version:'))
        self.assertIsNone(promotion.signed_dependency(dict(COMMIT, commit=changed), HEAD))

    def test_immutable_single_manifest_and_matching_metadata(self):
        comparison = {'behind_by': 0, 'ahead_by': 1, 'total_commits': 1,
                      'merge_base_commit': {'sha': BASE},
                      'files': [{'filename': promotion.MANIFEST, 'status': 'modified',
                                 'additions': 1, 'deletions': 1}]}
        with patch.object(promotion.gate, 'api_json', side_effect=[comparison, COMMIT]), \
             patch.object(promotion, 'file_at', side_effect=[MANIFEST_OLD, MANIFEST_NEW]):
            self.assertTrue(promotion.immutable_patch(REPO, PR, BASE, HEAD))
        for filename in ('.github/workflows/hugo.yml', 'Dockerfile', 'docker-compose.yml', 'uv.lock'):
            changed = dict(comparison, files=[dict(comparison['files'][0], filename=filename)])
            with patch.object(promotion.gate, 'api_json', return_value=changed):
                self.assertFalse(promotion.immutable_patch(REPO, PR, BASE, HEAD))
        with patch.object(promotion.gate, 'api_json', side_effect=[comparison, COMMIT]), \
             patch.object(promotion, 'file_at', side_effect=[MANIFEST_OLD, MANIFEST_NEW.replace('6.0.5', '6.0.6')]):
            self.assertFalse(promotion.immutable_patch(REPO, PR, BASE, HEAD))

    def test_pending_failure_stale_or_other_run_status_cannot_pass(self):
        status = {'context': promotion.gate.CONTEXT, 'state': 'success', 'target_url': URL,
                  'description': 'Clean Codex review and exact-head CI'}
        with patch.object(promotion.gate, 'api_json', return_value={'statuses': [status]}):
            self.assertTrue(promotion.trusted_status(REPO, HEAD, URL))
        for changed in (dict(status, state='pending'), dict(status, state='failure'),
                        dict(status, target_url='https://invalid.example')):
            with patch.object(promotion.gate, 'api_json', return_value={'statuses': [changed]}):
                self.assertFalse(promotion.trusted_status(REPO, HEAD, URL))

    def test_nonbot_wrong_base_or_unproven_ci_blocks(self):
        self.assertFalse(promotion.pr_origin(dict(PR, user={'id': 1}), REPO, BASE))
        self.assertFalse(promotion.pr_origin(PR, REPO, HEAD))
        self.assertFalse(promotion.eligible(REPO, dict(PR, mergeable_state='blocked'), BASE, URL))
        with patch.object(promotion, 'trusted_status', return_value=True), \
             patch.object(promotion, 'immutable_patch', return_value=True), \
             patch.object(promotion.gate, 'api_pages', return_value=[[]]), \
             patch.object(promotion.gate, 'status', return_value='passed'), \
             patch.object(promotion, 'review_threads_clean', return_value=True), \
             patch.object(promotion.gate, 'ci_passed', return_value=False):
            self.assertFalse(promotion.eligible(REPO, PR, BASE, URL))

    def test_native_app_bound_protection_required(self):
        required = {'checks': [{'context': name, 'app_id': 15368} for name in promotion.REQUIRED],
                    'enforcement_level': 'everyone'}
        branch = {'commit': {'sha': BASE}, 'protected': True,
                  'protection': {'enabled': True, 'required_status_checks': required}}
        with patch.object(promotion.gate, 'api_json', return_value=branch):
            self.assertEqual(promotion.protected_main(REPO), BASE)
        branch['protection']['required_status_checks'] = dict(required, enforcement_level='non_admins')
        with patch.object(promotion.gate, 'api_json', return_value=branch):
            with self.assertRaises(RuntimeError):
                promotion.protected_main(REPO)

    def test_merge_requires_current_head_and_base_and_native_sha(self):
        with patch.object(promotion, 'protected_main', return_value=BASE), \
             patch.object(promotion.gate, 'api_json', return_value=dict(PR, head={'sha': MERGED})), \
             patch.object(promotion, 'write_api') as write:
            with self.assertRaises(RuntimeError):
                promotion.merge_patch(REPO, PR, BASE, URL)
            write.assert_not_called()
        with patch.object(promotion, 'protected_main', side_effect=[BASE, MERGED]), \
             patch.object(promotion.gate, 'api_json', return_value=PR), \
             patch.object(promotion, 'eligible', return_value=True), \
             patch.object(promotion, 'write_api') as write:
            with self.assertRaises(RuntimeError):
                promotion.merge_patch(REPO, PR, BASE, URL)
            write.assert_not_called()
        receipt = dict(PR, merged=True, merge_commit_sha=MERGED)
        with patch.object(promotion, 'protected_main', return_value=BASE), \
             patch.object(promotion.gate, 'api_json', side_effect=[PR, receipt]), \
             patch.object(promotion, 'eligible', return_value=True), \
             patch.object(promotion, 'write_api', return_value={'merged': True, 'sha': MERGED}) as write, \
             patch.object(promotion, 'ensure_deployed') as deploy:
            promotion.merge_patch(REPO, PR, BASE, URL)
            self.assertEqual(write.call_args.args[1], {'sha': HEAD, 'merge_method': 'squash',
                          'commit_title': 'chore(deps): promote verified patch (#8)',
                          'commit_message': f'Verified Dependabot head: {HEAD}'})
            deploy.assert_called_once_with(REPO, MERGED)


class DeployPolicyTests(unittest.TestCase):
    def test_existing_exact_deploy_idempotent(self):
        run = {'id': 123, 'status': 'completed', 'conclusion': 'success', 'html_url': URL}
        jobs = [{'name': name, 'conclusion': 'success'} for name in promotion.DEPLOY_JOBS]
        with patch.object(promotion, 'protected_main', return_value=MERGED), \
             patch.object(promotion, 'matching_runs', return_value=[run]), \
             patch.object(promotion.gate, 'api_pages', return_value=[{'jobs': jobs}]), \
             patch.object(promotion, 'write_api') as write:
            promotion.ensure_workflow(REPO, MERGED, promotion.DEPLOY_PATH,
                                      promotion.DEPLOY_NAME, promotion.DEPLOY_JOBS, attempts=1)
            write.assert_not_called()

    def test_token_suppressed_push_dispatches_exact_ref_only_once(self):
        run = {'id': 123, 'status': 'completed', 'conclusion': 'success', 'html_url': URL}
        jobs = [{'name': name, 'conclusion': 'success'} for name in promotion.DEPLOY_JOBS]
        with patch.object(promotion, 'protected_main', return_value=MERGED), \
             patch.object(promotion, 'matching_runs', side_effect=[[], [run]]), \
             patch.object(promotion.gate, 'api_pages', return_value=[{'jobs': jobs}]), \
             patch.object(promotion, 'write_api') as write:
            promotion.ensure_workflow(REPO, MERGED, promotion.DEPLOY_PATH,
                                      promotion.DEPLOY_NAME, promotion.DEPLOY_JOBS, attempts=1)
            write.assert_called_once_with(
                f'repos/{REPO}/actions/workflows/{promotion.DEPLOY_PATH.rsplit("/", 1)[1]}/dispatches',
                {'ref': 'main', 'inputs': {'expected_main_sha': MERGED}})

    def test_no_stale_dispatch_or_skipped_deploy_success(self):
        with patch.object(promotion, 'protected_main', return_value=BASE), \
             patch.object(promotion, 'write_api') as write:
            with self.assertRaises(RuntimeError):
                promotion.ensure_workflow(REPO, MERGED, promotion.DEPLOY_PATH,
                                          promotion.DEPLOY_NAME, promotion.DEPLOY_JOBS)
            write.assert_not_called()
        run = {'id': 123, 'status': 'completed', 'conclusion': 'success'}
        with patch.object(promotion, 'protected_main', return_value=MERGED), \
             patch.object(promotion, 'matching_runs', return_value=[run]), \
             patch.object(promotion.gate, 'api_pages', return_value=[{'jobs': []}]):
            with self.assertRaises(RuntimeError):
                promotion.ensure_workflow(REPO, MERGED, promotion.DEPLOY_PATH,
                                          promotion.DEPLOY_NAME, promotion.DEPLOY_JOBS, attempts=1)

    def test_recover_exact_authenticated_squash(self):
        pr = dict(PR, state='closed', merged=True, merge_commit_sha=MERGED,
                  merged_by={'id': 41898282, 'login': 'github-actions[bot]'})
        with patch.object(promotion.gate, 'api_json', side_effect=[{'parents': [{'sha': BASE}]}, pr]), \
             patch.object(promotion.gate, 'api_pages', return_value=[[pr]]), \
             patch.object(promotion, 'trusted_status', return_value=True), \
             patch.object(promotion, 'immutable_patch', return_value=True), \
             patch.object(promotion, 'ensure_deployed') as deploy:
            self.assertTrue(promotion.recover_deployment(REPO, MERGED, BASE, URL))
            deploy.assert_called_once_with(REPO, MERGED)


if __name__ == '__main__':
    unittest.main()
