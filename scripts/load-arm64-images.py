#!/usr/bin/env python3
"""Fetch public, versioned ARM64 images on the host and load them into Rancher Desktop."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

MIRROR = 'greptime-registry.cn-hangzhou.cr.aliyuncs.com'
HUB = 'registry-1.docker.io'
IMAGES = {
    'operator': (MIRROR, 'greptime/greptimedb-operator', 'v1.3.0'),
    'initializer': (MIRROR, 'greptime/greptimedb-initializer', 'v1.3.0'),
    'greptime': (MIRROR, 'greptime/greptimedb', 'v1.3.2'),
    'rustfs': (HUB, 'rustfs/rustfs', '1.0.7'),
    'rc': (HUB, 'rustfs/rc', 'v0.1.38'),
    'python': (HUB, 'library/python', '3.13.18-alpine3.23'),
}
ACCEPT = ', '.join(('application/vnd.oci.image.index.v1+json', 'application/vnd.oci.image.manifest.v1+json',
                   'application/vnd.docker.distribution.manifest.list.v2+json',
                   'application/vnd.docker.distribution.manifest.v2+json'))
DOCKER = ['docker', '--context', 'rancher-desktop']


class Registry:
    def __init__(self, host, repo):
        self.base = f'https://{host}/v2/{repo}'
        self.token = None

    def fetch(self, path):
        def request():
            req = urllib.request.Request(self.base + path, headers={'Accept': ACCEPT})
            if self.token:
                req.add_unredirected_header('Authorization', 'Bearer ' + self.token)
            return urllib.request.urlopen(req, timeout=20)
        try:
            return request()
        except urllib.error.HTTPError as exc:
            challenge = exc.headers.get('WWW-Authenticate', '')
            if exc.code != 401 or not challenge.startswith('Bearer '):
                raise
            fields = dict(re.findall(r'(\w+)="([^"]+)"', challenge))
            realm = fields.pop('realm')
            if urllib.parse.urlsplit(realm).scheme != 'https':
                raise ValueError('Registry token endpoint is not HTTPS')
            with urllib.request.urlopen(realm + '?' + urllib.parse.urlencode(fields), timeout=20) as response:
                result = json.load(response)
            self.token = result.get('token') or result['access_token']
            return request()

    def read_json(self, path, desc=None):
        with self.fetch(path) as response:
            data = response.read()
        if desc:
            if len(data) != desc['size'] or 'sha256:' + hashlib.sha256(data).hexdigest() != desc['digest']:
                raise ValueError('Image manifest checksum mismatch')
        return json.loads(data)

    def blob(self, directory, desc):
        digest = desc['digest']
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            raise ValueError('Unexpected blob digest')
        target = directory / digest[7:]
        if self.base.startswith(f'https://{HUB}/'):
            if not self.token:
                raise ValueError('Expected a Docker Hub registry token from manifest resolution')
            url = self.base + '/blobs/' + digest
            subprocess.run(['curl', '--config', '-', '--fail', '--silent', '--location',
                            '--retry', '2', '--max-time', '150', '--output', str(target)],
                           input=f'url = "{url}"\nheader = "Authorization: Bearer {self.token}"\n',
                           text=True, check=True, timeout=470)
            with target.open('rb') as data:
                actual = hashlib.file_digest(data, 'sha256').hexdigest()
            if actual != digest[7:] or target.stat().st_size != desc['size']:
                raise ValueError('Image blob checksum mismatch')
            return target
        for attempt in range(3):
            try:
                with self.fetch('/blobs/' + digest) as response, target.open('wb') as output:
                    while chunk := response.read(1024 * 1024):
                        output.write(chunk)
                with target.open('rb') as data:
                    actual = hashlib.file_digest(data, 'sha256').hexdigest()
                if actual != digest[7:] or target.stat().st_size != desc['size']:
                    raise ValueError('Image blob checksum mismatch')
                return target
            except (OSError, ValueError) as exc:
                if isinstance(exc, urllib.error.HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                    raise
                if attempt == 2:
                    raise


def arm64_descriptor(index):
    return next(item for item in index['manifests']
                if item.get('platform', {}).get('architecture') == 'arm64' and item['platform'].get('os') == 'linux')


def load(key):
    host, repo, tag = IMAGES[key]
    target = f'docker.io/{repo}:{tag}'
    present = subprocess.run([*DOCKER, 'image', 'inspect', '--format', '{{.Os}}/{{.Architecture}}', target],
                             capture_output=True, text=True, timeout=20)
    if present.returncode == 0 and present.stdout.strip() == 'linux/arm64':
        print(f'{key}: ARM64 image already present', flush=True)
        return
    registry = Registry(host, repo)
    platform = arm64_descriptor(registry.read_json('/manifests/' + tag))
    if host != HUB:
        expected = arm64_descriptor(Registry(HUB, repo).read_json('/manifests/' + tag))
        if platform['digest'] != expected['digest']:
            raise ValueError('Official registries disagree on the ARM64 manifest digest')
    manifest = registry.read_json('/manifests/' + platform['digest'], platform)
    print(f'{key}: Downloading and verifying {len(manifest["layers"])} layers', flush=True)
    with tempfile.TemporaryDirectory(prefix='image-', dir=Path(__file__).resolve().parents[1] / '.chart-cache') as tmp:
        directory = Path(tmp)
        config = registry.blob(directory, manifest['config'])
        details = json.loads(config.read_bytes())
        if (details['os'], details['architecture']) != ('linux', 'arm64'):
            raise ValueError('Unexpected image architecture')
        layers = [registry.blob(directory, desc) for desc in manifest['layers']]
        archive = directory / 'docker.tar'
        with tarfile.open(archive, 'w') as tar:
            tar.add(config, f'{config.name}.json')
            for layer in layers:
                tar.add(layer, f'{layer.name}.tar.gz')
            content = json.dumps([{'Config': f'{config.name}.json', 'RepoTags': [target],
                                   'Layers': [f'{layer.name}.tar.gz' for layer in layers]}]).encode()
            entry = tarfile.TarInfo('manifest.json')
            entry.size = len(content)
            tar.addfile(entry, io.BytesIO(content))
        subprocess.run([*DOCKER, 'load', '--input', str(archive)], check=True, timeout=180)
        result = subprocess.check_output([*DOCKER, 'image', 'inspect', '--format', '{{.Os}}/{{.Architecture}}', target],
                                         text=True, timeout=20).strip()
        if result != 'linux/arm64':
            raise ValueError('Imported image is not linux/arm64')
        print(f'{key}: Imported and verified the ARM64 image', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('images', nargs='+', choices=IMAGES)
    args = parser.parse_args()
    (Path(__file__).resolve().parents[1] / '.chart-cache').mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {key: pool.submit(load, key) for key in dict.fromkeys(args.images)}
        failed = False
        for key, job in jobs.items():
            try:
                job.result()
            except Exception as exc:
                failed = True
                print(f'{key}: Download or import failed ({type(exc).__name__})', file=sys.stderr, flush=True)
        return int(failed)


if __name__ == '__main__':
    sys.exit(main())
