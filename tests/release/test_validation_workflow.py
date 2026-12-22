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
        # The parallel harness must run every former HTTP suite; retain the
        # implicit success() gate on packaging and exact-commit attestation.
        for step in (steps['All gateway HTTP regressions (parallel)'], steps['Mock HTTP framing regression tests'], steps['Smoke test published application']):
            self.assertIn("if: ${{ !cancelled() && steps.gateway_publish.outcome == 'success' }}", step)
            self.assertNotIn('continue-on-error', step)
            self.assertIn('timeout-minutes:', step)
        self.assertIn('tests/run_http_regressions.py', steps['All gateway HTTP regressions (parallel)'])
        self.assertIn('tests/test_parallel_http.py', steps['Parallel HTTP regression harness tests'])
        import ast
        module = ast.parse((ROOT / 'tests/run_http_regressions.py').read_text())
        suites = next(ast.literal_eval(n.value) for n in module.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'SUITES' for t in n.targets))
        expected = {'http_regression.py', 'logs_http_regression.py', 'queue_displacement_http_regression.py', 'hybrid_regression.py', 'handover_http_regression.py', 'resource_http_regression.py', 'gaming_eviction_http_regression.py', 'allocation_http_regression.py', 'voice_calibration_http_regression.py', 'cloud_stream_http_regression.py', 'model_library_http_regression.py', 'history_http_regression.py', 'management_regression.py', 'usage_http_regression.py', 'power_http_regression.py', 'operations_http_regression.py', 'deferred_http_regression.py', 'eventually_http_regression.py', 'voice_streaming_http_regression.py', 'voice_performance_http_regression.py', 'v16_integration_http_regression.py', 'dynamic_privacy_http_regression.py'}
        self.assertEqual(len(suites), len(expected))
        self.assertEqual({name for name, _ in suites}, expected)
        self.assertTrue(all(0 < timeout <= 300 for _, timeout in suites))
        self.assertNotIn('if:', steps['Package release'])  # implicit success() gate
        self.assertNotIn('continue-on-error:', build)

if __name__ == '__main__': unittest.main(verbosity=2)
