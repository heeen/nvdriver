// SPDX-License-Identifier: MIT
/*
 * debugfs nvidia_rs/release_retained (root only): `echo 0000:01:00.0 > release_retained`.
 *
 * A teardown that could not prove GSP-RM stopped keeps the DMA memory the firmware may still
 * reach (retired DMA contexts, abandoned GSP images); each set pins the module, so nvidia_rs
 * could only be replaced by a reboot. Once the GPU has been reset that memory is out of the
 * firmware's reach, so this file resets the GPU itself, by FLR only (never a secondary bus
 * reset), and frees the device's held sets only if the FLR succeeded. The GPU must be unbound,
 * so no driver can be using it during the reset. Our addition: stock has no such path.
 *
 * geodd03: AGENTS.md section 2 forbids GPU resets there; do not write this file on that machine.
 */
#include <linux/debugfs.h>
#include <linux/kernel.h>
#include <linux/pci.h>
#include <linux/uaccess.h>

#include "dma_adapter.h"
#include "gsp_dma_adapter.h"
#include "retained_release.h"

static ssize_t nv_rs_retained_release_write(struct file *file, const char __user *ubuf,
					    size_t count, loff_t *ppos)
{
	unsigned int domain, bus, slot, fn, contexts, images, allocations = 0;
	struct pci_dev *pdev;
	char buf[32];
	ssize_t ret;
	int rc;

	if (count == 0 || count >= sizeof(buf))
		return -EINVAL;
	if (copy_from_user(buf, ubuf, count))
		return -EFAULT;
	buf[count] = '\0';
	if (sscanf(strim(buf), "%x:%x:%x.%x", &domain, &bus, &slot, &fn) != 4 || slot > 0x1f || fn > 7)
		return -EINVAL;
	pdev = pci_get_domain_bus_and_slot(domain, bus, PCI_DEVFN(slot, fn));
	if (!pdev)
		return -ENODEV;
	pci_dev_lock(pdev);
	if (pdev->dev.driver) {
		pci_warn(pdev, "nvidia_rs: release_retained: unbind %s first\n", pdev->dev.driver->name);
		ret = -EBUSY;
		goto out;
	}
	if (!nv_rs_dma_has_retired(&pdev->dev)) {
		ret = -ENOENT;
		goto out;
	}
	if (pcie_reset_flr(pdev, true)) {
		pci_warn(pdev, "nvidia_rs: release_retained: no FLR, memory stays held until reboot\n");
		ret = -EOPNOTSUPP;
		goto out;
	}
	pci_save_state(pdev);
	rc = pcie_reset_flr(pdev, false);
	pci_restore_state(pdev);
	if (rc) {
		pci_err(pdev, "nvidia_rs: release_retained: FLR failed (%d), memory stays held\n", rc);
		ret = rc;
		goto out;
	}
	contexts = nv_rs_dma_release_retired(&pdev->dev, &allocations);
	images = nv_rs_gsp_radix3_release_retired(&pdev->dev);
	pci_info(pdev, "nvidia_rs: FLR done; freed %u retired DMA contexts (%u allocations) and %u GSP images\n",
		 contexts, allocations, images);
	ret = count;
out:
	pci_dev_unlock(pdev);
	pci_dev_put(pdev);
	return ret;
}

static const struct file_operations nv_rs_retained_release_fops = {
	.owner = THIS_MODULE,
	.write = nv_rs_retained_release_write,
	.llseek = noop_llseek,
};

void nv_rs_retained_release_register(struct dentry *root)
{
	debugfs_create_file("release_retained", 0200, root, NULL, &nv_rs_retained_release_fops);
}
