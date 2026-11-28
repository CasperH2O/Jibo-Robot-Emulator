#!/usr/bin/env python3
"""P0 gate: the robot's own init boots and brings up the registry and the system manager.

    smoke/p0-boot.py <profile>

Boots the virtual robot (it must be stopped), checks the gate, measures boot time and idle
CPU, waits until every service has started, shuts the robot down again and writes the numbers
to data/robots/<profile>/run/p0-boot.json.
Exit status 0 means every check passed.
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, services, emulator  # noqa: E402

BOOT_TIMEOUT = 900  # the first boot of a fresh disk resizes its filesystems
STARTED_TIMEOUT = 900  # for every service, after the system manager; then the stop is tried anyway
checks = []


def check(name, ok, detail=''):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)})
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail else ''}", flush=True)
    return ok


def registry():
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{emulator.host_port(8181)}/registry', timeout=3) as reply:
            return [record['name'] for record in json.load(reply)['records']]
    except (OSError, ValueError, KeyError):
        return None


def cpu_seconds(pid):
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / 100


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    if machine.status():
        raise SystemExit('Stop the virtual robot first: this check measures a boot.')
    started = time.monotonic()
    pid = machine.start()
    times = {}
    records = None
    while time.monotonic() - started < BOOT_TIMEOUT:
        records = registry()
        if records is not None and 'registry_s' not in times:
            times['registry_s'] = round(time.monotonic() - started, 1)
        if records and 'system-manager' in records:
            times['system_manager_s'] = round(time.monotonic() - started, 1)
            break
        time.sleep(1)
    check('service registry answers on the forwarded port', 'registry_s' in times, times.get('registry_s'))
    check('system manager is registered', 'system_manager_s' in times, times.get('system_manager_s'))

    def run(command):
        try:
            return machine.execute(command, timeout=60)
        except (OSError, TimeoutError, RuntimeError) as error:
            return 1, str(error)

    code, out = run('uname -r')
    check('root shell reachable from the host', code == 0)
    check('kernel reports the robot\'s release', out.strip() == '3.10.104', out.strip())
    code, out = run('cat /proc/1/comm; readlink /proc/1/exe')
    check('PID 1 is the image\'s own init', out.split() == ['init', '/bin/busybox'], ' '.join(out.split()))
    code, out = run('cat /proc/mounts')
    expected = {'/': '/dev/root', '/usr/local': '/dev/mmcblk0p4', '/var': '/dev/mmcblk0p5', '/opt': '/dev/mmcblk0p6'}
    # Only the robot's own mount points: vhw/init.c adds in-memory mounts of its own.
    mounts = {line.split()[1]: line.split()[0] for line in out.splitlines()
              if line.startswith('/dev/') and line.split()[1] in expected}
    # A robot runs from either of its two root partitions: an update moves it to the other.
    if mounts.get('/') in ('/dev/mmcblk0p1', '/dev/mmcblk0p2'):
        expected['/'] = mounts['/']
    check('partitions mounted where the robot mounts them', mounts == expected, mounts)
    code, out = run('/usr/bin/jibo-getmode')
    if 'mode' in machine.profile:
        check('robot mode is the profile\'s', out.strip() == machine.profile['mode'], out.strip())
    else:  # a clone of a robot keeps the mode that robot was in
        check('the robot is in a mode of its own', code == 0 and out.strip() != '', out.strip())
    code, out = run('pgrep -x jibo-system-man >/dev/null && pgrep -x jibo-service-re >/dev/null')
    check('registry and system manager processes are running', code == 0)
    code, out = run('grep -c "Service .* launched with PID" /var/log/messages')
    launched = int(out.strip() or 0) if out.strip().isdigit() else 0
    print(f'info  services the system manager has launched so far: {launched}')

    before, t0 = cpu_seconds(pid), time.monotonic()
    time.sleep(30)
    cpu = (cpu_seconds(pid) - before) / (time.monotonic() - t0)
    times['host_cpu_cores_after_boot'] = round(cpu, 2)
    print(f'info  QEMU used {cpu:.2f} host cores over 30 s (system manager still cycling through services)')

    # The launcher's stop waits for the end of start-up itself (a system manager that is still
    # starting services does not act on a shutdown); the time to every service is measured here.
    # An earlier OS has other services: there, start-up counts as over when the skill
    # runtime's own services are registered and no new one has appeared for a minute of the
    # robot's time.
    deadline = time.monotonic() + STARTED_TIMEOUT * machine.timescale
    names, changed, settled = set(), time.monotonic(), False
    while time.monotonic() < deadline:
        now = set(services.registry() or [])
        if now != names:
            names, changed = now, time.monotonic()
        settled = 'skills-service' in names and time.monotonic() - changed > 60 * machine.timescale
        if services.STARTED <= names or settled:
            times['all_services_s'] = round(changed - started, 1)
            break
        time.sleep(5)
    if services.STARTED <= names:
        print(f"info  every service registered after {times['all_services_s']} s; shutting down")
    elif settled:
        print(f"info  {len(names)} services registered after {times['all_services_s']} s, none since "
              f"(an earlier OS: {', '.join(sorted(names))}); shutting down")
    else:
        print('info  not every service registered (missing: '
              + ', '.join(sorted(services.STARTED - names)) + '); shutting down anyway')

    t0 = time.monotonic()
    how = machine.stop()
    times['shutdown_s'] = round(time.monotonic() - t0, 1)
    check('clean shutdown through the robot\'s init', how == 'shut down', how)

    result = {'profile': machine.profile['name'], 'times': times, 'checks': checks,
              'passed': all(c['ok'] for c in checks)}
    (machine.run / 'p0-boot.json').write_text(json.dumps(result, indent=2) + '\n')
    print('times', json.dumps(times))
    print('GO' if result['passed'] else 'NO-GO')
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
