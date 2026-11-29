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
 *   vhw.agent=1          run the guest agent
 *   vhw.gateway=<addr>   give the robot a default route through this address
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <dirent.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <net/route.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define NEWROOT "/newroot"
/* The screen as the robot's software sees it, and the touch panel's own coordinates: the panel
 * is a portrait one. */
#define SCREEN_WIDTH 1280
#define SCREEN_HEIGHT 720
#define PANEL_WIDTH 720
#define PANEL_HEIGHT 1280
/* At most this many configuration overrides, and as many added files. */
#define OVERRIDES 32
#define SEEDS 8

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

/* ---- input devices -----------------------------------------------------------------------
 * The robot has three: its power key (event0), its touch panel (event1) and the panel's stylus
 * input (event2), which reports nothing without a stylus. The guest agent creates them through
 * uinput, in that order and before anything else can take the numbers, with the names,
 * identifiers, event types and ranges of the real ones.
 */
static int power_key = -1, touch_screen = -1, stylus = -1;

static void input_event_write(int fd, int type, int code, int value)
{
	struct input_event event;

	memset(&event, 0, sizeof event);
	event.type = type;
	event.code = code;
	event.value = value;
	if (fd >= 0 && write(fd, &event, sizeof event) < 0)
		say("input: %s", strerror(errno));
}

/* `keys` and `axes` end in -1; `ranges` has the largest value of each axis. A device with
 * axes is one whose surface is the screen. */
static int input_create(const char *name, const char *phys, int product, int version,
			const int *keys, const int *axes, const int *ranges)
{
	struct uinput_user_dev device;
	int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK), i;

	if (fd < 0) {
		say("input %s: /dev/uinput: %s", name, strerror(errno));
		return -1;
	}
	memset(&device, 0, sizeof device);
	snprintf(device.name, sizeof device.name, "%s", name);
	device.id.product = product;
	device.id.version = version;
	ioctl(fd, UI_SET_EVBIT, EV_SYN);
	ioctl(fd, UI_SET_EVBIT, EV_KEY);
	for (i = 0; keys[i] >= 0; i++)
		ioctl(fd, UI_SET_KEYBIT, keys[i]);
	if (axes) {
		ioctl(fd, UI_SET_EVBIT, EV_ABS);
		for (i = 0; axes[i] >= 0; i++) {
			ioctl(fd, UI_SET_ABSBIT, axes[i]);
			device.absmax[axes[i]] = ranges[i];
		}
		ioctl(fd, UI_SET_PROPBIT, INPUT_PROP_DIRECT);
	}
	if (phys)
		ioctl(fd, UI_SET_PHYS, phys);
	if (write(fd, &device, sizeof device) != sizeof device || ioctl(fd, UI_DEV_CREATE) < 0) {
		say("input %s: %s", name, strerror(errno));
		close(fd);
		return -1;
	}
	return fd;
}

static void input_create_all(void)
{
	static const int power_keys[] = { KEY_POWER, -1 };
	/* The panel names the two single-touch axes and never reports on them. */
	static const int touch_keys[] = { BTN_TOUCH, BTN_TOOL_FINGER, KEY_WAKEUP, -1 };
	static const int touch_axes[] = { ABS_X, ABS_Y, ABS_MT_SLOT, ABS_MT_TOUCH_MAJOR,
					  ABS_MT_TOUCH_MINOR, ABS_MT_POSITION_X, ABS_MT_POSITION_Y,
					  ABS_MT_TRACKING_ID, -1 };
	static const int touch_ranges[] = { PANEL_WIDTH - 1, PANEL_HEIGHT - 1, 9, 255, 255,
					    PANEL_WIDTH - 1, PANEL_HEIGHT - 1, 65535 };
	static const int stylus_keys[] = { BTN_TOUCH, BTN_TOOL_PEN, BTN_TOOL_RUBBER, -1 };
	static const int stylus_axes[] = { ABS_X, ABS_Y, -1 };

	power_key = input_create("as3722-input", NULL, 0, 0, power_keys, NULL, NULL);
	touch_screen = input_create("synaptics_dsx", "synaptics_dsx/touch_input", 3, 0x2060,
				    touch_keys, touch_axes, touch_ranges);
	stylus = input_create("synaptics_dsx_stylus", "synaptics_dsx/stylus", 3, 0x2060,
			      stylus_keys, stylus_axes, touch_ranges);
}

/* One finger: down at or moved to the panel's point (x, y), or lifted (x < 0), reported the
 * way the panel does: a new contact with the two keys, then only what changed. (The kernel
 * drops a report of a value that has not changed, as it does for the panel's driver.) */
static void input_panel(int x, int y)
{
	static int touching, tracking;

	if (x < 0) {
		if (!touching)
			return;
		input_event_write(touch_screen, EV_ABS, ABS_MT_TRACKING_ID, -1);
		input_event_write(touch_screen, EV_KEY, BTN_TOUCH, 0);
		input_event_write(touch_screen, EV_KEY, BTN_TOOL_FINGER, 0);
	} else {
		if (!touching) {
			input_event_write(touch_screen, EV_ABS, ABS_MT_TRACKING_ID, tracking++ & 0xffff);
			input_event_write(touch_screen, EV_KEY, BTN_TOUCH, 1);
			input_event_write(touch_screen, EV_KEY, BTN_TOOL_FINGER, 1);
		}
		input_event_write(touch_screen, EV_ABS, ABS_MT_POSITION_X, x);
		input_event_write(touch_screen, EV_ABS, ABS_MT_POSITION_Y, y);
		input_event_write(touch_screen, EV_ABS, ABS_MT_TOUCH_MAJOR, 4);
		input_event_write(touch_screen, EV_ABS, ABS_MT_TOUCH_MINOR, 3);
	}
	touching = x >= 0;
	input_event_write(touch_screen, EV_SYN, SYN_REPORT, 0);
}

/* A finger on the screen, as the host moves it: down at or moved to the screen's point (x, y),
 * or lifted.
 *
 * The robot's X server would turn a real panel's picture on its side and its touch driver
 * follows that; here the picture is upright, so the driver only stretches the panel's
 * coordinates over the screen, and the finger is put where that leads to the point meant.
 *
 * A panel reports a moving finger every TOUCH_PERIOD_MS, a little further each time, and a
 * finger that rests not at all. The robot's touch library counts on it: a report far from
 * the one before it, with nothing near it after, is thrown away as noise. So a finger told to
 * be somewhere else travels there in as many reports as fit in the time since it was last
 * told (at most TOUCH_GLIDE_MS), and is lifted only when it has arrived. */
#define TOUCH_PERIOD_MS 9
#define TOUCH_GLIDE_MS 100
static struct {
	int down;		/* a finger is on the panel */
	int steps;		/* reports still to make on the way to (to_x, to_y) */
	int lift;		/* lift the finger on arrival */
	double x, y, to_x, to_y;	/* panel coordinates */
	struct timespec told, reported;
} finger;

static long ms_since(const struct timespec *then)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (now.tv_sec - then->tv_sec) * 1000 + (now.tv_nsec - then->tv_nsec) / 1000000;
}

static void input_screen(int x, int y)
{
	long since = ms_since(&finger.told);

	if (finger.down && finger.lift) {	/* down again before it was up: end that touch first */
		input_panel((int)finger.to_x, (int)finger.to_y);
		input_panel(-1, -1);
		finger.down = 0;
	}
	x = x < 0 ? 0 : x >= SCREEN_WIDTH ? SCREEN_WIDTH - 1 : x;
	y = y < 0 ? 0 : y >= SCREEN_HEIGHT ? SCREEN_HEIGHT - 1 : y;
	finger.to_x = (x + 0.5) * PANEL_WIDTH / SCREEN_WIDTH;
	finger.to_y = (y + 0.5) * PANEL_HEIGHT / SCREEN_HEIGHT;
	finger.lift = 0;
	clock_gettime(CLOCK_MONOTONIC, &finger.told);
	if (!finger.down) {
		finger.down = 1;
		finger.steps = 0;
		finger.x = finger.to_x;
		finger.y = finger.to_y;
		finger.reported = finger.told;
		input_panel((int)finger.x, (int)finger.y);
		return;
	}
	if (since > TOUCH_GLIDE_MS)
		since = TOUCH_GLIDE_MS;
	finger.steps = since < TOUCH_PERIOD_MS ? 1 : since / TOUCH_PERIOD_MS;
}

static void input_lift(void)
{
	if (finger.down && finger.steps) {
		finger.lift = 1;
	} else if (finger.down) {
		finger.down = 0;
		input_panel(-1, -1);
	}
}

/* How long the agent may wait before input_travel() has a report to make, in ms. */
static int input_due(void)
{
	long left;

	if (!finger.down || !finger.steps)
		return 1000;
	/* What is left of the period, not all of it again: the agent wakes for other things as
	 * well (the microphones' sound arrives all the time), and each time it waited the whole
	 * period afresh a moving finger was reported late. */
	left = TOUCH_PERIOD_MS - ms_since(&finger.reported);
	return left > 0 ? left : 0;
}

/* The next report of a finger on its way, when it is due. */
static void input_travel(void)
{
	if (!finger.down || !finger.steps || ms_since(&finger.reported) < TOUCH_PERIOD_MS)
		return;
	clock_gettime(CLOCK_MONOTONIC, &finger.reported);
	finger.x += (finger.to_x - finger.x) / finger.steps;
	finger.y += (finger.to_y - finger.y) / finger.steps;
	finger.steps--;
	input_panel((int)finger.x, (int)finger.y);
	if (!finger.steps && finger.lift)
		input_lift();
}

/* ---- the guest agent ---------------------------------------------------------------------
 * Carries out the host bridge's requests inside the robot. It talks over a virtio serial port,
 * in lines, and runs inside the robot's root.
 *
 * From the host:
 *   accel X Y Z          what the inertial sensor measures, in milli-g
 *   gyro X Y Z           and in milli-degrees per second
 *   run ID COMMAND       run a shell command as root
 *   pipe ID COMMAND      the same, with an input the host can write to:
 *   feed ID HEX            some input for command ID, hex-encoded
 *   shut ID                end of input for command ID
 *   tcp ID PORT          connect to a TCP port on the robot itself (127.0.0.1); from then on
 *                        the connection is "command" ID: feed it, read its output, shut it
 *   touch X Y            a finger touches the screen at, or moves to, this point
 *   release              the finger lifts
 *   power 1|0            the power key goes down or up
 * To the host:
 *   out ID HEX           some output of command ID (stdout and stderr), hex-encoded
 *   end ID STATUS        command ID has finished with this exit status
 *   gpio LINE=LEVEL/CHANGES ...   the main board's GPIO lines that are high or were ever
 *                        driven, once the host has spoken and again whenever one changes: some
 *                        of them power the motor boards, which the host emulates
 */
#define JOBS 16
static struct job {
	pid_t pid;	/* 0: free; -1: a connection (see agent_connect), not a process */
	int out;	/* read end of the command's output pipe */
	int in;		/* write end of its input pipe, or -1 */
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

/* The GPIO lines as our kernel's stand-in lists them (kernel/stubs/vhw-board.c). The file is
 * there once the robot's init has mounted /sys, and not at all with a kernel built before it
 * existed. */
#define LINES_FILE "/sys/devices/platform/vhw-board/gpio_lines"
static int lines = -1, lines_tries = 1200;

static void agent_lines(int port, int tell)
{
	char text[4200] = "gpio ";
	ssize_t n;

	if (lines < 0 || lseek(lines, 0, SEEK_SET) < 0)
		return;
	n = read(lines, text + 5, 4096);	/* reading it is what arms the next poll() */
	if (n <= 0 || !tell)
		return;
	text[5 + n] = '\0';
	if (text[4 + n] != '\n')
		strcat(text, "\n");
	agent_send(port, text);
}

static void agent_run(int port, const char *id, const char *command, int with_input)
{
	char line[80];
	int fds[2], input[2] = { -1, -1 }, i;

	for (i = 0; i < JOBS && jobs[i].pid; i++)
		;
	if (i == JOBS || strlen(id) >= sizeof jobs[i].id || pipe(fds) < 0 ||
	    (with_input && pipe(input) < 0)) {
		snprintf(line, sizeof line, "end %.20s 126\n", id);
		agent_send(port, line);
		return;
	}
	jobs[i].pid = fork();
	if (jobs[i].pid == 0) {
		setsid();
		dup2(with_input ? input[0] : open("/dev/null", O_RDONLY), 0);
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
	if (with_input)
		close(input[0]);
	if (jobs[i].pid < 0) {
		close(fds[0]);
		if (with_input)
			close(input[1]);
		jobs[i].pid = 0;
		snprintf(line, sizeof line, "end %s 126\n", id);
		agent_send(port, line);
		return;
	}
	jobs[i].out = fds[0];
	jobs[i].in = input[1];
	if (with_input)	/* never wait for a command that is slow to read */
		fcntl(input[1], F_SETFL, O_NONBLOCK);
	strcpy(jobs[i].id, id);
}

/* A connection to a service that listens only inside the robot, such as the skill runtime's
 * debugging port. It is kept like a command: what the host feeds goes to the service, what the
 * service sends is the output, and it ends when either side closes. */
static void agent_connect(int port, const char *id, int tcp_port)
{
	struct sockaddr_in address;
	char line[80];
	int i, fd = socket(AF_INET, SOCK_STREAM, 0);

	memset(&address, 0, sizeof address);
	address.sin_family = AF_INET;
	address.sin_port = htons(tcp_port);
	address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	for (i = 0; i < JOBS && jobs[i].pid; i++)
		;
	if (i == JOBS || strlen(id) >= sizeof jobs[i].id || fd < 0 ||
	    connect(fd, (struct sockaddr *)&address, sizeof address) < 0) {
		if (fd >= 0)
			close(fd);
		snprintf(line, sizeof line, "end %.20s 126\n", id);
		agent_send(port, line);
		return;
	}
	jobs[i].pid = -1;
	jobs[i].out = fd;
	jobs[i].in = dup(fd);
	strcpy(jobs[i].id, id);
}

static int hex_digit(char c)
{
	return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
}

/* Input for a command started with "pipe": hex digits, or NULL for the end of input. What the
 * command is too slow to take is dropped. */
static void agent_feed(const char *id, const char *hex)
{
	unsigned char data[2048];
	size_t length = 0;
	int i;

	for (i = 0; i < JOBS; i++)
		if (jobs[i].pid && jobs[i].in >= 0 && !strcmp(jobs[i].id, id))
			break;
	if (i == JOBS)
		return;
	if (!hex) {
		if (jobs[i].pid < 0)	/* a connection: closing it ends it */
			shutdown(jobs[i].out, SHUT_RDWR);
		close(jobs[i].in);
		jobs[i].in = -1;
		return;
	}
	for (; hex[0] && hex[1] && length < sizeof data; hex += 2) {
		int high = hex_digit(hex[0]), low = hex_digit(hex[1]);

		if (high < 0 || low < 0)
			break;
		data[length++] = high << 4 | low;
	}
	if (write(jobs[i].in, data, length) < 0 && errno != EAGAIN && errno != EPIPE)
		say("agent: feed %s: %s", id, strerror(errno));
}

/* Forward a command's output; when it has ended, report its exit status. */
static void agent_job_output(int port, struct job *job)
{
	static const char digits[] = "0123456789abcdef";
	/*
	 * Output goes to the host in lines of hex. The speaker recording is 192 KB a second, even in
	 * silence: sent 256 bytes at a time that was 750 lines a second, each a read, a write and a
	 * wake-up of the host, and more than a fifth of a processor of the robot's.
	 */
	unsigned char data[4096];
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
	if (job->in >= 0)
		close(job->in);
	if (job->pid > 0)
		waitpid(job->pid, &status, 0);
	snprintf(line, sizeof line, "end %s %d\n", job->id,
		 WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status));
	agent_send(port, line);
	job->pid = 0;
}

static void agent_line(int port, char *line)
{
	char *rest = strchr(line, ' '), *command;
	int x, y;

	if (!strcmp(line, "release")) {
		input_lift();
		return;
	}
	if (!rest)
		return;
	*rest++ = '\0';
	if (!strcmp(line, "shut")) {
		agent_feed(rest, NULL);
		return;
	}
	if (!strcmp(line, "accel")) {
		put("/sys/devices/platform/vhw-board/imu_accel", rest);
	} else if (!strcmp(line, "gyro")) {
		put("/sys/devices/platform/vhw-board/imu_gyro", rest);
	} else if (!strcmp(line, "touch") && sscanf(rest, "%d %d", &x, &y) == 2) {
		input_screen(x, y);
	} else if (!strcmp(line, "power")) {
		input_event_write(power_key, EV_KEY, KEY_POWER, atoi(rest) != 0);
		input_event_write(power_key, EV_SYN, SYN_REPORT, 0);
	} else if ((command = strchr(rest, ' ')) != NULL) {
		*command++ = '\0';
		if (!strcmp(line, "run") || !strcmp(line, "pipe"))
			agent_run(port, rest, command, line[0] == 'p');
		else if (!strcmp(line, "feed"))
			agent_feed(rest, command);
		else if (!strcmp(line, "tcp"))
			agent_connect(port, rest, atoi(command));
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
	signal(SIGPIPE, SIG_IGN);	/* a command or connection that has gone must not end the agent */
	input_create_all();
	for (;;) {
		struct pollfd fds[2 + JOBS];
		struct job *polled[JOBS];
		int count = 1, told = 0, wait;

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
			wait = input_due();
			if (lines < 0 && lines_tries > 0) {
				lines_tries--;
				lines = open(LINES_FILE, O_RDONLY | O_CLOEXEC);
				if (lines < 0 && wait > 250)
					wait = 250;	/* look again soon: /sys is mounted early */
			}
			fds[count].fd = lines;	/* after the commands; poll() skips it while it is -1 */
			fds[count].events = POLLPRI;
			fds[count].revents = 0;
			i = poll(fds, count + 1, wait);
			if (i < 0 && errno != EINTR)
				break;
			input_travel();
			for (i = 1; i < count; i++)
				if (fds[i].revents)
					agent_job_output(port, polled[i - 1]);
			if (fds[count].revents & (POLLPRI | POLLERR))
				agent_lines(port, told);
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
				if (!told && lines >= 0) {	/* a host is there: say where the lines are */
					agent_lines(port, 1);
					told = 1;
				}
				if (used == sizeof(line) - 1)
					used = 0;	/* an overlong line: drop it */
			} else if (fds[0].revents) {
				break;
			}
		}
		close(port);
		used = 0;
		/* The host has gone: what it started ends with it, so that a returning host finds
		 * no half of an old conversation (a recording, a debugging session) still open. */
		for (i = 0; i < JOBS; i++) {
			if (!jobs[i].pid)
				continue;
			if (jobs[i].pid > 0) {
				kill(-jobs[i].pid, SIGKILL);
				waitpid(jobs[i].pid, NULL, 0);
			}
			close(jobs[i].out);
			if (jobs[i].in >= 0)
				close(jobs[i].in);
			jobs[i].pid = 0;
		}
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

/* Additions: a file the robot does not have, in a directory it does (/additions/<n>, listed
 * in /additions/list), put there as soon as the robot's own init has mounted the filesystem
 * the directory is on. A directory on a read-only partition cannot take a new file, so the
 * directory is shadowed: an in-memory directory with each original entry mounted into it,
 * plus the new file, is mounted over the original. Paths and contents of the original
 * entries stay what they were. */
static int add_file(const char *source, const char *target, int number)
{
	static char shadowed[OVERRIDES][200];	/* directories already shadowed */
	char original[64], shadow[64], from[PATH_MAX], to[PATH_MAX], directory[200];
	const char *name = strrchr(target, '/');
	struct dirent *entry;
	struct stat info;
	DIR *listing;
	int i;

	if (!name || name == target || (size_t)(name - target) >= sizeof directory)
		return -1;
	memcpy(directory, target, name - target);
	directory[name - target] = '\0';
	for (i = 0; i < OVERRIDES; i++)
		if (!strcmp(shadowed[i], directory))	/* it is in memory now: just add the file */
			return copy_file(source, target) < 0 || chmod(target, 0755) < 0 ? -1 : 0;
	snprintf(shadowed[number], sizeof shadowed[number], "%s", directory);
	snprintf(original, sizeof original, "/dev/.vhw/add%d.original", number);
	snprintf(shadow, sizeof shadow, "/dev/.vhw/add%d", number);
	if (mkdir(original, 0755) < 0 || mkdir(shadow, 0755) < 0 ||
	    mount(directory, original, NULL, MS_BIND | MS_REC, NULL) < 0)
		return -1;
	listing = opendir(original);
	while (listing && (entry = readdir(listing)) != NULL) {
		if (!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, ".."))
			continue;
		snprintf(from, sizeof from, "%s/%s", original, entry->d_name);
		snprintf(to, sizeof to, "%s/%s", shadow, entry->d_name);
		if (stat(from, &info) < 0)
			continue;
		if (S_ISDIR(info.st_mode))
			mkdir(to, 0755);
		else
			close(open(to, O_WRONLY | O_CREAT, 0644));
		if (mount(from, to, NULL, MS_BIND | MS_REC, NULL) < 0)
			say("addition %s: %s: %s", target, entry->d_name, strerror(errno));
	}
	if (listing)
		closedir(listing);
	snprintf(to, sizeof to, "%s%s", shadow, name);
	if (copy_file(source, to) < 0 || chmod(to, 0755) < 0 ||
	    mount(shadow, directory, NULL, MS_BIND | MS_REC, NULL) < 0)
		return -1;
	return 0;
}

/* Configuration overrides. The launcher packs replacement files as /overrides/<n>, with
 * /overrides/list naming the file each one replaces. The robot's partitions stay untouched:
 * each replacement is kept in memory and mounted over its original, as soon as the
 * filesystem holding the original has been mounted by the robot's own init. */
/* Is the robot's /var its own partition yet (mounted by the robot's init)? */
static int var_mounted(void)
{
	struct stat root, var;

	return stat("/", &root) == 0 && stat("/var", &var) == 0 && root.st_dev != var.st_dev;
}

/* Per-robot state. /var holds what makes a robot this robot: its mode, its identity, the keys
 * its cloud gave it. The launcher packs what the profile says about those as /seeds/<n>, with
 * /seeds/list giving each file's mode and path. They are written into /var, not mounted over
 * it, as soon as the robot's init has mounted it: the robot can change them as it would its
 * own, until the next start. */
static void write_seed(const char *from, const char *target, unsigned int mode)
{
	char fresh[216];

	snprintf(fresh, sizeof fresh, "%s.vhw", target);
	if (copy_file(from, fresh) < 0 || chmod(fresh, mode) < 0 || rename(fresh, target) < 0)
		say("state %s: %s", target, strerror(errno));
	else
		say("state written: %s", target);
	unlink(from);
}

static void serve_overrides(void)
{
	static char target[OVERRIDES][200], addition[OVERRIDES][200], seed[SEEDS][200];
	char from[64], to[64];
	int number[2 * OVERRIDES], count = 0, added = 0, seeds = 0, pending, tries, i;
	char directory[200], *slash;
	unsigned int mode[SEEDS];
	FILE *list = fopen("/overrides/list", "r");

	mkdir(NEWROOT "/dev/.vhw", 0755);
	while (list && count < OVERRIDES && fscanf(list, "%d %199s", &number[count], target[count]) == 2) {
		snprintf(from, sizeof from, "/overrides/%d", number[count]);
		snprintf(to, sizeof to, NEWROOT "/dev/.vhw/%d", number[count]);
		if (copy_file(from, to) < 0)
			say("override %s: %s", target[count], strerror(errno));
		else
			count++;
	}
	if (list)
		fclose(list);
	list = fopen("/additions/list", "r");
	while (list && added < OVERRIDES && fscanf(list, "%d %199s", &number[OVERRIDES + added],
						    addition[added]) == 2) {
		snprintf(from, sizeof from, "/additions/%d", number[OVERRIDES + added]);
		snprintf(to, sizeof to, NEWROOT "/dev/.vhw/new%d", added);
		if (copy_file(from, to) < 0)
			say("addition %s: %s", addition[added], strerror(errno));
		else
			added++;
	}
	if (list)
		fclose(list);
	list = fopen("/seeds/list", "r");
	while (list && seeds < SEEDS && fscanf(list, "%d %o %199s", &i, &mode[seeds], seed[seeds]) == 3) {
		snprintf(from, sizeof from, "/seeds/%d", i);
		snprintf(to, sizeof to, NEWROOT "/dev/.vhw/state%d", seeds);
		if (copy_file(from, to) < 0 || chmod(to, 0600) < 0)
			say("state %s: %s", seed[seeds], strerror(errno));
		else
			seeds++;
	}
	if (list)
		fclose(list);
	if ((!count && !added && !seeds) || fork() != 0)
		return;
	enter_robot_root();
	for (pending = count + added, tries = 0; (pending || seeds) && tries < 3000; tries++) {
		for (i = 0; i < added; i++) {
			snprintf(directory, sizeof directory, "%s", addition[i]);
			slash = strrchr(directory, '/');
			if (!addition[i][0] || !slash)
				continue;
			*slash = '\0';
			if (access(directory, F_OK) < 0)
				continue;
			snprintf(from, sizeof from, "/dev/.vhw/new%d", i);
			if (add_file(from, addition[i], i) < 0)
				say("addition %s: %s", addition[i], strerror(errno));
			else
				say("addition in place: %s", addition[i]);
			unlink(from);
			addition[i][0] = '\0';
			pending--;
		}
		if (seeds && var_mounted()) {
			for (i = 0; i < seeds; i++) {
				snprintf(from, sizeof from, "/dev/.vhw/state%d", i);
				write_seed(from, seed[i], mode[i]);
			}
			seeds = 0;
		}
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
	for (i = 0; i < added; i++)
		if (addition[i][0])
			say("addition %s: its directory never appeared", addition[i]);
	if (seeds)
		say("state: /var was never mounted");
	_exit(0);
}

/* The robot's way out. A robot gets its default route from the Wi-Fi network it joins; the
 * virtual robot's radio never finds one. When the profile gives the robot the internet, the
 * route goes through its wired port instead, as soon as the robot's own init has given that
 * port its address. */
static void serve_gateway(const char *address)
{
	struct rtentry route;
	struct sockaddr_in *gateway = (struct sockaddr_in *)&route.rt_gateway;
	int fd, tries;

	memset(&route, 0, sizeof route);
	route.rt_dst.sa_family = AF_INET;
	route.rt_genmask.sa_family = AF_INET;
	gateway->sin_family = AF_INET;
	route.rt_flags = RTF_UP | RTF_GATEWAY;
	if (inet_pton(AF_INET, address, &gateway->sin_addr) != 1) {
		say("gateway %s: not an address", address);
		return;
	}
	if (fork() != 0)
		return;
	fd = socket(AF_INET, SOCK_DGRAM, 0);
	for (tries = 0; tries < 3000; tries++) {
		if (ioctl(fd, SIOCADDRT, &route) == 0 || errno == EEXIST) {
			say("default route through %s", address);
			_exit(0);
		}
		usleep(100000);	/* the gateway is out of reach until the port has its address */
	}
	say("gateway %s: %s", address, strerror(errno));
	_exit(1);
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
		{ NEWROOT "/dev/ttyTHS2", "hvc0" },	/* nothing: the robot's tools still open it */
	};
	char cmdline[2048] = "", root[128], shell[32], agent[32], gateway[32];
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
	option(cmdline, "vhw.gateway=", gateway, sizeof gateway);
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
	if (gateway[0])
		serve_gateway(gateway);

	/* Become the robot's root filesystem and run its own init. */
	if (chdir(NEWROOT) < 0 || mount(".", "/", NULL, MS_MOVE, NULL) < 0 || chroot(".") < 0 ||
	    chdir("/") < 0)
		fail("switch to the root partition");
	say("starting the robot's /sbin/init");
	execl("/sbin/init", "init", (char *)NULL);
	fail("exec /sbin/init");
	return 1;
}
