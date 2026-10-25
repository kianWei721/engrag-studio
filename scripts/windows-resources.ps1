# 只读Windows公开API；不访问注册表、不改分页文件、WSL或系统策略。
function Get-WindowsResourceSnapshot {
    if (-not ('EngRagVerification.WindowsResources' -as [type])) {
        $oldTemp, $oldTmp = $env:TEMP, $env:TMP
        try {
            $localTemp = Join-Path $PSScriptRoot '../.cache/windows-resource-compiler'
            New-Item -ItemType Directory -Force -Path $localTemp | Out-Null
            $env:TEMP = $env:TMP = [IO.Path]::GetFullPath($localTemp)
            Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
namespace EngRagVerification {
    public struct ResourceSnapshot {
        public ulong CommittedBytes, CommitLimit, PhysicalAvailable, PhysicalTotal;
        public double? CpuPercent;
    }
    public static class WindowsResources {
        [StructLayout(LayoutKind.Sequential)]
        private struct PerformanceInfo {
            public uint Size;
            public UIntPtr CommitTotal, CommitLimit, CommitPeak, PhysicalTotal, PhysicalAvailable;
            public UIntPtr SystemCache, KernelTotal, KernelPaged, KernelNonpaged, PageSize;
            public uint HandleCount, ProcessCount, ThreadCount;
        }
        [DllImport("psapi.dll", SetLastError=true)]
        private static extern bool GetPerformanceInfo(ref PerformanceInfo info, uint size);
        [DllImport("kernel32.dll", SetLastError=true)]
        private static extern bool GetSystemTimes(out long idle, out long kernel, out long user);
        private static long previousIdle, previousTotal;
        public static ResourceSnapshot Read() {
            var info = new PerformanceInfo();
            info.Size = (uint)Marshal.SizeOf(typeof(PerformanceInfo));
            if (!GetPerformanceInfo(ref info, info.Size)) throw new Win32Exception(Marshal.GetLastWin32Error());
            long idle, kernel, user;
            if (!GetSystemTimes(out idle, out kernel, out user)) throw new Win32Exception(Marshal.GetLastWin32Error());
            long total = kernel + user;
            double? cpu = null;
            if (previousTotal > 0 && total > previousTotal)
                cpu = Math.Max(0, Math.Min(100, 100.0 * (1 - (double)(idle - previousIdle) / (total - previousTotal))));
            previousIdle = idle; previousTotal = total;
            ulong page = info.PageSize.ToUInt64();
            return new ResourceSnapshot {
                CommittedBytes = info.CommitTotal.ToUInt64() * page,
                CommitLimit = info.CommitLimit.ToUInt64() * page,
                PhysicalAvailable = info.PhysicalAvailable.ToUInt64() * page,
                PhysicalTotal = info.PhysicalTotal.ToUInt64() * page,
                CpuPercent = cpu
            };
        }
    }
}
'@
        } finally { $env:TEMP, $env:TMP = $oldTemp, $oldTmp }
    }
    [EngRagVerification.WindowsResources]::Read()
}
