#!/usr/bin/env python3
"""Merge gateway Lovelace views into a full export without reformatting unrelated YAML.
Requires PyYAML. Never overwrites the input or publishes its contents.
"""
import argparse
import pathlib
import yaml

GATEWAY_PATHS = {"ai-gateway", "ai-gateway-queue", "ai-gateway-history", "ai-gateway-statistics", "ai-gateway-configuration", "ai-gateway-models"}


def added_views(view: str) -> list[dict]:
    doc = yaml.safe_load(view)
    views = doc.get('views', [doc]) if isinstance(doc, dict) else doc
    if not isinstance(views, list) or not views or any(not isinstance(v, dict) or not isinstance(v.get('path'), str) or not v['path'] for v in views):
        raise ValueError('Expected one view or a nonempty views list with paths')
    if len({v['path'] for v in views}) != len(views):
        raise ValueError('Duplicate paths in new views')
    return views


class DashboardDumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


def _string(dumper, value):
    return dumper.represent_scalar('tag:yaml.org,2002:str', value, style='|' if '\n' in value else None)


DashboardDumper.add_representer(str, _string)


def merge(original: str, view: str, replace_gateway: bool = False) -> str:
    root = yaml.safe_load(original)
    added = added_views(view)
    if not isinstance(root, dict) or not isinstance(root.get('views'), list) or not root['views'] or any(not isinstance(v, dict) for v in root['views']):
        raise ValueError('Expected a complete dashboard with a nonempty views list')
    paths = [v.get('path') for v in root['views'] if v.get('path') is not None]
    if len(set(paths)) != len(paths):
        raise ValueError('Existing dashboard has duplicate view paths; fix them before merging')
    new_paths = {v['path'] for v in added}
    replaced = []
    if replace_gateway:
        if not new_paths <= GATEWAY_PATHS or 'ai-gateway' not in new_paths:
            raise ValueError('Replacement is restricted to the known gateway views')
        for i, v in enumerate(root['views']):
            if v.get('path') in GATEWAY_PATHS:
                if v.get('title') != 'AI Gateway' and not str(v.get('title', '')).startswith('AI Gateway · '):
                    raise ValueError('Existing view occupies a gateway path with an unrelated title; refusing to remove it')
                replaced.append(i)
    if any(v.get('path') in new_paths for i, v in enumerate(root['views']) if i not in replaced):
        raise ValueError('View already exists; use --replace-gateway only for an existing gateway dashboard')

    node = yaml.compose(original, Loader=yaml.SafeLoader)
    seq = next(value for key, value in node.value if key.value == 'views')
    if not isinstance(seq, yaml.SequenceNode) or seq.flow_style or not seq.value:
        raise ValueError('Expected a nonempty block-style views list')
    lines = original.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    indices = []
    indent = None
    for item in seq.value:
        line = lines[item.start_mark.line]
        current = len(line) - len(line.lstrip(' '))
        if not line.lstrip().startswith('- ') or (indent is not None and current != indent):
            raise ValueError('Unsupported list layout; merge views manually')
        indent = current
        indices.append(starts[item.start_mark.line])
    end = seq.end_mark.index
    if end != len(original):
        end = original.rfind('\n', 0, end) + 1
    block = yaml.dump(added, Dumper=DashboardDumper, sort_keys=False, allow_unicode=True, width=120)
    block = ''.join(' ' * indent + line if line.strip() else line for line in block.splitlines(keepends=True))
    # Splice only gateway view blocks. Preserve unrelated views and top-level templates as text.
    if replaced:
        output = original
        for i in reversed(replaced):
            start, stop = indices[i], indices[i + 1] if i + 1 < len(indices) else end
            output = output[:start] + (block if i == replaced[0] else '') + output[stop:]
        expected_views = [v for i, v in enumerate(root['views']) if i not in replaced]
        expected_views[replaced[0]:replaced[0]] = added
    else:
        prefix, suffix = original[:end], original[end:]
        output = prefix + ('' if prefix.endswith('\n') else '\n') + block + suffix
        expected_views = root['views'] + added
    expected = dict(root, views=expected_views)
    if yaml.safe_load(output) != expected:
        raise ValueError('Merge validation failed; original left untouched')
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=pathlib.Path)
    parser.add_argument('output', type=pathlib.Path)
    parser.add_argument('--view', type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1] / 'home_assistant/dashboard-view.yaml')
    parser.add_argument('--replace-gateway', action='store_true', help='Replace only known AI Gateway views, preserving everything else')
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve() or args.output.exists():
        parser.error('Output must be a new file, distinct from input')
    output = merge(args.input.read_text(encoding='utf-8'), args.view.read_text(encoding='utf-8'), args.replace_gateway)
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write(output)
    print('Merged dashboard written; original unchanged.')


if __name__ == '__main__':
    main()
