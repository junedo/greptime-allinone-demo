#!/usr/bin/env python3
"""Create only this demo's Kubernetes Secrets without echoing generated values."""
import base64
import json
import secrets
import subprocess
import sys

NAMESPACE = 'greptime-allinone-demo'
KUBECTL = ['kubectl', '--context', 'rancher-desktop', '-n', NAMESPACE, '--request-timeout=15s']


def main():
    username = 'greptime_demo'
    password = secrets.token_hex(24)
    configurations = {
        'rustfs-admin': {'access-key-id': 'demo-admin-' + secrets.token_hex(6), 'secret-access-key': secrets.token_hex(24)},
        'greptime-rustfs-s3': {'access-key-id': 'demo-data-' + secrets.token_hex(6), 'secret-access-key': secrets.token_hex(24)},
        'greptime-frontend-auth': {'passwd': f'{username}={password}\n'},
        'greptime-client': {'username': username, 'password': password},
        'greptime-grafana': {'admin-password': secrets.token_hex(24)},
    }
    names = subprocess.check_output([*KUBECTL, 'get', 'secret', *configurations, '--ignore-not-found', '-o', 'name'], text=True).splitlines()
    if len(names) == len(configurations):
        print('Kept all five existing demo Secrets. Credentials were not changed.')
        return
    if names:
        sys.exit('Some demo Secrets already exist; nothing was changed. Create the missing Secrets first. '
                 'The database credentials must match passwd.')
    objects = [{'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': name, 'namespace': NAMESPACE},
                'type': 'Opaque', 'data': {key: base64.b64encode(value.encode()).decode() for key, value in fields.items()}}
               for name, fields in configurations.items()]
    result = subprocess.run([*KUBECTL, 'create', '-f', '-'], input=json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': objects}),
                            text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        sys.exit('Not all demo Secrets were created. Check only object names; do not print their contents.')
    print('Created all five demo Secrets without printing credentials.')


if __name__ == '__main__':
    main()
