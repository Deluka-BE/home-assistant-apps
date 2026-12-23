#Requires -Version 5.1
param (
    [Parameter(Mandatory)][ValidatePattern('^[a-z][a-z0-9-]{0,31}$')][string]$DeviceId,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9-]{1,63}$')][string]$ExpectedHost,
    [switch]$UseLegacyDesktopReceiver,
    [switch]$LegacyShutdown,
    [switch]$AllowSleep,
    [switch]$AllowHibernate,
    [switch]$AllowRestart
)

$ErrorActionPreference = 'Stop'
$command = $env:SSH_ORIGINAL_COMMAND
if ($DeviceId -ceq 'shed' -or ($UseLegacyDesktopReceiver -and $DeviceId -cne 'desktop')) { exit 64 }
if ([Environment]::MachineName -ine $ExpectedHost) { exit 66 }
if ($LegacyShutdown -and -not $UseLegacyDesktopReceiver) { exit 64 }

$legacy = 'C:\ProgramData\PCMCP\PcMcpDesktop.exe'
if ($command -ceq 'poweroff-check') {
    if (-not $UseLegacyDesktopReceiver) { exit 64 }
    if (-not $LegacyShutdown) { exit 65 }
    if (-not (Test-Path -LiteralPath $legacy -PathType Leaf)) { exit 1 }
    @{device_id=$DeviceId; host='online'; outcome='shutdown_allowed'} | ConvertTo-Json -Compress
    exit 0
}
if ($UseLegacyDesktopReceiver -and @('status', 'poweroff') -ccontains $command) {
    if ($LegacyShutdown) { & $legacy '--enable-shutdown' }
    else { & $legacy }
    exit $LASTEXITCODE
}
if ($command -ceq 'status') {
    @{device_id=$DeviceId; host='online'; outcome='checked'} | ConvertTo-Json -Compress
    exit 0
}
if (@('capabilities', 'sleep', 'hibernate', 'restart') -cnotcontains $command) { exit 64 }
if (($command -ceq 'sleep' -and -not $AllowSleep) -or
    ($command -ceq 'hibernate' -and -not $AllowHibernate) -or
    ($command -ceq 'restart' -and -not $AllowRestart)) { exit 65 }

try {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class PcMcpPowerNative {
    [StructLayout(LayoutKind.Sequential)]
    private struct Luid { public uint Low; public int High; }
    [StructLayout(LayoutKind.Sequential)]
    private struct Privilege { public Luid Id; public uint Attributes; }
    [StructLayout(LayoutKind.Sequential)]
    private struct TokenPrivileges { public uint Count; public Privilege Entry; }

    [DllImport("kernel32.dll")] private static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("advapi32.dll", SetLastError=true)]
    private static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern bool LookupPrivilegeValue(string system, string name, out Luid luid);
    [DllImport("advapi32.dll", SetLastError=true)]
    private static extern bool GetTokenInformation(IntPtr token, int type, IntPtr info, int size, out int used);
    [DllImport("advapi32.dll", SetLastError=true)]
    private static extern bool AdjustTokenPrivileges(IntPtr token, bool revoke,
        ref TokenPrivileges privileges, int size, IntPtr previous, IntPtr required);

    [DllImport("powrprof.dll")]
    [return: MarshalAs(UnmanagedType.U1)]
    public static extern bool IsPwrSuspendAllowed();
    [DllImport("powrprof.dll")]
    [return: MarshalAs(UnmanagedType.U1)]
    public static extern bool IsPwrHibernateAllowed();
    [DllImport("powrprof.dll", SetLastError=true)]
    [return: MarshalAs(UnmanagedType.U1)]
    public static extern bool SetSuspendState(
        [MarshalAs(UnmanagedType.U1)] bool hibernate,
        [MarshalAs(UnmanagedType.U1)] bool force,
        [MarshalAs(UnmanagedType.U1)] bool disableWakeEvents);

    public static bool ShutdownPrivilege(bool enable) {
        IntPtr token;
        if (!OpenProcessToken(GetCurrentProcess(), enable ? 0x28u : 0x8u, out token))
            return false;
        try {
            Luid id;
            if (!LookupPrivilegeValue(null, "SeShutdownPrivilege", out id))
                return false;
            if (enable) {
                var tp = new TokenPrivileges {
                    Count = 1, Entry = new Privilege { Id = id, Attributes = 2 }
                };
                bool ok = AdjustTokenPrivileges(token, false, ref tp, 0, IntPtr.Zero, IntPtr.Zero);
                return ok && Marshal.GetLastWin32Error() == 0;
            }
            int size;
            GetTokenInformation(token, 3, IntPtr.Zero, 0, out size);
            if (size < 4 || size > 65536) return false;
            var buffer = Marshal.AllocHGlobal(size);
            try {
                int used;
                if (!GetTokenInformation(token, 3, buffer, size, out used) || used < 4 || used > size)
                    return false;
                int count = Marshal.ReadInt32(buffer);
                int stride = Marshal.SizeOf(typeof(Privilege));
                if (count < 0 || count > (used - 4) / stride) return false;
                for (int i = 0; i < count; i++) {
                    var item = (Privilege)Marshal.PtrToStructure(
                        IntPtr.Add(buffer, 4 + i * stride), typeof(Privilege));
                    if (item.Id.Low == id.Low && item.Id.High == id.High) return true;
                }
                return false;
            } finally { Marshal.FreeHGlobal(buffer); }
        } finally { CloseHandle(token); }
    }
}
'@
    $actions = @()
    $shutdownExe = Join-Path ([Environment]::SystemDirectory) 'shutdown.exe'
    if ([PcMcpPowerNative]::ShutdownPrivilege($false)) {
        if ($AllowSleep -and [PcMcpPowerNative]::IsPwrSuspendAllowed()) { $actions += 'sleep' }
        if ($AllowHibernate -and [PcMcpPowerNative]::IsPwrHibernateAllowed()) { $actions += 'hibernate' }
        if ($AllowRestart -and (Test-Path -LiteralPath $shutdownExe -PathType Leaf)) { $actions += 'restart' }
    }
    if ($command -ceq 'capabilities') {
        @{device_id=$DeviceId; protocol=1; actions=$actions} | ConvertTo-Json -Compress
        exit 0
    }
    if ($actions -cnotcontains $command -or -not [PcMcpPowerNative]::ShutdownPrivilege($true)) { exit 65 }
    if ($command -ceq 'restart') {
        & $shutdownExe '/r' '/t' '0' *> $null
        if ($LASTEXITCODE -ne 0) { exit 1 }
    } elseif (-not [PcMcpPowerNative]::SetSuspendState(($command -ceq 'hibernate'), $false, $false)) {
        exit 1
    }
    @{device_id=$DeviceId; host='unknown'; outcome=($command + '_requested')} | ConvertTo-Json -Compress
    exit 0
} catch {
    exit 1
}
