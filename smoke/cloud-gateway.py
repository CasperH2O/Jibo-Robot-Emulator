#!/usr/bin/env python3
"""Check of the cloud gateway (bridge/cloud.py) and its settings (robotemu/cloud.py).

    smoke/cloud-gateway.py

Needs no robot, no image and no cloud: a made-up profile, a stand-in server on this machine,
and a client that behaves as the robot does. Checks that
- a certificate authority and a certificate for the profile's cloud names are made, and a
  client trusting only that authority completes a TLS connection to the gateway by name;
- a request for a mapped name reaches the server the profile gives for it, unchanged;
- a request signed an hour ago arrives signed for now, with a signature that is valid for the
  robot's key; a request signed with another key goes on as it came;
- a name the profile does not map is refused, and logged once however often it is asked for;
- a server that neither accepts nor refuses a connection gets the gateway's time-out, and the
  robot its answer (skipped, and said so, on a host where such a server cannot be made);
- the robot's hosts file and keys are produced as the profile says.
Exit status 0 means every check passed.
"""
import asyncio
import datetime
import hashlib
import json
import shutil
import socket
import ssl
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import cloud as gateway_module  # noqa: E402
from bridge import log as log_module  # noqa: E402
from robotemu import cloud, disk  # noqa: E402

PROFILE = {'name': 'smoke-cloud-gateway',
           'cloud': {'hosts': {}, 'credentials': 'cloud/credentials.json', 'trust': ['/etc/trusted.pem']}}
KEY_ID, SECRET = 'AKIDSMOKE', 'not-a-real-secret'
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def signed(host, body, stamp, secret=SECRET):
    """A request as the robot's cloud client sends it, signed at the time `stamp`."""
    headers = {'host': host, 'content-type': 'application/x-amz-json-1.1',
               'x-amz-target': 'Loop_20160324.ListLoops', 'x-amz-date': stamp,
               'x-amz-content-sha256': hashlib.sha256(body).hexdigest()}
    names = ';'.join(sorted(headers))
    authorization = (f'{gateway_module.ALGORITHM} Credential={KEY_ID}/{stamp[:8]}/api/jibo/aws4_request, '
                     f'SignedHeaders={names}, Signature=')
    _scope, value = gateway_module.signature(secret, 'POST', '/', headers, body, authorization + 'x', stamp)
    lines = [f'{name}: {content}' for name, content in headers.items()]
    lines += [f'Authorization: {authorization}{value}', f'Content-Length: {len(body)}']
    return ('POST / HTTP/1.1\r\n' + '\r\n'.join(lines) + '\r\n\r\n').encode() + body


def deaf_server():
    """A port on which a connection is neither accepted nor refused: a listener whose queue of
    waiting connections is full. Returns the sockets to keep open and the port; the port is
    None on a host that refuses or accepts the connection all the same."""
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(0)
    port = listener.getsockname()[1]
    held = [listener]
    for _ in range(64):
        caller = socket.socket()
        caller.settimeout(1)
        held.append(caller)
        try:
            caller.connect(('127.0.0.1', port))
        except TimeoutError:
            return held, port
        except OSError:
            break
    return held, None


async def main():
    received = []

    async def upstream(reader, writer):
        head = (await reader.readuntil(b'\r\n\r\n')).decode()
        request, *lines = head.strip().split('\r\n')
        headers = {name.lower(): value.strip() for name, _, value in (line.partition(':') for line in lines)}
        body = await reader.readexactly(int(headers.get('content-length', 0)))
        received.append((request, headers, body))
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok')
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(upstream, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    PROFILE['cloud']['hosts'] = {'api.example.test': f'http://127.0.0.1:{port}'}
    held, deaf = deaf_server()
    if deaf:
        PROFILE['cloud']['hosts']['deaf.example.test'] = f'http://127.0.0.1:{deaf}'
    where = cloud.directory(PROFILE)
    shutil.rmtree(disk.robot_dir(PROFILE), ignore_errors=True)
    try:
        where.mkdir(parents=True)
        (where / 'credentials.json').write_text(json.dumps(
            {'accessKeyId': KEY_ID, 'secretAccessKey': SECRET, 'region': 'api', 'endpoint': 'ignored'}))
        settings = cloud.gateway(PROFILE, timescale=2)
        settings['port'] = 0
        check('an authority and a certificate for the cloud names are made',
              (where / 'authority.pem').exists() and (where / 'gateway.pem').exists())
        trusted = cloud.trust(PROFILE, lambda path: b'-----OTHER-----\n')
        check('the authority is appended to the trust files the profile lists',
              list(trusted) == ['/etc/trusted.pem'] and trusted['/etc/trusted.pem'].startswith(b'-----OTHER-----\n')
              and (where / 'authority.pem').read_bytes() in trusted['/etc/trusted.pem'])
        state = cloud.state(PROFILE, lambda path: b'127.0.0.1 localhost\n')
        hosts = state['/var/etc/hosts'][0]
        check('the cloud names are added to the robot\'s hosts file, which keeps its own lines',
              hosts.startswith('127.0.0.1 localhost\n') and f'{cloud.GATEWAY_ADDRESS} api.example.test' in hosts, hosts)
        again = cloud.state(PROFILE, lambda path: hosts.encode() if path == '/var/etc/hosts' else None)
        check('a hosts file that already has them is left alone', '/var/etc/hosts' not in again)
        keys = json.loads(state['/var/jibo/credentials.json'][0])
        check('the robot gets its three key fields and nothing else, readable by root only',
              sorted(keys) == ['accessKeyId', 'region', 'secretAccessKey']
              and state['/var/jibo/credentials.json'][1] == 0o600, sorted(keys))

        gateway = gateway_module.Gateway(settings)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(settings['certificate'], settings['key'])
        listener = await asyncio.start_server(gateway.handle, '127.0.0.1', 0, ssl=context)
        gateway_port = listener.sockets[0].getsockname()[1]
        robot = ssl.create_default_context(cafile=str(where / 'authority.pem'))

        async def send(data, name='api.example.test'):
            reader, writer = await asyncio.open_connection('127.0.0.1', gateway_port, ssl=robot, server_hostname=name)
            writer.write(data)
            await writer.drain()
            reply = await asyncio.wait_for(reader.read(), 30)  # a gateway that never answers fails the check
            writer.close()
            return reply

        reply = await send(b'GET /healthcheck HTTP/1.1\r\nHost: api.example.test\r\n\r\n')
        check('a client trusting only that authority reaches the mapped server by name',
              reply.endswith(b'ok') and received and received[-1][0] == 'GET /healthcheck HTTP/1.1', reply[:15])

        now = datetime.datetime.now(datetime.timezone.utc)
        stale = (now - datetime.timedelta(hours=1)).strftime('%Y%m%dT%H%M%SZ')
        body = b'{"question": "which loops?"}'
        await send(signed('api.example.test', body, stale))
        _request, headers, got = received[-1]
        stamp = headers.get('x-amz-date', '')
        age = abs((now - datetime.datetime.strptime(stamp, '%Y%m%dT%H%M%SZ').replace(
            tzinfo=datetime.timezone.utc)).total_seconds())
        check('a request signed an hour ago arrives dated now', age < 30, f'{stamp}, was {stale}')
        _scope, expected = gateway_module.signature(SECRET, 'POST', '/', headers, got, headers['authorization'], stamp)
        check('its new signature is valid for the robot\'s key, over the same body',
              headers['authorization'].endswith('Signature=' + expected) and got == body
              and f'/{stamp[:8]}/api/jibo/' in headers['authorization'])

        await send(signed('api.example.test', body, stale, secret='another-key'))
        check('a request whose signature the gateway cannot reproduce goes on as it came',
              received[-1][1].get('x-amz-date') == stale and gateway.counts['not_reproduced'] == 1)

        before = len(received)
        reply = await send(b'GET / HTTP/1.1\r\nHost: elsewhere.example.test\r\n\r\n')
        check('a name the profile does not map is refused', reply.startswith(b'HTTP/1.1 502') and len(received) == before)
        logged = []
        said, log_module.log = log_module.log, logged.append
        try:
            for _ in range(3):
                await send(b'GET / HTTP/1.1\r\nHost: elsewhere.example.test\r\n\r\n')
            gateway.failing.period = 0
            await send(b'GET / HTTP/1.1\r\nHost: elsewhere.example.test\r\n\r\n')
        finally:
            log_module.log = said
        check('asked for again and again, it is logged once per period, with how often it came',
              len(logged) == 1 and '4 times' in logged[0], logged)

        if deaf:
            began = time.monotonic()
            reply = await send(b'GET / HTTP/1.1\r\nHost: deaf.example.test\r\n\r\n', 'deaf.example.test')
            took = time.monotonic() - began
            check('a server that neither accepts nor refuses is given up after the time-out, with an answer',
                  reply.startswith(b'HTTP/1.1 502') and gateway_module.CONNECT - 1 < took < gateway_module.CONNECT + 3
                  and gateway.counts['unreachable'] == 1, f'{reply[:12].decode("latin-1")} after {took:.1f} s')
        else:
            print('SKIP  a server that neither accepts nor refuses (this host refuses or accepts a connection '
                  'to a full listener)', flush=True)
        listener.close()
    finally:
        server.close()
        for one in held:
            one.close()
        shutil.rmtree(disk.robot_dir(PROFILE), ignore_errors=True)
    print('GO' if all(checks) else 'NO-GO')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
