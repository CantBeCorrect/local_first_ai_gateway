#!/usr/bin/env python3
"""Verify a release against a locally provisioned DER RSA certificate, never a downloaded key."""
import argparse
import hashlib
import pathlib
import re
import subprocess
import tempfile

ASSETS = (
    'local-first-ai-gateway-linux-x64.tar.gz',
    'local-first-ai-gateway-linux-x64.tar.gz.sha256',
    'local-first-ai-gateway-windows-x64.zip',
    'local-first-ai-gateway-windows-x64.zip.sha256',
    'local-first-ai-gateway-home-assistant.zip',
)
TAG = r'v(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})'


def verify(directory, cert, repo, tag, asset):
    directory, cert = pathlib.Path(directory), pathlib.Path(cert)
    if not re.fullmatch(TAG, tag) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) or asset not in ASSETS:
        raise ValueError('Unexpected release identity')
    manifest, signature = directory/'release-manifest.txt', directory/'release-manifest.sig'
    for path, limit in ((cert, 16384), (manifest, 8192), (signature, 1024)):
        if not path.is_file() or not 0 < path.stat().st_size <= limit:
            raise ValueError(f'Missing or oversized trust material: {path.name}')
    with tempfile.TemporaryDirectory() as work:
        pub = pathlib.Path(work)/'pub.pem'
        pub.write_bytes(subprocess.check_output(['/usr/bin/openssl', 'x509', '-inform', 'DER', '-in', str(cert), '-pubkey', '-noout']))
        subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-verify', str(pub), '-signature', str(signature), '-sigopt', 'rsa_padding_mode:pkcs1', str(manifest)], check=True, stdout=subprocess.DEVNULL)
    lines = manifest.read_bytes().decode('ascii').split('\n')
    if len(lines) != 4+len(ASSETS)+1 or lines[:3] != ['local-first-ai-gateway-release-v1', 'repository='+repo, 'version='+tag] or not re.fullmatch(r'commit=[a-f0-9]{40}', lines[3]) or lines[-1]:
        raise ValueError('Signed manifest identity or format mismatch')
    hashes = {}
    for name, line in zip(ASSETS, lines[4:-1]):
        match = re.fullmatch(r'([a-f0-9]{64})  '+re.escape(name), line)
        if not match:
            raise ValueError('Invalid signed asset list')
        hashes[name] = match[1]
    with (directory/asset).open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    if digest != hashes[asset]:
        raise ValueError('Signed asset digest mismatch')
    print(f'Authenticated {repo} {tag} {asset} ({lines[3]})')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('directory', 'cert', 'repo', 'tag', 'asset'):
        parser.add_argument(arg)
    a = parser.parse_args()
    verify(a.directory, a.cert, a.repo, a.tag, a.asset)
