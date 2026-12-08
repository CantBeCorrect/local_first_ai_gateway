"""Validation branch runs build/test jobs but cannot promote or attest a release."""
from pathlib import Path
import unittest
import re

ROOT = Path(__file__).resolve().parents[2]

class ValidationIsolation(unittest.TestCase):
    def test_validation_jobs_and_release_boundary(self):
        workflow = (ROOT / '.github/workflows/release.yml').read_text()
        self.assertIn('branches: [main, release-validation/v1.5.0]', workflow)
        jobs = dict(re.findall(r'^  (\w+):\n((?:    .*\n|\n)*)', workflow.split('\njobs:\n', 1)[1], re.M))
        validation = "if: github.ref == 'refs/heads/main' || github.ref == 'refs/heads/release-validation/v1.5.0'"
        for name in ('build','home_assistant','frontend','windows_agent'):
            self.assertIn(validation, jobs[name])
            self.assertNotIn('contents: write', jobs[name])
            self.assertNotIn('attest-build-provenance', jobs[name])
        self.assertIn("if: github.ref == 'refs/heads/main'\n", jobs['verified_build'])
        self.assertNotIn('release-validation', jobs['verified_build'])
        self.assertIn("if: startsWith(github.ref, 'refs/tags/')", jobs['release'])
        self.assertIn('--source-ref refs/heads/main', jobs['release'])
        self.assertIn('git merge-base --is-ancestor HEAD origin/main', jobs['release'])
        self.assertIn('select-tested-run.py', jobs['release'])
        self.assertIn('--draft', jobs['release'])
        self.assertNotIn('gh release edit', jobs['release'])

    def test_http_suite_continues_after_failure_without_allowing_release(self):
        workflow = (ROOT / '.github/workflows/release.yml').read_text()
        build = workflow.split('  build:\n', 1)[1].split('  home_assistant:\n', 1)[0]
        steps = dict(re.findall(r'^      - name: ([^\n]+)\n((?:        .*\n)*)', build, re.M))
        self.assertIn('id: gateway_publish', steps['Build and publish'])
        # Every independent published-binary regression and smoke step must run
        # after a prior test failure, but never when publishing failed or CI was cancelled.
        http_steps = [v for k, v in steps.items() if 'python3 tests/' in v and 'gateway-publish/LocalFirstAiGateway' in v]
        self.assertEqual(len(http_steps), 17)
        for step in http_steps + [steps['Mock HTTP framing regression tests'], steps['Smoke test published application']]:
            self.assertIn("if: ${{ !cancelled() && steps.gateway_publish.outcome == 'success' }}", step)
            self.assertNotIn('continue-on-error', step)
            self.assertIn('timeout-minutes:', step)
        self.assertNotIn('if:', steps['Package release'])  # implicit success() gate
        self.assertNotIn('continue-on-error:', build)

if __name__ == '__main__': unittest.main(verbosity=2)
