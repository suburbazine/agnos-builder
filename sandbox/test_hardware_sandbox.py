#!/usr/bin/env python3
"""Virtual sandbox test suite for Comma Four hardware.py driver/storage/IRQ tuning.
Runs against a mock /proc and /sys tree with zero host mutations.
"""
import importlib.util
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock


def _install_stub_modules():
  """Provide lightweight stubs for openpilot imports when running outside full repo."""
  def ensure_pkg(name):
    if name not in sys.modules:
      mod = types.ModuleType(name)
      mod.__path__ = []
      sys.modules[name] = mod
    return sys.modules[name]

  for pkg in (
    "openpilot", "openpilot.cereal", "openpilot.common", "openpilot.common.esim",
    "openpilot.common.hardware", "openpilot.common.hardware.comma",
  ):
    ensure_pkg(pkg)

  cereal_log = types.ModuleType("openpilot.cereal.log")
  cereal_log.DeviceState = types.SimpleNamespace(NetworkType=object(), NetworkStrength=object())
  sys.modules["openpilot.cereal"].log = cereal_log

  esim_base = types.ModuleType("openpilot.common.esim.base")
  esim_base.WEBBING_ICCID_PREFIX = "89"
  esim_base.LPABase = object
  sys.modules["openpilot.common.esim.base"] = esim_base

  utils = types.ModuleType("openpilot.common.utils")
  utils.sudo_read = lambda path: ""
  utils.sudo_write = lambda val, path: None
  sys.modules["openpilot.common.utils"] = utils

  gpio = types.ModuleType("openpilot.common.gpio")
  gpio.gpio_set = lambda *a, **kw: None
  gpio.gpio_init = lambda *a, **kw: None
  gpio.get_irqs_for_action = lambda action: []
  sys.modules["openpilot.common.gpio"] = gpio

  hw_base = types.ModuleType("openpilot.common.hardware.base")
  hw_base.HardwareBase = object
  hw_base.ThermalConfig = object
  hw_base.ThermalZone = object
  sys.modules["openpilot.common.hardware.base"] = hw_base

  pins = types.ModuleType("openpilot.common.hardware.comma.pins")
  pins.GPIO = types.SimpleNamespace(SOM_ST_IO=1, STM_RST_N=2, STM_BOOT0=3)
  sys.modules["openpilot.common.hardware.comma.pins"] = pins

  amp = types.ModuleType("openpilot.common.hardware.comma.amplifier")
  amp.Amplifier = object
  sys.modules["openpilot.common.hardware.comma.amplifier"] = amp


_install_stub_modules()
CANDIDATE_PATH = Path(__file__).parent / "hardware_candidate.py"
spec = importlib.util.spec_from_file_location("hardware_candidate", CANDIDATE_PATH)
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)


class TestHardwareSandbox(unittest.TestCase):
  def test_find_kthread_pids_matches_display_and_rotator_only(self):
    with tempfile.TemporaryDirectory() as proc_root:
      entries = {
        "100": "kworker/0:1",
        "257": "kgsl_worker_thr",
        "440": "crtc_commit:109",
        "441": "crtc_event:109",
        "442": "crtc_commit:161",
        "458": "rot_commitq_0_0",
        "460": "rot_doneq_0_0",
        "462": "rot_fenceq_0_0",
        "notapid": "crtc_commit:999",
      }
      for pid, comm in entries.items():
        d = os.path.join(proc_root, pid)
        os.makedirs(d)
        with open(os.path.join(d, "comm"), "w") as f:
          f.write(comm + "\n")

      pids = sorted(hw._find_kthread_pids(hw.DISPLAY_KTHREAD_PREFIXES, proc_root=proc_root))
      self.assertEqual(pids, [440, 441, 442, 458, 460, 462])

  def test_maybe_fstrim_data_rate_limited(self):
    with tempfile.TemporaryDirectory() as tmp:
      stamp = os.path.join(tmp, "last_fstrim")
      with mock.patch("os.path.exists", side_effect=lambda p: p == "/usr/sbin/fstrim" or os.path.lexists(p)), \
           mock.patch("subprocess.Popen") as popen:
        self.assertTrue(hw._maybe_fstrim_data(stamp_path=stamp, min_interval_s=3600.0))
        self.assertEqual(popen.call_count, 1)
        self.assertFalse(hw._maybe_fstrim_data(stamp_path=stamp, min_interval_s=3600.0))
        self.assertEqual(popen.call_count, 1)
        old = time.time() - 7200.0
        os.utime(stamp, (old, old))
        self.assertTrue(hw._maybe_fstrim_data(stamp_path=stamp, min_interval_s=3600.0))
        self.assertEqual(popen.call_count, 2)

  def test_power_save_hotplug_ordering_and_reaffine(self):
    events = []
    dev = hw.HardwareComma()
    dev.__dict__["amplifier"] = None

    def rec_write(val, path):
      events.append(("write", str(val), path))

    def rec_irq(cpu, action):
      events.append(("irq", cpu, action))

    def rec_kthreads(cpuset, prefixes):
      events.append(("kthreads", cpuset, prefixes))
      return [440, 441, 458]

    def rec_fstrim():
      events.append(("fstrim",))
      return True

    with mock.patch.object(hw, "sudo_write", side_effect=rec_write), \
         mock.patch.object(hw, "affine_irq", side_effect=rec_irq), \
         mock.patch.object(hw, "affine_kthreads", side_effect=rec_kthreads), \
         mock.patch.object(hw, "_maybe_fstrim_data", side_effect=rec_fstrim), \
         mock.patch("os.path.exists", return_value=True):
      # 1) Go offroad (powersave=True): display kthreads MUST move to 0-3 BEFORE cpu4..7 go offline
      dev.set_power_save(True)
      k_idx = next(i for i, e in enumerate(events) if e[0] == "kthreads" and e[1] == "0-3")
      off_idx = next(i for i, e in enumerate(events) if e == ("write", "0", "/sys/devices/system/cpu/cpu4/online"))
      self.assertLess(k_idx, off_idx, "display kthreads must migrate off core 5 before cpu4..7 offline")
      self.assertIn(("write", "1", hw.UFS_HIBERN8_DELAY_PATH), events)
      self.assertIn(("fstrim",), events)

      # 2) Go onroad (powersave=False): cpu4..7 come online BEFORE msm_drm, fts_ts & display kthreads pin to 5
      events.clear()
      dev.set_power_save(False)
      on5_idx = next(i for i, e in enumerate(events) if e == ("write", "1", "/sys/devices/system/cpu/cpu5/online"))
      drm_idx = next(i for i, e in enumerate(events) if e == ("irq", 5, "msm_drm"))
      fts_idx = next(i for i, e in enumerate(events) if e == ("irq", 5, "fts_ts"))
      k5_idx = next(i for i, e in enumerate(events) if e[0] == "kthreads" and e[1] == "5")
      self.assertLess(on5_idx, drm_idx)
      self.assertLess(on5_idx, fts_idx)
      self.assertLess(on5_idx, k5_idx)
      self.assertIn(("write", "50", hw.UFS_HIBERN8_DELAY_PATH), events)

  def test_initialize_hardware_applies_storage_vm_and_gpu_tuning(self):
    writes = {}
    runs = []
    dev = hw.HardwareComma()
    dev.__dict__["amplifier"] = None

    with mock.patch.object(hw, "sudo_write", side_effect=lambda v, p: writes.__setitem__(p, str(v))), \
         mock.patch.object(hw, "affine_irq"), \
         mock.patch.object(hw, "affine_kthreads") as ak, \
         mock.patch.object(hw, "gpio_init"), \
         mock.patch.object(hw, "gpio_set"), \
         mock.patch("subprocess.run", side_effect=lambda cmd, **kw: runs.append(cmd)), \
         mock.patch("subprocess.check_output", return_value="321\n"), \
         mock.patch("subprocess.call"), \
         mock.patch("os.path.exists", return_value=True), \
         mock.patch.object(Path, "exists", return_value=False):
      dev.initialize_hardware()

    self.assertIn(["sudo", "mount", "-o", "remount,nodiscard", "/data"], runs)
    self.assertEqual(writes["/sys/class/kgsl/kgsl-3d0/preemption"], "1")
    self.assertEqual(writes[hw.UFS_CLKGATE_PERF_PATH], "100")
    self.assertEqual(writes["/sys/block/sda/queue/iosched/quantum"], "32")
    self.assertEqual(writes["/sys/block/sda/queue/iosched/fifo_expire_sync"], "50")
    self.assertEqual(writes["/sys/block/sda/queue/iosched/fifo_expire_async"], "125")
    self.assertEqual(writes["/sys/block/sda/queue/iosched/target_latency_us"], "100000")
    self.assertEqual(writes["/proc/sys/vm/dirty_background_bytes"], "16777216")
    self.assertEqual(writes["/proc/sys/vm/dirty_bytes"], "67108864")
    self.assertEqual(writes["/proc/sys/vm/dirty_writeback_centisecs"], "200")
    self.assertEqual(writes["/proc/sys/vm/swappiness"], "0")
    self.assertEqual(writes["/proc/sys/vm/vfs_cache_pressure"], "50")
    self.assertEqual(writes["/proc/sys/vm/min_free_kbytes"], "32768")
    ak.assert_called_once_with("5", hw.DISPLAY_KTHREAD_PREFIXES)


if __name__ == "__main__":
  unittest.main(verbosity=2)
