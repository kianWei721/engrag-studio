# 仅使用本项目临时文件与合成对象，不运行Docker、Python或uv子进程。
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'tool-paths.ps1')

$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$scratchRoot = Join-Path $projectRoot ".cache/test-results/p1-baseline/tool-paths-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Path $scratchRoot | Out-Null
$results = [Collections.Generic.List[object]]::new()
$originalPath = [Environment]::GetEnvironmentVariable('PATH', 'Process')
$savedEnvironment = @{}
foreach ($name in @('ENGRAG_DOCKER_EXE', 'ENGRAG_PYTHON_EXE', 'ENGRAG_UV_EXE')) {
    $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

function New-SyntheticExecutable {
    param([string]$RelativePath)
    $path = Join-Path $scratchRoot $RelativePath
    $parentPath = Split-Path -Parent $path
    if (-not (Test-Path -LiteralPath $parentPath)) {
        New-Item -ItemType Directory -Path $parentPath -Force | Out-Null
    }
    # 空文件只用于路径存在性检查，从不执行。
    [IO.File]::WriteAllBytes($path, [byte[]]@())
    return [IO.Path]::GetFullPath($path)
}

function Assert-Equal {
    param($Actual, $Expected)
    if ($Actual -cne $Expected) { throw '合成测试结果与预期不一致。' }
}

function Assert-Throws {
    param([scriptblock]$Action)
    $rejected = $false
    try { & $Action | Out-Null } catch { $rejected = $true }
    if (-not $rejected) { throw '非法输入未被拒绝。' }
}

function Test-Case {
    param([string]$Name, [scriptblock]$Action)
    & $Action
    Assert-Equal ([Environment]::GetEnvironmentVariable('PATH', 'Process')) $originalPath
    $results.Add([pscustomobject]@{name=$Name;status='passed'})
}

$script:fakeDockerCommandPath = New-SyntheticExecutable 'command/docker.exe'
$script:fakeCommandCalls = 0
# 只替换当前测试脚本作用域的命令元数据查询，不修改PATH或应用配置。
function Get-Command {
    [CmdletBinding()]
    param([string]$Name, [string]$CommandType)
    if ($Name -ne 'docker.exe' -or $CommandType -ne 'Application') {
        throw '合成测试不允许查询其他命令。'
    }
    $script:fakeCommandCalls++
    [pscustomobject]@{Source=$script:fakeDockerCommandPath}
}

$explicitDocker = New-SyntheticExecutable 'explicit/docker.exe'
$environmentDocker = New-SyntheticExecutable 'environment/docker.exe'
$projectPython = New-SyntheticExecutable 'backend/.venv/Scripts/python.exe'
$projectUv = New-SyntheticExecutable '.tools/uv/uv.exe'
$explicitPython = New-SyntheticExecutable 'explicit/python.exe'
$environmentPython = New-SyntheticExecutable 'environment/python.exe'
$explicitUv = New-SyntheticExecutable 'explicit/uv.exe'
$environmentUv = New-SyntheticExecutable 'environment/uv.exe'

try {
    Test-Case 'Docker显式参数优先于进程变量与命令' {
        [Environment]::SetEnvironmentVariable('ENGRAG_DOCKER_EXE', $environmentDocker, 'Process')
        $script:fakeCommandCalls = 0
        Assert-Equal (Resolve-ProjectDocker -DockerExe $explicitDocker) $explicitDocker
        Assert-Equal $script:fakeCommandCalls 0
    }
    Test-Case 'Docker进程变量优先于命令' {
        $script:fakeCommandCalls = 0
        Assert-Equal (Resolve-ProjectDocker) $environmentDocker
        Assert-Equal $script:fakeCommandCalls 0
    }
    Test-Case 'Docker未提供路径时使用命令元数据' {
        [Environment]::SetEnvironmentVariable('ENGRAG_DOCKER_EXE', $null, 'Process')
        $script:fakeCommandCalls = 0
        Assert-Equal (Resolve-ProjectDocker) $script:fakeDockerCommandPath
        Assert-Equal $script:fakeCommandCalls 1
    }
    Test-Case 'Docker非法相对路径不回退到有效变量' {
        [Environment]::SetEnvironmentVariable('ENGRAG_DOCKER_EXE', $environmentDocker, 'Process')
        Assert-Throws { Resolve-ProjectDocker -DockerExe 'relative/docker.exe' }
    }
    Test-Case 'Docker缺失文件不静默回退' {
        Assert-Throws { Resolve-ProjectDocker -DockerExe (Join-Path $scratchRoot 'missing.exe') }
        [Environment]::SetEnvironmentVariable('ENGRAG_DOCKER_EXE', 'relative.exe', 'Process')
        Assert-Throws { Resolve-ProjectDocker }
    }
    Test-Case 'Python默认使用项目虚拟环境' {
        [Environment]::SetEnvironmentVariable('ENGRAG_PYTHON_EXE', $null, 'Process')
        Assert-Equal (Resolve-ProjectPython -RootPath $scratchRoot) $projectPython
    }
    Test-Case 'Python进程变量与显式参数分别覆盖默认' {
        [Environment]::SetEnvironmentVariable('ENGRAG_PYTHON_EXE', $environmentPython, 'Process')
        Assert-Equal (Resolve-ProjectPython -RootPath $scratchRoot) $environmentPython
        Assert-Equal (Resolve-ProjectPython -PythonExe $explicitPython -RootPath $scratchRoot) $explicitPython
    }
    Test-Case 'Python非法相对路径及缺失路径均拒绝' {
        Assert-Throws { Resolve-ProjectPython -PythonExe 'relative.exe' -RootPath $scratchRoot }
        Assert-Throws { Resolve-ProjectPython -PythonExe (Join-Path $scratchRoot 'missing.exe') -RootPath $scratchRoot }
    }
    Test-Case 'uv默认使用项目工具目录' {
        [Environment]::SetEnvironmentVariable('ENGRAG_UV_EXE', $null, 'Process')
        Assert-Equal (Resolve-ProjectUv -RootPath $scratchRoot) $projectUv
    }
    Test-Case 'uv进程变量与显式参数分别覆盖默认' {
        [Environment]::SetEnvironmentVariable('ENGRAG_UV_EXE', $environmentUv, 'Process')
        Assert-Equal (Resolve-ProjectUv -RootPath $scratchRoot) $environmentUv
        Assert-Equal (Resolve-ProjectUv -UvExe $explicitUv -RootPath $scratchRoot) $explicitUv
    }
    Test-Case 'uv缺失的项目工具不得触发全局安装' {
        [Environment]::SetEnvironmentVariable('ENGRAG_UV_EXE', $null, 'Process')
        Assert-Throws { Resolve-ProjectUv -RootPath (Join-Path $scratchRoot 'other-project') }
        Assert-Throws { Resolve-ProjectUv -UvExe 'relative.exe' -RootPath $scratchRoot }
    }

    # 真正经过项目环境初始化入口，不能只测底层解析函数后声称bootstrap优先级正确。
    foreach ($invalidUv in @('relative/missing-uv.exe', (Join-Path $scratchRoot 'missing-uv.exe'))) {
        Test-Case "项目环境入口显式uv覆盖无效进程变量：$invalidUv" {
            [Environment]::SetEnvironmentVariable('ENGRAG_UV_EXE', $invalidUv, 'Process')
            # 该入口只初始化路径并定义Invoke-ProjectUv，此处绝不调用后者。
            . (Join-Path $PSScriptRoot 'project-env.ps1') -UvExe $explicitUv
            Assert-Equal $ProjectUv $explicitUv
        }
        Test-Case "项目环境入口没有显式uv时拒绝无效进程变量：$invalidUv" {
            [Environment]::SetEnvironmentVariable('ENGRAG_UV_EXE', $invalidUv, 'Process')
            Assert-Throws { . (Join-Path $PSScriptRoot 'project-env.ps1') }
        }
    }
    Test-Case 'bootstrap初始化语句实际传递显式UvExe且不执行其余脚本' {
        $parseTokens = $null
        $parseErrors = $null
        $bootstrapAst = [Management.Automation.Language.Parser]::ParseFile(
            (Join-Path $PSScriptRoot 'bootstrap.ps1'), [ref]$parseTokens, [ref]$parseErrors
        )
        Assert-Equal @($parseErrors).Count 0
        $initializers = @($bootstrapAst.FindAll({
            param($node)
            $node -is [Management.Automation.Language.CommandAst] -and
            $node.InvocationOperator -eq [Management.Automation.Language.TokenKind]::Dot -and
            $node.Extent.Text.Contains("'project-env.ps1'")
        }, $true))
        Assert-Equal $initializers.Count 1
        $initializer = $initializers[0]
        $elements = $initializer.CommandElements
        Assert-Equal $elements.Count 3
        Assert-Equal ($elements[1] -is [Management.Automation.Language.CommandParameterAst]) $true
        Assert-Equal $elements[1].ParameterName 'UvExe'
        Assert-Equal ($elements[2] -is [Management.Automation.Language.VariableExpressionAst]) $true
        Assert-Equal $elements[2].VariablePath.UserPath 'UvExe'
        # 只允许已检查的单条初始化语句，禁止执行bootstrap中的下载、安装或命令调用。
        Assert-Equal $elements[0].Extent.Text "(Join-Path `$PSScriptRoot 'project-env.ps1')"
        Assert-Equal $initializer.Extent.Text ". (Join-Path `$PSScriptRoot 'project-env.ps1') -UvExe `$UvExe"
        [Environment]::SetEnvironmentVariable('ENGRAG_UV_EXE', 'relative/invalid-uv.exe', 'Process')
        # 使用真实脚本文件上下文提供PSScriptRoot，不改写自动变量，也不执行完整bootstrap。
        $entryDirectory = Join-Path $scratchRoot 'bootstrap-initializer/scripts'
        New-Item -ItemType Directory -Path $entryDirectory | Out-Null
        foreach ($initializationFile in @('project-env.ps1', 'tool-paths.ps1')) {
            [IO.File]::Copy(
                (Join-Path $PSScriptRoot $initializationFile),
                (Join-Path $entryDirectory $initializationFile), $false
            )
        }
        $entryScript = Join-Path $entryDirectory 'initializer-only.ps1'
        $entrySource = "param([string]`$UvExe)`n" + $initializer.Extent.Text + "`n`$ProjectUv`n"
        [IO.File]::WriteAllText($entryScript, $entrySource, [Text.UTF8Encoding]::new($false))
        $resolvedEntryUv = & $entryScript -UvExe $explicitUv
        Assert-Equal $resolvedEntryUv $explicitUv
    }

    $tag = 'qdrant/qdrant:v1.20.0'
    $digest = 'sha256:9bfc89f9914fc14876a88c05270685921a55b8877b254a98bcc1cc2f0a424cd2'
    $imageId = 'sha256:' + ('a' * 64)
    foreach ($reference in @($tag, "$tag@$digest")) {
        Test-Case "Qdrant批准引用加实际digest核对：$reference" {
            $container = [pscustomobject]@{Config=[pscustomobject]@{Image=$reference};Image=$imageId}
            Assert-ProjectQdrantImage -Container $container -InspectImage {
                param($requestedId)
                Assert-Equal $requestedId $imageId
                [pscustomobject]@{Id=$imageId;RepoDigests=@("qdrant/qdrant@$digest")}
            }
        }
    }
    Test-Case 'Qdrant正确标签加错误RepoDigest仍拒绝' {
        $container = [pscustomobject]@{Config=[pscustomobject]@{Image=$tag};Image=$imageId}
        Assert-Throws {
            Assert-ProjectQdrantImage -Container $container -InspectImage {
                [pscustomobject]@{Id=$imageId;RepoDigests=@('qdrant/qdrant@sha256:' + ('0' * 64))}
            }
        }
    }
    Test-Case 'Qdrant错误镜像ID拒绝' {
        $container = [pscustomobject]@{Config=[pscustomobject]@{Image=$tag};Image=$imageId}
        Assert-Throws {
            Assert-ProjectQdrantImage -Container $container -InspectImage {
                [pscustomobject]@{Id=('sha256:' + ('b' * 64));RepoDigests=@("qdrant/qdrant@$digest")}
            }
        }
    }
    Test-Case 'Qdrant非批准标签在image inspect前拒绝' {
        $container = [pscustomobject]@{Config=[pscustomobject]@{Image='qdrant/qdrant:latest'};Image=$imageId}
        $script:unexpectedImageInspect = $false
        Assert-Throws {
            Assert-ProjectQdrantImage -Container $container -InspectImage {
                $script:unexpectedImageInspect = $true
                [pscustomobject]@{Id=$imageId;RepoDigests=@("qdrant/qdrant@$digest")}
            }
        }
        Assert-Equal $script:unexpectedImageInspect $false
    }
} finally {
    foreach ($entry in $savedEnvironment.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value, 'Process')
    }
}

$report = [ordered]@{kind='synthetic_only_no_executable_invocations';passed=$results.Count;cases=$results}
$report | ConvertTo-Json -Depth 6 | Set-Content -Encoding utf8 (Join-Path $scratchRoot 'report.json')
$report | ConvertTo-Json -Depth 6
