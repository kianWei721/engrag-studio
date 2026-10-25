param(
    [ValidateSet('Start', 'Status')][string]$Action = 'Start',
    [string]$DockerExe,
    [string]$DockerContext = 'desktop-linux'
)

$ErrorActionPreference = 'Stop'
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$DockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$originalPath = $env:PATH
try {
    # 仅补齐此脚本进程的 PATH，不修改用户/系统 PATH 或全局 Context。
    $env:PATH = "$(Split-Path $DockerExe);$originalPath"
    $composeArguments = @('--context', $DockerContext, 'compose', '--project-directory', $projectRoot, '--file', (Join-Path $projectRoot 'compose.yaml'))
    & $DockerExe @composeArguments config --quiet
    if ($LASTEXITCODE -ne 0) { throw 'Compose 配置检查失败。' }
    if ($Action -eq 'Start') {
        # 不重建已有容器，不执行 down、rm 或删除卷。
        & $DockerExe @composeArguments up -d --no-recreate qdrant
        if ($LASTEXITCODE -ne 0) { throw 'Qdrant 启动失败。' }
    }
    & $DockerExe @composeArguments ps -a --format json
    if ($LASTEXITCODE -ne 0) { throw 'Qdrant 状态检查失败。' }
}
finally {
    $env:PATH = $originalPath
}
