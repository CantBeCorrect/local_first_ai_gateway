#!/usr/bin/env python3
"""Append the gateway view to a full Lovelace YAML export, preserving source text.
Requires PyYAML. Never overwrites the input or publishes its contents.
"""
import argparse
import pathlib
import sys
import yaml


def merge(original: str, view: str) -> str:
    root = yaml.safe_load(original)
    added = yaml.safe_load(view)
    if not isinstance(root, dict) or not isinstance(root.get('views'), list):
        raise ValueError('Expected a complete dashboard with a views list')
    if not isinstance(added, dict) or not added.get('path'):
        raise ValueError('Expected a single gateway view with a path')
    if any(v.get('path') == added['path'] for v in root['views']):
        raise ValueError('Gateway view already exists; replace that view explicitly instead')
    # Use YAML node source offsets to locate the existing block-sequence. This
    # preserves every unrelated comment, card and template instead of re-dumping.
    node = yaml.compose(original)
    seq = next(value for key, value in node.value if key.value == 'views')
    if not isinstance(seq, yaml.SequenceNode) or seq.flow_style or not seq.value:
        raise ValueError('Expected a nonempty block-style views list')
    first = seq.value[0].start_mark
    line = original.splitlines()[first.line]
    indent = len(line) - len(line.lstrip(' '))
    if not line.lstrip().startswith('- '):
        raise ValueError('Unsupported list layout; merge the standalone view manually')
    block = yaml.safe_dump([added], sort_keys=False, allow_unicode=True, width=1000)
    block = ''.join(' ' * indent + line if line.strip() else line for line in block.splitlines(keepends=True))
    offset = seq.end_mark.index
    # end_mark may be positioned at a following key after its indentation.
    if offset != len(original):
        offset = original.rfind('\n', 0, offset) + 1
    prefix, suffix = original[:offset], original[offset:]
    output = prefix + ('' if prefix.endswith('\n') else '\n') + block + suffix
    expected = dict(root)
    expected['views'] = root['views'] + [added]
    if yaml.safe_load(output) != expected:
        raise ValueError('Merge validation failed; original left untouched')
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=pathlib.Path)
    parser.add_argument('output', type=pathlib.Path)
    parser.add_argument('--view', type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1] / 'home_assistant/dashboard-view.yaml')
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve() or args.output.exists():
        parser.error('Output must be a new file, distinct from input')
    output = merge(args.input.read_text(encoding='utf-8'), args.view.read_text(encoding='utf-8'))
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write(output)
    print('Merged dashboard written; original unchanged.')


if __name__ == '__main__':
    main()
