#!/usr/bin/env bash
# Build our QEMU: the pinned upstream source plus the patches in qemu/patches, compiled with
# the zig compiler that scripts/setup fetched for the kernel build (so no host compiler, and
# no root, are needed). Needs scripts/setup to have run.
# Output: data/system/qemu/build/qemu-system-arm (robotemu/emulator.py uses it when it exists).
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA="$(cd -- "$HERE/.." && pwd)/data"
SYS="$DATA/system"
Q="$SYS/qemu"
SRC="${QEMU_SRC_DIR:-$Q}/qemu-8.2.2"      # QEMU_SRC_DIR and QEMU_BUILD: to build somewhere else
BUILD="${QEMU_BUILD:-$Q/build}"
SYSROOT="$Q/sysroot"                      # unpacked -dev packages (kind qemu-build in the lock file)
LIB="$SYSROOT/usr/lib/x86_64-linux-gnu"
mkdir -p "$Q/bin" "$Q/py"

# Source, with our patches applied once, in order. Which ones are in is written down in the
# source directory: a later patch changes the same files, so an earlier one can no longer be
# recognised by trying to take it out. (A patch that changed needs a fresh source directory.)
mkdir -p "$(dirname "$SRC")"
[ -d "$SRC" ] || tar xf "$DATA/downloads/qemu-8.2.2.tar.xz" -C "$(dirname "$SRC")"
APPLIED="$SRC/.robot-emu-patches"
touch "$APPLIED"
for change in "$HERE"/patches/*.patch; do
  name="$(basename "$change")"
  grep -qxF "$name" "$APPLIED" && continue
  if patch -d "$SRC" -p1 -N -s --dry-run < "$change" > /dev/null 2>&1; then
    patch -d "$SRC" -p1 -N -s < "$change"
  elif ! patch -d "$SRC" -p1 -R -s --dry-run < "$change" > /dev/null 2>&1; then
    echo "qemu/patches/$name does not apply" >&2; exit 1
  fi
  echo "$name" >> "$APPLIED"
done

# QEMU's configure wants pip and setuptools to make a virtual environment; their wheels are
# unpacked here (kind qemu-wheel).
for wheel in "$Q"/whl/usr/share/python-wheels/*.whl; do
  python3 -I -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$wheel" "$Q/py"
done
# The -dev packages link to runtime libraries that are not in them: point those links at the
# system's (zlib, pixman, ffi, pcre2) and at the ones scripts/setup unpacked (fdt, slirp).
for lib in libz.so.1.3 libpixman-1.so.0.42.2 libffi.so.8.1.4 libpcre2-8.so.0.11.2; do
  ln -sf "/usr/lib/x86_64-linux-gnu/$lib" "$LIB/$lib"
done
ln -sf "$SYS/host/usr/lib/x86_64-linux-gnu/libfdt.so.1" "$LIB/libfdt.so.1"
ln -sf "$SYS/host/usr/lib/x86_64-linux-gnu/libslirp.so.0" "$LIB/libslirp.so.0"

# zig as the C compiler, archiver and pkg-config. Four things its drivers do differently from
# what QEMU's build expects: meson asks the linker for its version and does not know zig's
# answer; optimised builds define NDEBUG, which QEMU refuses; there is no -rpath-link; and the
# linker reads neither thin archives nor the .fa extension of QEMU's internal ones.
ZIG="$SYS/zig-x86_64-linux-0.15.2/zig"
for compiler in cc c++; do
  cat > "$Q/bin/$compiler" <<WRAP
#!/bin/bash
args=()
linking=1
for arg in "\$@"; do
  [ "\$arg" = "-Wl,--version" ] && { echo "LLD 20.1.2 (compatible with GNU linkers)"; exit 0; }
  case "\$arg" in -Wl,-rpath-link*|-Wl,--rpath-link*) continue;; esac
  case "\$arg" in *.fa) ln -sf "\$(basename "\$arg")" "\$arg.a"; arg="\$arg.a";; esac
  case "\$arg" in -c|-E|-S) linking=0;; esac
  args+=("\$arg")
done
exec "$ZIG" $compiler "\${args[@]}" -UNDEBUG \$([ \$linking = 1 ] && echo -Wl,--build-id=sha1)
WRAP
done
cat > "$Q/bin/ar" <<WRAP
#!/bin/bash
args=("\$@")
args[0]="\${args[0]//T/}"
exec "$ZIG" ar "\${args[@]}"
WRAP
cat > "$Q/bin/ranlib" <<WRAP
#!/bin/sh
exec "$ZIG" ranlib "\$@"
WRAP
cat > "$Q/bin/pkg-config" <<WRAP
#!/bin/sh
export PKG_CONFIG_LIBDIR="$LIB/pkgconfig:$SYSROOT/usr/share/pkgconfig" PKG_CONFIG_SYSROOT_DIR="$SYSROOT" LD_LIBRARY_PATH="$LIB"
exec "$SYSROOT/usr/bin/pkgconf" "\$@"
WRAP
chmod +x "$Q"/bin/*

export PYTHONPATH="$Q/py" ZIG_GLOBAL_CACHE_DIR="$SYS/zig-cache" PATH="$Q/bin:$SYSROOT/usr/bin:/usr/bin:/bin"
if [ ! -f "$BUILD/build.ninja" ]; then
  mkdir -p "$BUILD"
  (cd "$BUILD" && "$SRC/configure" --target-list=arm-softmmu --cc=cc --host-cc=cc --cxx=c++ \
     --python=/usr/bin/python3 --ninja="$SYSROOT/usr/bin/ninja" --without-default-features \
     --enable-slirp --enable-fdt=system --enable-pixman --disable-werror --disable-docs \
     --disable-install-blobs --extra-cflags="-I$SYSROOT/usr/include" --extra-ldflags="-L$LIB")
fi
"$SYSROOT/usr/bin/ninja" -C "$BUILD" qemu-system-arm
sha256sum "$BUILD/qemu-system-arm"
