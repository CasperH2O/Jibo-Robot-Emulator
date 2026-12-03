// SPDX-License-Identifier: GPL-2.0
/*
 * vhw-display: a display controller without a display, for the robot emulator.
 *
 * The robot's screen is driven by its graphics processor through a vendor X driver. The
 * virtual machine has neither. This driver offers the kernel's generic mode-setting
 * interface instead (/dev/dri/card0), with one output that is always connected and has one
 * mode, the size of the robot's screen. The X server's generic "modesetting" driver can then
 * draw into ordinary memory.
 *
 * Nothing is scanned out. The host reads the picture straight from the guest's memory; it
 * finds it through
 *
 *   /sys/devices/platform/vhw-display/scanout   "<physical address> <width> <height> <pitch>"
 *
 * (all zero while no picture is set, and again once the controller is switched off). Pixels
 * are 32 bits: blue, green, red, unused.
 */
#include <linux/dma-mapping.h>
#include <linux/hrtimer.h>
#include <linux/init.h>
#include <linux/module.h>
#include <linux/platform_device.h>
#include <linux/spinlock.h>

#include <drm/drmP.h>
#include <drm/drm_crtc.h>
#include <drm/drm_crtc_helper.h>
#include <drm/drm_fb_cma_helper.h>
#include <drm/drm_gem_cma_helper.h>

#define VHW_WIDTH	1280
#define VHW_HEIGHT	720
#define VHW_REFRESH	60

struct vhw_display {
	struct drm_crtc crtc;
	struct drm_encoder encoder;
	struct drm_connector connector;
	struct hrtimer vblank;
	spinlock_t vblank_lock;
	bool vblank_enabled;	/* somebody waits for vertical blanking */
	bool vblank_ticking;	/* the timer is going, or about to start itself again */
	/* what the host should read */
	spinlock_t lock;
	dma_addr_t paddr;
	unsigned int width, height, pitch;
};

static struct vhw_display *vhw_display_of(struct drm_device *drm)
{
	return drm->dev_private;
}

/* ---- the picture's location, for the host ---------------------------------------------- */

/* The picture is now `fb`, or there is none (NULL). */
static void vhw_scanout_set(struct drm_crtc *crtc, struct drm_framebuffer *fb)
{
	struct vhw_display *display = vhw_display_of(crtc->dev);
	struct drm_gem_cma_object *memory = fb ? drm_fb_cma_get_gem_obj(fb, 0) : NULL;
	unsigned long flags;

	spin_lock_irqsave(&display->lock, flags);
	if (memory && fb->bits_per_pixel == 32) {
		display->paddr = memory->paddr + fb->offsets[0] + crtc->y * fb->pitches[0] + crtc->x * 4;
		display->width = min_t(unsigned int, crtc->mode.hdisplay, fb->width - crtc->x);
		display->height = min_t(unsigned int, crtc->mode.vdisplay, fb->height - crtc->y);
		display->pitch = fb->pitches[0];
	} else {
		display->paddr = 0;
		display->width = display->height = display->pitch = 0;
	}
	spin_unlock_irqrestore(&display->lock, flags);
}

static ssize_t scanout_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct drm_device *drm = platform_get_drvdata(to_platform_device(dev));
	struct vhw_display *display = drm ? vhw_display_of(drm) : NULL;
	unsigned long flags;
	ssize_t length;

	if (!display)
		return sprintf(buf, "0 0 0 0\n");
	spin_lock_irqsave(&display->lock, flags);
	length = sprintf(buf, "0x%llx %u %u %u\n", (unsigned long long)display->paddr,
			 display->width, display->height, display->pitch);
	spin_unlock_irqrestore(&display->lock, flags);
	return length;
}

static DEVICE_ATTR(scanout, 0444, scanout_show, NULL);

/* ---- controller ------------------------------------------------------------------------ */

static void vhw_crtc_dpms(struct drm_crtc *crtc, int mode)
{
}

static bool vhw_crtc_mode_fixup(struct drm_crtc *crtc, const struct drm_display_mode *mode,
				struct drm_display_mode *adjusted_mode)
{
	return true;
}

static void vhw_crtc_prepare(struct drm_crtc *crtc)
{
}

static void vhw_crtc_commit(struct drm_crtc *crtc)
{
}

static int vhw_crtc_mode_set_base(struct drm_crtc *crtc, int x, int y,
				  struct drm_framebuffer *old_fb)
{
	vhw_scanout_set(crtc, crtc->fb);
	return 0;
}

static int vhw_crtc_mode_set(struct drm_crtc *crtc, struct drm_display_mode *mode,
			     struct drm_display_mode *adjusted_mode, int x, int y,
			     struct drm_framebuffer *old_fb)
{
	vhw_scanout_set(crtc, crtc->fb);
	return 0;
}

static void vhw_crtc_load_lut(struct drm_crtc *crtc)
{
}

/* The helper forgets the framebuffer (crtc->fb) only after this call, and the framebuffer's
 * memory may be given back right then: the host must stop reading it now. */
static void vhw_crtc_disable(struct drm_crtc *crtc)
{
	vhw_scanout_set(crtc, NULL);
}

/* Show another picture, and tell the caller at once, with the time it is now, that it is
 * showing: no vertical blanking is waited for. */
static int vhw_crtc_page_flip(struct drm_crtc *crtc, struct drm_framebuffer *fb,
			      struct drm_pending_vblank_event *event)
{
	struct drm_device *drm = crtc->dev;
	unsigned long flags;

	crtc->fb = fb;
	vhw_scanout_set(crtc, fb);
	if (event) {
		spin_lock_irqsave(&drm->event_lock, flags);
		drm_send_vblank_event(drm, -1, event);
		spin_unlock_irqrestore(&drm->event_lock, flags);
	}
	return 0;
}

static void vhw_crtc_destroy(struct drm_crtc *crtc)
{
	drm_crtc_cleanup(crtc);
}

static const struct drm_crtc_funcs vhw_crtc_funcs = {
	.destroy = vhw_crtc_destroy,
	.set_config = drm_crtc_helper_set_config,
	.page_flip = vhw_crtc_page_flip,
};

static const struct drm_crtc_helper_funcs vhw_crtc_helper_funcs = {
	.dpms = vhw_crtc_dpms,
	.mode_fixup = vhw_crtc_mode_fixup,
	.prepare = vhw_crtc_prepare,
	.commit = vhw_crtc_commit,
	.mode_set = vhw_crtc_mode_set,
	.mode_set_base = vhw_crtc_mode_set_base,
	.load_lut = vhw_crtc_load_lut,
	.disable = vhw_crtc_disable,
};

/* ---- output: one connector that is always connected, with one mode --------------------- */

static void vhw_encoder_dpms(struct drm_encoder *encoder, int mode)
{
}

static bool vhw_encoder_mode_fixup(struct drm_encoder *encoder,
				   const struct drm_display_mode *mode,
				   struct drm_display_mode *adjusted_mode)
{
	return true;
}

static void vhw_encoder_prepare(struct drm_encoder *encoder)
{
}

static void vhw_encoder_commit(struct drm_encoder *encoder)
{
}

static void vhw_encoder_mode_set(struct drm_encoder *encoder, struct drm_display_mode *mode,
				 struct drm_display_mode *adjusted_mode)
{
}

static void vhw_encoder_destroy(struct drm_encoder *encoder)
{
	drm_encoder_cleanup(encoder);
}

static const struct drm_encoder_funcs vhw_encoder_funcs = {
	.destroy = vhw_encoder_destroy,
};

static const struct drm_encoder_helper_funcs vhw_encoder_helper_funcs = {
	.dpms = vhw_encoder_dpms,
	.mode_fixup = vhw_encoder_mode_fixup,
	.prepare = vhw_encoder_prepare,
	.commit = vhw_encoder_commit,
	.mode_set = vhw_encoder_mode_set,
};

static enum drm_connector_status vhw_connector_detect(struct drm_connector *connector,
						      bool force)
{
	return connector_status_connected;
}

static int vhw_connector_get_modes(struct drm_connector *connector)
{
	struct drm_display_mode *mode = drm_cvt_mode(connector->dev, VHW_WIDTH, VHW_HEIGHT,
						     VHW_REFRESH, false, false, false);

	if (!mode)
		return 0;
	mode->type |= DRM_MODE_TYPE_PREFERRED;
	drm_mode_probed_add(connector, mode);
	return 1;
}

static int vhw_connector_mode_valid(struct drm_connector *connector,
				    struct drm_display_mode *mode)
{
	return mode->hdisplay == VHW_WIDTH && mode->vdisplay == VHW_HEIGHT ? MODE_OK : MODE_BAD;
}

static struct drm_encoder *vhw_connector_best_encoder(struct drm_connector *connector)
{
	return &vhw_display_of(connector->dev)->encoder;
}

static void vhw_connector_destroy(struct drm_connector *connector)
{
	drm_sysfs_connector_remove(connector);
	drm_connector_cleanup(connector);
}

static const struct drm_connector_funcs vhw_connector_funcs = {
	.dpms = drm_helper_connector_dpms,
	.detect = vhw_connector_detect,
	.fill_modes = drm_helper_probe_single_connector_modes,
	.destroy = vhw_connector_destroy,
};

static const struct drm_connector_helper_funcs vhw_connector_helper_funcs = {
	.get_modes = vhw_connector_get_modes,
	.mode_valid = vhw_connector_mode_valid,
	.best_encoder = vhw_connector_best_encoder,
};

/* ---- vertical blanking: a timer, sixty times a second while somebody waits for it ------- */

static enum hrtimer_restart vhw_vblank_tick(struct hrtimer *timer)
{
	struct vhw_display *display = container_of(timer, struct vhw_display, vblank);
	enum hrtimer_restart again = HRTIMER_NORESTART;
	unsigned long flags;

	drm_handle_vblank(display->crtc.dev, 0);
	spin_lock_irqsave(&display->vblank_lock, flags);
	if (display->vblank_enabled) {
		hrtimer_forward_now(timer, ktime_set(0, NSEC_PER_SEC / VHW_REFRESH));
		again = HRTIMER_RESTART;
	} else {
		display->vblank_ticking = false;
	}
	spin_unlock_irqrestore(&display->vblank_lock, flags);
	return again;
}

static int vhw_enable_vblank(struct drm_device *drm, int crtc)
{
	struct vhw_display *display = vhw_display_of(drm);
	unsigned long flags;

	spin_lock_irqsave(&display->vblank_lock, flags);
	display->vblank_enabled = true;
	/* A timer that was switched off less than a period ago is still going and simply goes
	 * on; one that restarts itself must not be started a second time. */
	if (!display->vblank_ticking) {
		display->vblank_ticking = true;
		hrtimer_start(&display->vblank, ktime_set(0, NSEC_PER_SEC / VHW_REFRESH),
			      HRTIMER_MODE_REL);
	}
	spin_unlock_irqrestore(&display->vblank_lock, flags);
	return 0;
}

/* The timer stops by itself at its next tick. */
static void vhw_disable_vblank(struct drm_device *drm, int crtc)
{
	struct vhw_display *display = vhw_display_of(drm);
	unsigned long flags;

	spin_lock_irqsave(&display->vblank_lock, flags);
	display->vblank_enabled = false;
	spin_unlock_irqrestore(&display->vblank_lock, flags);
}

/* ---- the DRM device -------------------------------------------------------------------- */

static const struct drm_mode_config_funcs vhw_mode_config_funcs = {
	.fb_create = drm_fb_cma_create,
};

static int vhw_display_setup(struct drm_device *drm, struct vhw_display *display)
{
	int error;

	drm_mode_config_init(drm);
	drm->mode_config.min_width = drm->mode_config.min_height = 1;
	drm->mode_config.max_width = drm->mode_config.max_height = 4096;
	drm->mode_config.funcs = &vhw_mode_config_funcs;

	error = drm_crtc_init(drm, &display->crtc, &vhw_crtc_funcs);
	if (error)
		return error;
	drm_crtc_helper_add(&display->crtc, &vhw_crtc_helper_funcs);

	display->encoder.possible_crtcs = 1;
	error = drm_encoder_init(drm, &display->encoder, &vhw_encoder_funcs,
				 DRM_MODE_ENCODER_VIRTUAL);
	if (error)
		return error;
	drm_encoder_helper_add(&display->encoder, &vhw_encoder_helper_funcs);

	error = drm_connector_init(drm, &display->connector, &vhw_connector_funcs,
				   DRM_MODE_CONNECTOR_VIRTUAL);
	if (error)
		return error;
	drm_connector_helper_add(&display->connector, &vhw_connector_helper_funcs);
	drm_mode_connector_attach_encoder(&display->connector, &display->encoder);
	drm_sysfs_connector_add(&display->connector);

	error = drm_vblank_init(drm, 1);
	if (error)
		return error;
	/*
	 * There is no interrupt line, and the DRM core takes that to mean no vertical blanking:
	 * a wait for one would return at once. Saying that the interrupt is on makes it wait
	 * for the timer, and the second setting lets the core stop the timer when nobody waits.
	 */
	drm->irq_enabled = 1;
	drm->vblank_disable_allowed = 1;
	return device_create_file(drm->dev, &dev_attr_scanout);
}

/* Also takes back a vhw_display_setup() that stopped half way. */
static int vhw_display_unload(struct drm_device *drm)
{
	struct vhw_display *display = vhw_display_of(drm);

	device_remove_file(drm->dev, &dev_attr_scanout);
	display->vblank_enabled = false;
	hrtimer_cancel(&display->vblank);
	drm_vblank_cleanup(drm);
	drm_mode_config_cleanup(drm);
	platform_set_drvdata(drm->platformdev, NULL);
	drm->dev_private = NULL;
	kfree(display);
	return 0;
}

static int vhw_display_load(struct drm_device *drm, unsigned long flags)
{
	struct vhw_display *display = kzalloc(sizeof(*display), GFP_KERNEL);
	int error;

	if (!display)
		return -ENOMEM;
	spin_lock_init(&display->lock);
	spin_lock_init(&display->vblank_lock);
	hrtimer_init(&display->vblank, CLOCK_MONOTONIC, HRTIMER_MODE_REL);
	display->vblank.function = vhw_vblank_tick;
	drm->dev_private = display;
	platform_set_drvdata(drm->platformdev, drm);

	error = vhw_display_setup(drm, display);
	if (error)
		vhw_display_unload(drm);
	return error;
}

static const struct file_operations vhw_display_fops = {
	.owner = THIS_MODULE,
	.open = drm_open,
	.release = drm_release,
	.unlocked_ioctl = drm_ioctl,
	.poll = drm_poll,
	.read = drm_read,
	.fasync = drm_fasync,
	.llseek = no_llseek,
	.mmap = drm_gem_cma_mmap,
};

static struct drm_driver vhw_display_driver = {
	.driver_features = DRIVER_GEM | DRIVER_MODESET,
	.load = vhw_display_load,
	.unload = vhw_display_unload,
	.get_vblank_counter = drm_vblank_count,
	.enable_vblank = vhw_enable_vblank,
	.disable_vblank = vhw_disable_vblank,
	.gem_free_object = drm_gem_cma_free_object,
	.gem_vm_ops = &drm_gem_cma_vm_ops,
	.dumb_create = drm_gem_cma_dumb_create,
	.dumb_map_offset = drm_gem_cma_dumb_map_offset,
	.dumb_destroy = drm_gem_cma_dumb_destroy,
	.fops = &vhw_display_fops,
	.name = "vhw-display",
	.desc = "robot-emulator virtual display",
	.date = "20261116",
	.major = 1,
	.minor = 0,
};

static int vhw_display_probe(struct platform_device *pdev)
{
	pdev->dev.coherent_dma_mask = DMA_BIT_MASK(32);
	pdev->dev.dma_mask = &pdev->dev.coherent_dma_mask;
	return drm_platform_init(&vhw_display_driver, pdev);
}

static struct platform_driver vhw_display_platform_driver = {
	.probe = vhw_display_probe,
	.driver = {
		.name = "vhw-display",
		.owner = THIS_MODULE,
		.suppress_bind_attrs = true,	/* one device, set up once at start-up */
	},
};

static int __init vhw_display_init(void)
{
	int error = platform_driver_register(&vhw_display_platform_driver);

	if (error)
		return error;
	return PTR_RET(platform_device_register_simple("vhw-display", -1, NULL, 0));
}
late_initcall(vhw_display_init);

MODULE_DESCRIPTION("A display controller without a display, for the robot emulator");
MODULE_LICENSE("GPL v2");
