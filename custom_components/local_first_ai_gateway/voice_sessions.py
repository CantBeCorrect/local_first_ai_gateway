"""Opt-in per-satellite playback leases; never inspect or transmit speech content."""
import asyncio
import hashlib
import uuid

ACTIVE = {"listening", "processing", "responding"}


class VoiceSessionBridge:
    def __init__(self, hass, entry, api, entities, estimate_only=()):
        self.hass, self.entry, self.api = hass, entry, api
        self.entities = set(entities)
        self.estimate_only = set(estimate_only)
        self.sessions = {}
        self.locks = {entity: asyncio.Lock() for entity in self.entities}
        self.closed = False
        self.unsubscribe = None
        self.task = None

    def start(self):
        from homeassistant.helpers.event import async_track_state_change_event
        from homeassistant.core import callback

        @callback
        def changed(event):
            if self.closed:
                return
            state = event.data.get("new_state")
            if state is not None:
                self._observe(state.entity_id, state.state)

        self.unsubscribe = async_track_state_change_event(self.hass, list(self.entities), changed)
        for entity in self.entities:
            state = self.hass.states.get(entity)
            if state is not None:
                self._observe(entity, state.state)
        self.task = self.hass.async_create_background_task(self._loop(), "gateway voice lease heartbeat")
        self.entry.async_on_unload(self.close)

    def _observe(self, entity, phase):
        if self.closed or entity not in self.entities:
            return
        previous = self.sessions.get(entity)
        if phase in ACTIVE:
            # A new listening turn after responding/idle is a new bounded session.
            new = previous is None or previous[1] == "idle" or (phase == "listening" and previous[1] == "responding")
            current = (uuid.uuid4().hex if new else previous[0], phase)
        elif phase == "idle" and previous and previous[1] in ACTIVE:
            current = (previous[0], "idle")
        else:
            return  # unavailable/unknown: let the bounded gateway lease expire
        self.sessions[entity] = current
        self.hass.async_create_task(self._send(entity, current))

    async def _send(self, entity, expected):
        async with self.locks[entity]:
            if self.closed or self.sessions.get(entity) != expected:
                return
            satellite = hashlib.sha256(f"{self.entry.entry_id}:{entity}".encode()).hexdigest()
            try:
                await self.api.request("/gateway/manage/voice/session", method="POST", timeout=3, data={
                    "satellite": satellite, "session": expected[0], "phase": "idle_estimated" if expected[1] == "idle" and entity in self.estimate_only else expected[1]})
            except Exception:  # connectivity failure: bounded lease expires; active phase retried
                return

    async def _loop(self):
        while not self.closed:
            await asyncio.sleep(8)
            reports = []
            for entity, current in list(self.sessions.items()):
                state = self.hass.states.get(entity)
                if current[1] in ACTIVE and state is not None and state.state == current[1]:
                    reports.append(self._send(entity, current))
            await asyncio.gather(*reports)

    def close(self):
        self.closed = True
        if self.unsubscribe:
            self.unsubscribe()
        if self.task:
            self.task.cancel()
