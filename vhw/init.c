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

static void say(const char *format, ...)
{
	char line[256];
	va_list args;
	int fd, length;

	va_start(args, format);
	length = vsnprintf(line, sizeof line, format, args);
	va_end(args);
	if (length >= (int)sizeof line)
		length = sizeof line - 1;
	fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
	if (fd < 0)
		return;
	dprintf(fd, "vhw: %.*s\n", length, line);
	close(fd);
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
	if (chroot(NEWROOT) < 0 || chdir("/") < 0)
		_exit(1);
	snprintf(path, sizeof path, "/dev/%s", tty);
	for (;;) {
		pid_t child = fork();
		if (child == 0) {
			int fd;
			setsid();
			fd = open(path, O_RDWR);
			if (fd < 0)
				_exit(1);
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
			_exit(1);
		}
		if (child > 0)
			waitpid(child, NULL, 0);
		sleep(1);
	}
}

int main(void)
{
	char cmdline[2048] = "", root[128], shell[32];
	int fd, tries;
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
	say("root partition %s mounted", root);

	/* The robot's kernel mounts devtmpfs on /dev itself; hand ours over. */
	umount("/proc");
	if (mount("/dev", NEWROOT "/dev", NULL, MS_MOVE, NULL) < 0)
		fail("move /dev");

	/* Virtual hardware: the robot's console is ttyS0; this machine's first port is ttyAMA0. */
	if (symlink("ttyAMA0", NEWROOT "/dev/ttyS0") < 0 && errno != EEXIST)
		say("symlink ttyS0: %s", strerror(errno));

	if (shell[0])
		serve_shell(shell);

	/* Become the robot's root filesystem and run its own init. */
	if (chdir(NEWROOT) < 0 || mount(".", "/", NULL, MS_MOVE, NULL) < 0 || chroot(".") < 0 ||
	    chdir("/") < 0)
		fail("switch to the root partition");
	say("starting the robot's /sbin/init");
	execl("/sbin/init", "init", (char *)NULL);
	fail("exec /sbin/init");
	return 1;
}
