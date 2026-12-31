// Draws the skill's WebGL in this browser. The skill runs in the robot; its WebGL calls arrive
// here through the bridge (web/gl-robot.js records them) and are carried out, in order, on a
// canvas of the same size with this machine's graphics processor.
'use strict';

// The kinds of binary argument a WebGL call takes. A batch names the kind; nothing else is
// made from a name that came over the wire.
const ARRAYS = new Map([Int8Array, Uint8Array, Uint8ClampedArray, Int16Array, Uint16Array, Int32Array,
                        Uint32Array, Float32Array, Float64Array, DataView].map((kind) => [kind.name, kind]));

class Replayer {
  constructor(holder, onChange) {
    this.holder = holder;          // element the canvases go into
    this.onChange = onChange || (() => {});
    this.contexts = new Map();     // id in the robot -> {canvas, gl, objects, extensions, drawn, covered}
    this.waiting = [];
    this.busy = false;
    this.stats = { frames: 0, commands: 0, errors: 0, lastError: '', bytes: 0, shown: null, covered: false };
  }

  // One message from the bridge: 4 bytes of length, JSON, then the binary pieces.
  receive(buffer) {
    const length = new DataView(buffer).getUint32(0);
    const batch = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, length)));
    let at = 4 + length;
    batch.pieces = batch.b.map((size) => { const piece = buffer.slice(at, at + size); at += size; return piece; });
    this.stats.bytes += buffer.byteLength;
    this.waiting.push(batch);
    this.pump();
  }

  async pump() {
    if (this.busy) return;
    this.busy = true;
    try {
      while (this.waiting.length) {
        const batch = this.waiting.shift();
        await this.decodePictures(batch);   // so that the batch itself runs in one go: one frame
        this.run(batch);
      }
    } finally {
      this.busy = false;
    }
  }

  reset() {
    for (const context of this.contexts.values()) context.canvas.remove();
    this.contexts.clear();
    this.waiting = [];
    this.stats.shown = null;
    this.stats.covered = false;
    this.onChange();
  }

  async decodePictures(batch) {
    const jobs = [];
    for (const command of batch.c) {
      if (command[2][0] === '!') continue;
      command[3].forEach((value, index) => {
        if (!value || typeof value !== 'object' || Array.isArray(value)) return;
        if ('f' in value || 'u' in value) {
          jobs.push(new Promise((resolve) => {
            const image = new Image();
            const address = 'u' in value ? value.u : URL.createObjectURL(new Blob([batch.pieces[value.f]]));
            image.onload = image.onerror = () => {
              if (!('u' in value)) URL.revokeObjectURL(address);
              command[3][index] = { ready: image.naturalWidth ? image : null };
              resolve();
            };
            // A picture's address is one that holds the picture itself: this page fetches
            // nothing from elsewhere on a skill's word.
            if ('u' in value && !/^data:/i.test(String(address))) image.onerror();
            else image.src = address;
          }));
        }
      });
    }
    await Promise.all(jobs);
  }

  make(id, about) {
    const old = this.contexts.get(id);
    if (old) old.canvas.remove();
    // A skill may make contexts it never draws with; keep the newest few.
    while (this.contexts.size >= 6) {
      const [oldest, context] = this.contexts.entries().next().value;
      context.canvas.remove();
      this.contexts.delete(oldest);
    }
    const canvas = document.createElement('canvas');
    canvas.width = about.size[0];
    canvas.height = about.size[1];
    canvas.hidden = true;
    this.place(canvas, about);
    const gl = canvas.getContext('webgl', about.attributes) || canvas.getContext('experimental-webgl', about.attributes);
    this.holder.appendChild(canvas);
    this.contexts.set(id, { canvas, gl, objects: new Map(), extensions: {}, drawn: false, covered: !!about.covered });
  }

  // Where the skill's canvas sits on the robot's 1280 x 720 screen is where ours goes.
  place(canvas, about) {
    const [left, top, width, height] = about.box || [0, 0, 1280, 720];
    if (!width || !height) return;
    canvas.style.left = (100 * left / 1280) + '%';
    canvas.style.top = (100 * top / 720) + '%';
    canvas.style.width = (100 * width / 1280) + '%';
    canvas.style.height = (100 * height / 720) + '%';
  }

  value(context, batch, packed) {
    if (packed === null || typeof packed !== 'object' || Array.isArray(packed)) return packed;
    if ('o' in packed) return context.objects.get(packed.o) || null;
    if ('ready' in packed) return packed.ready;
    if ('d' in packed) {
      return new ImageData(new Uint8ClampedArray(batch.pieces[packed.b]), packed.d[0], packed.d[1]);
    }
    if ('b' in packed) {
      const piece = batch.pieces[packed.b];
      if (packed.t === 'ArrayBuffer') return piece;
      if (!ARRAYS.has(packed.t)) throw new Error('no array of the kind ' + packed.t);
      return new (ARRAYS.get(packed.t))(piece);
    }
    return null;
  }

  run(batch) {
    for (const [id, extension, name, packed, result, extra] of batch.c) {
      if (name === '!context') { this.make(id, packed); continue; }
      const context = this.contexts.get(id);
      if (!context || !context.gl) continue;
      const gl = context.gl;
      if (name === '!size') {
        if (context.canvas.width !== packed.size[0]) context.canvas.width = packed.size[0];
        if (context.canvas.height !== packed.size[1]) context.canvas.height = packed.size[1];
        this.place(context.canvas, packed);
        context.covered = !!packed.covered;
        continue;
      }
      try {
        const args = packed.map((each) => this.value(context, batch, each));
        if (name === 'getExtension') { context.extensions[args[0]] = gl.getExtension(args[0]); continue; }
        if (extra && extra.attributes) {
          for (const [attribute, place] of Object.entries(extra.attributes)) {
            if (place >= 0) gl.bindAttribLocation(args[0], place, attribute);
          }
        }
        const target = extension ? context.extensions[extension] : gl;
        if (!target || typeof target[name] !== 'function') throw new Error('no ' + (extension || 'WebGL') + '.' + name);
        const made = target[name](...args);
        if (result) context.objects.set(result, made);
        if (extra && extra.forget) extra.forget.forEach((gone) => context.objects.delete(gone));
        if (name === 'drawArrays' || name === 'drawElements' || name.endsWith('ANGLE')) context.drawn = true;
        this.stats.commands++;
      } catch (error) {
        this.stats.errors++;
        this.stats.lastError = name + ': ' + error.message;
      }
    }
    this.stats.frames++;
    // Show the canvas that is being drawn on.
    let shown = null;
    for (const [id, context] of this.contexts) if (context.drawn) shown = id;
    for (const [id, context] of this.contexts) context.canvas.hidden = id !== shown;
    // Behind the rest of the skill's page there is nothing of it to see.
    const covered = shown !== null && this.contexts.get(shown).covered;
    if (shown !== this.stats.shown || covered !== this.stats.covered) {
      Object.assign(this.stats, { shown, covered });
      this.onChange();
    }
  }
}

window.Replayer = Replayer;
