"""Enumerate repository-owned entities from actual declarations, without importing HA.
The selected trusted declarations/setup bodies run with inert entity factories;
no network, HA instance, or configuration is needed. Actual HA imports are tested separately.
"""
import ast
import asyncio
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / 'custom_components/local_first_ai_gateway'


def nodes(filename):
    return ast.parse((COMPONENT / filename).read_text()).body


def run_nodes(items, scope):
    exec(compile(ast.Module(body=items, type_ignores=[]), '<entity declarations>', 'exec'), scope)


def setting_specs():
    scope = {'__name__': __name__, 'dataclass': dataclass}
    for node in nodes('const.py'):
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id in ('PROFILE_NAMES', 'PRIORITIES'):
            scope[node.targets[0].id] = ast.literal_eval(node.value)
    selected = []
    for node in nodes('entities.py'):
        if isinstance(node, ast.ClassDef) and node.name == 'Setting' or isinstance(node, ast.FunctionDef) and node.name == 'number' or isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'SETTINGS' or isinstance(node, ast.For):
            selected.append(node)
    run_nodes(selected, scope)
    return scope['SETTINGS']


def option_specs():
    scope = {'__name__': __name__, 'dataclass': dataclass, 'Any': Any}
    run_nodes(nodes('const.py'), scope)
    for node in nodes('dynamic_entities/scope.py'):
        if isinstance(node, ast.Assign) and node.targets[0].id in ('PROTECTION_LABELS', 'BROAD_OFF_DOMAINS'):
            scope[node.targets[0].id] = ast.literal_eval(node.value)
    run_nodes([node for node in nodes('entities.py')
               if (isinstance(node, ast.ClassDef) and node.name == 'OptionSetting')
               or (isinstance(node, ast.Assign) and node.targets[0].id == 'OPTION_SETTINGS')], scope)
    return scope['OPTION_SETTINGS']


def option_id(spec):
    # The existing _opt_ unique IDs use stable keys. HA generates the
    # default entity IDs from the device and display names instead.
    slug = re.sub(r'[^a-z0-9]+', '_', spec.name.lower()).strip('_')
    return f'{spec.kind}.local_first_ai_gateway_{slug}'


def inventory():
    result = []
    def add(kind, key, name):
        # Names here are ASCII; HA's slugification lowercases and separates words.
        slug = re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_')
        if slug != key:
            raise AssertionError(f'Entity {kind}.{key} generates unexpected default name {slug}')
        result.append(f'{kind}.local_first_ai_gateway_{key}')
    for spec in setting_specs():
        add(spec.kind, spec.key, spec.name)
    result.extend(option_id(spec) for spec in option_specs())
    for domain in ('sensor', 'binary_sensor', 'button'):
        def sensor_factory(entry, source, key, name, *_args, **_kwargs):
            add(domain, key, name)
        def button_factory(entry, key, name, *_args, **_kwargs):
            add(domain, key, name)
        scope = {'GatewaySensor':sensor_factory, 'GatewayLocalSensor':button_factory, 'GatewayBinarySensor':sensor_factory, 'GatewayConnectivity':sensor_factory, 'GatewayButton':button_factory,
                 'BinarySensorDeviceClass': SimpleNamespace(CONNECTIVITY='connectivity'),
                 'queue_attributes':None, 'provider_attributes':None, 'usage_attributes':None, 'usage_value':lambda *args:None}
        fn = next(node for node in nodes(domain+'.py') if isinstance(node, ast.AsyncFunctionDef) and node.name == 'async_setup_entry')
        run_nodes([fn], scope)
        asyncio.run(scope['async_setup_entry'](None,None,lambda _:None))
    assert len(result)==len(set(result)), 'Duplicate entity IDs'
    return sorted(result)


if __name__ == '__main__':
    print('\n'.join(inventory()))
