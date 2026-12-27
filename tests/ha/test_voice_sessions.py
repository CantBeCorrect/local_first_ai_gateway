"""Pure Python tests of HA event bridge; no real HA installation needed."""
import asyncio
import importlib.util
import pathlib
import types
import unittest

spec = importlib.util.spec_from_file_location('voice_sessions', pathlib.Path(__file__).resolve().parents[2] / 'custom_components/local_first_ai_gateway/voice_sessions.py')
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)

class FakeHass:
    def __init__(self): self.tasks=[]
    def async_create_task(self, coro): self.tasks.append(asyncio.create_task(coro))
    async def drain(self):
        tasks,self.tasks=self.tasks,[]
        await asyncio.gather(*tasks)

class Api:
    def __init__(self): self.calls=[]
    async def request(self,path,**kwargs): self.calls.append((path,kwargs))

class VoiceBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass=FakeHass(); self.api=Api()
        self.bridge=mod.VoiceSessionBridge(self.hass,types.SimpleNamespace(entry_id='gateway-entry'),self.api,['assist_satellite.a','assist_satellite.b'],['assist_satellite.b'])
    async def observe(self,entity,phase):
        self.bridge._observe(entity,phase)
        await self.hass.drain()
        return self.api.calls[-1][1]['data']
    async def test_satellite_label_is_entry_scoped_and_unambiguous(self):
        event = await self.observe("assist_satellite.a", "processing")
        registry = types.SimpleNamespace(async_get=lambda entity: types.SimpleNamespace(device_id=entity[-1]))
        tag = mod.assist_tag("gateway-entry", "my-chat", "a", self.bridge.entities, registry)
        self.assertIn(event["satellite"], tag)
        self.assertNotIn("my-chat", tag)
        self.assertNotIn("assist_satellite", tag)
        rows = [{"satelliteKey": event["satellite"]}]
        mod.label_satellites(rows, "other-entry", self.bridge.entities)
        self.assertNotIn("satelliteEntityId", rows[0])
        mod.label_satellites(rows, "gateway-entry", self.bridge.entities)
        self.assertEqual(rows[0]["satelliteEntityId"], "assist_satellite.a")
        registry.async_get = lambda _: types.SimpleNamespace(device_id="a")
        self.assertEqual(mod.assist_tag("gateway-entry", None, "a", self.bridge.entities, registry), "")

    async def test_real_playback_and_followup(self):
        first=await self.observe('assist_satellite.a','listening')
        for phase in ('processing','responding','idle'):
            event=await self.observe('assist_satellite.a',phase)
            self.assertEqual(event['session'],first['session']); self.assertEqual(event['phase'],phase)
        event=await self.observe('assist_satellite.a','listening')
        self.assertNotEqual(first['session'],event['session']);self.assertEqual(first['satellite'],event['satellite'])
        self.assertEqual(set(event),{'satellite','session','phase'})
    async def test_second_satellite_and_unreliable_idle(self):
        one=await self.observe('assist_satellite.a','processing')
        two=await self.observe('assist_satellite.b','processing')
        self.assertNotEqual(one['satellite'],two['satellite'])
        self.assertEqual((await self.observe('assist_satellite.b','idle'))['phase'],'idle_estimated')
        self.assertEqual(self.bridge.sessions['assist_satellite.a'][1],'processing')
    async def test_stale_updates_coalesced_and_unavailable_does_not_renew(self):
        self.bridge._observe('assist_satellite.a','listening')
        self.bridge._observe('assist_satellite.a','processing')
        await self.hass.drain()
        self.assertEqual(len(self.api.calls),1)
        self.assertEqual(self.api.calls[0][1]['data']['phase'],'processing')
        await self.observe('assist_satellite.a','unavailable')
        self.assertEqual(len(self.api.calls),1)
        self.bridge.close()
        self.bridge._observe('assist_satellite.a','responding')
        await self.hass.drain(); self.assertEqual(len(self.api.calls),1)

    async def test_arbitration_reference_negotiation_one_use_replacement_and_unload(self):
        # Without capability negotiation, registration is skipped cleanly.
        await self.observe('assist_satellite.a', 'listening')
        ref_none = await self.bridge.async_register_arbitration_decision(
            'assist_satellite.a', wake_id='wake-1', decision='winner', arb_run_id='obs-1-a-1'
        )
        self.assertIsNone(ref_none)

        # Enable negotiated capability and register decision
        self.bridge.gateway_capabilities = {'arbitrationDecisions': True}
        self.api.request = self._make_arb_api()
        ref1 = await self.bridge.async_register_arbitration_decision(
            'assist_satellite.a', wake_id='wake-1', decision='winner', arb_run_id='obs-1-a-1'
        )
        self.assertIsNotNone(ref1)
        registry = types.SimpleNamespace(async_get=lambda entity: types.SimpleNamespace(device_id=entity[-1]))
        tag1 = self.bridge.consume_arbitration_ref('a', registry)
        self.assertIn(f'[lfag-arb-v1:{ref1}]', tag1)
        # One-use: second consume returns empty string
        self.assertEqual(self.bridge.consume_arbitration_ref('a', registry), '')

        # Replacement by a new listening turn invalidates prior reference
        ref2 = await self.bridge.async_register_arbitration_decision(
            'assist_satellite.a', wake_id='wake-2', decision='winner', arb_run_id='obs-1-a-2'
        )
        self.assertIsNotNone(ref2)
        await self.observe('assist_satellite.a', 'idle')
        self.assertEqual(self.bridge.consume_arbitration_ref('a', registry), '')

        # Unload clears references and triggers remote cleanup
        await self.observe('assist_satellite.a', 'listening')
        ref3 = await self.bridge.async_register_arbitration_decision(
            'assist_satellite.a', wake_id='wake-3', decision='winner', arb_run_id='obs-1-a-3'
        )
        self.assertIsNotNone(ref3)
        self.bridge.close()
        await self.hass.drain()
        self.assertEqual(self.bridge.arbitration_refs, {})
        self.assertTrue(any(path == '/gateway/manage/voice/arbitration' and kw.get('method') == 'DELETE' for path, kw in self.api.calls))

    def _make_arb_api(self):
        async def _req(path, **kwargs):
            self.api.calls.append((path, kwargs))
            if path == '/gateway/manage/voice/arbitration':
                return {'registered': True}
            return {'accepted': True, 'capabilities': {'arbitrationDecisions': True}}
        return _req

if __name__=='__main__': unittest.main(verbosity=2)
