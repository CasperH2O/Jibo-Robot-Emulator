"""What a WebGL context holds, kept up to date from the calls made on it.

A browser may start showing the robot long after the skill set up its drawing. To bring it up
to date, the bridge follows every call the skill makes (the batches of web/gl-robot.js) and
keeps, for each context, the calls that still matter: the latest contents of each buffer and
texture, each program with its shaders and uniform values, each setting's last value, what is
bound where. A texture updated piece by piece keeps its full image and the last 32 pieces
(a piece that a later one covers is dropped). `snapshot()` gives those back as one batch that
rebuilds the context.

Memory stays bounded by what the context holds, not by how long the skill has been drawing.
Not kept: the pixels of off-screen drawing (a texture the skill rendered into earlier comes
back empty until the skill renders into it again).

A batch is a JSON header {c: commands, b: lengths of the binary pieces} and the pieces.
A command is [context, extension or null, name, arguments, result id, extra]; arguments refer
to objects as {"o": id} and to pieces as {"b": n} (typed arrays), {"f": n} (an encoded
picture) or {"d": [w, h], "b": n} (pixels).
"""
import json
import struct

ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 0x8892, 0x8893
TEXTURE0, TEXTURE_2D, TEXTURE_CUBE_MAP = 0x84C0, 0x0DE1, 0x8513
FRAMEBUFFER, RENDERBUFFER = 0x8D40, 0x8D41
CUBE_FACES = range(0x8515, 0x851B)
MAX_PARTIAL = 32  # partial updates of one texture level that are kept
# How pixels are unpacked for a texture until the skill says otherwise (pixelStorei): the
# alignments are 4, the colour space conversion is the browser's, everything else is off.
PIXEL_STORE_DEFAULTS = {0x0CF5: 4, 0x0D05: 4, 0x9243: 0x9244}

# Settings whose last call is what counts, per function name ...
SETTINGS = {'blendColor', 'blendEquation', 'blendEquationSeparate', 'blendFunc', 'blendFuncSeparate',
            'clearColor', 'clearDepth', 'clearStencil', 'colorMask', 'cullFace', 'depthFunc', 'depthMask',
            'depthRange', 'frontFace', 'lineWidth', 'polygonOffset', 'sampleCoverage', 'scissor',
            'stencilFunc', 'stencilMask', 'stencilOp', 'viewport'}
# ... and per function name and first argument.
SETTINGS_BY_FIRST = {'hint', 'stencilFuncSeparate', 'stencilMaskSeparate', 'stencilOpSeparate',
                     'vertexAttrib1f', 'vertexAttrib2f', 'vertexAttrib3f', 'vertexAttrib4f',
                     'vertexAttrib1fv', 'vertexAttrib2fv', 'vertexAttrib3fv', 'vertexAttrib4fv'}
FORGOTTEN = {'drawArrays', 'drawElements', 'clear', 'finish', 'flush', 'drawArraysInstancedANGLE',
             'drawElementsInstancedANGLE', 'copyTexImage2D', 'copyTexSubImage2D'}


def parse(message):
    """A batch as (header, pieces)."""
    length, = struct.unpack_from('>I', message)
    header = json.loads(message[4:4 + length])
    pieces, at = [], 4 + length
    for size in header['b']:
        pieces.append(message[at:at + size])
        at += size
    return header, pieces


def build(commands_with_pieces):
    """A batch from [(command, its pieces)]: piece numbers in the commands count from 0 per
    command and are renumbered here."""
    commands, pieces = [], []
    for command, own in commands_with_pieces:
        if own:
            command = list(command)
            command[3] = [_shifted(value, len(pieces)) for value in command[3]]
            pieces += own
        commands.append(command)
    header = json.dumps({'c': commands, 'b': [len(piece) for piece in pieces]},
                        separators=(',', ':')).encode()
    return struct.pack('>I', len(header)) + header + b''.join(pieces)


def _shifted(value, by):
    if isinstance(value, dict):
        value = dict(value)
        for key in ('b', 'f'):
            if key in value:
                value[key] += by
    return value


def _own(command, pieces):
    """The command with its own copies of the pieces it refers to, numbered from 0."""
    own, arguments = [], []
    for value in command[3]:
        if isinstance(value, dict) and ('b' in value or 'f' in value):
            value = dict(value)
            key = 'b' if 'b' in value else 'f'
            own.append(pieces[value[key]])
            value[key] = len(own) - 1
        arguments.append(value)
    return [command[0], command[1], command[2], arguments, *command[4:]], own


def _id(value):
    return value.get('o') if isinstance(value, dict) else None


def _extent(kept):
    """What a partial texture update covers, from its own offset on: (width, height) when the
    call gives them or carries pixels, else the picture it carries (its size is not known here)."""
    command, own = kept
    arguments = command[3]
    if len(arguments) >= 8:  # ..., x, y, width, height, format, [type,] data
        return tuple(arguments[4:6])
    source = arguments[-1]
    if isinstance(source, dict) and 'd' in source:
        return tuple(source['d'])
    return json.dumps(source, sort_keys=True), own


def _covers(new, old):
    """Whether one partial update leaves nothing of an earlier one at the same offset."""
    if all(isinstance(side, (int, float)) for side in (*new, *old)):
        return new[0] >= old[0] and new[1] >= old[1]
    return new == old


class Context:
    """One WebGL context's lasting state."""

    def __init__(self, number, about):
        self.number, self.about = number, about
        self.extensions = {}   # name -> command
        self.objects = {}      # id -> {'kind', 'make', ...}, in creation order
        self.settings = {}     # key -> command, in the order last set
        self.pixel_store = {}  # parameter -> command
        self.unit = TEXTURE0
        self.textures = {}     # (unit, target) -> texture id
        self.buffer = None     # the ARRAY_BUFFER binding
        self.elements = {}     # vertex array id (None: the default) -> ELEMENT_ARRAY_BUFFER binding
        self.program = self.framebuffer = self.renderbuffer = self.vertex_array = None
        self.attributes = {}   # (vertex array id, index) -> {'pointer': (command, buffer id), ...}

    # -- following the calls ---------------------------------------------------------------
    def call(self, command, pieces):
        extension, name, arguments = command[1], command[2], command[3]
        result = command[4] if len(command) > 4 else 0
        first = arguments[0] if arguments else None
        if name in FORGOTTEN:
            return
        kept = _own(command, pieces)
        if name == 'getExtension':
            self.extensions[first] = kept
        elif name.startswith('create') and result:
            self.objects[result] = {'kind': name[6:], 'make': kept}
        elif name.startswith('delete'):
            self._deleted(_id(first), kept)
        elif name == 'shaderSource':
            self._object(first)['source'] = kept
        elif name == 'compileShader':
            self._object(first)['compile'] = kept
        elif name in ('attachShader', 'detachShader', 'bindAttribLocation'):
            self._object(first).setdefault('parts', []).append(kept)
        elif name == 'linkProgram':
            program = self._object(first)
            program['link'] = kept
            program['locations'], program['uniforms'] = {}, {}
        elif name == 'getUniformLocation' and result:
            self._object(first).setdefault('locations', {})[result] = kept
        elif name == 'useProgram':
            self.program = _id(first)
        elif name.startswith('uniform'):
            if _id(first) and self.program in self.objects:
                self.objects[self.program].setdefault('uniforms', {})[_id(first)] = kept
        elif name == 'bindBuffer':
            if first == ELEMENT_ARRAY_BUFFER:
                self.elements[self.vertex_array] = _id(arguments[1])
            else:
                self.buffer = _id(arguments[1])
            if _id(arguments[1]) in self.objects:
                self.objects[_id(arguments[1])].setdefault('target', first)
        elif name in ('bufferData', 'bufferSubData'):
            bound = self.elements.get(self.vertex_array) if first == ELEMENT_ARRAY_BUFFER else self.buffer
            if bound in self.objects:
                # The buffer's contents themselves are kept, so that any number of partial
                # uploads costs no more than the buffer's size.
                thing, given = self.objects[bound], kept[1][0] if kept[1] else b''
                if name == 'bufferData':
                    size = arguments[1] if isinstance(arguments[1], (int, float)) else len(given)
                    thing['bytes'] = bytearray(given) if given else bytearray(int(size))
                    thing['usage'] = arguments[2]
                elif 'bytes' in thing:
                    start = int(arguments[1])
                    if start + len(given) <= len(thing['bytes']):
                        thing['bytes'][start:start + len(given)] = given
        elif name == 'activeTexture':
            self.unit = first
        elif name == 'bindTexture':
            self.textures[(self.unit, first)] = _id(arguments[1])
            if _id(arguments[1]) in self.objects:
                self.objects[_id(arguments[1])].setdefault('target', first)
        elif name in ('texImage2D', 'texSubImage2D', 'compressedTexImage2D', 'compressedTexSubImage2D'):
            texture = self._texture(first)
            if texture is not None:
                images = texture.setdefault('images', {})
                entry = (kept, list(self.pixel_store.values()))
                if name in ('texImage2D', 'compressedTexImage2D'):
                    images[(first, arguments[1])] = [entry]
                else:
                    parts = images.setdefault((first, arguments[1]), [])
                    where, extent = arguments[2:4], _extent(kept)
                    parts[:] = [old for old in parts if old[0][0][2] != name or old[0][0][3][2:4] != where
                                or not _covers(extent, _extent(old[0]))]
                    parts.append(entry)
                    del parts[1:-MAX_PARTIAL]  # the full image, and the latest partial updates
        elif name in ('texParameteri', 'texParameterf'):
            texture = self._texture(first)
            if texture is not None:
                texture.setdefault('parameters', {})[arguments[1]] = kept
        elif name == 'generateMipmap':
            texture = self._texture(first)
            if texture is not None:
                texture['mipmap'] = kept
        elif name == 'pixelStorei':
            self.pixel_store[first] = kept
        elif name == 'bindFramebuffer':
            self.framebuffer = _id(arguments[1])
        elif name in ('framebufferTexture2D', 'framebufferRenderbuffer'):
            if self.framebuffer in self.objects:
                self.objects[self.framebuffer].setdefault('attached', {})[arguments[1]] = kept
        elif name == 'bindRenderbuffer':
            self.renderbuffer = _id(arguments[1])
        elif name == 'renderbufferStorage':
            if self.renderbuffer in self.objects:
                self.objects[self.renderbuffer]['storage'] = kept
        elif name == 'bindVertexArrayOES':
            self.vertex_array = _id(first)
        elif name == 'vertexAttribPointer':
            self._attribute(first)['pointer'] = (kept, self.buffer)
        elif name in ('enableVertexAttribArray', 'disableVertexAttribArray'):
            self._attribute(first)['enabled'] = kept
        elif name == 'vertexAttribDivisorANGLE':
            self._attribute(first)['divisor'] = kept
        elif name in ('enable', 'disable'):
            self._set(('capability', first), kept)
        elif name in SETTINGS_BY_FIRST:
            self._set((name, first), kept)
        else:  # the settings in SETTINGS, and anything this module does not know
            self._set((extension, name), kept)

    def _object(self, reference):
        return self.objects.setdefault(_id(reference), {'kind': '?'})

    def _texture(self, target):
        bound = self.textures.get((self.unit, TEXTURE_CUBE_MAP if target in CUBE_FACES else target))
        return self.objects.get(bound)

    def _attribute(self, index):
        return self.attributes.setdefault((self.vertex_array, index), {})

    def _set(self, key, kept):
        self.settings.pop(key, None)
        self.settings[key] = kept

    def _attached(self, shader):
        return any(part[0][2] == 'attachShader' and _id(part[0][3][1]) == shader
                   for thing in self.objects.values() if thing['kind'] == 'Program'
                   for part in thing.get('parts', []))

    def _deleted(self, gone, kept):
        thing = self.objects.get(gone)
        if thing and thing['kind'] == 'Shader' and self._attached(gone):
            # WebGL keeps a deleted shader for as long as a program has it attached, and
            # skills delete their shaders right after linking. So do we.
            thing['deleted'] = kept
            return
        self.objects.pop(gone, None)
        if thing and thing['kind'] == 'Program':
            for shader in [identifier for identifier, other in self.objects.items()
                           if 'deleted' in other and not self._attached(identifier)]:
                del self.objects[shader]
        self.attributes = {key: value for key, value in self.attributes.items() if key[0] != gone}
        self.elements.pop(gone, None)
        for name in ('buffer', 'program', 'framebuffer', 'renderbuffer', 'vertex_array'):
            if getattr(self, name) == gone:
                setattr(self, name, None)

    # -- giving it back --------------------------------------------------------------------
    def snapshot(self):
        """[(command, pieces)] that rebuild this context in a browser."""
        number = self.number
        out = [([number, None, '!context', self.about], [])]

        def call(name, *arguments, extension=None):
            out.append(([number, extension, name, list(arguments)], []))

        def ref(identifier):
            return {'o': identifier} if identifier in self.objects else None

        out += self.extensions.values()
        for thing in self.objects.values():
            if 'make' in thing:
                out.append(thing['make'])
        for identifier, thing in self.objects.items():
            kind = thing['kind']
            if kind == 'Shader':
                out += [thing[key] for key in ('source', 'compile') if key in thing]
        for identifier, thing in self.objects.items():
            if thing['kind'] == 'Program' and 'link' in thing:
                out += thing.get('parts', [])
                out.append(thing['link'])
                out += thing.get('locations', {}).values()
                if thing.get('uniforms'):
                    call('useProgram', ref(identifier))
                    out += thing['uniforms'].values()
        out += [thing['deleted'] for thing in self.objects.values() if 'deleted' in thing]
        for identifier, thing in self.objects.items():
            if thing['kind'] == 'Buffer' and 'bytes' in thing:
                # With no vertex array bound, so that only the default one's element binding
                # changes; further down it gets the skill's own, if the skill ever set one there.
                target = thing.get('target', ARRAY_BUFFER)
                call('bindBuffer', target, ref(identifier))
                out.append(([number, None, 'bufferData', [target, {'b': 0, 't': 'Uint8Array'}, thing['usage']]],
                            [bytes(thing['bytes'])]))
            elif thing['kind'] == 'Renderbuffer' and 'storage' in thing:
                call('bindRenderbuffer', RENDERBUFFER, ref(identifier))
                out.append(thing['storage'])
        call('activeTexture', TEXTURE0)
        for identifier, thing in self.objects.items():
            if thing['kind'] != 'Texture' or 'target' not in thing:
                continue
            call('bindTexture', thing['target'], ref(identifier))
            for parts in thing.get('images', {}).values():
                for kept, pixel_store in parts:
                    # Unpacked as it was then: what the skill had not set yet was at its
                    # default, whatever an image before this one in the snapshot has set.
                    was_set = {command[3][0] for command, _pieces in pixel_store}
                    for parameter in self.pixel_store:
                        if parameter not in was_set:
                            call('pixelStorei', parameter, PIXEL_STORE_DEFAULTS.get(parameter, 0))
                    out += pixel_store
                    out.append(kept)
            out += thing.get('parameters', {}).values()
            if 'mipmap' in thing:
                out.append(thing['mipmap'])
        for identifier, thing in self.objects.items():
            if thing['kind'] == 'Framebuffer' and thing.get('attached'):
                call('bindFramebuffer', FRAMEBUFFER, ref(identifier))
                out += thing['attached'].values()
        # Vertex attributes, per vertex array; the default one (None) first.
        arrays = sorted({key[0] for key in self.attributes} | set(self.elements), key=lambda a: (a is not None, a or 0))
        for array in arrays:
            if array is not None and array not in self.objects:
                continue
            if array is not None or self.vertex_array is not None:
                call('bindVertexArrayOES', ref(array), extension='OES_vertex_array_object')
            for (owner, _index), attribute in self.attributes.items():
                if owner != array:
                    continue
                if 'pointer' in attribute and attribute['pointer'][1] in self.objects:
                    call('bindBuffer', ARRAY_BUFFER, ref(attribute['pointer'][1]))
                    out.append(attribute['pointer'][0])
                out += [attribute[key] for key in ('enabled', 'divisor') if key in attribute]
            if array in self.elements:
                call('bindBuffer', ELEMENT_ARRAY_BUFFER, ref(self.elements[array]))
        # Settings and what is bound, as the skill left them.
        out += self.pixel_store.values()
        out += self.settings.values()
        if arrays and (self.vertex_array is None or self.vertex_array in self.objects):
            if any(array is not None for array in arrays):
                call('bindVertexArrayOES', ref(self.vertex_array), extension='OES_vertex_array_object')
        call('bindBuffer', ARRAY_BUFFER, ref(self.buffer))
        for (unit, target), texture in self.textures.items():
            call('activeTexture', unit)
            call('bindTexture', target, ref(texture))
        call('activeTexture', self.unit)
        call('useProgram', ref(self.program))
        call('bindRenderbuffer', RENDERBUFFER, ref(self.renderbuffer))
        call('bindFramebuffer', FRAMEBUFFER, ref(self.framebuffer))
        return out


class State:
    """All the contexts of the skill page that is connected."""

    def __init__(self):
        self.contexts = {}

    def follow(self, message):
        header, pieces = parse(message)
        for command in header['c']:
            number, name = command[0], command[2]
            if name == '!context':
                self.contexts[number] = Context(number, command[3])
                # A skill may make contexts it never draws with; keep the newest few.
                while len(self.contexts) > 6:
                    del self.contexts[next(iter(self.contexts))]
            elif number in self.contexts:
                if name == '!size':
                    self.contexts[number].about = command[3]
                elif not name.startswith('!'):
                    self.contexts[number].call(command, pieces)

    def snapshot(self):
        """One batch that brings a browser up to date, or None when there is nothing to draw."""
        commands = [each for context in self.contexts.values() for each in context.snapshot()]
        return build(commands) if commands else None
