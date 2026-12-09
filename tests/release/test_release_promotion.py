"""Run-selection regression fixtures. No network or credentials required."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('promotion', ROOT/'tools/release/select-tested-run.py')
promotion = importlib.util.module_from_spec(spec)
spec.loader.exec_module(promotion)
REPO = 'owner/repo'
SHA = 'a'*40


def run(**changes):
    return dict(id=1, path='.github/workflows/release.yml', head_sha=SHA, head_branch='main', head_repository={'full_name': REPO},
                event='push', status='completed', conclusion='success') | changes


def fixtures(runs, artifacts=None, jobs=None):
    artifacts = [{'name':'verified-release','expired':False}] if artifacts is None else artifacts
    jobs = [{'name':n,'status':'completed','conclusion':'success'} for n in promotion.REQUIRED_JOBS] if jobs is None else jobs
    def get(path, **params):
        if path.endswith('/actions/runs'):
            assert params == {'per_page':100}, params
            return [{'workflow_runs':runs[:1]}, {'workflow_runs':runs[1:]}]
        if path.endswith('/artifacts'):
            return [{'artifacts':artifacts}]
        if path.endswith('/jobs'):
            assert params['filter']=='latest'
            return [{'jobs':jobs}]
        raise AssertionError(path)
    return get


class PromotionTests(unittest.TestCase):
    def test_exact_commit(self):
        self.assertEqual(promotion.select(REPO,SHA,fixtures([run()])),1)
    def test_manual_main_recovery(self):
        self.assertEqual(promotion.select(REPO,SHA,fixtures([run(event='workflow_dispatch')])),1)
    def test_reject_invalid_runs(self):
        for change in ({'head_sha':'b'*40},{'head_branch':'other'},{'head_repository':{'full_name':'fork/repo'}},
                       {'event':'pull_request'},{'conclusion':'failure'},{'status':'in_progress'},
                       {'path':'.github/workflows/other.yml'},{'path':None},{'head_repository':None},
                       {'id':0},{'id':True},{'id':'1'}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                promotion.select(REPO,SHA,fixtures([run(**change)]))
    def test_reject_missing_or_expired_artifact(self):
        for assets in ([],[{'name':'verified-release','expired':True}], [{'name':'wrong','expired':False}],
                       [{'name':'verified-release','expired':False}]*2):
            with self.subTest(assets=assets),self.assertRaises(RuntimeError):
                promotion.select(REPO,SHA,fixtures([run()],artifacts=assets))
    def test_reject_missing_or_skipped_job(self):
        jobs=[{'name':n,'status':'completed','conclusion':'success'} for n in promotion.REQUIRED_JOBS]
        for invalid in (jobs[:-1], jobs + [jobs[0]], [dict(j,conclusion='skipped') if j['name']=='frontend' else j for j in jobs],
                        [dict(j,status='in_progress') if j['name']=='frontend' else j for j in jobs]):
            with self.assertRaises(RuntimeError):
                promotion.select(REPO,SHA,fixtures([run()],jobs=invalid))
    def test_skip_wrong_commit_and_find_correct(self):
        self.assertEqual(promotion.select(REPO,SHA,fixtures([run(id=2,head_sha='b'*40),run(id=3,path='.github/workflows/other.yml'),run()])),1)

if __name__ == '__main__': unittest.main()
