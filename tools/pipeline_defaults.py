"""Generate the frontend's reset values from the gateway's built-in RuntimeSettings."""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/ha"))
from entity_inventory import setting_specs


def defaults():
    source = (ROOT / "Management/RuntimeSettings.cs").read_text()
    scalars = {}
    for kind, name, literal in re.findall(
        r'public (bool|int|string) (\w+) \{ get; init; \}(?: = ([^;]+);)?', source
    ):
        scalars[name[0].lower() + name[1:]] = json.loads(literal) if literal else {"int": 0, "bool": False}[kind]
    signature = re.search(r'record ProfileSettings\((.+)\);', source)[1]
    common = {k[0].lower() + k[1:]: json.loads(v) for k, v in re.findall(r'(\w+) = ([^,]+)', signature)}
    profiles = {}
    for name, priority, wait, cloud, extras in re.findall(
        r'\["([\w-]+)"\] = new\("(\w+)", (\d+), (true|false), \[\]([^)]*)\)', source
    ):
        extra_values = {k[0].lower() + k[1:]: json.loads(v) for k, v in re.findall(r'(\w+):([^,]+)', extras)}
        profiles[name] = dict(common, priority=priority, localWaitSeconds=int(wait),
                              allowCloud=json.loads(cloud), **extra_values)
    scalars["profiles"] = profiles
    result = {}
    for spec in setting_specs():
        if spec.key.startswith("history_") and spec.key not in {"history_retention_days", "history_max_rows"}:
            continue
        value = scalars
        for key in spec.path:
            value = value[key]
        result[spec.key] = value
    return json.dumps(result, indent=2, sort_keys=True)


if __name__ == "__main__":
    card = ROOT / "custom_components/local_first_ai_gateway/frontend/pipeline-card.js"
    text = card.read_text()
    result = re.sub(r"const DEFAULTS = \{.*?\};", "const DEFAULTS = " + defaults() + ";", text, count=1, flags=re.S)
    if "--check" in sys.argv:
        assert result == text and "const DEFAULTS = " in text, "Run python tools/pipeline_defaults.py"
    else:
        card.write_text(result)
