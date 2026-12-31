// Runs inside the robot, in the page of a skill. The bridge puts it there through the skill
// runtime's debugging port, before the page's own scripts (bridge/gl.py); no file of the
// robot is changed.
//
// The virtual robot has no graphics processor, so the skill's WebGL is drawn by a software
// renderer on an emulated processor: about one frame a second. This script reports the
// skill's WebGL calls to the bridge, which keeps track of what the context holds
// (bridge/gl_state.py). While a browser is showing the robot, the calls that produce pixels
// (draw and clear) are carried out in that browser, by a real graphics processor (web/gl.js),
// and left out here. Everything else is still carried out here as well, so the skill's own
// context is always complete: questions the skill asks it (limits, shader results, uniform
// locations) get its answers, and when the browser leaves, drawing simply continues here.
(function () {
  'use strict';
  if (window.__robotemuGL) return 'present';
  var BRIDGE = '%BRIDGE%';              // ws://<host as the robot sees it>:<port>/gl/robot
  var MAX_QUEUED = 48 << 20;            // bytes waiting to be sent before giving up on the bridge
  var MAX_PICTURES = 64;                // encoded pictures remembered, to fetch each file only once
  var GL = window.WebGLRenderingContext;
  if (!GL) return 'no-webgl';

  var remote = false;                   // is a browser drawing for us?
  var socket = null;
  var started = false;                  // has this document a WebGL context, and so a connection to keep?
  var linked = false;                   // is the bridge following our calls?
  var link = 0;                         // counts the connections to the bridge
  var early = [], earlyBytes = 0;       // messages made while the connection was still opening
  var nextContext = 1;
  var recent = [];                      // the newest contexts, whose canvases are looked at (covered)
  var commands = [], blobs = [], blobBytes = 0;
  var pictures = new Map();             // picture address -> bytes
  var stats = { frames: 0, commands: 0, bytes: 0, dropped: 0 };
  window.__robotemuGL = { stats: stats, remote: function () { return remote; } };

  // Calls that only ask a question: answered by the robot's own context, never sent.
  var ASK = /^(get|is)[A-Z]|^(checkFramebufferStatus|readPixels|finish|flush)$/;
  // Calls that produce pixels: carried out in the browser instead, while there is one.
  var DRAW = { drawArrays: 1, drawElements: 1, clear: 1, drawArraysInstancedANGLE: 1, drawElementsInstancedANGLE: 1 };
  var MAKES = /^create[A-Z]/;
  var DROPS = /^delete[A-Z]/;

  // What to do with a call, decided once per function name.
  function kindOf(name) {
    if (name === 'getUniformLocation' || name === 'getExtension') return name;
    if (ASK.test(name)) return 'ask';
    if (DRAW[name]) return 'draw';
    if (name === 'viewport' || name === 'linkProgram') return name;
    if (MAKES.test(name)) return 'make';
    if (DROPS.test(name)) return 'drop';
    return 'plain';
  }

  function blob(view) {
    var bytes = new Uint8Array(view.buffer.slice(view.byteOffset, view.byteOffset + view.byteLength));
    blobs.push(bytes);
    blobBytes += bytes.length;
    return blobs.length - 1;
  }

  // The encoded file behind an image element, fetched the way the page fetched it.
  function pictureBytes(address) {
    if (pictures.has(address)) return pictures.get(address);
    var bytes = null;
    try {
      var request = new XMLHttpRequest();
      request.open('GET', address, false);
      request.overrideMimeType('text/plain; charset=x-user-defined');
      request.send();
      var text = request.responseText;
      if (text && text.length) {
        bytes = new Uint8Array(text.length);
        for (var i = 0; i < text.length; i++) bytes[i] = text.charCodeAt(i) & 255;
      }
    } catch (error) { bytes = null; }
    if (pictures.size >= MAX_PICTURES) pictures.delete(pictures.keys().next().value);
    pictures.set(address, bytes);
    return bytes;
  }

  var scratch = null;
  function pixelsOf(element, width, height) {
    if (!scratch) scratch = document.createElement('canvas');
    scratch.width = width;
    scratch.height = height;
    var pen = scratch.getContext('2d');
    pen.clearRect(0, 0, width, height);
    pen.drawImage(element, 0, 0, width, height);
    return pen.getImageData(0, 0, width, height);
  }

  function sizeOf(element) {
    if (element instanceof HTMLImageElement) return [element.naturalWidth, element.naturalHeight];
    if (window.HTMLVideoElement && element instanceof HTMLVideoElement) return [element.videoWidth, element.videoHeight];
    return [element.width, element.height];
  }

  function isElement(value) {
    return value instanceof HTMLImageElement || value instanceof HTMLCanvasElement ||
      (window.HTMLVideoElement && value instanceof HTMLVideoElement);
  }

  // One argument, in a form that can cross to the browser.
  function pack(context, value) {
    if (value === null || value === undefined) return null;
    var kind = typeof value;
    if (kind === 'number' || kind === 'boolean' || kind === 'string') return value;
    if (ArrayBuffer.isView(value)) return { b: blob(value), t: value.constructor.name };
    if (value instanceof ArrayBuffer) return { b: blob(new Uint8Array(value)), t: 'ArrayBuffer' };
    if (Array.isArray(value)) return Array.prototype.slice.call(value);
    var id = context.ids.get(value);
    if (id) return { o: id };
    if (value instanceof ImageData) return { d: [value.width, value.height], b: blob(value.data) };
    if (isElement(value)) {
      var size = sizeOf(value);
      if (value instanceof HTMLImageElement && value.src) {
        if (value.src.slice(0, 5) === 'data:') return { u: value.src };
        var bytes = pictureBytes(value.src);
        if (bytes) return { f: blob(bytes) };
      }
      if (!size[0] || !size[1]) return null;
      var data = pixelsOf(value, size[0], size[1]);
      return { d: [data.width, data.height], b: blob(data.data) };
    }
    return null;
  }

  function send(context, extension, name, args, result, extra) {
    var packed = [];
    for (var i = 0; i < args.length; i++) packed.push(pack(context, args[i]));
    var command = [context.id, extension, name, packed];
    if (result || extra) command.push(result || 0);
    if (extra) command.push(extra);
    commands.push(command);
  }

  function note(context, name, value) {
    commands.push([context.id, null, '!' + name, value]);
  }

  // Does this element, which lies over the canvas, hide what is behind it?
  function hides(element, canvas) {
    if (!/^rgb\(|, 1\)$/.test(getComputedStyle(element).backgroundColor)) return false;
    for (var each = element; each && !each.contains(canvas); each = each.parentElement) {
      if (parseFloat(getComputedStyle(each).opacity) < 1) return false;
    }
    return true;
  }

  // Is the canvas hidden at this point of the page? Only a background colour counts as hiding
  // it, not a picture; and an element that takes no touches (pointer-events) is not found here.
  function coveredAt(canvas, x, y) {
    var pile = document.elementsFromPoint(x, y);   // from the top down
    var at = pile.indexOf(canvas);
    return at > 0 && pile.slice(0, at).some(function (element) { return hides(element, canvas); });
  }

  // Is the canvas hidden behind the rest of the page, or not displayed? The browser then shows
  // the robot's own screen only. Five points decide: the middle, and near each corner.
  // A canvas that is not in the page counts as seen.
  function covered(canvas) {
    if (!document.documentElement.contains(canvas)) return false;
    var box = canvas.getBoundingClientRect();
    if (!box.width || !box.height || getComputedStyle(canvas).visibility === 'hidden') return true;
    return [[0.5, 0.5], [0.02, 0.02], [0.98, 0.02], [0.02, 0.98], [0.98, 0.98]].every(function (at) {
      return coveredAt(canvas, box.left + at[0] * box.width, box.top + at[1] * box.height);
    });
  }

  function look() {
    if (!remote) return;
    recent.forEach(function (context) {
      if (!known(context)) return;
      var now = covered(context.canvas);
      if (now === context.covered) return;
      context.covered = now;
      note(context, 'size', describe(context));
    });
  }

  function describe(context) {
    var box = context.canvas.getBoundingClientRect();
    return { attributes: context.real.getContextAttributes.call(context.gl),
             size: [context.gl.drawingBufferWidth, context.gl.drawingBufferHeight],
             box: [box.left, box.top, box.width, box.height], covered: context.covered };
  }

  function sized(context) {
    var width = context.gl.drawingBufferWidth, height = context.gl.drawingBufferHeight;
    if (width !== context.width || height !== context.height) {
      context.width = width;
      context.height = height;
      note(context, 'size', describe(context));
    }
  }

  // Is the bridge following this context, from its beginning and without a gap?
  function known(context) {
    return linked && context.link === link;
  }

  // The skill's canvas in the robot shows nothing while a browser draws: otherwise its last
  // picture would stay on the robot's screen.
  function blank(context) {
    var gl = context.gl, ask = context.real;
    if (gl.isContextLost()) return;
    var frame = ask.getParameter.call(gl, GL.FRAMEBUFFER_BINDING);
    var colour = ask.getParameter.call(gl, GL.COLOR_CLEAR_VALUE);
    var mask = ask.getParameter.call(gl, GL.COLOR_WRITEMASK);
    var scissor = ask.isEnabled.call(gl, GL.SCISSOR_TEST);
    ask.bindFramebuffer.call(gl, GL.FRAMEBUFFER, null);
    if (scissor) ask.disable.call(gl, GL.SCISSOR_TEST);
    ask.colorMask.call(gl, true, true, true, true);
    ask.clearColor.call(gl, 0, 0, 0, 0);
    ask.clear.call(gl, GL.COLOR_BUFFER_BIT);
    ask.clearColor.call(gl, colour[0], colour[1], colour[2], colour[3]);
    ask.colorMask.call(gl, mask[0], mask[1], mask[2], mask[3]);
    if (scissor) ask.enable.call(gl, GL.SCISSOR_TEST);
    ask.bindFramebuffer.call(gl, GL.FRAMEBUFFER, frame);
  }

  function invoke(context, extension, name, kind, real, target, args) {
    if (!known(context)) return real.apply(target, args);
    var result;
    if (kind === 'plain') {
      result = real.apply(target, args);
      send(context, extension, name, args);
      return result;
    }
    if (kind === 'ask') return real.apply(target, args);
    if (kind === 'draw') {
      if (!remote) return real.apply(target, args);
      if (context.blanked !== link) { context.blanked = link; blank(context); }
      sized(context);
      send(context, extension, name, args);
      return undefined;
    }
    if (kind === 'getUniformLocation') {
      var location = real.apply(target, args);
      var program = context.ids.get(args[0]);
      if (!location || !program) return location;
      var key = program + ' ' + args[1];
      var seen = context.uniforms[key];
      if (!seen) {
        seen = context.uniforms[key] = context.next++;
        send(context, extension, name, args, seen);
      }
      context.ids.set(location, seen);
      return location;
    }
    if (kind === 'getExtension') {
      var object = real.apply(target, args);
      if (object) {
        send(context, extension, name, args);
        wrapExtension(context, String(args[0]), object);
      }
      return object;
    }
    if (kind === 'viewport') sized(context);
    result = real.apply(target, args);
    if (kind === 'make') {
      if (!result) return result;
      var id = context.next++;
      context.ids.set(result, id);
      send(context, extension, name, args, id);
      return result;
    }
    if (kind === 'linkProgram') {
      // The browser's linker must give the attributes the numbers the robot's did: the skill
      // uses the robot's numbers.
      var places = {}, ask = context.real;
      var count = ask.getProgramParameter.call(context.gl, args[0], GL.ACTIVE_ATTRIBUTES) || 0;
      for (var i = 0; i < count; i++) {
        var info = ask.getActiveAttrib.call(context.gl, args[0], i);
        if (info) places[info.name] = ask.getAttribLocation.call(context.gl, args[0], info.name);
      }
      var linked_program = context.ids.get(args[0]);
      var forget = [];
      for (var each in context.uniforms) {
        if (each.indexOf(linked_program + ' ') === 0) { forget.push(context.uniforms[each]); delete context.uniforms[each]; }
      }
      send(context, extension, name, args, 0, { attributes: places, forget: forget });
      return result;
    }
    if (kind === 'drop') {
      var gone = context.ids.get(args[0]);
      var dropped = [];
      if (name === 'deleteProgram' && gone) {
        for (var entry in context.uniforms) {
          if (entry.indexOf(gone + ' ') === 0) { dropped.push(context.uniforms[entry]); delete context.uniforms[entry]; }
        }
      }
      send(context, extension, name, args, 0, { forget: dropped.concat(gone ? [gone] : []) });
      return result;
    }
    send(context, extension, name, args);
    return result;
  }

  function wrapAll(context, object, prototype, extension) {
    Object.getOwnPropertyNames(prototype).forEach(function (name) {
      var property = Object.getOwnPropertyDescriptor(prototype, name);
      if (!property || typeof property.value !== 'function' || name === 'constructor') return;
      var real = property.value, kind = kindOf(name);
      if (!extension) context.real[name] = real;
      object[name] = function () { return invoke(context, extension, name, kind, real, object, arguments); };
    });
  }

  function wrapExtension(context, name, object) {
    if (object.__robotemu || name === 'WEBGL_lose_context') return;
    object.__robotemu = true;
    wrapAll(context, object, Object.getPrototypeOf(object), name);
  }

  function begin(context) {
    context.link = link;
    context.ids = new WeakMap();
    context.next = 1;
    context.uniforms = {};
    context.width = context.height = 0;
    context.covered = false;
    context.blanked = 0;
    if (known(context)) note(context, 'context', describe(context));
  }

  function adopt(canvas, gl) {
    // The bridge keeps one connection, for the document that draws: one without WebGL (a
    // frame in the skill's page, say) must not take it. So the first context connects.
    if (!started) { started = true; connect(); }
    var context = { id: nextContext++, canvas: canvas, gl: gl, real: {} };
    gl.__robotemu = context;
    recent = recent.concat(context).slice(-6);   // as many as the browser keeps (gl.js)
    wrapAll(context, gl, GL.prototype, null);
    begin(context);
    // A context that was lost comes back empty; the skill sets it up again from the start.
    canvas.addEventListener('webglcontextrestored', function () { begin(context); });
    return context;
  }

  var getContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind) {
    var gl = getContext.apply(this, arguments);
    if (gl && (kind === 'webgl' || kind === 'experimental-webgl') && !gl.__robotemu) adopt(this, gl);
    return gl;
  };

  // ---- to the bridge -----------------------------------------------------------------------
  function flush() {
    if (!commands.length) return;
    var open = linked && socket && socket.readyState === 1;
    var opening = linked && socket && socket.readyState === 0;
    if ((open && socket.bufferedAmount > MAX_QUEUED) || (opening && earlyBytes > MAX_QUEUED)) {
      stats.dropped++;
      socket.close();              // the bridge cannot keep up: draw in the robot again
      unlink();
      return;
    }
    if (open || opening) {
      var lengths = blobs.map(function (each) { return each.length; });
      var head = new TextEncoder().encode(JSON.stringify({ c: commands, b: lengths }));
      var message = new Uint8Array(4 + head.length + blobBytes);
      new DataView(message.buffer).setUint32(0, head.length);
      message.set(head, 4);
      var at = 4 + head.length;
      for (var i = 0; i < blobs.length; i++) { message.set(blobs[i], at); at += blobs[i].length; }
      if (open) {
        socket.send(message.buffer);
      } else {
        early.push(message.buffer);
        earlyBytes += message.length;
      }
      stats.frames++;
      stats.commands += commands.length;
      stats.bytes += message.length;
    }
    commands = [];
    blobs = [];
    blobBytes = 0;
  }

  function unlink() {
    // Contexts made so far can no longer be followed: they draw in the robot from here on.
    linked = false;
    remote = false;
    link++;
    early = [];
    earlyBytes = 0;
    commands = [];
    blobs = [];
    blobBytes = 0;
  }

  function connect() {
    try { socket = new WebSocket(BRIDGE); } catch (error) { socket = null; }
    if (!socket) { setTimeout(connect, 2000); return; }
    socket.binaryType = 'arraybuffer';
    // Followed from here on, not from the moment the connection opens: a page can make its
    // context in its first script, before any event reaches it, and a context is followed
    // from its beginning or never. What is recorded meanwhile waits in `early`.
    link++;
    linked = true;
    var mine = socket;
    socket.onopen = function () {
      if (socket !== mine) return;
      for (var i = 0; i < early.length; i++) socket.send(early[i]);
      early = [];
      earlyBytes = 0;
    };
    socket.onmessage = function (event) {
      var message;
      try { message = JSON.parse(event.data); } catch (error) { return; }
      if ('remote' in message) remote = !!message.remote && linked;
    };
    socket.onclose = function () { socket = null; unlink(); setTimeout(connect, 2000); };
    socket.onerror = function () {};
  }

  var requestFrame = window.requestAnimationFrame;
  window.requestAnimationFrame = function (callback) {
    return requestFrame.call(window, function (time) {
      try { callback(time); } finally { flush(); }
    });
  };
  setInterval(flush, 100);   // for drawing done outside animation frames
  setInterval(look, 500);
  // For the bridge: did this get here before the page could have made a WebGL context?
  // A page whose own scripts have begun may have one that was never seen being made, on a
  // canvas it has yet to put in the document.
  if (location.protocol === 'about:') return 'blank';
  return document.scripts.length || document.querySelector('canvas') ? 'late' : 'early';
})();
