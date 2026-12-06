"""Static final HA delivery and lossless dashboard merge regression tests."""
import pathlib
import sys
import unittest
import yaml
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
from merge_dashboard import merge


class DeliveryTests(unittest.TestCase):
    def test_merge_preserves_views_templates_and_following_keys(self):
        view = (ROOT / 'home_assistant/dashboard-view.yaml').read_text()
        for original in ('# important\ntitle: Home\nviews:\n- title: Home\n  path: start\n  cards: []\nbutton_card_templates: {x: {}}\n',
                         'title: Home\nviews:\n  - title: Home\n    path: start\n    cards: []\n# trailing comment\n'):
            result = merge(original, view)
            before, after = yaml.safe_load(original), yaml.safe_load(result)
            self.assertEqual(after.pop('views'), before.pop('views') + [yaml.safe_load(view)])
            self.assertEqual(before, after)
            with self.assertRaises(ValueError):
                merge(result, view)

    def test_package_no_duplicate_native_entities_or_automatic_execution(self):
        package = yaml.safe_load((ROOT / 'home_assistant/packages/local_first_ai_gateway.yaml').read_text())
        self.assertEqual(set(package), {'script'})
        self.assertEqual(set(package['script']), {'local_first_ai_gateway_ai_task_test','local_first_ai_gateway_conversation_test'})
        for script in package['script'].values():
            self.assertEqual(script['mode'], 'single')
            self.assertEqual(len(script['fields']), 1)
            self.assertTrue(next(iter(script['fields'].values()))['required'])
            self.assertEqual(script['sequence'][-1]['response_variable'], 'result')


if __name__ == '__main__':
    unittest.main(verbosity=2)
