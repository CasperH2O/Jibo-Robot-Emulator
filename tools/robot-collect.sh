#!/bin/sh
# Collect hardware-facing facts from a real robot, to model its virtual hardware on.
#
# Read-only: it only lists and reads. It prints no credentials, keys, Wi-Fi settings or photos,
# and of the identity file only the field names. Process lists, the kernel's log and the
# services' answers are printed as they are, so MAC addresses, the values of the identity file
# and the robot's host name are masked wherever they turn up in them (values of six characters
# or more). That is all it knows to mask: read the output before you share it.
#
#   ssh root@<robot> 'sh -s' < tools/robot-collect.sh > robot-facts.txt
#
# Works with the robot's BusyBox shell. Takes under a minute. Two things it can only see at the
# right moment: run it while the robot moves its head (two readings of each axis a little apart
# then give the neck's encoder ticks per turn), and once more on the charger after a while off
# it (the charging current).

section() { echo; echo "=== $1"; }
show() { for f in "$@"; do [ -e "$f" ] && { echo "--- $f"; cat "$f" 2>&1; }; done; }
keys() {  # field names and value types of a JSON file, never the values
    [ -f "$1" ] || { echo "$1: absent"; return; }
    node -e 'var j=JSON.parse(require("fs").readFileSync(process.argv[1]));
             Object.keys(j).forEach(function(k){console.log("  "+k+": "+typeof j[k])})' "$1" 2>&1 |
        sed "s|^|$1 |"
}

# A sed program that replaces each of the robot's own identity values, and its host name, by
# the name of its field.
mask() {
    {
        node -e 'try { var j = JSON.parse(require("fs").readFileSync("/var/jibo/identity.json"));
                       Object.keys(j).forEach(function (k) { if (typeof j[k] === "string") console.log(k + "\t" + j[k]); });
                 } catch (e) {}' 2>/dev/null
        printf 'hostname\t%s\n' "$(cat /proc/sys/kernel/hostname 2>/dev/null)"
    } | while IFS="$(printf '\t')" read -r field value; do
        [ "${#value}" -ge 6 ] || continue
        printf 's/%s/<%s>/g\n' "$(printf '%s' "$value" | sed 's|[][\\/.*^$]|\\&|g')" "$field"
    done
}
MASK="$(mask)"

{
section "system"
uname -r; uname -m
cat /proc/cmdline
/usr/bin/jibo-getmode 2>&1
show /etc/jibo-release /etc/os-release /usr/local/etc/jibo-release 2>/dev/null
cat /proc/uptime; cat /proc/loadavg
grep -c processor /proc/cpuinfo; grep MemTotal /proc/meminfo

section "disk"
cat /proc/partitions
cat /proc/mounts
df -k 2>&1

section "sound"
show /proc/asound/cards /proc/asound/pcm /proc/asound/devices
for card in /proc/asound/card[0-9]*; do
    n=${card##*card}
    echo "--- mixer controls of card $n"; amixer -c "$n" scontrols 2>&1
    for stream in "$card"/pcm*/sub0/hw_params; do echo "--- $stream"; cat "$stream" 2>&1; done
done

section "input devices"
cat /proc/bus/input/devices
ls -l /etc/pointercal 2>&1
for device in /dev/input/event1 /dev/input/event2; do   # what each can report, and its ranges
    echo "--- evtest $device"
    evtest "$device" 2>&1 & reader=$!
    sleep 1; kill "$reader" 2>/dev/null; wait "$reader" 2>/dev/null
done

section "device nodes"
ls -l /dev/ttyTHS* /dev/ttyS* /dev/spidev* /dev/i2c-* /dev/watchdog* /dev/video* /dev/fb* \
      /dev/uinput /dev/rtc* 2>&1
ls -l /dev/input /dev/snd 2>&1

section "sysfs: thermal, hwmon, backlight, gpio"
for z in /sys/class/thermal/thermal_zone*; do echo "$z type=$(cat "$z/type" 2>&1) temp=$(cat "$z/temp" 2>&1)"; done
for h in /sys/class/hwmon/hwmon*; do
    echo "--- $h name=$(cat "$h/name" "$h/device/name" 2>/dev/null | head -1)"
    for f in "$h"/*_input "$h"/pwm* "$h"/device/*_input "$h"/device/pwm*; do
        [ -f "$f" ] && echo "$f=$(cat "$f" 2>&1)"
    done
done
for b in /sys/class/backlight/*; do echo "$b brightness=$(cat "$b/brightness" 2>&1) max=$(cat "$b/max_brightness" 2>&1)"; done
ls /sys/class/gpio 2>&1
cat /sys/kernel/debug/gpio 2>&1 | head -80

section "motor boards as the device tree names them"
for f in /proc/device-tree/jibo-bodyboards/*/part /proc/device-tree/jibo-bodyboards/*/revision; do
    echo "$f=$(tr -d '\0' < "$f" 2>&1)"
done

section "kernel modules"
cat /proc/modules 2>&1 | awk '{print $1, $2}'

section "network interfaces (names and state only)"
for i in /sys/class/net/*; do echo "${i##*/} $(cat "$i/operstate" 2>&1)"; done
netstat -ltn 2>&1

section "processes"
ps 2>&1

section "service registry"
(curl -s -m 5 http://127.0.0.1:8181/registry || wget -q -T 5 -O - http://127.0.0.1:8181/registry) 2>&1
echo

section "body service (motor boards, power, sensors as the robot reports them)"
for path in axis_info axis_tuning settings faults charge; do
    echo "--- /$path"
    (curl -s -m 5 "http://127.0.0.1:8282/$path" || wget -q -T 5 -O - "http://127.0.0.1:8282/$path") 2>&1
    echo
done
# The live values are WebSocket streams; read one message of each with the robot's own Node.
for modules in /usr/local/bin/jibo-ssm/node_modules /usr/local/lib/node_modules /usr/lib/node_modules; do
    [ -d "$modules/ws" ] && NODE_PATH="$modules" && export NODE_PATH
done
node -e '
var WS = require("ws"), paths = ["axis_state", "power", "misc", "imu", "touch", "led_state"], left = paths.length;
function done() { if (!--left) process.exit(0); }
paths.forEach(function (path) {
    var socket = new WS("ws://127.0.0.1:8282/" + path), seen = 0, started = Date.now(), finished = false;
    socket.on("message", function (message) {
        // The second message of each; of the axes also one from half a second later.
        var last = path !== "axis_state" || (seen >= 2 && Date.now() - started > 500);
        if (finished || (++seen !== 2 && !(last && seen > 2))) return;
        console.log("--- /" + path); console.log(String(message));
        if (last) { finished = true; socket.close(); done(); }
    });
    socket.on("error", function (error) { console.log("--- /" + path + " " + error.message); done(); });
});
setTimeout(function () { process.exit(0); }, 8000);' 2>&1

section "disk: partition start sectors"
for part in /sys/block/mmcblk0/mmcblk0p*; do echo "${part##*/} start=$(cat "$part/start" 2>&1) sectors=$(cat "$part/size" 2>&1)"; done

section "bootloader settings (which root partition is started; serial numbers left out)"
cat /etc/fw_env.config 2>&1 | grep -v '^#'
cat /sys/block/mmcblk0boot0/force_ro /sys/block/mmcblk0boot1/force_ro 2>&1
fw_printenv 2>&1 | grep -v -i -E '^(serial|board|eth[0-9]*addr|.*mac|.*uuid|.*guid)'

section "display"
grep -E "driver|Driver|Virtual screen|Mode|Rotat|\(EE\)" /var/log/Xorg.0.log 2>&1 | head -40
DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority xdpyinfo 2>&1 | grep -E "dimensions|resolution|depth of root"
DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority xrandr -q 2>&1 | head -8
DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority xinput list 2>&1

section "per-robot state (names only)"
ls -la /var/jibo 2>&1 | awk '{print $1, $3, $4, $5, $NF}'
show /var/jibo/mode.json
keys /var/jibo/identity.json
keys /var/jibo/credentials.json

section "boot log (first 300 lines)"
dmesg 2>&1 | head -300
} 2>&1 | sed -e "$MASK" -e 's/\([0-9a-fA-F]\{2\}:\)\{5\}[0-9a-fA-F]\{2\}/xx:xx:xx:xx:xx:xx/g'
