"""The robot's cloud, as a profile describes it.

This repository has no cloud and starts none. A profile can say where the robot's cloud host
names are served (`cloud.hosts`: name -> URL of a server you run or choose), which keys the
robot was given when it was registered there (`cloud.credentials`: a file under the emulator's
directory), and which files on the robot hold the certificate authorities it trusts
(`cloud.trust`). With `cloud.hosts` empty the robot is left alone and reaches whatever its
names resolve to on the internet, as a real robot would.

With hosts given, the launcher does what a robot owner does to point a robot at another
server, without changing the partitions:

- the names resolve, in the robot's hosts file, to an address that QEMU forwards to the
  bridge's gateway (bridge/cloud.py), which passes each connection on to the URL for its name;
- the robot's cloud connections are TLS, so the gateway presents a certificate for those
  names, issued by a certificate authority made for this emulator alone, and that authority is
  appended to the robot's trust files (mounted over the originals, like any override);
- the robot's keys are written to /var/jibo/credentials.json, where first-time setup puts them.

docs/DEVIATIONS.md lists all of this.
"""
import json
import subprocess

from . import disk

GATEWAY_ADDRESS = '172.24.84.2'  # as the robot sees it; QEMU forwards its port 443 to the bridge
GATEWAY_PORT = 8291              # the bridge's gateway on the host (loopback only)
MARK = '# robot-emulator: the cloud of this emulator\'s profile'
OPENSSL_ENV = {'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'LANG': 'C'}


def hosts(profile):
    """{cloud host name: (host, port)} where the profile says each name is served."""
    routes = {}
    for name, url in profile.get('cloud', {}).get('hosts', {}).items():
        scheme, _, rest = url.partition('://')
        address, _, port = rest.rstrip('/').partition(':')
        if scheme != 'http' or not address or '/' in address + port or not (port or '80').isdigit():
            raise SystemExit(f'cloud.hosts: {name} must map to http://host[:port], not {url!r}')
        routes[name.lower()] = (address, int(port or 80))
    return routes


def directory(profile):
    return disk.robot_dir(profile) / 'cloud'


def _openssl(*arguments, cwd):
    try:
        result = subprocess.run(['openssl', *arguments], cwd=cwd, env=OPENSSL_ENV, capture_output=True, text=True)
    except FileNotFoundError:
        raise SystemExit('A profile that maps cloud host names needs openssl on this machine.') from None
    if result.returncode:
        raise SystemExit('openssl ' + arguments[0] + ' failed: ' + result.stderr[-400:])


def authority(profile):
    """This emulator's certificate authority and the gateway's certificate for the profile's cloud
    names, made on first use. Returns the authority's certificate (PEM text)."""
    names = sorted(hosts(profile))
    where = directory(profile)
    where.mkdir(parents=True, exist_ok=True)
    where.chmod(0o700)
    if not (where / 'authority.pem').exists():
        _openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'authority.key',
                 '-out', 'authority.pem', '-days', '3650', '-subj',
                 f"/O=robot-emulator/CN=robot-emulator {profile['name']} private authority",
                 '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign',
                 cwd=where)
    listed = where / 'gateway.names'
    if not (where / 'gateway.pem').exists() or not listed.exists() or listed.read_text().split() != names:
        (where / 'gateway.ext').write_text(
            'basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\n'
            'extendedKeyUsage=serverAuth\nsubjectAltName=' + ','.join('DNS:' + name for name in names) + '\n')
        _openssl('req', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'gateway.key', '-out', 'gateway.csr',
                 '-subj', f'/O=robot-emulator/CN={names[0]}', cwd=where)
        _openssl('x509', '-req', '-in', 'gateway.csr', '-CA', 'authority.pem', '-CAkey', 'authority.key',
                 '-CAcreateserial', '-out', 'gateway.pem', '-days', '3650', '-extfile', 'gateway.ext',
                 cwd=where)
        listed.write_text('\n'.join(names) + '\n')
    for name in ('authority.key', 'gateway.key'):
        (where / name).chmod(0o600)
    return (where / 'authority.pem').read_text()


def credentials(profile):
    """The robot's keys for its cloud, or None when the profile names none or the file is not
    there yet (the robot then behaves as one that was never registered)."""
    name = profile.get('cloud', {}).get('credentials')
    path = disk.robot_dir(profile) / name if name else None
    if not path or not path.exists():
        return None
    given = json.loads(path.read_text())
    missing = [key for key in ('accessKeyId', 'secretAccessKey') if not given.get(key)]
    if missing:
        raise SystemExit(f'{path} has no {" or ".join(missing)}')
    # A robot's file has exactly these three fields; anything else in ours stays on the host.
    return {'accessKeyId': given['accessKeyId'], 'secretAccessKey': given['secretAccessKey'],
            'region': given.get('region', 'api')}


def trust(profile, read):
    """{trust file on the robot: its content with this emulator's authority appended}. `read`
    returns a file's content, or None for one the robot does not have (any more): an update
    or a removed skill can take a listed file away, and that must not keep the robot from starting."""
    routes = hosts(profile)
    if not routes:
        return {}
    certificate, files = authority(profile), {}
    for path in profile.get('cloud', {}).get('trust', []):
        content = read(path)
        if content is None:
            print(f'  note: the robot has no {path}; this trust file of the profile is left out', flush=True)
        else:
            files[path] = content.rstrip(b'\n') + b'\n' + certificate.encode()
    return files


def state(profile, read):
    """{file on the robot's var partition: (content, mode)}: what the profile's cloud needs in
    the robot's own state. `read` returns a file's current content, or None."""
    files = {}
    routes = hosts(profile)
    current = (read('/var/etc/hosts') or b'').decode(errors='replace')
    kept = [line for line in current.splitlines() if not line.endswith(MARK)]
    lines = kept + [f'{GATEWAY_ADDRESS} {name} {MARK}' for name in sorted(routes)]
    if lines != current.splitlines():
        files['/var/etc/hosts'] = ('\n'.join(lines) + '\n', 0o644)
    keys = credentials(profile)
    if keys:
        files['/var/jibo/credentials.json'] = (json.dumps(keys) + '\n', 0o600)
    return files


def gateway(profile, timescale):
    """What the bridge's gateway needs, or None when the profile maps no cloud names."""
    routes = hosts(profile)
    if not routes:
        return None
    authority(profile)
    where = directory(profile)
    keys = credentials(profile) or {}
    return {'port': GATEWAY_PORT, 'certificate': str(where / 'gateway.pem'), 'key': str(where / 'gateway.key'),
            'routes': {name: list(target) for name, target in routes.items()},
            # The robot signs its requests with the time on its own clock, which runs slow on
            # purpose; the gateway signs them again with ours (see bridge/cloud.py).
            'redate': timescale != 1, 'accessKeyId': keys.get('accessKeyId'),
            'secretAccessKey': keys.get('secretAccessKey')}
