"""A gateway between the robot and the cloud its profile names.

The robot reaches its cloud by fixed host names, over TLS on port 443. When a profile maps
those names to servers of your own (robotemu/cloud.py), the names resolve inside the robot to
an address that QEMU forwards here. This gateway accepts the TLS connection with a
certificate for those names, reads the request's Host header, and passes the request on in
plain HTTP to the server the profile gives for that name. WebSocket upgrades are passed
through and then carried both ways untouched.

One thing is changed on the way. The robot signs its cloud requests (AWS Signature Version 4)
with the time on its own clock, and a server rejects a signature whose time is too far from
its own. A robot whose clock runs slow on purpose (the time scale) drifts out of that window
within the hour. So when the time scale is not 1, a signed request is signed again here with
the same key and the host's time. The gateway first checks that it can reproduce the robot's
own signature; if it cannot, the request goes on as it came.
"""
import asyncio
import datetime
import hashlib
import hmac
import ssl
import urllib.parse

from .log import Repeating
from .log import log as bridge_log

ALGORITHM = 'AWS4-HMAC-SHA256'
LIMIT = 1 << 16  # the most header bytes a request may have
CONNECT = 5  # seconds a server gets to accept a connection


def log(text):
    bridge_log('cloud: ' + text)


def _hmac(key, text):
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def signature(secret, method, target, headers, body, authorization, stamp):
    """The Signature Version 4 signature of a request, with the scope and signed headers named
    in its Authorization header, at the time `stamp` (YYYYMMDDTHHMMSSZ).
    `headers` is {lower-case name: value}; x-amz-date in it is taken as `stamp`."""
    fields = dict(part.strip().split('=', 1) for part in authorization[len(ALGORITHM):].split(','))
    _key_id, _date, region, service, terminator = fields['Credential'].split('/')
    signed = fields['SignedHeaders'].split(';')
    path, _, query = target.partition('?')
    pairs = sorted(urllib.parse.parse_qsl(query, keep_blank_values=True))
    canonical_query = '&'.join(urllib.parse.quote(key, safe='-_.~') + '=' + urllib.parse.quote(value, safe='-_.~')
                               for key, value in pairs)
    values = dict(headers, **{'x-amz-date': stamp})
    canonical_headers = ''.join(f"{name}:{' '.join(values.get(name, '').split())}\n" for name in signed)
    payload = values.get('x-amz-content-sha256') or hashlib.sha256(body).hexdigest()
    canonical = '\n'.join([method, urllib.parse.quote(urllib.parse.unquote(path), safe='/-_.~'),
                           canonical_query, canonical_headers, ';'.join(signed), payload])
    scope = f'{stamp[:8]}/{region}/{service}/{terminator}'
    to_sign = '\n'.join([ALGORITHM, stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = ('AWS4' + secret).encode()
    for part in (stamp[:8], region, service, terminator):
        key = _hmac(key, part)
    return scope, hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()


def redated(secret, key_id, method, target, lines, body, now):
    """The header lines of a signed request, signed again at the time `now`; or None when the
    request is not signed with this key, or its signature cannot be reproduced."""
    headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(':') for line in lines)}
    authorization = headers.get('authorization', '')
    stamp = headers.get('x-amz-date', '')
    if not authorization.startswith(ALGORITHM) or not stamp:
        return None
    try:
        fields = dict(part.strip().split('=', 1) for part in authorization[len(ALGORITHM):].split(','))
        if fields['Credential'].split('/')[0] != key_id:
            return None
        if signature(secret, method, target, headers, body, authorization, stamp)[1] != fields['Signature']:
            return None
        scope, fresh = signature(secret, method, target, headers, body, authorization, now)
    except (KeyError, ValueError):
        return None
    signed = (f"{ALGORITHM} Credential={key_id}/{scope}, SignedHeaders={fields['SignedHeaders']}, "
              f'Signature={fresh}')
    result = []
    for line in lines:
        name = line.partition(':')[0].strip().lower()
        if name == 'authorization':
            line = 'Authorization: ' + signed
        elif name == 'x-amz-date':
            line = 'X-Amz-Date: ' + now
        result.append(line)
    return result


async def _carry(reader, writer):
    try:
        while data := await reader.read(1 << 16):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, ssl.SSLError):
        pass
    finally:
        try:
            writer.close()
        except (ConnectionError, OSError):
            pass


class Gateway:
    def __init__(self, settings):
        self.settings = settings
        self.routes = {name: tuple(target) for name, target in settings['routes'].items()}
        # 'streams' counts WebSocket connections: the robot's speech hub and notifications.
        self.counts = {'requests': 0, 'streams': 0, 'redated': 0, 'not_reproduced': 0, 'unknown_host': 0,
                       'unreachable': 0}
        self.warned = False
        # A robot asks again and again while a server is away: say so now and then, not each time.
        self.failing = Repeating()

    def state(self):
        return {'routes': {name: f'http://{host}:{port}' for name, (host, port) in self.routes.items()},
                'redate': self.settings['redate'], 'registered': bool(self.settings.get('secretAccessKey')),
                **self.counts}

    async def _refuse(self, writer, status, text):
        try:
            body = (text + '\n').encode()
            writer.write(f'HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n'
                         'Connection: close\r\n\r\n'.encode() + body)
            await writer.drain()
        except (ConnectionError, OSError, ssl.SSLError):
            pass
        writer.close()

    async def handle(self, reader, writer):
        try:
            head = await reader.readuntil(b'\r\n\r\n')
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError, ssl.SSLError):
            writer.close()
            return
        request, *lines = head[:-4].decode('latin-1').split('\r\n')
        method, _, rest = request.partition(' ')
        target = rest.rpartition(' ')[0]
        headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(':') for line in lines)}
        name = headers.get('host', '').partition(':')[0].lower()
        self.counts['requests'] += 1
        if name not in self.routes:
            self.counts['unknown_host'] += 1
            self.failing.log(name, f'cloud: no server is given for the host name {name!r} ({method} {target})')
            await self._refuse(writer, '502 Bad Gateway', f"robot-emulator: the profile's cloud.hosts has no {name}")
            return
        upgrade = 'upgrade' in headers.get('connection', '').lower()
        body = b''
        if not upgrade:
            try:
                if headers.get('content-length', '').isdigit():
                    body = await reader.readexactly(int(headers['content-length']))
            except (asyncio.IncompleteReadError, ConnectionError, OSError, ssl.SSLError):
                writer.close()
                return
            # One request per connection: the next request needs its own signature check.
            lines = [line for line in lines if line.partition(':')[0].strip().lower() != 'connection']
            lines.append('Connection: close')
            secret = self.settings.get('secretAccessKey')
            if self.settings['redate'] and secret and 'authorization' in headers:
                now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
                fresh = redated(secret, self.settings['accessKeyId'], method, target, lines, body, now)
                if fresh:
                    lines = fresh
                    self.counts['redated'] += 1
                elif headers['authorization'].startswith(ALGORITHM):
                    self.counts['not_reproduced'] += 1
                    if not self.warned:
                        self.warned = True
                        log(f'could not reproduce the signature of {method} {target} for {name}; '
                            'signed requests go on with the time on the robot\'s clock')
        host, port = self.routes[name]
        try:
            # Where a closed port swallows a connection instead of refusing it, the robot would
            # wait minutes for each answer; its shutdown, which uploads its log, never ends.
            upstream_reader, upstream_writer = await asyncio.wait_for(asyncio.open_connection(host, port), CONNECT)
        except OSError as error:
            self.counts['unreachable'] += 1
            self.failing.log((host, port), f'cloud: {name}: nothing answers at {host}:{port} '
                                           f'({str(error) or f"no connection in {CONNECT} s"})')
            await self._refuse(writer, '502 Bad Gateway', f'robot-emulator: nothing answers at {host}:{port} for {name}')
            return
        if upgrade:
            self.counts['streams'] += 1
        upstream_writer.write('\r\n'.join([request, *lines]).encode('latin-1') + b'\r\n\r\n' + body)
        await asyncio.gather(_carry(reader, upstream_writer), _carry(upstream_reader, writer))

    async def serve(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.settings['certificate'], self.settings['key'])
        # The robot's software is from 2017; let it use the protocol versions and ciphers it has.
        context.minimum_version = ssl.TLSVersion.TLSv1
        context.set_ciphers('DEFAULT:@SECLEVEL=0')
        server = await asyncio.start_server(self.handle, '127.0.0.1', self.settings['port'], ssl=context,
                                            limit=LIMIT)
        log(f"gateway on 127.0.0.1:{self.settings['port']} for {', '.join(sorted(self.routes))}")
        async with server:
            await server.serve_forever()
