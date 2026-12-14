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
        print('保留五个已存在的 Demo Secret；未更改凭据。')
        return
    if names:
        sys.exit('检测到部分 Demo Secret 已存在，未修改。请先补齐对应 Secret；数据库账号需与 passwd 一致。')
    objects = [{'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': name, 'namespace': NAMESPACE},
                'type': 'Opaque', 'data': {key: base64.b64encode(value.encode()).decode() for key, value in fields.items()}}
               for name, fields in configurations.items()]
    result = subprocess.run([*KUBECTL, 'create', '-f', '-'], input=json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': objects}),
                            text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        sys.exit('Demo Secret 创建未全部成功；请只检查对象名称，不要输出内容。')
    print('五个 Demo Secret 已创建，未输出凭据。')


if __name__ == '__main__':
    main()
