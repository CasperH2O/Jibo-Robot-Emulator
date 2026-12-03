// SPDX-License-Identifier: GPL-2.0
/*
 * vhw-board: stand-ins for the robot's main-board devices on the virtual machine.
 *
 * The robot's software reads temperatures, drives a fan, a backlight and a few GPIO lines, and
 * talks to an inertial sensor over SPI. This driver provides those interfaces at the paths
 * and with the names found on a real robot, backed by plain values instead of hardware.
 * docs/PROVENANCE.md lists where each name and value was observed.
 *
 *   /sys/class/thermal/thermal_zone0..5   fixed temperatures
 *   /sys/class/hwmon/hwmon0..6            fixed temperatures and voltages, a fan PWM value
 *   /sys/class/backlight/backlight.9      brightness 0..10
 *   /sys/class/gpio                       lines 16..255, remembered; the host can follow them
 *   /dev/spidev1.0                        an ICM-20608-G that lies still
 *
 * The sensed motion can be changed while running (units: milli-g and milli-degrees/second):
 *   /sys/devices/platform/vhw-board/imu_accel   "x y z"
 *   /sys/devices/platform/vhw-board/imu_gyro    "x y z"
 *
 * The GPIO lines that were ever driven or are high, each as "line=level/changes", for the host
 * to follow; poll() on the file wakes at every change:
 *   /sys/devices/platform/vhw-board/gpio_lines
 */
#include <linux/backlight.h>
#include <linux/err.h>
#include <linux/gpio.h>
#include <linux/hwmon.h>
#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_device.h>
#include <linux/spi/spi.h>
#include <linux/string.h>
#include <linux/thermal.h>
#include <linux/workqueue.h>

/* ---- thermal zones -------------------------------------------------------------------- */

static struct vhw_zone {
	const char *type;
	unsigned long millicelsius;
	enum thermal_device_mode mode;
	struct thermal_zone_device *device;
} vhw_zones[] = {
	{ "com-thermal", 32250 }, { "cpu-thermal", 32500 }, { "CPU-therm", 36500 },
	{ "GPU-therm", 34000 }, { "MEM-therm", 32500 }, { "PLL-therm", 37000 },
};

static int vhw_zone_get_temp(struct thermal_zone_device *zone, unsigned long *temp)
{
	*temp = ((struct vhw_zone *)zone->devdata)->millicelsius;
	return 0;
}

/* The robot's software switches a zone's mode; nothing here depends on it. */
static int vhw_zone_get_mode(struct thermal_zone_device *zone, enum thermal_device_mode *mode)
{
	*mode = ((struct vhw_zone *)zone->devdata)->mode;
	return 0;
}

static int vhw_zone_set_mode(struct thermal_zone_device *zone, enum thermal_device_mode mode)
{
	((struct vhw_zone *)zone->devdata)->mode = mode;
	return 0;
}

static const struct thermal_zone_device_ops vhw_zone_ops = {
	.get_temp = vhw_zone_get_temp,
	.get_mode = vhw_zone_get_mode,
	.set_mode = vhw_zone_set_mode,
};

/* ---- hwmon devices -------------------------------------------------------------------- */

struct vhw_value {
	struct device_attribute attr;
	long value;
};

static ssize_t vhw_value_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	return sprintf(buf, "%ld\n", container_of(attr, struct vhw_value, attr)->value);
}

static ssize_t vhw_value_store(struct device *dev, struct device_attribute *attr,
			       const char *buf, size_t count)
{
	long value;
	int error = kstrtol(buf, 0, &value);

	if (error)
		return error;
	container_of(attr, struct vhw_value, attr)->value = value;
	return count;
}

#define VHW_VALUE(_name, _mode, _value) \
	{ .attr = __ATTR(_name, _mode, vhw_value_show, vhw_value_store), .value = _value }

static struct vhw_value vhw_cpu_therm[] = { VHW_VALUE(temp1_input, 0444, 36000) };
static struct vhw_value vhw_gpu_therm[] = { VHW_VALUE(temp1_input, 0444, 34000) };
static struct vhw_value vhw_mem_therm[] = { VHW_VALUE(temp1_input, 0444, 32000) };
static struct vhw_value vhw_pll_therm[] = { VHW_VALUE(temp1_input, 0444, 37000) };
static struct vhw_value vhw_tmp451[] = {
	VHW_VALUE(temp1_input, 0444, 32250), VHW_VALUE(temp2_input, 0444, 32500),
};
static struct vhw_value vhw_pwmfan[] = { VHW_VALUE(pwm1, 0644, 175) };
static struct vhw_value vhw_iio_hwmon[] = {
	VHW_VALUE(in1_input, 0444, 5037), VHW_VALUE(in2_input, 0444, 5109),
	VHW_VALUE(in3_input, 0444, 56),
	VHW_VALUE(temp1_input, 0444, 40029), VHW_VALUE(temp2_input, 0444, 41820),
	VHW_VALUE(temp3_input, 0444, 44434), VHW_VALUE(temp4_input, 0444, 38460),
	VHW_VALUE(temp5_input, 0444, 40700), VHW_VALUE(temp6_input, 0444, 39953),
};

static ssize_t vhw_hwmon_name_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	return sprintf(buf, "%s\n", (const char *)dev_get_drvdata(dev));
}

static struct device_attribute vhw_hwmon_name = __ATTR(name, 0444, vhw_hwmon_name_show, NULL);

/* In registration order, which decides the hwmonN number. */
static const struct {
	const char *name;
	struct vhw_value *values;
	unsigned int count;
} vhw_hwmons[] = {
	{ "CPU-therm", vhw_cpu_therm, ARRAY_SIZE(vhw_cpu_therm) },
	{ "GPU-therm", vhw_gpu_therm, ARRAY_SIZE(vhw_gpu_therm) },
	{ "MEM-therm", vhw_mem_therm, ARRAY_SIZE(vhw_mem_therm) },
	{ "PLL-therm", vhw_pll_therm, ARRAY_SIZE(vhw_pll_therm) },
	{ "tmp451", vhw_tmp451, ARRAY_SIZE(vhw_tmp451) },
	{ "pwmfan", vhw_pwmfan, ARRAY_SIZE(vhw_pwmfan) },
	{ "iio_hwmon", vhw_iio_hwmon, ARRAY_SIZE(vhw_iio_hwmon) },
};

static struct device *vhw_hwmon_devices[ARRAY_SIZE(vhw_hwmons)];

static int vhw_hwmon_register(struct device *parent)
{
	unsigned int i, j;

	for (i = 0; i < ARRAY_SIZE(vhw_hwmons); i++) {
		struct device *hwmon = hwmon_device_register(parent);
		int error;

		if (IS_ERR(hwmon))
			return PTR_ERR(hwmon);
		vhw_hwmon_devices[i] = hwmon;
		dev_set_drvdata(hwmon, (void *)vhw_hwmons[i].name);
		error = device_create_file(hwmon, &vhw_hwmon_name);
		for (j = 0; !error && j < vhw_hwmons[i].count; j++)
			error = device_create_file(hwmon, &vhw_hwmons[i].values[j].attr);
		if (error)
			return error;
	}
	return 0;
}

/* ---- backlight ------------------------------------------------------------------------ */

static int vhw_backlight_update(struct backlight_device *backlight)
{
	return 0;
}

static const struct backlight_ops vhw_backlight_ops = {
	.update_status = vhw_backlight_update,
};

static struct backlight_device *vhw_backlight;

/* ---- GPIO ----------------------------------------------------------------------------- */

/* Lines 0..15 are left to the virtual machine's own controller, which sits at number 0. */
#define VHW_GPIO_BASE 16
#define VHW_GPIO_LINES (256 - VHW_GPIO_BASE)

static u8 vhw_gpio_level[VHW_GPIO_LINES] = {
	[84 - VHW_GPIO_BASE] = 1,	/* an input that reads high on a robot at rest */
};

static int vhw_gpio_direction_input(struct gpio_chip *chip, unsigned int offset)
{
	return 0;
}

static int vhw_gpio_get(struct gpio_chip *chip, unsigned int offset)
{
	return vhw_gpio_level[offset];
}

/*
 * Some lines lead somewhere on a robot: three of them power its motor boards and choose
 * whether those start their firmware or their bootloader. The boards are emulated on the host,
 * so the host is told: gpio_lines lists each line with its level and how often it has changed
 * (a line that went down and up again between two readings is then not missed), and whoever
 * polls the file is woken at a change.
 */
static u32 vhw_gpio_changes[VHW_GPIO_LINES];
static struct device *vhw_gpio_device;

static void vhw_gpio_tell(struct work_struct *work)
{
	sysfs_notify(&vhw_gpio_device->kobj, NULL, "gpio_lines");
}
static DECLARE_WORK(vhw_gpio_work, vhw_gpio_tell);

static void vhw_gpio_set(struct gpio_chip *chip, unsigned int offset, int value)
{
	if (vhw_gpio_level[offset] == !!value)
		return;
	vhw_gpio_level[offset] = !!value;
	vhw_gpio_changes[offset]++;
	schedule_work(&vhw_gpio_work);	/* a line may be driven where sleeping is not allowed */
}

static ssize_t gpio_lines_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	ssize_t length = 0;
	unsigned int i;

	for (i = 0; i < VHW_GPIO_LINES && length < PAGE_SIZE - 32; i++)
		if (vhw_gpio_level[i] || vhw_gpio_changes[i])
			length += sprintf(buf + length, "%u=%u/%u ", i + VHW_GPIO_BASE,
					  vhw_gpio_level[i], vhw_gpio_changes[i]);
	return length + sprintf(buf + length, "\n");
}
static DEVICE_ATTR(gpio_lines, 0444, gpio_lines_show, NULL);

static int vhw_gpio_direction_output(struct gpio_chip *chip, unsigned int offset, int value)
{
	vhw_gpio_set(chip, offset, value);
	return 0;
}

static bool vhw_gpio_added;
static struct gpio_chip vhw_gpio = {
	.label = "tegra-gpio",
	.owner = THIS_MODULE,
	.base = VHW_GPIO_BASE,
	.ngpio = VHW_GPIO_LINES,
	.direction_input = vhw_gpio_direction_input,
	.direction_output = vhw_gpio_direction_output,
	.get = vhw_gpio_get,
	.set = vhw_gpio_set,
};

/* ---- inertial sensor: ICM-20608-G register model (from its public register map) ------- */

#define IMU_GYRO_CONFIG		0x1b
#define IMU_ACCEL_CONFIG	0x1c
#define IMU_INT_STATUS		0x3a
#define IMU_ACCEL_XOUT_H	0x3b
#define IMU_TEMP_OUT_H		0x41
#define IMU_GYRO_XOUT_H		0x43
#define IMU_PWR_MGMT_1		0x6b
#define IMU_WHO_AM_I		0x75
#define IMU_ID			0xaf
#define IMU_READ		0x80

static DEFINE_MUTEX(vhw_imu_lock);
static u8 vhw_imu_reg[128];
static int vhw_imu_accel[3] = { 0, 0, 1000 };	/* milli-g */
static int vhw_imu_gyro[3];			/* milli-degrees per second */

static void vhw_imu_reset(void)
{
	memset(vhw_imu_reg, 0, sizeof(vhw_imu_reg));
	vhw_imu_reg[IMU_PWR_MGMT_1] = 0x40;
	vhw_imu_reg[IMU_WHO_AM_I] = IMU_ID;
}

static s16 vhw_imu_clamp(s64 value)
{
	return clamp_t(s64, value, -32768, 32767);
}

static u8 vhw_imu_read(unsigned int reg)
{
	unsigned int accel_range = (vhw_imu_reg[IMU_ACCEL_CONFIG] >> 3) & 3;
	unsigned int gyro_range = (vhw_imu_reg[IMU_GYRO_CONFIG] >> 3) & 3;
	unsigned int offset;
	s16 word;

	if (reg == IMU_INT_STATUS)
		return 1;	/* data ready */
	if (reg < IMU_ACCEL_XOUT_H || reg >= IMU_GYRO_XOUT_H + 6)
		return vhw_imu_reg[reg];
	/* Fourteen bytes of measurements: seven 16-bit words, high byte first. */
	offset = reg - IMU_ACCEL_XOUT_H;
	if (reg < IMU_TEMP_OUT_H)
		/* full scale is 2, 4, 8 or 16 g */
		word = vhw_imu_clamp(div_s64((s64)vhw_imu_accel[offset / 2] * (16384 >> accel_range),
					     1000));
	else if (reg < IMU_GYRO_XOUT_H)
		word = 1634;	/* 30 degrees Celsius: (30 - 25) * 326.8 */
	else
		/* full scale is 250, 500, 1000 or 2000 degrees per second */
		word = vhw_imu_clamp(div_s64((s64)vhw_imu_gyro[(reg - IMU_GYRO_XOUT_H) / 2] * 32768,
					     250000L << gyro_range));
	return (offset & 1) ? word & 0xff : (word >> 8) & 0xff;
}

static void vhw_imu_write(unsigned int reg, u8 value)
{
	if (reg == IMU_PWR_MGMT_1 && (value & 0x80))
		vhw_imu_reset();
	else if (reg != IMU_WHO_AM_I)
		vhw_imu_reg[reg] = value;
}

/* The first byte of a message selects a register; each further byte moves to the next one. */
static int vhw_spi_transfer_one_message(struct spi_master *master, struct spi_message *message)
{
	struct spi_transfer *transfer;
	int reg = -1;
	bool reading = false;

	mutex_lock(&vhw_imu_lock);
	list_for_each_entry(transfer, &message->transfers, transfer_list) {
		const u8 *tx = transfer->tx_buf;
		u8 *rx = transfer->rx_buf;
		unsigned int i;

		for (i = 0; i < transfer->len; i++) {
			u8 in = tx ? tx[i] : 0, out = 0;

			if (reg < 0) {
				reading = in & IMU_READ;
				reg = in & 0x7f;
			} else {
				if (reading)
					out = vhw_imu_read(reg);
				else
					vhw_imu_write(reg, in);
				reg = (reg + 1) & 0x7f;
			}
			if (rx)
				rx[i] = out;
		}
		message->actual_length += transfer->len;
		if (transfer->cs_change)
			reg = -1;
	}
	mutex_unlock(&vhw_imu_lock);
	message->status = 0;
	spi_finalize_current_message(master);
	return 0;
}

static int vhw_spi_setup(struct spi_device *spi)
{
	return 0;
}

static ssize_t vhw_vector_show(int *vector, char *buf)
{
	return sprintf(buf, "%d %d %d\n", vector[0], vector[1], vector[2]);
}

static ssize_t vhw_vector_store(int *vector, const char *buf, size_t count)
{
	int value[3];

	if (sscanf(buf, "%d %d %d", &value[0], &value[1], &value[2]) != 3)
		return -EINVAL;
	mutex_lock(&vhw_imu_lock);
	memcpy(vector, value, sizeof(value));
	mutex_unlock(&vhw_imu_lock);
	return count;
}

static ssize_t imu_accel_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	return vhw_vector_show(vhw_imu_accel, buf);
}

static ssize_t imu_accel_store(struct device *dev, struct device_attribute *attr,
			       const char *buf, size_t count)
{
	return vhw_vector_store(vhw_imu_accel, buf, count);
}

static ssize_t imu_gyro_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	return vhw_vector_show(vhw_imu_gyro, buf);
}

static ssize_t imu_gyro_store(struct device *dev, struct device_attribute *attr,
			      const char *buf, size_t count)
{
	return vhw_vector_store(vhw_imu_gyro, buf, count);
}

static DEVICE_ATTR(imu_accel, 0644, imu_accel_show, imu_accel_store);
static DEVICE_ATTR(imu_gyro, 0644, imu_gyro_show, imu_gyro_store);

static struct spi_board_info vhw_imu_info = {
	.modalias = "spidev",
	.max_speed_hz = 8000000,
	.chip_select = 0,
	.mode = SPI_MODE_3,
};

static struct spi_master *vhw_spi_master;

static int vhw_imu_register(struct device *parent)
{
	struct spi_master *master = spi_alloc_master(parent, 0);
	int error;

	if (!master)
		return -ENOMEM;
	vhw_imu_reset();
	master->bus_num = 1;
	master->num_chipselect = 1;
	master->mode_bits = SPI_CPOL | SPI_CPHA | SPI_CS_HIGH;
	master->setup = vhw_spi_setup;
	master->transfer_one_message = vhw_spi_transfer_one_message;
	error = spi_register_master(master);
	if (error) {
		spi_master_put(master);
		return error;
	}
	vhw_spi_master = master;
	if (!spi_new_device(master, &vhw_imu_info))
		return -ENODEV;
	error = device_create_file(parent, &dev_attr_imu_accel);
	return error ? error : device_create_file(parent, &dev_attr_imu_gyro);
}

/* ---- the platform device that owns all of the above ----------------------------------- */

static int vhw_board_setup(struct device *dev)
{
	static const struct backlight_properties backlight = {
		.type = BACKLIGHT_RAW,
		.max_brightness = 10,
		.brightness = 4,
	};
	unsigned int i;
	int error;

	for (i = 0; i < ARRAY_SIZE(vhw_zones); i++) {
		struct thermal_zone_device *zone = thermal_zone_device_register(
			vhw_zones[i].type, 0, 0, &vhw_zones[i], &vhw_zone_ops, NULL, 0, 0);

		if (IS_ERR(zone))
			return PTR_ERR(zone);
		vhw_zones[i].device = zone;
	}
	error = vhw_hwmon_register(dev);
	if (error)
		return error;
	vhw_backlight = backlight_device_register("backlight.9", dev, NULL, &vhw_backlight_ops,
						  &backlight);
	if (IS_ERR(vhw_backlight)) {
		error = PTR_ERR(vhw_backlight);
		vhw_backlight = NULL;
		return error;
	}
	vhw_gpio.dev = dev;
	vhw_gpio_device = dev;
	error = gpiochip_add(&vhw_gpio);
	if (error)
		return error;
	vhw_gpio_added = true;
	error = device_create_file(dev, &dev_attr_gpio_lines);
	if (error)
		return error;
	return vhw_imu_register(dev);
}

/* Take back what a vhw_board_setup() that failed had registered, the last first. */
static void vhw_board_undo(struct device *dev)
{
	unsigned int i;

	device_remove_file(dev, &dev_attr_imu_gyro);
	device_remove_file(dev, &dev_attr_imu_accel);
	if (vhw_spi_master)
		spi_unregister_master(vhw_spi_master);	/* and the sensor on it */
	vhw_spi_master = NULL;
	device_remove_file(dev, &dev_attr_gpio_lines);
	if (vhw_gpio_added && gpiochip_remove(&vhw_gpio))
		dev_warn(dev, "the GPIO lines are in use and stay\n");
	vhw_gpio_added = false;
	cancel_work_sync(&vhw_gpio_work);
	if (vhw_backlight)
		backlight_device_unregister(vhw_backlight);
	vhw_backlight = NULL;
	for (i = 0; i < ARRAY_SIZE(vhw_hwmon_devices); i++) {
		if (vhw_hwmon_devices[i])
			hwmon_device_unregister(vhw_hwmon_devices[i]);	/* with its files */
		vhw_hwmon_devices[i] = NULL;
	}
	for (i = 0; i < ARRAY_SIZE(vhw_zones); i++) {
		if (vhw_zones[i].device)
			thermal_zone_device_unregister(vhw_zones[i].device);
		vhw_zones[i].device = NULL;
	}
}

static int vhw_board_probe(struct platform_device *pdev)
{
	int error = vhw_board_setup(&pdev->dev);

	if (error)
		vhw_board_undo(&pdev->dev);
	return error;
}

static struct platform_driver vhw_board_driver = {
	.probe = vhw_board_probe,
	.driver = {
		.name = "vhw-board",
		.owner = THIS_MODULE,
		.suppress_bind_attrs = true,	/* one device, set up once at start-up */
	},
};

static int __init vhw_board_init(void)
{
	int error = platform_driver_register(&vhw_board_driver);

	if (error)
		return error;
	return PTR_RET(platform_device_register_simple("vhw-board", -1, NULL, 0));
}
device_initcall(vhw_board_init);

MODULE_DESCRIPTION("Stand-ins for a Jibo robot's main-board devices");
MODULE_LICENSE("GPL v2");
