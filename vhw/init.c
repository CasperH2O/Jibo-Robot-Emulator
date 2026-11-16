// SPDX-License-Identifier: MIT
/*
 * vhw init: the first program the guest kernel runs, from the initramfs.
 *
 * A real robot's bootloader starts the kernel, and the kernel mounts the root partition and
 * runs /sbin/init. Here this program sits in between. It mounts the root partition named on
 * the kernel command line, prepares the virtual hardware the robot's software expects to
 * find, and then hands over to the robot's own /sbin/init, unchanged.
 *
 * Kernel command line options it reads:
 *   root=/dev/...        the root partition (as on the robot)
 *   vhw.shell=<tty>      serve a root shell on this serial port, for the host's tooling
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#define NEWROOT "/newroot"

/* Messages go to the console, next to the kernel's own. */
static void say(const char *format, ...)
{
	static const char *const logs[] = { "/dev/console", NEWROOT "/dev/console" };
	char line[256];
	va_list args;
	size_t i;
	int fd, length;

	va_start(args, format);
	length = vsnprintf(line, sizeof line, format, args);
	va_end(args);
	if (length >= (int)sizeof line)
		length = sizeof line - 1;
	/* /dev moves into the robot's root on the way; try both places. */
	for (i = 0; i < sizeof(logs) / sizeof(logs[0]); i++) {
		fd = open(logs[i], O_WRONLY | O_NOCTTY | O_CLOEXEC);
		if (fd < 0)
			continue;
		dprintf(fd, "vhw: %.*s\r\n", length, line);
		close(fd);
		return;
	}
}

/* The robot's root directory, opened once it is mounted. Helper processes enter it through
 * this handle: by the time one of them runs, init may already have moved the mount away from
 * its first path. */
static int robot_root = -1;

static void enter_robot_root(void)
{
	if (fchdir(robot_root) < 0 || chroot(".") < 0 || chdir("/") < 0)
		_exit(1);
	close(robot_root);
}

static void fail(const char *what)
{
	say("FATAL %s: %s", what, strerror(errno));
	for (;;)
		pause(); /* keep the kernel alive so the message can be read */
}

/* Copy the value of "key=" from the kernel command line; empty when absent. */
static void option(const char *cmdline, const char *key, char *value, size_t size)
{
	const char *at = cmdline;
	size_t length = strlen(key);

	value[0] = '\0';
	while ((at = strstr(at, key)) != NULL) {
		if (at == cmdline || at[-1] == ' ') {
			size_t n = strcspn(at + length, " \n");
			if (n >= size)
				n = size - 1;
			memcpy(value, at + length, n);
			value[n] = '\0';
			return;
		}
		at += length;
	}
}

/* A root shell on a serial port, restarted whenever it exits. Runs inside the robot's root. */
static void serve_shell(const char *tty)
{
	char path[64];

	if (fork() != 0)
		return;
	enter_robot_root();
	snprintf(path, sizeof path, "/dev/%s", tty);
	for (;;) {
		pid_t child = fork();
		if (child == 0) {
			int fd;
			setsid();
			fd = open(path, O_RDWR | O_NOCTTY | O_NONBLOCK);	/* do not wait for a carrier */
			if (fd < 0) {
				say("shell: open %s: %s", path, strerror(errno));
				_exit(1);
			}
			fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) & ~O_NONBLOCK);
			ioctl(fd, TIOCSCTTY, 1);
			dup2(fd, 0);
			dup2(fd, 1);
			dup2(fd, 2);
			if (fd > 2)
				close(fd);
			setenv("HOME", "/root", 1);
			setenv("PATH", "/usr/local/bin:/usr/local/sbin:/bin:/sbin:/usr/bin:/usr/sbin", 1);
			setenv("TERM", "vt100", 1);
			setenv("PS1", "robot-emulator# ", 1);
			execl("/bin/sh", "sh", (char *)NULL);
			say("shell: exec /bin/sh: %s", strerror(errno));
			_exit(1);
		}
		if (child > 0)
			waitpid(child, NULL, 0);
		sleep(1);
	}
}

/* Write a short text to a file; quietly does nothing while the file does not exist yet. */
static void put(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY);

	if (fd < 0)
		return;
	if (write(fd, text, strlen(text)) < 0)
		say("agent: write %s: %s", path, strerror(errno));
	close(fd);
}

/* ---- the guest agent ---------------------------------------------------------------------
 * Carries out the host bridge's requests inside the robot. It talks over a virtio serial port,
 * in lines, and runs inside the robot's root.
 *
 * From the host:
 *   accel X Y Z          what the inertial sensor measures, in milli-g
 *   gyro X Y Z           and in milli-degrees per second
 *   run ID COMMAND       run a shell command as root
 * To the host:
 *   out ID HEX           some output of command ID (stdout and stderr), hex-encoded
 *   end ID STATUS        command ID has finished with this exit status
 */
#define JOBS 8
static struct job {
	pid_t pid;
	int out;	/* read end of the command's output pipe; -1 when closed */
	char id[24];
} jobs[JOBS];

static void agent_send(int port, const char *text)
{
	size_t length = strlen(text);

	while (length) {
		ssize_t n = write(port, text, length);

		if (n < 0 && errno != EINTR && errno != EAGAIN)
			return;
		if (n > 0) {
			text += n;
			length -= n;
		}
	}
}

static void agent_run(int port, const char *id, const char *command)
{
	char line[80];
	int fds[2], i;

	for (i = 0; i < JOBS && jobs[i].pid; i++)
		;
	if (i == JOBS || strlen(id) >= sizeof jobs[i].id || pipe(fds) < 0) {
		snprintf(line, sizeof line, "end %.20s 126\n", id);
		agent_send(port, line);
		return;
	}
	jobs[i].pid = fork();
	if (jobs[i].pid == 0) {
		setsid();
		dup2(open("/dev/null", O_RDONLY), 0);
		dup2(fds[1], 1);
		dup2(fds[1], 2);
		for (i = 3; i < 64; i++)
			close(i);
		setenv("HOME", "/root", 1);
		setenv("PATH", "/usr/local/bin:/usr/local/sbin:/bin:/sbin:/usr/bin:/usr/sbin", 1);
		execl("/bin/sh", "sh", "-c", command, (char *)NULL);
		_exit(127);
	}
	close(fds[1]);
	if (jobs[i].pid < 0) {
		close(fds[0]);
		jobs[i].pid = 0;
		snprintf(line, sizeof line, "end %s 126\n", id);
		agent_send(port, line);
		return;
	}
	jobs[i].out = fds[0];
	strcpy(jobs[i].id, id);
}

/* Forward a command's output; when it has ended, report its exit status. */
static void agent_job_output(int port, struct job *job)
{
	static const char digits[] = "0123456789abcdef";
	unsigned char data[256];
	char line[40 + 2 * sizeof data], *at;
	ssize_t n = read(job->out, data, sizeof data), i;
	int status = 0;

	if (n > 0) {
		at = line + snprintf(line, sizeof line, "out %s ", job->id);
		for (i = 0; i < n; i++) {
			*at++ = digits[data[i] >> 4];
			*at++ = digits[data[i] & 15];
		}
		strcpy(at, "\n");
		agent_send(port, line);
		return;
	}
	if (n < 0 && (errno == EINTR || errno == EAGAIN))
		return;
	close(job->out);
	waitpid(job->pid, &status, 0);
	snprintf(line, sizeof line, "end %s %d\n", job->id,
		 WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status));
	agent_send(port, line);
	job->pid = 0;
}

static void agent_line(int port, char *line)
{
	char *rest = strchr(line, ' '), *command;

	if (!rest)
		return;
	*rest++ = '\0';
	if (!strcmp(line, "accel")) {
		put("/sys/devices/platform/vhw-board/imu_accel", rest);
	} else if (!strcmp(line, "gyro")) {
		put("/sys/devices/platform/vhw-board/imu_gyro", rest);
	} else if (!strcmp(line, "run") && (command = strchr(rest, ' ')) != NULL) {
		*command++ = '\0';
		agent_run(port, rest, command);
	}
}

static void serve_agent(void)
{
	static char line[4096];

	char path[64];
	size_t used = 0;
	int port, device, i;

	if (fork() != 0)
		return;
	enter_robot_root();
	for (;;) {
		struct pollfd fds[1 + JOBS];
		struct job *polled[JOBS];
		int count = 1;

		/* The machine has one virtio serial device, with one port; its number varies. */
		for (port = -1, device = 0; port < 0 && device < 32; device++) {
			snprintf(path, sizeof path, "/dev/vport%dp1", device);
			port = open(path, O_RDWR | O_NOCTTY);
		}
		if (port < 0) {
			sleep(1);
			continue;
		}
		say("agent: serving on %s", path);
		for (;;) {
			fds[0].fd = port;
			fds[0].events = POLLIN;
			for (count = 1, i = 0; i < JOBS; i++) {
				if (!jobs[i].pid)
					continue;
				polled[count - 1] = &jobs[i];
				fds[count].fd = jobs[i].out;
				fds[count++].events = POLLIN;
			}
			if (poll(fds, count, 1000) < 0 && errno != EINTR)
				break;
			for (i = 1; i < count; i++)
				if (fds[i].revents)
					agent_job_output(port, polled[i - 1]);
			if (fds[0].revents & POLLIN) {
				ssize_t n = read(port, line + used, sizeof(line) - 1 - used);
				char *end;

				if (n <= 0)
					break;	/* no host connected */
				used += n;
				line[used] = '\0';
				while ((end = strchr(line, '\n')) != NULL) {
					*end = '\0';
					agent_line(port, line);
					used -= end + 1 - line;
					memmove(line, end + 1, used + 1);
				}
				if (used == sizeof(line) - 1)
					used = 0;	/* an overlong line: drop it */
			} else if (fds[0].revents) {
				break;
			}
		}
		close(port);
		used = 0;
		sleep(1);
	}
}

/* Copy a small file; returns 0 on success. */
static int copy_file(const char *from, const char *to)
{
	char buffer[4096];
	ssize_t n = 0;
	int in = open(from, O_RDONLY), out;

	if (in < 0)
		return -1;
	out = open(to, O_WRONLY | O_CREAT | O_TRUNC, 0644);
	while (out >= 0 && (n = read(in, buffer, sizeof buffer)) > 0)
		if (write(out, buffer, n) != n)
			n = -1;
	close(in);
	if (out >= 0)
		close(out);
	return out < 0 || n < 0 ? -1 : 0;
}

/* Configuration overrides. The launcher packs replacement files as /overrides/<n>, with
 * /overrides/list naming the file each one replaces. The robot's partitions stay untouched:
 * each replacement is kept in memory and mounted over its original, as soon as the
 * filesystem holding the original has been mounted by the robot's own init. */
#define OVERRIDES 16
static void serve_overrides(void)
{
	static char target[OVERRIDES][200];
	char from[64], to[64];
	int number[OVERRIDES], count = 0, pending, tries, i;
	FILE *list = fopen("/overrides/list", "r");

	if (!list)
		return;
	mkdir(NEWROOT "/dev/.vhw", 0755);
	while (count < OVERRIDES && fscanf(list, "%d %199s", &number[count], target[count]) == 2) {
		snprintf(from, sizeof from, "/overrides/%d", number[count]);
		snprintf(to, sizeof to, NEWROOT "/dev/.vhw/%d", number[count]);
		if (copy_file(from, to) < 0)
			say("override %s: %s", target[count], strerror(errno));
		else
			count++;
	}
	fclose(list);
	if (!count || fork() != 0)
		return;
	enter_robot_root();
	for (pending = count, tries = 0; pending && tries < 3000; tries++) {
		for (i = 0; i < count; i++) {
			if (!target[i][0] || access(target[i], F_OK) < 0)
				continue;
			snprintf(from, sizeof from, "/dev/.vhw/%d", number[i]);
			if (mount(from, target[i], NULL, MS_BIND, NULL) < 0)
				say("override %s: %s", target[i], strerror(errno));
			else
				say("override in place: %s", target[i]);
			target[i][0] = '\0';
			pending--;
		}
		usleep(100000);
	}
	for (i = 0; i < count; i++)
		if (target[i][0])
			say("override %s: the file never appeared", target[i]);
	_exit(0);
}

/* Give the sound cards the names the robot's software opens them by ("hw:ADC", ...). The
 * kernel command line cannot do this for built-in drivers: it would name the first card after
 * the whole comma-separated list. */
static void name_sound_cards(void)
{
	static const char *const names[] = { "ADC", "TLV320DAC3100", "Loopback" };
	char path[64];
	size_t i;
	int fd;

	mkdir("/sys", 0755);
	if (mount("sysfs", "/sys", "sysfs", 0, NULL) < 0) {
		say("mount /sys: %s", strerror(errno));
		return;
	}
	/* In this order: the first card holds the name "Loopback" until it is renamed. */
	for (i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
		snprintf(path, sizeof(path), "/sys/class/sound/card%u/id", (unsigned)i);
		fd = open(path, O_WRONLY);
		if (fd < 0 || write(fd, names[i], strlen(names[i])) < 0)
			say("name sound card %u %s: %s", (unsigned)i, names[i], strerror(errno));
		if (fd >= 0)
			close(fd);
	}
	umount("/sys");
}

int main(void)
{
	/* The robot's name for each serial port, and this machine's port behind it. */
	static const char *const ports[][2] = {
		{ NEWROOT "/dev/ttyS0", "ttyAMA0" },	/* console */
		{ NEWROOT "/dev/ttyTHS0", "ttyAMA1" },	/* neck motor board */
		{ NEWROOT "/dev/ttyTHS1", "ttyAMA2" },	/* pelvis and torso motor boards */
	};
	char cmdline[2048] = "", root[128], shell[32], agent[32];
	int fd, tries;
	size_t i;
	ssize_t n;

	if (mount("devtmpfs", "/dev", "devtmpfs", 0, NULL) < 0)
		fail("mount /dev");
	if (mount("proc", "/proc", "proc", 0, NULL) < 0)
		fail("mount /proc");
	fd = open("/proc/cmdline", O_RDONLY);
	if (fd < 0 || (n = read(fd, cmdline, sizeof cmdline - 1)) < 0)
		fail("read /proc/cmdline");
	cmdline[n] = '\0';
	close(fd);
	option(cmdline, "root=", root, sizeof root);
	option(cmdline, "vhw.shell=", shell, sizeof shell);
	option(cmdline, "vhw.agent=", agent, sizeof agent);
	if (!root[0]) {
		errno = EINVAL;
		fail("no root= on the kernel command line");
	}

	/* Like the kernel's "rootwait": the disk appears a moment after boot. */
	for (tries = 0; access(root, F_OK) < 0; tries++) {
		if (tries == 300)
			fail(root);
		usleep(100 * 1000);
	}
	if (mount(root, NEWROOT, "ext4", 0, NULL) < 0)
		fail("mount the root partition");
	robot_root = open(NEWROOT, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	if (robot_root < 0)
		fail("open the root partition");
	say("root partition %s mounted", root);

	/* The robot's kernel mounts devtmpfs on /dev itself; hand ours over. */
	umount("/proc");
	if (mount("/dev", NEWROOT "/dev", NULL, MS_MOVE, NULL) < 0)
		fail("move /dev");

	name_sound_cards();

	/* Virtual hardware: the robot's serial ports under the names its software opens. */
	for (i = 0; i < sizeof(ports) / sizeof(ports[0]); i++)
		if (symlink(ports[i][1], ports[i][0]) < 0 && errno != EEXIST)
			say("symlink %s: %s", ports[i][0], strerror(errno));

	serve_overrides();
	if (shell[0])
		serve_shell(shell);
	if (agent[0] == '1')
		serve_agent();

	/* Become the robot's root filesystem and run its own init. */
	if (chdir(NEWROOT) < 0 || mount(".", "/", NULL, MS_MOVE, NULL) < 0 || chroot(".") < 0 ||
	    chdir("/") < 0)
		fail("switch to the root partition");
	say("starting the robot's /sbin/init");
	execl("/sbin/init", "init", (char *)NULL);
	fail("exec /sbin/init");
	return 1;
}
