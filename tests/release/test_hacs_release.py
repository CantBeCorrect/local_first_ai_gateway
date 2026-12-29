import json
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]

class HacsCompatibility(unittest.TestCase):
    def test_release_structure(self):
        hacs=json.loads((ROOT/'hacs.json').read_text())
        self.assertFalse(hacs.get('zip_release',False))
        self.assertFalse(hacs.get('content_in_root',False))
        integration=ROOT/'custom_components/local_first_ai_gateway'
        self.assertEqual([p.name for p in (ROOT/'custom_components').iterdir() if p.is_dir()],['local_first_ai_gateway'])
        manifest=json.loads((integration/'manifest.json').read_text())
        self.assertEqual(manifest['domain'],'local_first_ai_gateway')
        self.assertRegex(manifest['version'],r'^\d+\.\d+\.\d+$')
        for file in ('__init__.py','manifest.json','frontend/history-card.js','frontend/providers-card.js','frontend/models-card.js','frontend/dynamic-entities-card.js','frontend/overview-card.js','frontend/pipeline-card.js','frontend/statistics-card.js'):
            self.assertTrue((integration/file).is_file(),file)
        workflow=yaml.safe_load((ROOT/'.github/workflows/release.yml').read_text())
        release=workflow['jobs']['release']
        commands='\n'.join(step.get('run','') for step in release['steps'])
        self.assertIn('--draft',commands)
        self.assertNotIn('gh release edit',commands)
        self.assertIn('local-first-ai-gateway-home-assistant.zip',commands)
        self.assertIn('git merge-base --is-ancestor HEAD origin/main',commands)

if __name__=='__main__': unittest.main()
