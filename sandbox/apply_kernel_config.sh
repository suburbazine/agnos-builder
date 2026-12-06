#!/usr/bin/env bash
set -euo pipefail

# Applies verified AGNOS 20.6 performance Kconfig trims on top of stock tici_defconfig.
# Usage: apply_kernel_config.sh <kernel_src_dir> <out_dir>
KSRC="$1"
KOUT="$2"
SC="$KSRC/scripts/config"
CFG="$KOUT/.config"

"$SC" --file "$CFG" --set-str LOCALVERSION "-opt2"

# 1. Remove ARM64 syscall/IRQ vulnerability mitigations (single-purpose embedded device)
"$SC" --file "$CFG" --disable UNMAP_KERNEL_AT_EL0
"$SC" --file "$CFG" --disable HARDEN_BRANCH_PREDICTOR

# 2. Remove permissive-only LSMs & per-syscall audit hook (keep CONFIG_SECURITY + xattrs for libcap/systemd)
"$SC" --file "$CFG" --disable SECURITY_SELINUX
"$SC" --file "$CFG" --disable SECURITY_SMACK
"$SC" --file "$CFG" --disable AUDIT
"$SC" --file "$CFG" --disable AUDITSYSCALL
"$SC" --file "$CFG" --disable AUDIT_WATCH
"$SC" --file "$CFG" --disable AUDIT_TREE

# 3. Strip Android vendor debug bloat (keep DEBUG_FS=y for /sys/kernel/debug/msm_vidc and PSTORE_RAM/CONSOLE=y)
"$SC" --file "$CFG" --disable SLUB_DEBUG
"$SC" --file "$CFG" --disable CGROUP_DEBUG
"$SC" --file "$CFG" --disable IOMMU_DEBUG
"$SC" --file "$CFG" --disable IOMMU_DEBUG_TRACKING
"$SC" --file "$CFG" --disable RMNET_DATA_DEBUG_PKT
"$SC" --file "$CFG" --disable SCSI_UFSHCD_CMD_LOGGING
"$SC" --file "$CFG" --disable FAULT_INJECTION
"$SC" --file "$CFG" --disable FAULT_INJECTION_DEBUG_FS
"$SC" --file "$CFG" --disable FAULT_INJECTION_STACKTRACE_FILTER
"$SC" --file "$CFG" --disable PSTORE_FTRACE
"$SC" --file "$CFG" --disable FUNCTION_TRACER
"$SC" --file "$CFG" --disable DYNAMIC_FTRACE

# 4. Raise tick granularity 100 Hz -> 250 Hz (eliminates 100 Hz control-loop tick aliasing, NO_HZ_IDLE stays active)
"$SC" --file "$CFG" --disable HZ_100
"$SC" --file "$CFG" --enable HZ_250

# 5. Built-in WireGuard (official wireguard-linux-compat backport for Linux 4.9)
"$SC" --file "$CFG" --enable NET_UDP_TUNNEL
"$SC" --file "$CFG" --enable WIREGUARD
