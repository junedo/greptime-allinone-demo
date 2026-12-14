#!/usr/bin/env python3
"""Validate the demo deployment contract without reading any Kubernetes Secret."""
import re
import sys
import tomllib

import yaml

NS = 'greptime-allinone-demo'
RELEASE = 'greptime'
COMMUNITY_IMAGE = 'docker.io/greptime/greptimedb:v1.3.2'
INITIALIZER_IMAGE = 'docker.io/greptime/greptimedb-initializer:v1.3.0'
ETCD = f'etcd.{NS}.svc.cluster.local:2379'
S3 = {'bucket': NS, 'root': 'greptime/', 'region': 'us-east-1',
      'endpoint': 'http://rustfs:9000'}
S3_ENV = {'ACCESS_KEY_ID': 'access-key-id', 'SECRET_ACCESS_KEY': 'secret-access-key'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def documents():
    return [obj for obj in yaml.safe_load_all(sys.stdin) if obj]


def named(items, name):
    return next((item for item in items if item.get('name') == name), {})


def ref(items, name, secret, key):
    return named(items, name).get('valueFrom', {}).get('secretKeyRef') == {
        'name': secret, 'key': key,
    }


def volume(template, secret, mount_path):
    return any(v.get('secret') == {'secretName': secret}
               and any(m.get('name') == v.get('name') and m.get('mountPath') == mount_path
                       for m in template['main'].get('volumeMounts', []))
               for v in template.get('volumes', []))


def chart(objects):
    # The chart release owns only its CR and optional namespaced account/config objects.
    require(all(o['kind'] in {'GreptimeDBCluster', 'ServiceAccount', 'ConfigMap', 'Role', 'RoleBinding'}
                and o['metadata'].get('namespace') == NS
                and 'helm.sh/hook' not in (o['metadata'].get('annotations') or {})
                for o in objects), 'Chart includes disallowed resources or hooks')
    clusters = [o for o in objects if o['kind'] == 'GreptimeDBCluster']
    require(len(clusters) == 1 and clusters[0]['apiVersion'] == 'greptime.io/v1alpha1'
            and clusters[0]['metadata']['name'] == RELEASE, 'invalid cluster kind, release or CRD version')
    spec = clusters[0]['spec']
    base = spec['base']
    image = COMMUNITY_IMAGE
    require(base['main']['image'] == image and not base.get('imagePullSecrets'),
            'expected the public community image without pull secrets')
    require(spec['initializer']['image'] == INITIALIZER_IMAGE, 'unexpected initializer image')
    require(not any(spec.get(k) for k in ('flownode', 'frontendGroups', 'datanodeGroups',
                                         'prometheusMonitor', 'monitoring')), 'unexpected additional roles')
    for role, replicas in [('frontend', 1), ('meta', 1), ('datanode', 2)]:
        item = spec[role]
        require(item['replicas'] == replicas and item['template']['main'].get('image', image) == image,
                f'{role}: wrong replicas or overridden image')
    frontend, meta, datanode = (spec[k] for k in ('frontend', 'meta', 'datanode'))
    require(spec['httpPort'] == 4000 and spec['mysqlPort'] == 4002
            and frontend['service']['type'] == 'ClusterIP'
            and frontend.get('enableHttpApiServer') is False, 'frontend Service/port contract changed')
    require(volume(frontend['template'], 'greptime-frontend-auth', '/etc/greptimedb/auth')
            and named(frontend['template']['main'].get('env', []), 'GREPTIMEDB_FRONTEND__USER_PROVIDER').get('value')
            == 'static_user_provider:file:/etc/greptimedb/auth/passwd', 'frontend auth missing')
    for role in (frontend, meta, datanode):
        template = role['template']
        require(not any(arg.startswith('--license') for arg in template['main'].get('extraArgs', []))
                and not any('license' in v.get('secret', {}).get('secretName', '').lower()
                            for v in template.get('volumes', [])), 'community deployment must not require a license')
    require(meta['backendStorage'] == {'etcd': {'endpoints': [ETCD], 'storeKeyPrefix': NS}},
            'Meta must use the dedicated etcd')
    mc = tomllib.loads(meta['config'])
    require(mc.get('enable_region_failover') is False and mc.get('allow_region_failover_on_local_wal') is False
            and not meta.get('enableRegionFailover', False) and mc['wal']['provider'] == 'raft_engine',
            'both Meta failover flags must be off with Local WAL')
    require(tomllib.loads(datanode['config'])['wal'] == {'provider': 'raft_engine', 'dir': '/wal',
                                                       'sync_write': True}, 'Datanode WAL configuration drifted')
    require(set(spec['wal']) == {'raftEngine'}, 'unexpected remote WAL')
    fs = spec['wal']['raftEngine']['fs']
    require(all(fs.get(k) == v for k, v in {'name': 'wal', 'mountPath': '/wal', 'storageClassName': 'local-path',
                                           'storageSize': '5Gi', 'storageRetainPolicy': 'Retain'}.items()),
            'dedicated WAL PVC contract changed')
    data = datanode['storage']['fs']
    require(data['mountPath'] == '/data/greptimedb' and data['useEmptyDir'] is False
            and data['storageRetainPolicy'] == 'Retain' and datanode['startNodeID'] == 1,
            'Datanode data/WAL mounts or node ID contract changed')
    s3 = spec['objectStorage']['s3']
    require(all(s3.get(k) == v for k, v in S3.items()) and not s3.get('secretName')
            and not s3.get('enableVirtualHostStyle'), 'S3 path-style contract changed or unsafe Secret handling')
    env = datanode['template']['main'].get('env', [])
    require(all(ref(env, f'GREPTIMEDB_DATANODE__STORAGE__{key}', 'greptime-rustfs-s3', secret_key)
                for key, secret_key in S3_ENV.items()), 'Datanode must use env Secret references for S3')
    require(datanode['template']['labels']['demo.greptime.io/role'] == 'datanode'
            and meta['template']['labels']['demo.greptime.io/role'] == 'meta', 'storage network policy labels missing')


def base(objects):
    require(all(o['kind'] != 'Secret' and (o['metadata'].get('namespace') == NS
                or (o['kind'] == 'Namespace' and o['metadata']['name'] == NS)) for o in objects),
            'base contains a Secret or wrong namespace')
    index = {(o['kind'], o['metadata']['name']): o for o in objects}
    require(len(index) == len(objects), 'duplicate base objects')
    require(all(o['spec'].get('type', 'ClusterIP') == 'ClusterIP' and not o['spec'].get('externalIPs')
                for o in objects if o['kind'] == 'Service'), 'non-private base Service')
    deployments = ['rustfs', 'etcd', 'otel-collector', 'gateway-service', 'inventory-service',
                   'payment-service', 'grafana']
    for name in deployments:
        pod = index[('Deployment', name)]['spec']['template']['spec']
        require(not any(pod.get(field) for field in ('hostNetwork', 'hostPID', 'hostIPC')),
                f'{name}: unexpected host namespace')
        if name.endswith('-service'):
            container = named(pod['containers'], name) or pod['containers'][0]
            require(container['image'] == f'greptimedb-demo/{name}:local'
                    and container.get('imagePullPolicy') in ('Never', 'IfNotPresent'),
                    f'{name}: local image contract changed')
    for name, port in [('rustfs', 9000), ('etcd', 2379)]:
        claim = index[('PersistentVolumeClaim', f'{name}-data')]['spec']
        require(claim['accessModes'] == ['ReadWriteOnce'] and claim['storageClassName'] == 'local-path',
                f'{name}: independent local PVC required')
        require([p['port'] for p in index[('Service', name)]['spec']['ports']] == [port],
                f'{name}: wrong service port')
        template = index[('Deployment', name)]['spec']['template']['spec']
        require(named(template['volumes'], 'data')['persistentVolumeClaim']['claimName'] == f'{name}-data'
                and not template.get('automountServiceAccountToken', True), f'{name}: wrong PVC or token mount')
    require(('Deployment', 'greptimedb') not in index and ('StatefulSet', 'greptimedb') not in index,
            'old standalone included in base')
    # Also check the namespace-scoped allow rules match the component labels.
    for name in ('etcd', 'rustfs'):
        require(('NetworkPolicy', f'{name}-ingress') in index, 'missing backend ingress policy')
    require(('Job', 'rustfs-init') in index and ('ConfigMap', 'rustfs-bootstrap') in index,
            'RustFS bootstrap is missing')


def datanodes(objects):
    statefulset = objects[0]['spec']
    claims = {p['metadata']['name']: p['spec'] for p in statefulset['volumeClaimTemplates']}
    require(statefulset['replicas'] == 2 and claims['wal']['accessModes'] == ['ReadWriteOnce']
            and claims['wal']['storageClassName'] == 'local-path'
            and claims['wal']['resources']['requests']['storage'] == '5Gi', 'StatefulSet WAL PVC is not 2 x 5Gi RWO')
    for op in ('whenDeleted', 'whenScaled'):
        require((statefulset.get('persistentVolumeClaimRetentionPolicy') or {}).get(op, 'Retain') == 'Retain',
                'Kubernetes StatefulSet WAL claim policy must retain PVCs')
    image = COMMUNITY_IMAGE
    for item in objects[1]['items']:
        # Validate that each stable ordinal uses its own real claim, not the same PVC or emptyDir.
        pod = item['spec']
        name = item['metadata']['name']
        require(re.fullmatch(r'greptime-datanode-[01]', name), 'unexpected Datanode ordinal')
        container = named(pod['containers'], 'datanode')
        require(container['image'] == image and named(container['volumeMounts'], 'wal')['mountPath'] == '/wal'
                and named(pod['volumes'], 'wal')['persistentVolumeClaim']['claimName'] == f'wal-{name}',
                'wrong Datanode WAL mount or image')
    require({o['metadata']['name'] for o in objects[1]['items']} == {'greptime-datanode-0', 'greptime-datanode-1'}
            and len(objects[1]['items']) == 2, 'expected exactly two distinct Datanodes')
    bound = objects[2]['items']
    require(len(bound) == 2 and all(p['status']['phase'] == 'Bound' and p['spec']['volumeName'] for p in bound)
            and len({p['spec']['volumeName'] for p in bound}) == 2, 'WAL claims must bind to separate PVs')


def main():
    mode = sys.argv[1]
    objects = documents()
    if mode == 'chart':
        chart(objects)
    elif mode in ('base', 'infra', 's3-init', 'apps', 'large-dashboard', 'etcdkeeper'):
        base(objects)
        if mode != 'base':
            def group(obj):
                if obj['metadata']['name'] in {'etcdkeeper', 'etcdkeeper-proxy', 'etcd-ingress-etcdkeeper'}:
                    return 'etcdkeeper'
                if obj['kind'] == 'ConfigMap' and obj['metadata']['name'] == 'grafana-greptime-cluster-dashboard':
                    return 'large-dashboard'
                if obj['kind'] == 'Job' and obj['metadata']['name'] == 'rustfs-init':
                    return 's3-init'
                if obj['kind'] == 'Namespace' or obj['metadata']['name'] in {
                        'rustfs', 'rustfs-data', 'rustfs-bootstrap', 'rustfs-ingress',
                        'etcd', 'etcd-data', 'etcd-ingress'}:
                    return 'infra'
                return 'apps'
            yaml.safe_dump_all([o for o in objects if group(o) == mode], sys.stdout)
    elif mode == 'frontend':
        service, = objects
        spec = service['spec']
        ports = {p['port']: p['targetPort'] for p in spec['ports']}
        require(service['metadata']['namespace'] == NS and spec['type'] == 'ClusterIP'
                and not spec.get('externalIPs') and
                all((isinstance(ports.get(n), str) and ports[n]) or ports.get(n) == n for n in (4000, 4002)),
                'frontend must expose ports 4000 and 4002 via a private Service')
    elif mode == 'datanodes':
        datanodes(objects)
    else:
        raise ValueError('unknown validation mode')


if __name__ == '__main__':
    try:
        main()
    except ValueError as exc:
        # Do not propagate parser exception excerpts (they may contain manifest data).
        print('Deployment validation failed: ' + (str(exc) if type(exc) is ValueError else 'Unable to parse configuration'), file=sys.stderr)
        sys.exit(1)
    except (KeyError, IndexError, TypeError, AttributeError, yaml.YAMLError):
        print('Deployment validation failed: Manifest has missing required fields or an invalid format.', file=sys.stderr)
        sys.exit(1)
