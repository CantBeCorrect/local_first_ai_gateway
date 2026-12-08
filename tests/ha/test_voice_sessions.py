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

if __name__=='__main__': unittest.main(verbosity=2)
