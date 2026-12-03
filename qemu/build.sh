#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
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
HOSTLIB=/usr/lib/x86_64-linux-gnu
# The processor the binary is compiled for: a fixed one, so that it runs on any x86-64 host of
# the last fifteen years and the same source gives the same code everywhere. QEMU_MCPU: another.
MCPU="${QEMU_MCPU:-x86_64_v2}"
mkdir -p "$Q/bin" "$Q/py"

stop() { echo "qemu/build.sh: $*" >&2; exit 1; }
[ -f "$DATA/downloads/qemu-8.2.2.tar.xz" ] && [ -d "$LIB" ] || stop "run scripts/setup first"

# Source, with our patches applied once, in order. Which ones are in is written down in the
# source directory, each with its SHA-256: a later patch changes the same files, so an earlier
# one can no longer be recognised by trying to take it out.
APPLIED="$SRC/.robot-emu-patches"
WANTED="$(cd "$HERE/patches" && sha256sum -- *.patch)"

# The record is made last: a source directory without one is unpacked again. Files get the
# archive's dates back, so what was compiled from the old directory has to go too.
unpack_source() {
  rm -rf "$SRC"
  mkdir -p "$(dirname "$SRC")"
  tar xf "$DATA/downloads/qemu-8.2.2.tar.xz" -C "$(dirname "$SRC")"
  rm -f "$BUILD/.robot-emu-build"
  : > "$APPLIED"
}

# Apply the patches that the record does not have yet. Fails when the record has something
# else than the first of our patches (one changed, or is gone), or when a patch does not apply
# exactly as it was made: no fuzz, no hunk left out.
apply_patches() {
  local done_count line name
  [ -f "$APPLIED" ] || return 1
  done_count="$(wc -l < "$APPLIED")"
  [ "$(printf '%s\n' "$WANTED" | head -n "$done_count")" = "$(cat "$APPLIED")" ] || return 1
  printf '%s\n' "$WANTED" | tail -n "+$((done_count + 1))" | while read -r line; do
    name="${line#*  }"
    patch -d "$SRC" -p1 -N -s --fuzz=0 --dry-run < "$HERE/patches/$name" > /dev/null 2>&1 &&
      patch -d "$SRC" -p1 -N -s --fuzz=0 < "$HERE/patches/$name" ||
      { echo "qemu/build.sh: qemu/patches/$name does not apply to $SRC" >&2; exit 1; }
    echo "$line" >> "$APPLIED"
  done
}

if ! apply_patches; then
  [ ! -d "$SRC" ] || echo "qemu/build.sh: $SRC does not match qemu/patches; unpacking QEMU 8.2.2 afresh"
  unpack_source
  apply_patches || stop "qemu/patches does not apply to QEMU 8.2.2 exactly; $APPLIED lists the ones that did"
fi

# QEMU's configure wants pip and setuptools to make a virtual environment; their wheels are
# unpacked here (kind qemu-wheel).
for wheel in "$Q"/whl/usr/share/python-wheels/*.whl; do
  python3 -I -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$wheel" "$Q/py"
done
# The -dev packages link to runtime libraries that are not in them: point those links at the
# system's (zlib, pixman, ffi, pcre2) and at the ones scripts/setup unpacked (fdt, slirp).
# The -dev packages are Ubuntu 24.04's and name that release's files; the system's library is
# looked up by the name programs load it by, which other releases with the same one share.
system_library() {   # the file the -dev package links to, the name it is loaded by, its package
  [ -e "$HOSTLIB/$2" ] || stop "$HOSTLIB/$2 is missing (package $3). This build is made for" \
    "Ubuntu 24.04 on x86-64: install the package, or build on that release."
  ln -sf "$HOSTLIB/$2" "$LIB/$1"
}
system_library libz.so.1.3 libz.so.1 zlib1g
system_library libpixman-1.so.0.42.2 libpixman-1.so.0 libpixman-1-0
system_library libffi.so.8.1.4 libffi.so.8 libffi8
system_library libpcre2-8.so.0.11.2 libpcre2-8.so.0 libpcre2-8-0
for lib in libfdt.so.1 libslirp.so.0; do
  [ -e "$SYS/host$HOSTLIB/$lib" ] || stop "$SYS/host$HOSTLIB/$lib is missing: run scripts/setup"
  ln -sf "$SYS/host$HOSTLIB/$lib" "$LIB/$lib"
done
[ -x /usr/bin/python3 ] || stop "/usr/bin/python3 is missing: QEMU's build runs on the system's" \
  "Python (Ubuntu 24.04 has 3.12)"

# zig as the C compiler, archiver and pkg-config. Four things its drivers do differently from
# what QEMU's build expects: meson asks the linker for its version and does not know zig's
# answer; optimised builds define NDEBUG, which QEMU refuses; there is no -rpath-link; and the
# linker reads neither thin archives nor the .fa extension of QEMU's internal ones.
# Two things are ours: zig compiles for the processor it runs on unless told (-mcpu), and the
# short ways through floating-point arithmetic in the patches count on a product and a sum
# being rounded one after the other, never fused (-ffp-contract=off). Input from standard
# input with no language named goes straight to clang, which spells the processor its own way.
ZIG="$SYS/zig-x86_64-linux-0.15.2/zig"
[ -x "$ZIG" ] || stop "$ZIG is missing: run scripts/setup"
for compiler in cc c++; do
  cat > "$Q/bin/$compiler" <<WRAP
#!/bin/bash
args=()
linking=1
cpu=-mcpu=$MCPU
piped=0
for arg in "\$@"; do
  [ "\$arg" = "-Wl,--version" ] && { echo "LLD 20.1.2 (compatible with GNU linkers)"; exit 0; }
  case "\$arg" in -Wl,-rpath-link*|-Wl,--rpath-link*) continue;; esac
  case "\$arg" in *.fa) ln -sf "\$(basename "\$arg")" "\$arg.a"; arg="\$arg.a";; esac
  case "\$arg" in -c|-E|-S) linking=0;; -) [ \$piped = 0 ] && piped=1;; -x*) piped=-1;; esac
  args+=("\$arg")
done
[ \$piped = 1 ] && cpu=-march=${MCPU//_/-}
exec "$ZIG" $compiler "\${args[@]}" -UNDEBUG \$cpu -ffp-contract=off \$([ \$linking = 1 ] && echo -Wl,--build-id=sha1)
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
# What a build directory was made from: the patches, this script and the processor. When that
# changed everything is compiled again: a file that went back to an older version, or a
# compiler option that changed, is nothing ninja would notice.
MADE_FROM="$(printf '%s\n' "$WANTED" "$(sha256sum < "${BASH_SOURCE[0]}")" "$MCPU")"
if [ -f "$BUILD/build.ninja" ] && [ "$(cat "$BUILD/.robot-emu-build" 2> /dev/null)" != "$MADE_FROM" ]; then
  echo "qemu/build.sh: the patches or the way of building changed; building everything again"
  rm -rf "$BUILD"
fi
if [ ! -f "$BUILD/build.ninja" ]; then
  mkdir -p "$BUILD"
  (cd "$BUILD" && "$SRC/configure" --target-list=arm-softmmu --cc=cc --host-cc=cc --cxx=c++ \
     --python=/usr/bin/python3 --ninja="$SYSROOT/usr/bin/ninja" --without-default-features \
     --enable-slirp --enable-fdt=system --enable-pixman --disable-werror --disable-docs \
     --disable-install-blobs --extra-cflags="-I$SYSROOT/usr/include" --extra-ldflags="-L$LIB")
  printf '%s\n' "$MADE_FROM" > "$BUILD/.robot-emu-build"
fi
"$SYSROOT/usr/bin/ninja" -C "$BUILD" qemu-system-arm
sha256sum "$BUILD/qemu-system-arm"
