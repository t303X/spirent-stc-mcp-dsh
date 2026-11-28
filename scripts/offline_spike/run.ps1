#requires -Version 7.0
# Explicit TclLibPaths can be supplied for independent vendor installation diagnostics.
param([ValidateSet('throughput','latency','fl','b2b','forwarding_test','max_forward_test',
    'addr_caching_capacity','addr_learn_rate','broadcast','vlan_broadcast','bgp','ospf','dhcp')]
    [string[]]$Cases = @('throughput','latency','fl','b2b','forwarding_test','max_forward_test',
    'addr_caching_capacity','addr_learn_rate','broadcast','vlan_broadcast','bgp','ospf','dhcp'),
    [string[]]$TclLibPaths = @(), [string]$ReadbackXml)
$ErrorActionPreference = 'Stop'
if (-not $TclLibPaths -and -not $ReadbackXml) {
    $python = Join-Path $PSScriptRoot '../../.venv/Scripts/python.exe'
    $report = & $python -I -m spirent_mcp.vendor_runtime check --packages-only
    if ($LASTEXITCODE -ne 0) { throw "Vendor Tcl dependency check failed: $report" }
    $TclLibPaths = ($report | Out-String | ConvertFrom-Json).lib_paths
}
$reg = 'HKLM:/SOFTWARE/WOW6432Node/Spirent Communications/Spirent TestCenter x64/5.18/Components/Spirent TestCenter Application x64'
$app = Join-Path (Get-ItemProperty -LiteralPath $reg).TARGETDIR 'Spirent TestCenter Application'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../output/vendor-offline'))
$failed = 0
$selected = $Cases
if ($ReadbackXml) { $selected = @('readback'); $ReadbackXml = (Resolve-Path -LiteralPath $ReadbackXml).Path }
foreach ($case in $selected) {
    $out = Join-Path (Join-Path $root $case) ([DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss-fffffff'))
    $null = New-Item -ItemType Directory -Path $out -Force
    $info = [Diagnostics.ProcessStartInfo]::new((Join-Path $app 'Tcl/bin/tclsh86.exe'))
    # LoadFromXML checks the base result path even when no test will run (102 characters).
    $sessionDir = if ($ReadbackXml) { Split-Path $out -Parent } else { $out }
    $info.WorkingDirectory = $sessionDir
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    foreach ($key in @($info.Environment.Keys)) {
        if ($key -match '^(STC_|SPIRENTD_)') { $null = $info.Environment.Remove($key) }
    }
    $info.Environment['STC_SESSION_LOOPBACK'] = 'true'
    $info.Environment['ALLOW_SPIRENT_ANALYTICS'] = 'false'
    $info.Environment['STC_INIT_ARGS'] = '--telemetry.enable=false --system.serverAllowTelemetry=false --dutcollector.enable=false --apolloLogShipper.enable=false --system.enableEnhancedResults=false --system.enableEnhancedL47=false'
    $info.Environment['STC_USER_DATA_PATH'] = $sessionDir
    $info.Environment['TCL_LIBRARY'] = Join-Path $app 'Tcl/lib/tcl8.6'
    $info.Environment['PATH'] = "$(Join-Path $app 'Tcl/bin');$app;$env:PATH"
    $xml = if ($ReadbackXml) { $ReadbackXml } else { Join-Path $out 'config.xml' }
    foreach ($arg in (Join-Path $PSScriptRoot 'export.tcl'),$app,$case,$xml) {
        $info.ArgumentList.Add($arg)
    }
    foreach ($path in $TclLibPaths) { $info.ArgumentList.Add((Resolve-Path -LiteralPath $path).Path) }
    $process = [Diagnostics.Process]::Start($info)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $timeout = if ($ReadbackXml) { 480000 } else { 150000 }
        $timedOut = !$process.WaitForExit($timeout)
        if ($timedOut) { $process.Kill($true); $process.WaitForExit() }
        $log = $stdout.Result + "`n" + $stderr.Result
        if ($timedOut) { $log += "`nExternal timeout after $timeout ms" }
        [IO.File]::WriteAllText((Join-Path $out 'vendor.log'), $log)
        Write-Output "$case [$($process.ExitCode)] $out"
        if ($process.ExitCode -ne 0) { $failed++; $log -split '\r?\n' | Select-String -Pattern '^FAILED ' }
    } finally { $process.Dispose() }
}
if ($failed) { exit 1 }
