#!/usr/bin/env bash
# Build the software OpenGL library for the robot's skill runtime: Mesa's off-screen renderer,
# for ARM. The skill runtime (Electron) draws the robot's face with WebGL on the robot's
# graphics processor; the virtual machine has none. Electron can use a library called
# libosmesa.so from its own directory instead (--use-gl=osmesa), and this builds one.
# Needs scripts/setup to have run. Output: data/system/gl/libosmesa.so
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA="$(cd -- "$HERE/.." && pwd)/data"
SYS="$DATA/system"
GL="$SYS/gl"
export PATH="$SYS/gcc-linaro-4.9.4-2017.01-x86_64_arm-linux-gnueabihf/bin:$SYS/host/usr/bin:/usr/bin:/bin"
mkdir -p "$GL/py/distutils"
cd "$GL"
# A source directory gets its name once it is unpacked whole, so that an interrupted run is not
# taken for a finished one.
for archive in mesa-18.3.6.tar.xz zlib-1.2.8.tar.gz Mako-1.1.6.tar.gz MarkupSafe-2.0.1.tar.gz; do
  name="${archive%.tar.*}"
  [ -d "$name" ] && continue
  rm -rf unpacking
  mkdir unpacking
  tar xf "$DATA/downloads/$archive" -C unpacking
  mv "unpacking/$name" "$name"
  rmdir unpacking
done
# Mesa's build scripts are Python, with the Mako template module. Its configure check also
# wants distutils, which current Python no longer has; this is the part it uses.
: > py/distutils/__init__.py
cat > py/distutils/version.py <<'PY'
class StrictVersion:
    def __init__(self, text):
        self.parts = tuple(int(part) for part in text.split('.') if part.isdigit())

    def __lt__(self, other):
        return self.parts < other.parts

    def __ge__(self, other):
        return self.parts >= other.parts


LooseVersion = StrictVersion
PY
export PYTHONPATH="$GL/py:$GL/Mako-1.1.6:$GL/MarkupSafe-2.0.1/src"

if [ ! -f zlib/lib/libz.a ]; then
  (cd zlib-1.2.8 && CHOST=arm-linux-gnueabihf CC=arm-linux-gnueabihf-gcc CFLAGS="-O2 -fPIC" \
     ./configure --static --prefix="$GL/zlib" && make -j"$(nproc)" install) > zlib-build.log 2>&1 ||
    { echo "zlib did not build; see $GL/zlib-build.log" >&2; exit 1; }
fi

FLAGS="-O2 -mcpu=cortex-a15 -mfpu=neon-vfpv4 -mfloat-abi=hard"
cd mesa-18.3.6
# Only the off-screen renderer: no window system, no hardware drivers. The host-side compiler
# is the one scripts/setup fetched for the kernel build (kernel/build.sh writes its wrapper).
[ -x "$SYS/wrappers/host-cc" ] || { echo "run kernel/build.sh first (it sets up the host compiler)" >&2; exit 1; }
[ -f Makefile ] || ./configure --host=arm-linux-gnueabihf --build=x86_64-pc-linux-gnu \
  CC=arm-linux-gnueabihf-gcc CXX=arm-linux-gnueabihf-g++ \
  CC_FOR_BUILD="$SYS/wrappers/host-cc" CXX_FOR_BUILD="$SYS/wrappers/host-cc" PYTHON=python3 \
  PKG_CONFIG=/bin/false ZLIB_CFLAGS="-I$GL/zlib/include" ZLIB_LIBS="-L$GL/zlib/lib -lz" \
  EXPAT_CFLAGS=-DNO_EXPAT EXPAT_LIBS=-lm CFLAGS="$FLAGS" CXXFLAGS="$FLAGS" \
  --enable-osmesa --disable-gallium-osmesa --disable-shared-glapi --disable-dri --disable-dri3 \
  --disable-glx --disable-egl --disable-gbm --disable-gles1 --disable-gles2 --disable-xvmc \
  --disable-vdpau --disable-va --disable-omx-bellagio --disable-llvm --disable-libunwind \
  --disable-valgrind --disable-asm --with-gallium-drivers= --with-dri-drivers= \
  --with-vulkan-drivers= --with-platforms= --with-osmesa-bits=8 --prefix="$GL/out" \
  > "$GL/mesa-configure.log" 2>&1 ||
  { echo "Mesa could not be configured; see $GL/mesa-configure.log" >&2; exit 1; }
# -k: one component (the driver configuration reader) needs a library we do not have and is
# not part of the off-screen renderer.
make -k -j"$(nproc)" > "$GL/mesa-build.log" 2>&1 || true
[ -f lib/libOSMesa.so.8.0.0 ] || { echo "Mesa did not build; see $GL/mesa-build.log" >&2; exit 1; }
arm-linux-gnueabihf-strip -o "$GL/libosmesa.so" lib/libOSMesa.so.8.0.0
sha256sum "$GL/libosmesa.so"
