param([string]$UvExe)

# 项目工具仅在调用期间使用隔离环境，结束后恢复当前 PowerShell 的进程变量。
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$ProjectUv = Join-Path $ProjectRoot '.tools\uv\uv.exe'
if ($UvExe -or $env:ENGRAG_UV_EXE) {
    $ProjectUv = Resolve-ProjectUv -UvExe $UvExe -RootPath $ProjectRoot
}

function Invoke-ProjectUv {
    param([Parameter(Mandatory = $true)][string[]]$UvArguments)
    $ProjectUv = Resolve-ProjectUv -UvExe $ProjectUv -RootPath $ProjectRoot

    $projectVariables = @{
        UV_CACHE_DIR = Join-Path $ProjectRoot '.cache\uv'
        UV_PYTHON_CACHE_DIR = Join-Path $ProjectRoot '.cache\python'
        UV_PYTHON_INSTALL_DIR = Join-Path $ProjectRoot '.tools\python'
        UV_PYTHON_BIN_DIR = Join-Path $ProjectRoot '.tools\bin'
        UV_PYTHON_INSTALL_BIN = 'false'
        UV_PYTHON_INSTALL_REGISTRY = 'false'
        UV_PYTHON_NO_REGISTRY = 'true'
        UV_PYTHON_PREFERENCE = 'only-managed'
        UV_PYTHON = '3.12.15'
        UV_TOOL_DIR = Join-Path $ProjectRoot '.tools\packages'
        UV_TOOL_BIN_DIR = Join-Path $ProjectRoot '.tools\bin'
        UV_PROJECT_ENVIRONMENT = Join-Path $ProjectRoot 'backend\.venv'
        UV_NO_PROGRESS = '1'
        UV_DEFAULT_INDEX = 'https://pypi.org/simple'
        UV_INDEX_URL = $null
        UV_EXTRA_INDEX_URL = $null
        TMP = Join-Path $ProjectRoot '.cache\tmp'
        TEMP = Join-Path $ProjectRoot '.cache\tmp'
        TMPDIR = Join-Path $ProjectRoot '.cache\tmp'
    }
    $savedVariables = @{}
    New-Item -ItemType Directory -Force -Path $projectVariables.TEMP | Out-Null
    try {
        foreach ($name in $projectVariables.Keys) {
            $savedVariables[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
            if ($null -eq $projectVariables[$name]) {
                Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
            }
            else {
                [Environment]::SetEnvironmentVariable($name, $projectVariables[$name], 'Process')
            }
        }
        & $ProjectUv --no-config --directory (Join-Path $ProjectRoot 'backend') @UvArguments
        if ($LASTEXITCODE -ne 0) {
            throw "项目 uv 命令执行失败，退出码：$LASTEXITCODE"
        }
    }
    finally {
        foreach ($name in $savedVariables.Keys) {
            # PowerShell 将 null 传给 .NET 字符串参数时可能变为空串，显式移除原先不存在的变量。
            if ($null -eq $savedVariables[$name]) {
                Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
            }
            else {
                [Environment]::SetEnvironmentVariable($name, $savedVariables[$name], 'Process')
            }
        }
    }
}
