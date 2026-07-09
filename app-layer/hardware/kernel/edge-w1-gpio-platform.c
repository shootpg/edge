// SPDX-License-Identifier: GPL-2.0
/*
 * 智能网关 Edge GPIO88 DS18B20 platform glue.
 *
 * This module does not implement a 1-Wire stack. It only maps the board GPIO
 * line to the standard Linux w1-gpio platform driver without touching DTS.
 */

#include <linux/gpio/machine.h>
#include <linux/init.h>
#include <linux/module.h>
#include <linux/platform_device.h>

#define EDGE_W1_GPIO_CHIP_LABEL "ls2k0300_gpio"
#define EDGE_W1_GPIO_LINE 88
#define EDGE_W1_GPIO_DEV_ID "w1-gpio.0"

static struct platform_device *edge_w1_gpio_device;

static struct gpiod_lookup_table edge_w1_gpio_table = {
	.dev_id = EDGE_W1_GPIO_DEV_ID,
	.table = {
		GPIO_LOOKUP_IDX(EDGE_W1_GPIO_CHIP_LABEL, EDGE_W1_GPIO_LINE, NULL, 0,
				GPIO_ACTIVE_HIGH | GPIO_OPEN_DRAIN),
		{}
	},
};

static int __init edge_w1_gpio_platform_init(void)
{
	int ret;

	gpiod_add_lookup_table(&edge_w1_gpio_table);
	edge_w1_gpio_device = platform_device_register_simple("w1-gpio", 0, NULL, 0);
	if (IS_ERR(edge_w1_gpio_device)) {
		ret = PTR_ERR(edge_w1_gpio_device);
		edge_w1_gpio_device = NULL;
		gpiod_remove_lookup_table(&edge_w1_gpio_table);
		return ret;
	}

	pr_info("smart-gateway-edge-w1: registered %s line %d for w1-gpio\n",
		EDGE_W1_GPIO_CHIP_LABEL, EDGE_W1_GPIO_LINE);
	return 0;
}

static void __exit edge_w1_gpio_platform_exit(void)
{
	if (edge_w1_gpio_device)
		platform_device_unregister(edge_w1_gpio_device);
	gpiod_remove_lookup_table(&edge_w1_gpio_table);
	pr_info("smart-gateway-edge-w1: unregistered w1-gpio platform device\n");
}

module_init(edge_w1_gpio_platform_init);
module_exit(edge_w1_gpio_platform_exit);

MODULE_DESCRIPTION("智能网关 Edge GPIO88 platform glue for Linux w1-gpio");
MODULE_AUTHOR("智能网关 Edge");
MODULE_LICENSE("GPL");
