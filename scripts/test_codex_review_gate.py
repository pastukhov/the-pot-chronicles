"""Regression cases for exact-head trusted status publication."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('gate', Path(__file__).with_name('codex_review_gate.py'))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

SHA, BASE = '1' * 40, '2' * 40
GOOD = {'commit_sha': SHA, 'status': 'completed', 'has_unresolved_findings': False,
        'has_any_findings': False}


def comment(state, user=gate.BOT):
    return {'user': {'id': user, 'type': 'Bot'}, 'body': gate.HEADER + '\n' +
            gate.PREFIX + json.dumps({'code_review': state}) + ' -->'}


class ReviewGateTests(unittest.TestCase):
    def test_exact_clean_review_only(self):
        self.assertEqual(gate.status([comment(GOOD)], SHA), 'passed')
        self.assertEqual(gate.status([comment(GOOD)], BASE), 'waiting')
        self.assertEqual(gate.status([comment(GOOD, 1)], SHA), 'waiting')
        self.assertEqual(gate.status([comment(dict(GOOD, has_any_findings=True))], SHA), 'blocked')
        self.assertEqual(gate.status([comment(dict(GOOD, has_unresolved_findings=True))], SHA), 'blocked')
        self.assertEqual(gate.status([comment(GOOD), comment(GOOD)], SHA), 'blocked')

    def test_only_exact_current_head_gets_success(self):
        with patch.object(gate, 'current_head', side_effect=[True, True]), \
             patch.object(gate, 'wait', return_value=0), patch.object(gate, 'publish') as publish:
            self.assertEqual(gate.verify('owner/repo', 10, SHA, BASE), 0)
            self.assertEqual([x.args[2] for x in publish.call_args_list], ['pending', 'success'])
            self.assertTrue(all(x.args[1] == SHA for x in publish.call_args_list))

    def test_head_or_base_changes_while_waiting(self):
        with patch.object(gate, 'current_head', side_effect=[True, False]), \
             patch.object(gate, 'wait', return_value=0), patch.object(gate, 'publish') as publish:
            self.assertEqual(gate.verify('owner/repo', 10, SHA, BASE), 1)
            self.assertEqual([x.args[2] for x in publish.call_args_list], ['pending', 'failure'])

    def test_review_failure(self):
        with patch.object(gate, 'current_head', return_value=True), \
             patch.object(gate, 'wait', return_value=1), patch.object(gate, 'publish') as publish:
            self.assertEqual(gate.verify('owner/repo', 10, SHA, BASE), 1)
            self.assertEqual([x.args[2] for x in publish.call_args_list], ['pending', 'failure'])

    def test_summary_change_rechecks_latest_head(self):
        pr = {'state': 'open', 'head': {'sha': SHA}, 'base': {'sha': BASE, 'ref': 'main'}}
        with patch.object(gate, 'api_json', return_value=pr),              patch.object(gate, 'verify', return_value=0) as verify:
            self.assertEqual(gate.verify_summary_change('owner/repo', 10, BASE), 0)
            verify.assert_called_once_with('owner/repo', 10, SHA, BASE)

    def test_summary_change_with_outdated_base_cannot_publish(self):
        pr = {'state': 'open', 'head': {'sha': SHA}, 'base': {'sha': SHA, 'ref': 'main'}}
        with patch.object(gate, 'api_json', return_value=pr),              patch.object(gate, 'verify') as verify:
            self.assertEqual(gate.verify_summary_change('owner/repo', 10, BASE), 1)
            verify.assert_not_called()

    def test_late_summary_and_rereview_replace_previous_status(self):
        pr = {'state': 'open', 'head': {'sha': SHA}, 'base': {'sha': BASE, 'ref': 'main'}}
        with patch.object(gate, 'api_json', return_value=pr),              patch.object(gate, 'current_head', return_value=True),              patch.object(gate, 'wait', side_effect=[1, 0, 1]),              patch.object(gate, 'publish') as publish:
            self.assertEqual(gate.verify_summary_change('owner/repo', 10, BASE), 1)
            self.assertEqual(gate.verify_summary_change('owner/repo', 10, BASE), 0)
            self.assertEqual(gate.verify_summary_change('owner/repo', 10, BASE), 1)
            self.assertEqual([x.args[2] for x in publish.call_args_list],
                             ['pending', 'failure', 'pending', 'success', 'pending', 'failure'])

    def test_stale_event_never_writes_status(self):
        with patch.object(gate, 'current_head', return_value=False), patch.object(gate, 'publish') as publish:
            self.assertEqual(gate.verify('owner/repo', 10, SHA, BASE), 1)
            publish.assert_not_called()


if __name__ == '__main__':
    unittest.main()
