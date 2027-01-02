"""Final HA delivery, exact entity inventory and lossless dashboard merge regression tests."""
import pathlib
import sys
import re
import unittest
import yaml
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
from merge_dashboard import merge, added_views, GATEWAY_PATHS
from entity_inventory import inventory, option_id, option_specs, setting_specs

VIEW = (ROOT / 'home_assistant/dashboard-view.yaml').read_text()
ENTITY_PATTERN = r'\b(?:sensor|binary_sensor|button|switch|number|select|text)\.local_first_ai_gateway_[a-z0-9_]+'


class DeliveryTests(unittest.TestCase):
    def test_pipeline_defaults_match_gateway(self):
        from pipeline_defaults import defaults
        card = (ROOT / 'custom_components/local_first_ai_gateway/frontend/pipeline-card.js').read_text()
        self.assertIn("const DEFAULTS = " + defaults() + ";", card)

    def test_merge_preserves_views_templates_and_following_keys(self):
        for original in ('# important\ntitle: Home\nviews:\n- title: Home\n  path: start\n  cards: []\nbutton_card_templates: {x: {}}\n',
                         'title: Home\nviews:\n  - title: Home\n    path: start\n    cards: []\n# trailing comment\n'):
            result = merge(original, VIEW)
            before, after = yaml.safe_load(original), yaml.safe_load(result)
            self.assertEqual(after.pop('views'), before.pop('views') + added_views(VIEW))
            self.assertEqual(before, after)
            with self.assertRaises(ValueError):
                merge(result, VIEW)
            self.assertEqual(merge(result, VIEW, True), result)

    def test_replace_only_gateway_views(self):
        original = '''title: Home
button_card_templates: {x: {}}
views:
  - title: Home
    path: start
    cards: []
  - title: AI Gateway
    path: ai-gateway
    cards: [{type: entities, entities: [sensor.old]}]
  - title: Keep me
    path: other
    cards:
      - type: markdown
        content: |
          Preserve this text exactly!
  - title: AI Gateway · History
    path: ai-gateway-history
    cards: []
other_top_level: keep
'''
        result = merge(original, VIEW, True)
        doc = yaml.safe_load(result)
        self.assertEqual([v['path'] for v in doc['views']], ['start'] + [v['path'] for v in added_views(VIEW)] + ['other'])
        self.assertIn('  - title: Keep me\n    path: other\n    cards:\n      - type: markdown\n        content: |\n          Preserve this text exactly!\n', result)
        self.assertIn('other_top_level: keep\n', result)
        self.assertNotIn('sensor.old', result)
        with self.assertRaises(ValueError):
            merge(original.replace('title: AI Gateway\n', 'title: Unrelated user dashboard\n'), VIEW, True)
        with self.assertRaises(ValueError):
            merge(original, 'title: arbitrary\npath: other\ncards: []', True)

    def test_dashboard_update_preserves_installed_audio_ids(self):
        original = "views:\n  - title: Home\n    path: start\n    cards: []\n"
        fresh = merge(original, VIEW)
        previous = fresh.replace("_audio_voxlock_", "_audio_gpu_tse_").replace("_audio_gpu_tse_chunk_ms", "_audio_voxlock_chunk_ms").replace(
            "_audio_legacy_sidecar_min_free_vram_mib", "_audio_gpu_tse_min_free_vram_mib")
        self.assertNotEqual(fresh, previous)
        self.assertEqual(merge(previous, VIEW, True), previous)

    def test_legacy_single_view_supported(self):
        original = 'views:\n  - title: Home\n    path: start\n    cards: []\n'
        single = 'title: AI Gateway\npath: ai-gateway\ncards: []\n'
        self.assertEqual(yaml.safe_load(merge(original, single))['views'][-1], yaml.safe_load(single))

    def test_six_views_and_native_entity_inventory(self):
        views = added_views(VIEW)
        self.assertEqual({v['path'] for v in views}, GATEWAY_PATHS)
        self.assertEqual(len(views), 6)
        self.assertFalse(views[0].get('subview', False))
        self.assertTrue(all(v.get('subview') for v in views[1:]))
        ids = set(inventory())
        self.assertEqual(len(ids), 497)
        options = option_specs()
        self.assertEqual(len(options), 103)
        self.assertEqual(len({s.key for s in options}), len(options))
        self.assertEqual(len({(s.option_key, s.member) for s in options}), len(options))
        rows = re.findall(ENTITY_PATTERN, VIEW)
        for spec in options:
            self.assertEqual(rows.count(option_id(spec)), 1, spec.key)
        self.assertEqual(len(setting_specs()), 246)
        self.assertEqual(set(re.findall(ENTITY_PATTERN, VIEW)), ids)
        docs = (ROOT / 'docs/home-assistant-entities.md').read_text().split('## Complete default native entity ID index (v1.1)', 1)[1]
        self.assertEqual(set(re.findall(ENTITY_PATTERN, docs)), ids)
        self.assertNotIn('script.local_first_ai_gateway_', VIEW)
        self.assertNotIn('optional YAML package', VIEW)
        self.assertNotIn('/config/integrations', VIEW)
        actions = set(yaml.safe_load((ROOT/'custom_components/local_first_ai_gateway/services.yaml').read_text()))
        self.assertEqual(len(actions), 33)
        self.assertTrue(set(re.findall(r'local_first_ai_gateway\.([a-z_]+)', VIEW)) <= actions)
        for view in views:
            nav = view['sections'][0]['cards'][0]
            self.assertEqual(nav['type'], 'custom:local-first-ai-gateway-nav')
            self.assertEqual(nav['active_path'], view['path'])
            self.assertEqual(nav.get('grid_options', {}).get('columns'), 'full')
            self.assertEqual(view.get('max_columns'), 3)

    def test_legacy_package_no_duplicate_native_entities_or_automatic_execution(self):
        # Kept only for backwards compatibility. Nothing in v1.1 requires its installation.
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
