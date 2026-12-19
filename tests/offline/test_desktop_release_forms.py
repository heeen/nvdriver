#!/usr/bin/env python3
"""Offline: tools/desktop_release.sh maps each release to its form, its nvidia_rs arguments and its stages, checks the
620 GSP-RM image, and prints the GRUB entries."""
import subprocess
import tempfile
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[2] / "tools" / "desktop_release.sh"
BDF = "0000:01:00.0"


def run(release, script):
    return subprocess.run(
        ["bash", "-c", f'set -e; . "{LIB}"; NV_RS_DRIVER_VERSION={release}; nv_rs_desktop_release k; {script}'],
        capture_output=True, text=True)


class ReleaseForms(unittest.TestCase):
    def stages(self, release):
        out = run(release, 'echo "$NV_RS_FORM"; for n in 1 2; do nv_rs_form_has_stage "$NV_RS_FORM" $n && echo $n; done; true')
        self.assertEqual(out.returncode, 0, out.stderr)
        form, *stages = out.stdout.split()
        return form, stages

    def test_forms_and_stages(self):
        self.assertEqual(self.stages("580.178.04"), ("580", ["1", "2"]))
        self.assertEqual(self.stages("615.71.09"), ("615", ["1"]))
        self.assertEqual(self.stages("620.73.04"), ("620", ["2"]))

    def test_620_release_args(self):
        # the release's own GSP-RM, as the 620.73.04 trial loaded nvidia_rs (nv620-spike/flr-cycle.sh NV_RS_EXTRA)
        out = run("620.73.04", 'nv_rs_release_args "$NV_RS_FORM" "$NV_RS_RELEASE"')
        self.assertEqual(out.stdout.strip(), "ga10x_gsp=1 ga10x_gsp_rm=620.73.04 driver_version=620.73.04")

    def gsp_ok(self, files, device="0x1e87", allow="0"):
        """nv_rs_620_gsp_ok for an RTX 2080 (TU104) with FILES under the firmware root."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for relative in files:
                (work / "fw" / relative).parent.mkdir(parents=True, exist_ok=True)
                (work / "fw" / relative).touch()
            (work / "pci" / BDF).mkdir(parents=True)
            (work / "pci" / BDF / "device").write_text(device + "\n")
            (work / "path").write_text("")
            return subprocess.run(
                ["bash", "-c", '. "$1"; NV_RS_FIRMWARE_DIR="$2/fw" NV_RS_PCI_SYSFS="$2/pci" NV_RS_FW_PATH_PARAM="$2/path" '
                 'NV_RS_FW_COMPRESSION="" NV_RS_ALLOW_MISSING_FW="$4" nv_rs_620_gsp_ok k 620.73.04 "$3" "to go on"',
                 "ok", str(LIB), tmp, BDF, allow], capture_output=True, text=True)

    def test_620_needs_the_release_gsp_image_of_the_chip(self):
        pair = ["nvidia/620.73.04/gsp_tu10x.bin", "nvidia/620.73.04/ucodes_tu10x.bin"]
        self.assertEqual(self.gsp_ok(pair).returncode, 0)
        image_only = self.gsp_ok(["nvidia/620.73.04/gsp_tu10x.bin"])
        self.assertEqual(image_only.returncode, 1)
        self.assertIn("ucodes_tu10x.bin (missing)", image_only.stderr)
        missing = self.gsp_ok(["nvidia/620.73.04/gsp_ga10x.bin", "nvidia/580.178.04/gsp_tu10x.bin"])
        self.assertEqual(missing.returncode, 1)
        self.assertIn("GSP-RM 620.73.04 firmware", missing.stderr)
        self.assertEqual(self.gsp_ok([], allow="1").returncode, 0)
        self.assertEqual(self.gsp_ok(["nvidia/620.73.04/gsp_ga10x.bin", "nvidia/620.73.04/ucodes_ga10x.bin"],
                                     device="0x2684").returncode, 0)

    def hook_differs(self, form, release, hook_form, hook_ver):
        with tempfile.TemporaryDirectory() as tmp:
            hook = Path(tmp) / "hook"
            lines = [f"FORM={hook_form}"]
            if hook_ver:
                lines.append(f"DRIVER_VER={hook_ver}")
            hook.write_text("\n".join(lines) + "\n")
            return subprocess.run(
                ["bash", "-c", '. "$1"; NV_RS_BOOT_HOOK="$2"; nv_rs_hook_differs "$3" "$4"',
                 "hook", str(LIB), str(hook), form, release],
                capture_output=True, text=True)

    def test_hook_differs_compares_the_pinned_620_release(self):
        self.assertEqual(self.hook_differs("620", "620.73.04", "620", "620.73.04").returncode, 1)
        self.assertEqual(self.hook_differs("620", "620.85.02", "620", "620.73.04").returncode, 0)
        self.assertEqual(self.hook_differs("615", "615.71.09", "615", "615.71.09").returncode, 1)
        self.assertEqual(self.hook_differs("580", "580.178.04", "580", "").returncode, 1)

    def test_grub_stage2_entry(self):
        out = subprocess.run(
            ["bash", "-c", '. "$1"; nv_rs_grub_entry 2 debian Ubuntu 7.4.0-x "" boot-uuid root-uuid initrd.img-7.4.0-x '
             '"quiet splash"', "entry", str(LIB)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        self.assertEqual(lines[0], "menuentry 'Ubuntu — nvidia_rs Desktop (Stage 2)' --class ubuntu --class gnu-linux "
                                   "--class gnu --class os {")
        self.assertIn("\tlinux\t/vmlinuz-7.4.0-x root=UUID=root-uuid ro quiet splash "
                      "modprobe.blacklist=nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm nv_rs_desktop=stage2", lines)
        self.assertIn("\tinitrd\t/initrd.img-7.4.0-x", lines)
        self.assertIn("\tsearch --no-floppy --fs-uuid --set=root boot-uuid", lines)
        self.assertIn("\tset gfxpayload=$linux_gfx_mode", lines)
        self.assertEqual(lines[-1], "}")
        generic = subprocess.run(
            ["bash", "-c", '. "$1"; nv_rs_grub_entry 2 generic Void 7.4.0-x /boot b r initramfs-7.4.0-x.img "" '
             '"$(printf "\tinsmod part_gpt")"', "entry", str(LIB)], capture_output=True, text=True)
        self.assertTrue(generic.stdout.startswith("menuentry 'Void — nvidia_rs Desktop (Stage 2)'"))
        self.assertIn("\tinsmod part_gpt\n", generic.stdout)
        self.assertIn("\tinitrd\t/boot/initramfs-7.4.0-x.img\n", generic.stdout)

    def test_unknown_release_refused(self):
        out = run("595.1.2", "true")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("620.x", out.stderr)


if __name__ == "__main__":
    unittest.main()
