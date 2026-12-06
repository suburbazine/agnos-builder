#!/usr/bin/env python3
"""Automated verification gate for custom AGNOS 20.6 boot.img & Kconfig diff."""
import hashlib
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

REQUIRED_Y = [
  "CONFIG_PREEMPT",
  "CONFIG_NO_HZ_IDLE",
  "CONFIG_HZ_250",
  "CONFIG_IKCONFIG",
  "CONFIG_IKCONFIG_PROC",
  "CONFIG_DEBUG_FS",
  "CONFIG_PSTORE_RAM",
  "CONFIG_PSTORE_CONSOLE",
  "CONFIG_CGROUPS",
  "CONFIG_CGROUP_SCHED",
  "CONFIG_CGROUP_CPUACCT",
  "CONFIG_CPUSETS",
  "CONFIG_EXT4_FS",
  "CONFIG_EXT4_FS_SECURITY",
  "CONFIG_TMPFS",
  "CONFIG_TMPFS_XATTR",
  "CONFIG_OVERLAY_FS",
  "CONFIG_QCOM_KGSL",
  "CONFIG_QCOM_KGSL_IOMMU",
  "CONFIG_SPECTRA_CAMERA",
  "CONFIG_DRM_MSM",
  "CONFIG_DRM_MSM_DSI_STAGING",
  "CONFIG_QCA_CLD_WLAN",
  "CONFIG_SCSI_UFSHCD",
  "CONFIG_SCSI_UFS_QCOM",
  "CONFIG_SPI_QCOM_GENI",
  "CONFIG_I2C_QCOM_GENI",
  "CONFIG_NET_UDP_TUNNEL",
  "CONFIG_WIREGUARD",
]

MUST_BE_DISABLED = [
  "CONFIG_UNMAP_KERNEL_AT_EL0",
  "CONFIG_HARDEN_BRANCH_PREDICTOR",
  "CONFIG_SECURITY_SELINUX",
  "CONFIG_SECURITY_SMACK",
  "CONFIG_AUDIT",
  "CONFIG_AUDITSYSCALL",
  "CONFIG_SLUB_DEBUG",
  "CONFIG_CGROUP_DEBUG",
  "CONFIG_IOMMU_DEBUG",
  "CONFIG_IOMMU_DEBUG_TRACKING",
  "CONFIG_RMNET_DATA_DEBUG_PKT",
  "CONFIG_SCSI_UFSHCD_CMD_LOGGING",
  "CONFIG_FAULT_INJECTION",
  "CONFIG_FUNCTION_TRACER",
  "CONFIG_DYNAMIC_FTRACE",
  "CONFIG_PSTORE_FTRACE",
  "CONFIG_HZ_100",
]


def parse_config(path: Path) -> dict[str, str]:
  cfg = {}
  for line in path.read_text().splitlines():
    if line.startswith("CONFIG_") and "=" in line:
      k, v = line.split("=", 1)
      cfg[k] = v
  return cfg


def main():
  boot_img = Path(sys.argv[1])
  final_cfg_path = Path(sys.argv[2])
  key_path = Path(sys.argv[3])

  cfg = parse_config(final_cfg_path)
  assert cfg.get("CONFIG_HZ") == "250", f"Expected CONFIG_HZ=250, got {cfg.get('CONFIG_HZ')}"
  assert cfg.get("CONFIG_LOCALVERSION") == '"-opt2"', f"Unexpected LOCALVERSION: {cfg.get('CONFIG_LOCALVERSION')}"

  missing = [k for k in REQUIRED_Y if cfg.get(k) != "y"]
  assert not missing, f"CRITICAL drivers/features missing from .config: {missing}"

  still_on = [k for k in MUST_BE_DISABLED if k in cfg]
  assert not still_on, f"Target overhead options still enabled in .config: {still_on}"
  print(f"[PASS] Kconfig gate: all {len(REQUIRED_Y)} critical drivers =y, all {len(MUST_BE_DISABLED)} overhead flags disabled.")

  data = boot_img.read_bytes()
  size = len(data)
  max_boot_part = 64 * 1024 * 1024
  assert 10 * 1024 * 1024 < size < max_boot_part, f"Unexpected boot.img size: {size}"

  magic = data[:8]
  assert magic == b"ANDROID!", f"Bad Android boot magic: {magic!r}"
  k_sz, k_addr, r_sz, r_addr, s_sz, s_addr, tags_addr, page_sz, hdr_ver, os_ver = struct.unpack("<10I", data[8:48])
  assert page_sz == 4096, f"Bad page_size: {page_sz}"
  assert hdr_ver == 0, f"Bad hdr_ver: {hdr_ver}"
  assert k_addr == 0x80008000, f"Bad kernel_addr: {hex(k_addr)}"
  assert r_addr == 0x80008000, f"Bad ramdisk_addr: {hex(r_addr)}"
  assert s_addr == 0x80F00000, f"Bad second_addr: {hex(s_addr)}"
  assert tags_addr == 0x80000100, f"Bad tags_addr: {hex(tags_addr)}"
  assert r_sz == 0 and s_sz == 0, f"Unexpected ramdisk/second size: {r_sz}/{s_sz}"
  cmdline = data[64:576].split(b"\x00", 1)[0].decode()
  assert "isolcpus=6,7" in cmdline and "console=ttyMSM0,115200n8" in cmdline, f"Bad cmdline: {cmdline}"
  print(f"[PASS] Android boot.img v0 header verified: size={size} kernel_size={k_sz} addr={hex(k_addr)}")

  # Check appended DTB inside Image-dtb contains FDT magic and comma mici model string
  kernel_blob = data[page_sz:page_sz + k_sz]
  fdt_count = kernel_blob.count(b"\xd0\x0d\xfe\xed")
  assert fdt_count >= 1, "No appended FDT DTB magic (0xd00dfeed) found in Image-dtb!"
  assert b"comma mici" in kernel_blob, "Comma Four ('comma mici') DTB not found in Image-dtb!"
  assert b"qcom,sda845-mtp" in kernel_blob, "qcom,sda845-mtp compatible string not found in Image-dtb!"
  assert b"4.9.103-opt2" in kernel_blob, "Kernel version banner '4.9.103-opt2' not found in Image-dtb!"
  assert b"WireGuard" in kernel_blob, "WireGuard driver banner not found in Image-dtb!"
  print(f"[PASS] Appended DTBs & WireGuard verified ({fdt_count} FDT headers, 'comma mici' + '4.9.103-opt2' + 'WireGuard' present).")

  # Verify 2048-byte vble-qti.key RSA signature trailer
  nonsecure = data[:-2048]
  sig_padded = data[-2048:]
  sig_bytes = sig_padded[:256]  # RSA-2048 signature = 256 bytes
  with tempfile.TemporaryDirectory() as td:
    td_p = Path(td)
    dgst = td_p / "img.sha256"
    sig = td_p / "img.sig"
    pub = td_p / "pub.pem"
    dgst.write_bytes(hashlib.sha256(nonsecure).digest())
    sig.write_bytes(sig_bytes)
    subprocess.run(["openssl", "rsa", "-in", str(key_path), "-pubout", "-out", str(pub)], check=True, capture_output=True)
    res = subprocess.run(
      ["openssl", "pkeyutl", "-verify", "-in", str(dgst), "-sigfile", str(sig),
       "-pubin", "-inkey", str(pub), "-pkeyopt", "digest:sha256", "-pkeyopt", "rsa_padding_mode:pkcs1"],
      capture_output=True, text=True,
    )
    assert res.returncode == 0, f"vble-qti RSA signature verify FAILED: {res.stdout} {res.stderr}"
  print(f"[PASS] vble-qti.key RSA-2048 trailer verified! SHA256={hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
  main()
