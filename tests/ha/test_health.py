"""Pure health and diagnostics tests, plus native repair lifecycle with mocked HA."""
import importlib
import pathlib
import sys
import types
import unittest
from datetime import datetime, timezone
from unittest.mock import patch, Mock
ROOT = pathlib.Path(__file__).resolve().parents[2]
pkg=types.ModuleType('gateway_health_test'); pkg.__path__=[str(ROOT/'custom_components/local_first_ai_gateway')]; sys.modules[pkg.__name__]=pkg
health=importlib.import_module(pkg.__name__+'.health')

class HealthTests(unittest.TestCase):
    def test_dashboard_checks(self):
        doc = {"configuredKeys": ["private-id"], "settings": {
            "cloudEnabled": True, "localModel": "local", "providers": [
                {"id": "private-id", "enabled": True, "models": [{"enabled": True}]}
            ]}}
        status = {"ollamaReachable": False, "power": {"agentOnline": True},
                  "modelHealth": {"activeModelMissing": True}}
        result = health.dashboard_checks(status, {"waiting": ["private-id"]}, doc)
        self.assertTrue(result["cloud_ready"] and result["agent_online"] and result["missing"])
        self.assertNotIn("private-id", str(result))
        doc["configuredKeys"] = []
        self.assertFalse(health.dashboard_checks(None, None, doc)["cloud_ready"])
        unknown = health.dashboard_checks(None, None, None)
        self.assertFalse(unknown["gateway"])
        self.assertIsNone(unknown["ready"])
        self.assertIsNone(unknown["cloud"])

    def test_sleep_is_not_failure(self):
        data={'ollamaReachable':False,'power':{'agentOnline':False},'deployment':{'installedVersion':'v1.3.1','windowsInstalledVersion':'v1.3.0'}}
        self.assertEqual(health.assess(data),('local_standby',set()))
    def test_versions_and_protocol(self):
        data={'ollamaReachable':True,'power':{'agentOnline':True},'deployment':{'installedVersion':'v1.3.1','windowsInstalledVersion':'v1.3.0'}}
        self.assertEqual(health.assess(data),('version_skew',{'version_mismatch'}))
        data['power']['agentProtocolCompatibility']='incompatible'
        self.assertEqual(health.assess(data)[0],'degraded')
        self.assertIn('protocol_incompatible',health.assess(data)[1])
    def test_certificate_expiry_mismatch_and_persistent_signature_event(self):
        data={'deployment':{'updateState':'checking','windowsUpdateState':'disabled','linuxCertificateExpiry':'2026-12-10T00:00:00Z','linuxCertificateFingerprint':'AA','windowsCertificateFingerprint':'BB','updateEvents':[{'component':'linux','state':'signature_failed'}]}}
        self.assertEqual(health.assess(data,datetime(2026,12,1,tzinfo=timezone.utc))[1],{'linux_update_failed','signature_failed','certificate_expiring','certificate_mismatch'})
        data['deployment']['updateState']='installed'; self.assertNotIn('signature_failed',health.assess(data)[1])
    def test_diagnostics_allowlist(self):
        data={'power':{'agentOnline':True,'transitionId':'secret-id'},'deployment':{'installedVersion':'v1.3.1','reservationId':'secret-reservation','updateEvents':[{'component':'windows','state':'installed','prompt':'secret-prompt'}]},'usage':{'provider':'secret-provider'},'token':'secret-token'}
        diag=health.diagnostics(data); self.assertNotIn('secret',repr(diag)); self.assertEqual(diag['deployment']['installedVersion'],'v1.3.1')
    def test_model_repairs(self):
        data={'ollamaReachable':True,'modelHealth':{'activeModelMissing':True,'jobFailed':True,'inventoryFresh':True}}
        self.assertEqual(health.assess(data),('degraded',{'active_model_missing','model_job_failed'}))
        data['modelHealth']={'inventoryFresh':False};data['ollamaReachable']=False
        self.assertEqual(health.assess(data),('local_standby',set()))
    def test_repair_lifecycle(self):
        # Import using real HA helpers in CI; patch only the issue/timer functions.
        try: import homeassistant.helpers.issue_registry
        except ImportError: self.skipTest('Real HA not installed locally; CI runs this test with HA')
        repairs=importlib.import_module(pkg.__name__+'.repairs'); hass=Mock(); entry=Mock(); entry.entry_id='fixture'
        c=entry.runtime_data.status; c.last_update_success=True; c.data={'deployment':{'updateState':'signature_failed'}}
        c.async_add_listener=Mock(return_value=Mock())
        with patch.object(repairs.ir,'async_create_issue') as create,patch.object(repairs.ir,'async_delete_issue') as delete,patch.object(repairs,'async_call_later') as timer,patch.object(repairs,'monotonic',return_value=0):
            repairs.register_repairs(hass,entry)
            refresh=c.async_add_listener.call_args.args[0]
            self.assertEqual({x.kwargs['translation_key'] for x in create.call_args_list},{'signature_failed','linux_update_failed'})
            create.reset_mock(); refresh(); create.assert_not_called()
            c.data={'deployment':{'updateState':'checking'}}; refresh(); create.assert_not_called()
            c.data={'deployment':{'updateState':'installed'}}; refresh(); self.assertTrue(any(x.args[-1]=='fixture_signature_failed' for x in delete.call_args_list))
            c.last_update_success=False; refresh(); timer.assert_called_once(); timer.call_args.args[2](None); self.assertEqual(create.call_args.kwargs['translation_key'],'gateway_unreachable')
            c.last_update_success=True; refresh(); self.assertTrue(any(x.args[-1]=='fixture_gateway_unreachable' for x in delete.call_args_list))
            entry.async_on_unload.call_args.args[0]()
if __name__=='__main__': unittest.main(verbosity=2)
