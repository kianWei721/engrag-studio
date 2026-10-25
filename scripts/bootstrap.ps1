param([switch]$UpdateLock, [string]$UvExe)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'project-env.ps1') -UvExe $UvExe

if ([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString() -ne 'X64') {
    throw '当前脚本仅提供 Windows x64 工具包；其他架构需先确认对应工具链。'
}

$uvVersion = '0.13.5'
$uvSha256 = 'a38b8d1902b7cfbc76b423ba1bb456f623f42064cdc72628b6075b89afd1019a'
if (-not (Test-Path -LiteralPath $ProjectUv)) {
    $archivePath = Join-Path $ProjectRoot '.cache\downloads\uv-0.13.5-windows-x64.zip'
    New-Item -ItemType Directory -Force -Path (Split-Path $archivePath) | Out-Null
    Invoke-WebRequest -Uri "https://github.com/astral-sh/uv/releases/download/$uvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $archivePath -TimeoutSec 120
    if ((Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $uvSha256) {
        throw 'uv 压缩包 SHA256 不匹配，停止执行。'
    }
    Expand-Archive -LiteralPath $archivePath -DestinationPath (Join-Path $ProjectRoot '.tools\uv')
}

$actualVersion = & $ProjectUv --version
if ($LASTEXITCODE -ne 0 -or $actualVersion -notmatch '^uv 0\.13\.5(?:\s|$)') {
    throw "项目 uv 版本不符合预期：$actualVersion"
}

# 不注册 Python，不安装全局命令，不更新用户或系统 PATH。
Invoke-ProjectUv -UvArguments @('python', 'install', '3.12.15', '--no-registry', '--no-bin')
if ($UpdateLock) {
    Invoke-ProjectUv -UvArguments @('lock')
}
if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot 'backend\uv.lock'))) {
    throw '缺少 uv.lock；仅首次初始化或明确更新依赖时使用 -UpdateLock。'
}
Invoke-ProjectUv -UvArguments @('sync', '--locked', '--group', 'dev')
