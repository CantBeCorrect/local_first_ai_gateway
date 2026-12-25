"""One-shot voice benchmark. Build authorized LLM data without starting an Assist turn."""

import asyncio
from uuid import uuid4

from .api import GatewayError


def _probes(tools):
    """Only score examples valid under the agent's actual argument schemas."""
    from jsonschema import Draft202012Validator

    examples = [
        ("find_entities", "Find devices named Blue Lantern.", {"query": "Blue Lantern"}),
        ("search_entities", "Find devices named Blue Lantern.", {"query": "Blue Lantern"}),
        ("get_area_entities", "List devices in the Garden Room.", {"area": "Garden Room"}),
        ("HassTurnOn", "Turn on Blue Lantern.", {"name": "Blue Lantern"}),
        ("HassTurnOff", "Turn off Blue Lantern.", {"name": "Blue Lantern"}),
        ("GetDateTime", "What time is it now?", {}),
        ("GetLiveContext", "What is the current state of my home?", {}),
    ]
    probes = []
    for tool in tools:
        fn = tool["function"]
        schema = fn["parameters"]
        for name, prompt, args in examples:
            if fn["name"].split(".")[-1] != name:
                continue
            if args.keys() <= schema.get("properties", {}).keys() and Draft202012Validator(schema).is_valid(args):
                probes.append({"prompt": prompt, "tool": fn["name"], "arguments": args})
    return probes[:3]


def choices(hass, gateway_url=None):
    from homeassistant.helpers import entity_registry as er

    from .dynamic_entities.scope import normalize_url_origin

    registry = er.async_get(hass)
    origin = normalize_url_origin(gateway_url)

    def same_gateway(item):
        entry = hass.config_entries.async_get_entry(item.config_entry_id) if item.config_entry_id else None
        return origin and entry and normalize_url_origin(entry.data.get("url")) == origin

    def options(domain, platform):
        return sorted(
            name for name in hass.states.async_entity_ids(domain)
            if (item := registry.async_get(name)) and item.platform == platform
            and hass.states.get(name).state != "unavailable"
            and (domain != "conversation" or same_gateway(item))
        )

    return {"agents": options("conversation", "ollama"), "speech": options("tts", "wyoming")}


async def _prepare(hass, user_id, agent_id, speech, overlap, gateway_url, *, run=None):
    """Render a detached system prompt under the initiating user or live pipeline context."""
    from homeassistant.components import conversation
    from homeassistant.components.conversation.chat_log import current_chat_log
    from homeassistant.components.ollama.const import CONF_NUM_CTX, CONF_THINK, DEFAULT_NUM_CTX
    from homeassistant.components.ollama.entity import _format_tool
    from homeassistant.const import CONF_LLM_HASS_API, CONF_PROMPT
    from homeassistant.core import Context

    available = choices(hass, gateway_url)
    if run is not None and agent_id not in available["agents"]:
        agent_id = conversation.async_get_agent(hass, agent_id).entity_id
    if agent_id not in available["agents"] or (speech and speech not in available["speech"]):
        raise ValueError
    agent = conversation.async_get_agent(hass, agent_id)
    settings = {**agent.entry.data, **agent.subentry.data}
    # A detached log avoids both conversation history and the agent's tool executor.
    log = conversation.ChatLog(hass, uuid4().hex)
    request = conversation.ConversationInput(
        text="", context=run.context if run is not None else Context(user_id=user_id), conversation_id=log.conversation_id,
        device_id=run.device_id if run is not None else None,
        satellite_id=run.satellite_id if run is not None else None,
        language=run.pipeline.conversation_language if run is not None else hass.config.language,
        agent_id=agent_id,
    )
    token = current_chat_log.set(log)
    try:
        await log.async_provide_llm_data(
            request.as_llm_context("ollama"), settings.get(CONF_LLM_HASS_API),
            settings.get(CONF_PROMPT), None,
        )
    finally:
        current_chat_log.reset(token)
    tools = [_format_tool(tool, log.llm_api.custom_serializer) for tool in log.llm_api.tools] if log.llm_api else []
    data = {
        "systemPrompt": log.content[0].content, "tools": tools,
        "context": int(settings.get(CONF_NUM_CTX, DEFAULT_NUM_CTX)),
        "think": settings.get(CONF_THINK),
    }
    if run is not None:
        return {**data, "alias": settings["model"]}
    return {**data, "probes": _probes(tools), "synthesize": bool(speech), "overlapMs": overlap}


async def _first_audio(hass, speech, text):
    from homeassistant.components import tts

    if speech not in choices(hass)["speech"]:
        return False

    async def message():
        yield text

    stream = tts.async_create_stream(hass, speech, options={tts.ATTR_PREFERRED_FORMAT: "wav"})
    stream.async_set_message_stream(message())
    # Wyoming emits a 44-byte WAV header separately for streaming voices.
    header = bytearray()
    async for chunk in stream.async_stream_result():
        header.extend(chunk[:45-len(header)])
        if len(header) > 44:
            return header[:4] == b"RIFF" and header[8:12] == b"WAVE" and header[36:40] == b"data"
    return False


async def _synthesize(hass, api, job, speech):
    """Acknowledge the first audio bytes without creating a playback request."""
    seq, ready = 0, False
    while True:
        try:
            item = await api.request(
                "/gateway/manage/models/voice-audio", method="POST",
                data={"job": job, "sequence": seq, "ready": ready}, timeout=18,
            )
        except GatewayError:
            return  # The gateway times out and releases the runner.
        if item.get("waiting"):
            seq = 0
            continue
        if item.get("finished"):
            return
        seq = item["sequence"]
        try:
            async with asyncio.timeout(25):
                ready = await _first_audio(hass, speech, item["text"])
        except Exception:
            ready = False  # Never include engine errors or speech content in logs.


async def start(hass, entry, user_id, msg):
    if not msg["confirm"]:
        raise GatewayError("invalid_value")
    api = entry.runtime_data.settings.api
    speech = msg.get("speech")
    try:
        data = await _prepare(hass, user_id, msg.get("agent"), speech, msg["overlap_ms"], api.url)
    except Exception:
        raise GatewayError("voice_configuration") from None
    result = await api.request("/gateway/manage/models/job", method="POST", data={
        "kind": "voice", "model": msg["model"], "confirm": True, "wake": msg["wake"], "voice": data,
    })
    if speech:
        entry.async_create_background_task(hass, _synthesize(hass, api, result["id"], speech), "voice benchmark speech")
    return {"id": result["id"]}
