#!/usr/bin/env bash
# Build the guest kernel: upstream Linux 3.10.104 for QEMU's vexpress-a15 machine.
# Needs scripts/setup to have run. Output: data/system/kernel/arch/arm/boot/{zImage,dts/*.dtb}
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SYS="$(cd -- "$HERE/.." && pwd)/data/system"
OUT="$SYS/kernel"
export PATH="$SYS/host/usr/bin:$SYS/gcc-linaro-4.9.4-2017.01-x86_64_arm-linux-gnueabihf/bin:/usr/bin:/bin"
export ZIG_GLOBAL_CACHE_DIR="$SYS/zig-cache"
mkdir -p "$SYS/wrappers" "$OUT"
# The kernel's host-side build tools are compiled with zig, so no host compiler is required.
cat > "$SYS/wrappers/host-cc" <<WRAP
#!/bin/sh
exec "$SYS/zig-x86_64-linux-0.15.2/zig" cc -target x86_64-linux-gnu.2.17 -std=gnu89 -fcommon "\$@"
WRAP
chmod +x "$SYS/wrappers/host-cc"
# Reproducible banner.
export KBUILD_BUILD_USER=robot-emulator KBUILD_BUILD_HOST=qemu KBUILD_BUILD_VERSION=1
export KBUILD_BUILD_TIMESTAMP='2026-11-16 00:00:00 UTC'
cd "$SYS/linux-3.10.104"
# Our stand-in drivers (kernel/stubs) are built as part of the kernel, from drivers/vhw.
rm -rf drivers/vhw
mkdir drivers/vhw
cp "$HERE"/stubs/*.c "$HERE/stubs/Kconfig" "$HERE/stubs/Makefile" drivers/vhw/
grep -q 'drivers/vhw/Kconfig' drivers/Kconfig ||
  sed -i 's|^endmenu$|source "drivers/vhw/Kconfig"\n\nendmenu|' drivers/Kconfig
grep -q 'vhw/' drivers/Makefile || echo 'obj-y += vhw/' >> drivers/Makefile
sed -i 's|^obj-$(CONFIG_VHW_BOARD) += vhw/$|obj-y += vhw/|' drivers/Makefile
# Small changes to existing kernel files; each patch says why. Applied once.
for change in "$HERE"/patches/*.patch; do
  if patch -p1 -N -s --dry-run < "$change" > /dev/null 2>&1; then
    patch -p1 -N -s < "$change"
  elif ! patch -p1 -R -s --dry-run < "$change" > /dev/null 2>&1; then
    echo "kernel/patches/$(basename "$change") does not apply" >&2; exit 1
  fi
done
# Thermal zones would otherwise add hwmon devices of their own and shift the hwmonN numbers;
# the stand-in driver registers the robot's seven hwmon devices itself.
sed -i 's/^\tdepends on HWMON=y || HWMON=THERMAL$/\tdepends on (HWMON=y || HWMON=THERMAL) \&\& !VHW_BOARD/' \
  drivers/thermal/Kconfig
opts=(O="$OUT" ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- HOSTCC="$SYS/wrappers/host-cc")
make "${opts[@]}" vexpress_defconfig
while read -r action name value; do
  case "$action" in
    ''|'#'*) ;;
    enable|disable) scripts/config --file "$OUT/.config" "--$action" "$name" ;;
    set-val|set-str) scripts/config --file "$OUT/.config" "--$action" "$name" "${value:-}" ;;
    *) echo "config.fragment: unknown action '$action'" >&2; exit 1 ;;
  esac
done < "$HERE/config.fragment"
make "${opts[@]}" olddefconfig
# Report fragment lines the kernel's dependency rules did not accept.
while read -r action name _; do
  case "$action" in
    enable) grep -q "^CONFIG_$name=y" "$OUT/.config" || echo "warning: $name is not enabled" >&2 ;;
    disable) ! grep -q "^CONFIG_$name=y" "$OUT/.config" || echo "warning: $name is still enabled" >&2 ;;
  esac
done < "$HERE/config.fragment"
make "${opts[@]}" -j"$(nproc)" zImage dtbs
sha256sum "$OUT/arch/arm/boot/zImage" "$OUT/arch/arm/boot/dts/vexpress-v2p-ca15-tc1.dtb"
