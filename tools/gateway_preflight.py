#!/usr/bin/env python3
"""Gateway inference preflight from a trusted LAN client; standard library only.
Default: metadata/readiness checks, never inference. --profile explicitly runs one
synthetic text request; cloud-eligible profiles require --allow-cloud or a local-only header.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request




def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('url', help='Gateway base URL, without /api or /v1')
    p.add_argument('--profile', help='Profile advertised by /gateway/profiles')
    p.add_argument('--allow-cloud', action='store_true', help='Permit an explicitly cloud-eligible synthetic test to incur API charges')
    p.add_argument('--timeout', type=int, default=300)
    args = p.parse_args()
    if args.allow_cloud and not args.profile:
        p.error('--allow-cloud requires --profile')
    if not 1 <= args.timeout <= 3600:
        p.error('timeout must be 1–3600 seconds')
    base = args.url.rstrip('/')
    token = os.environ.get("GATEWAY_INFERENCE_TOKEN")
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(NoRedirect())
    def call(path, body=None, headers=None, timeout=15):
        req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Content-Type':'application/json', **({'Authorization':'Bearer '+token} if token and path.startswith('/api/') else {}), **(headers or {})})
        try:
            with opener.open(req, timeout=timeout) as response:
                return response.status, response.headers, json.loads(response.read(4 * 1024 * 1024))
        except urllib.error.HTTPError as error:
            return error.code, error.headers, None
        except (OSError, ValueError) as error:
            print(f'{path}: {type(error).__name__}', file=sys.stderr)
            return 0, {}, None
    failed = False
    profiles = set()
    for path in ('/health', '/gateway/status', '/api/version', '/gateway/profiles', '/api/tags'):
        code, h, doc = call(path)
        print(f'{path}: HTTP {code}', f'cache={h.get("X-Gateway-Cache", "-")}')
        if code != 200 or doc is None:
            failed = True
            continue
        if path == '/gateway/status':
            print('  ', {k: doc.get(k) for k in ('ollamaReachable','localModelReady','warmupStage','cloudEnabled','queue','active')})
        elif path == '/api/tags':
            models = {m.get('model') or m.get('name') for m in doc.get('models', [])}
            missing = {f'gateway-{name}:latest' for name in sorted(profiles)} - models
            print('  missing aliases:', ', '.join(sorted(missing)) or 'none')
            failed |= bool(missing)
        elif path == '/gateway/profiles':
            for profile in doc:
                alias = profile.get('model', '')
                if alias.startswith('gateway-') and alias.endswith(':latest'):
                    profiles.add(alias[8:-7])
                print('  ', {k: profile.get(k) for k in ('model','localWaitSeconds','allowCloud','cloudEnabled')})
    for profile in sorted(profiles):
        alias = f'gateway-{profile}:latest'
        code, h, doc = call('/api/show', {'model':alias})
        print(f'/api/show {alias}: HTTP {code} cache={h.get("X-Gateway-Cache", "-")}',
              'capabilities=' + str(doc.get('capabilities', [])) if isinstance(doc, dict) else '')
        failed |= code != 200
    if failed:
        print('Metadata preflight failed. Check gateway configuration, HA reachability, and prime metadata once with desktop awake. No inference sent.')
        return 1
    if args.profile and args.profile not in profiles:
        p.error('Unknown profile. Available: ' + (', '.join(sorted(profiles)) or 'none (routing disabled)'))
    if args.profile:
        alias = f'gateway-{args.profile}:latest'
        headers = {} if args.allow_cloud and not args.profile.startswith('private') and args.profile != 'voice-private' else {'X-Gateway-Privacy':'local-only'}
        code, h, doc = call('/api/chat', {'model':alias,'messages':[{'role':'user','content':'Reply with GATEWAY_OK only.'}], 'stream':False,'options':{'num_ctx':4096}}, headers, args.timeout)
        route = h.get('X-Gateway-Route','unknown')
        print(f'Inference: HTTP {code}, route={route}, request={h.get("X-Gateway-Request-Id","-")}')
        if headers and route == 'cloud':
            print('ERROR: local-only test routed to cloud', file=sys.stderr)
            return 1
        if code != 200 or not isinstance(doc, dict):
            return 1
        matched = 'GATEWAY_OK' in (doc.get('message', {}).get('content') or '')
        print('Expected marker returned:', matched)
        if not matched:
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
