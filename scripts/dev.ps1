param([string]$PythonExe)

$ErrorActionPreference = 'Stop'
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$pythonPath = Resolve-ProjectPython -PythonExe $PythonExe -RootPath $projectRoot
$arguments = @('-m', 'uvicorn', 'engrag.main:create_app', '--factory', '--host', '127.0.0.1', '--port', '8000', '--workers', '1')
$envFile = Join-Path $projectRoot '.env'
if (Test-Path -LiteralPath $envFile) {
    $arguments += @('--env-file', $envFile)
}
& $pythonPath @arguments
if ($LASTEXITCODE -ne 0) {
    throw "开发服务退出，退出码：$LASTEXITCODE"
}
