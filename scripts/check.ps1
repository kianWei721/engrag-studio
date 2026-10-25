param(
    [switch]$Qdrant,
    [switch]$RestartQdrant,
    [string]$DockerExe,
    [string]$QdrantContainerId,
    [string]$DockerContext = 'desktop-linux',
    [string]$PythonExe
)

$ErrorActionPreference = 'Stop'
if ($RestartQdrant -and (-not $Qdrant -or -not $DockerExe -or -not $QdrantContainerId)) {
    throw '重启测试需同时显式指定 -Qdrant、-DockerExe 和 -QdrantContainerId。'
}
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$pythonPath = Resolve-ProjectPython -PythonExe $PythonExe -RootPath $projectRoot
Push-Location (Join-Path $projectRoot 'backend')
try {
    & $pythonPath -m ruff check --cache-dir (Join-Path $projectRoot '.cache\ruff') .
    if ($LASTEXITCODE -ne 0) { throw 'Ruff 检查失败。' }
    & $pythonPath -m ruff format --check --cache-dir (Join-Path $projectRoot '.cache\ruff') .
    if ($LASTEXITCODE -ne 0) { throw '格式检查失败。' }
    $testArguments = @(
        '-m', 'pytest',
        '--basetemp', (Join-Path $projectRoot '.cache\pytest'),
        '--junitxml', (Join-Path $projectRoot '.cache\test-results\pytest.xml')
    )
    if ($Qdrant) {
        $testArguments += @('--run-qdrant')
    }
    if ($RestartQdrant) {
        $testArguments += @(
            '--run-qdrant-restart', '--docker-exe', $DockerExe,
            '--qdrant-container-id', $QdrantContainerId, '--docker-context', $DockerContext
        )
    }
    & $pythonPath @testArguments
    if ($LASTEXITCODE -ne 0) { throw 'pytest 检查失败。' }
}
finally {
    Pop-Location
}
