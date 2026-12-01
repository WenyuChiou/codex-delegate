param(
    [string]$Prompt = "",
    [string]$Repo = "",
    [string]$Model = "",
    [ValidateSet("read-only", "workspace-write")]
    [string]$Sandbox = "workspace-write",
    [string]$OutputFile = "",
    [string]$LogFile = "",
    [string]$BriefFile = "",
    [bool]$Synchronous = $true,
    # Appended after the original parameters so existing positional calls
    # keep their bindings; -ServiceTier and v0.1.6 flags follow the same rule.
    [string]$Effort = "",
    [string]$ServiceTier = "",
    [switch]$StdinPrompt,
    [string]$Timeout = "0",
    [switch]$StrictExit,
    [switch]$ScopeCheck,
    [string[]]$Allowed = @(),
    [string[]]$Expected = @()
)

# ValidateSet is case-insensitive, while Codex requires canonical values.
$Sandbox = $Sandbox.ToLowerInvariant()

$timeoutSec = 0
if ($null -ne $Timeout -and "$Timeout" -ne "") {
    if ("$Timeout" -notmatch '^\d+\z') {
        [Console]::Error.WriteLine("Error: -Timeout must be a non-negative integer (seconds); got '$Timeout'")
        exit 2
    }
    $timeoutSec = [int]"$Timeout"
}

$Allowed = @($Allowed | Where-Object { $null -ne $_ -and $_ -ne "" })
$Expected = @($Expected | Where-Object { $null -ne $_ -and $_ -ne "" })

# -Effort wins over CODEX_DELEGATE_EFFORT, which lets delegation default to a
# cheaper effort without touching the interactive ~/.codex/config.toml.
# "default" (or neither set) passes no override (parity with run_codex.sh).
# Supported levels vary by model and CLI (Codex answers an unsupported one
# with HTTP 400, reported as status "error"), so only the shape is checked.
if (-not $Effort) { $Effort = "$env:CODEX_DELEGATE_EFFORT" }
$Effort = $Effort.ToLowerInvariant()
if ($Effort -eq "default") { $Effort = "" }
if ($Effort -and $Effort -cnotmatch '^[a-z]+\z') {
    [Console]::Error.WriteLine("Error: -Effort (or CODEX_DELEGATE_EFFORT) must be one word such as low, medium, high or xhigh, or default; got '$Effort'")
    exit 2
}
$effortLabel = if ($Effort) { $Effort } else { "default" }

# -ServiceTier wins over CODEX_DELEGATE_SERVICE_TIER; "default" (or neither
# set) passes no override (parity with run_codex.sh). Only the shape is checked.
if (-not $ServiceTier) { $ServiceTier = "$env:CODEX_DELEGATE_SERVICE_TIER" }
$ServiceTier = $ServiceTier.ToLowerInvariant()
if ($ServiceTier -eq "default") { $ServiceTier = "" }
if ($ServiceTier -and $ServiceTier -cnotmatch '^[a-z]+\z') {
    [Console]::Error.WriteLine("Error: -ServiceTier (or CODEX_DELEGATE_SERVICE_TIER) must be one word such as fast or flex, or default; got '$ServiceTier'")
    exit 2
}
$serviceTierLabel = if ($ServiceTier) { $ServiceTier } else { "default" }

# Default --repo to the caller's working directory.
# Resolved here (not at param default) so it reflects the shell's PWD
# at invocation time, not the script's parse-time location.
if (-not $Repo) { $Repo = (Get-Location).Path }

$ErrorActionPreference = "Continue"

# Brief discipline guard (parity with run_codex.sh):
# Refuse inline -Prompt > 500 chars unless an on-disk brief exists.
# Escape hatch: env var CODEX_DELEGATE_ALLOW_INLINE=1.
if ($env:CODEX_DELEGATE_ALLOW_INLINE -ne "1") {
    if ($BriefFile) {
        if (-not (Test-Path -LiteralPath $BriefFile -PathType Leaf)) {
            $alt = Join-Path $Repo $BriefFile
            if (Test-Path -LiteralPath $alt -PathType Leaf) {
                $BriefFile = $alt
            } else {
                [Console]::Error.WriteLine("codex-delegate: -BriefFile '$BriefFile' does not exist on disk.")
                [Console]::Error.WriteLine("Write the brief first; the wrapper requires it on disk for audit traceability.")
                exit 2
            }
        }
        # -C changes Codex's cwd; keep the validated brief and its derived
        # log location stable across caller-relative and repo-relative paths.
        $BriefFile = (Resolve-Path -LiteralPath $BriefFile).ProviderPath
        if (-not $Prompt) {
            $Prompt = "Read $BriefFile and execute all instructions inside."
        }
        if (-not $LogFile) {
            $briefDir = Split-Path -Parent $BriefFile
            $briefStem = [System.IO.Path]::GetFileNameWithoutExtension($BriefFile)
            $LogFile = Join-Path $briefDir "$briefStem.txt"
        }
    }
    elseif ($Prompt -and $Prompt.Length -gt 500) {
        $match = [regex]::Match($Prompt, '[^\s]*codex_task_[^\s]+\.md')
        if (-not $match.Success) {
            [Console]::Error.WriteLine("codex-delegate: brief must be on disk for audit traceability.")
            [Console]::Error.WriteLine("  Inline prompt is $($Prompt.Length) chars (> 500) and no -BriefFile passed.")
            [Console]::Error.WriteLine("  Write .ai\codex_task_<slug>.md first, then either:")
            [Console]::Error.WriteLine("    pwsh run_codex.ps1 -BriefFile .ai\codex_task_<slug>.md ...")
            [Console]::Error.WriteLine("  or")
            [Console]::Error.WriteLine("    pwsh run_codex.ps1 -Prompt 'Read .ai\codex_task_<slug>.md and execute' ...")
            [Console]::Error.WriteLine("  Escape hatch (one-off shell debugging): set CODEX_DELEGATE_ALLOW_INLINE=1")
            exit 2
        }
        $referencedBrief = $match.Value
        $checkPath = $referencedBrief
        if (-not (Test-Path -LiteralPath $checkPath -PathType Leaf)) {
            $alt = Join-Path $Repo $checkPath
            if (Test-Path -LiteralPath $alt -PathType Leaf) {
                $checkPath = $alt
            }
        }
        if (-not (Test-Path -LiteralPath $checkPath -PathType Leaf)) {
            [Console]::Error.WriteLine("codex-delegate: prompt references '$referencedBrief' but it does not exist on disk.")
            [Console]::Error.WriteLine("Write the brief first; the wrapper requires it on disk for audit traceability.")
            [Console]::Error.WriteLine("Escape hatch (one-off shell debugging): set CODEX_DELEGATE_ALLOW_INLINE=1")
            exit 2
        }
    }
}

if (-not $Prompt) {
    [Console]::Error.WriteLine("Error: -Prompt is required (or pass -BriefFile)")
    exit 1
}

$env:PYTHONIOENCODING = "utf-8"
if (Get-Command chcp -ErrorAction SilentlyContinue) { chcp 65001 | Out-Null }
# UTF-8 console, but BOM-less and set AFTER chcp: chcp re-derives the console
# encodings as BOM-emitting UTF-8, and PS 5.1 writes the InputEncoding /
# $OutputEncoding preamble into a native command's stdin pipe — codex would
# receive stray BOM bytes on its (otherwise closed) stdin.
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

function Write-Utf8NoBom {
    param([string]$Path, [string]$Content)
    [System.IO.File]::WriteAllText($Path, $Content, $utf8NoBom)
}

function Resolve-ResearchHubCommand {
    $custom = $env:RESEARCH_HUB_BIN
    if ($custom) {
        if (Test-Path -LiteralPath $custom -PathType Leaf) {
            if ($custom -match '\.py\z') {
                foreach ($pyName in @("python", "python3")) {
                    $pyCmd = Get-Command $pyName -ErrorAction SilentlyContinue | Select-Object -First 1
                    if ($pyCmd -and $pyCmd.Source) {
                        return @($pyCmd.Source, $custom)
                    }
                }
                return $null
            }
            return @($custom)
        }
        $cmd = Get-Command $custom -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd -and $cmd.Source) {
            return @($cmd.Source)
        }
        if ($custom -match '^(.+?)\s+-m\s+research_hub\s*\z') {
            $pyCandidate = $Matches[1].Trim().Trim('"')
            $pyCmd = Get-Command $pyCandidate -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($pyCmd -and $pyCmd.Source) {
                return @($pyCmd.Source, "-m", "research_hub")
            }
        }
        return $null
    }
    $rhCmd = Get-Command "research-hub" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($rhCmd -and $rhCmd.Source) {
        return @($rhCmd.Source)
    }
    foreach ($pyName in @("python", "python3")) {
        $pyCmd = Get-Command $pyName -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($pyCmd -and $pyCmd.Source) {
            & $pyCmd.Source -c "import research_hub" 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @($pyCmd.Source, "-m", "research_hub")
            }
        }
    }
    return $null
}

$rhParts = @()
$scopeSnapDir = ""
$scopeSnapFile = ""
$baselineCommit = ""
$scopeCheckJson = ""

if ($ScopeCheck) {
    if ($Allowed.Count -eq 0) {
        [Console]::Error.WriteLine("Error: -ScopeCheck requires at least one -Allowed path")
        exit 2
    }
    $rhParts = @(Resolve-ResearchHubCommand)
    if ($rhParts.Count -eq 0 -or -not $rhParts[0]) {
        [Console]::Error.WriteLine("Error: -ScopeCheck requires research-hub CLI (or RESEARCH_HUB_BIN / python -m research_hub)")
        exit 2
    }
    $rhExe = $rhParts[0]
    [string[]]$rhPrefix = if ($rhParts.Count -gt 1) { @($rhParts[1..($rhParts.Count - 1)]) } else { @() }

    $repoFull = try { (Resolve-Path -LiteralPath $Repo).ProviderPath } catch { [System.IO.Path]::GetFullPath($Repo) }
    $tempBase = [System.IO.Path]::GetTempPath()
    $tempFull = try { (Resolve-Path -LiteralPath $tempBase).ProviderPath } catch { [System.IO.Path]::GetFullPath($tempBase) }
    $repoPrefix = $repoFull.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    if ($tempFull.Equals($repoFull, [StringComparison]::OrdinalIgnoreCase) -or $tempFull.StartsWith($repoPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        [Console]::Error.WriteLine("Error: temp directory '$tempFull' is inside -Repo '$repoFull'")
        exit 2
    }
    $scopeSnapDir = Join-Path $tempBase ("codex_scope_" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $scopeSnapDir -Force | Out-Null
    $scopeSnapFile = Join-Path $scopeSnapDir "before_snapshot.json"

    $preOut = & $rhExe @rhPrefix context check-scope --vault $Repo --write-snapshot $scopeSnapFile 2>&1 | Out-String
    $preRc = $LASTEXITCODE
    if ($preRc -ne 0 -or -not (Test-Path -LiteralPath $scopeSnapFile -PathType Leaf)) {
        Remove-Item -LiteralPath $scopeSnapDir -Recurse -Force -ErrorAction SilentlyContinue
        [Console]::Error.WriteLine("Error: pre-run scope snapshot failed for '$Repo' (exit $preRc): $preOut")
        exit 2
    }

    $gitCmd = Get-Command git -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($gitCmd) {
        $headOut = & $gitCmd.Source -C $Repo rev-parse --verify HEAD 2>$null
        if ($LASTEXITCODE -eq 0 -and $headOut) {
            $baselineCommit = "$headOut".Trim()
        }
    }
}

$logPath = if ($LogFile) { $LogFile } else { Join-Path (Join-Path $Repo ".ai") "codex_output.txt" }
$donePath = "$logPath.done"
$errorPath = "$logPath.error"
$fallbackPath = "$logPath.fallback_claude"
$resultPath = "$logPath.result.json"

$aiDir = Join-Path $Repo ".ai"
if (!(Test-Path $aiDir)) { New-Item -ItemType Directory -Path $aiDir -Force | Out-Null }

Remove-Item $logPath -ErrorAction SilentlyContinue
Remove-Item $fallbackPath -ErrorAction SilentlyContinue
Remove-Item $donePath -ErrorAction SilentlyContinue
Remove-Item $errorPath -ErrorAction SilentlyContinue
Remove-Item $resultPath -ErrorAction SilentlyContinue

function Test-QuotaError {
    param([string]$Output, [int]$ExitCode)

    if ($ExitCode -eq 429) { return $true }
    # A successful run is never a quota failure: without this gate, a
    # legitimate exit-0 transcript that merely mentions a quota-like
    # phrase (e.g. building a "purchase more credits" store page) would
    # be reclassified as fallback and its good diff discarded.
    if ($ExitCode -eq 0) { return $false }
    $patterns = @(
        "quota exceeded", "rate limit", "rate_limit", "quota_exceeded",
        "insufficient_quota", "too many requests", "RateLimitError",
        "exceeded your current quota",
        # codex-cli 0.144.x wording (observed live 2026-07-21): keep these
        # SPECIFIC - a match turns a hard error into fallback, so a loose
        # pattern would mislabel real failures as quota and send the
        # operator waiting on a reset instead of debugging.
        "hit your usage limit", "purchase more credits"
    )
    foreach ($pattern in $patterns) {
        if ($Output -ilike "*$pattern*") { return $true }
    }
    # Bare 429 also occurs in source line numbers and unrelated task output.
    if ($Output -imatch '(?<![a-z0-9_])(HTTP(?:/[0-9.]+)?[\s:=-]*429|status(?:[\s_-]*code)?[\s:=-]*429)(?![0-9])') { return $true }
    return $false
}

function Write-ResultJson {
    param(
        [string]$Status,
        [string]$ModelUsed,
        [string]$Summary,
        [string[]]$FilesChanged = @(),
        [string]$ScopeCheckJson = ""
    )

    # Assemble JSON by hand. Windows PowerShell 5.1 `ConvertTo-Json` renders an
    # empty `@()` hashtable property as `null`, not `[]`, which would break the
    # array contract for files_changed / risks / tests_run. Each scalar is
    # escaped by running `ConvertTo-Json` on the single value. This mirrors the
    # hand-built JSON in run_codex.sh, keeping the two wrappers byte-compatible.
    function ConvertTo-JsonScalar($value) {
        if ($null -eq $value) { $value = "" }
        return ([string]$value | ConvertTo-Json -Compress)
    }

    $filesArr =
        if ($FilesChanged -and @($FilesChanged).Count -gt 0) {
            "[" + ((@($FilesChanged) | ForEach-Object { ConvertTo-JsonScalar $_ }) -join ",") + "]"
        } else { "[]" }

    $timestamp = [DateTime]::UtcNow.ToString("o")
    $lines = @(
        "{",
        ('  "status": ' + (ConvertTo-JsonScalar $Status) + ","),
        '  "delegate": "codex",',
        ('  "model": ' + (ConvertTo-JsonScalar $ModelUsed) + ","),
        ('  "reasoning_effort": ' + (ConvertTo-JsonScalar $effortLabel) + ","),
        ('  "service_tier": ' + (ConvertTo-JsonScalar $serviceTierLabel) + ","),
        ('  "log_file": ' + (ConvertTo-JsonScalar $logPath) + ","),
        ('  "output_file": ' + (ConvertTo-JsonScalar $OutputFile) + ","),
        ('  "summary": ' + (ConvertTo-JsonScalar $Summary) + ","),
        '  "risks": [],',
        ('  "files_changed": ' + $filesArr + ","),
        '  "tests_run": [],'
    )
    if ($ScopeCheckJson) {
        $lines += ('  "scope_check": ' + $ScopeCheckJson + ",")
    }
    $lines += ('  "timestamp_utc": ' + (ConvertTo-JsonScalar $timestamp))
    $lines += "}"
    $json = ($lines -join "`n")

    Write-Utf8NoBom -Path $resultPath -Content $json
}

function Invoke-GitProcess {
    param([string]$GitExe, [string]$WorkingDir, [string]$GitArgs)
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $GitExe
    $startInfo.Arguments = $GitArgs
    $startInfo.WorkingDirectory = $WorkingDir
    $startInfo.UseShellExecute = $false
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardOutputEncoding = $utf8NoBom
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    [void]$process.Start()
    $outTask = $process.StandardOutput.ReadToEndAsync()
    $errTask = $process.StandardError.ReadToEndAsync()
    $process.WaitForExit()
    [void][System.Threading.Tasks.Task]::WaitAll(@($outTask, $errTask))
    $code = $process.ExitCode
    $process.Dispose()
    return @{ Code = $code; Stdout = $outTask.Result }
}

# Snapshot dirty paths plus their content identity. Use raw NUL-delimited
# output so quoting, whitespace, and rename arrows cannot corrupt path names.
# Resolve --show-toplevel so --repo <subdir> joins porcelain paths accurately.
function Get-GitStatusSnapshot {
    param([string]$Path)
    $snapshot = New-Object 'System.Collections.Generic.Dictionary[string,string]' -ArgumentList ([StringComparer]::Ordinal)
    $gitCommand = Get-Command git -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $gitCommand) { return $snapshot }
    try {
        $topRes = Invoke-GitProcess -GitExe $gitCommand.Source -WorkingDir $Path -GitArgs "rev-parse --show-toplevel"
        if ($topRes.Code -ne 0) { return $snapshot }
        $toplevel = if ($topRes.Stdout) { $topRes.Stdout.Trim("`r", "`n") } else { $Path }
        if (-not $toplevel) { $toplevel = $Path }

        $res = Invoke-GitProcess -GitExe $gitCommand.Source -WorkingDir $Path -GitArgs "status --porcelain=v1 -z --untracked-files=all"
        if ($res.Code -ne 0) { return $snapshot }
        $raw = $res.Stdout
        $records = $raw.Split([char]0)
        for ($i = 0; $i -lt $records.Length; $i++) {
            $record = $records[$i]
            if ($record.Length -lt 4) { continue }
            $status = $record.Substring(0, 2)
            $relative = $record.Substring(3)
            if ($status -match '[RC]') {
                $i++
                if ($status -match 'R' -and $i -lt $records.Length) { $snapshot[$records[$i]] = "$status|renamed-source" }
            }
            $fullPath = Join-Path $toplevel $relative
            $identity = "missing"
            try {
                $item = Get-Item -LiteralPath $fullPath -Force -ErrorAction Stop
                if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                    $identity = "link:" + ($item.Target -join ";")
                } elseif ($item.PSIsContainer) {
                    $identity = "directory"
                } else {
                    $identity = "sha256:" + (Get-FileHash -LiteralPath $fullPath -Algorithm SHA256 -ErrorAction Stop).Hash
                }
            } catch {
                if (Test-Path -LiteralPath $fullPath) { $identity = "unreadable" }
            }
            $snapshot[$relative] = "$status|$identity"
        }
    } catch { return @{} }
    return $snapshot
}

# Compare both directions, including dirty files restored to a clean state.
function Get-FilesChanged {
    param([System.Collections.IDictionary]$Before = @{}, [System.Collections.IDictionary]$After = @{})
    $paths = New-Object 'System.Collections.Generic.HashSet[string]' -ArgumentList ([StringComparer]::Ordinal)
    foreach ($relative in @($Before.Keys) + @($After.Keys)) {
        if ($Before[$relative] -cne $After[$relative]) { [void]$paths.Add($relative) }
    }
    [string[]]$ordered = @($paths)
    [Array]::Sort($ordered, [StringComparer]::Ordinal)
    return $ordered
}

function Format-ProcessArgument {
    param([string]$Arg)
    if ($null -eq $Arg -or $Arg -eq "") { return '""' }
    if ($Arg -notmatch '[\s"\\]') { return $Arg }
    $escaped = $Arg -replace '(\\*)"', '$1$1\"'
    $escaped = $escaped -replace '(\\+)$', '$1$1'
    if ($escaped -match '[\s"]') {
        return '"' + $escaped + '"'
    }
    return $Arg
}

function Stop-ProcessTree {
    param([System.Diagnostics.Process]$Process)
    if ($env:OS -eq "Windows_NT" -or $PSVersionTable.PSVersion.Major -lt 6 -or $IsWindows) {
        & taskkill /T /F /PID $Process.Id 2>&1 | Out-Null
    } else {
        try { $Process.Kill($true) } catch {}
    }
    try { [void]$Process.WaitForExit(2000) } catch {}
}

function Invoke-PostScopeCheck {
    if (-not $ScopeCheck) {
        return @{ Enabled = $false; ExitCode = 0; Output = ""; Json = "" }
    }
    $rhExe = $rhParts[0]
    [string[]]$rhPrefix = if ($rhParts.Count -gt 1) { @($rhParts[1..($rhParts.Count - 1)]) } else { @() }
    [string[]]$scopeArgs = @($rhPrefix) + @("context", "check-scope", "--vault", $Repo, "--before-snapshot", $scopeSnapFile)
    if ($baselineCommit) {
        $scopeArgs += @("--baseline-commit", $baselineCommit)
    }
    $scopeArgs += @("--allowed") + @($Allowed)
    if ($Expected.Count -gt 0) {
        $scopeArgs += @("--expected") + @($Expected)
    }
    $scopeArgs += @("--no-compile")
    $scOut = & $rhExe @scopeArgs 2>&1 | Out-String
    $scRc = $LASTEXITCODE
    $scJson = if ($scRc -eq 0) { '{"passed":true,"exit_code":0}' } else { "{`"passed`":false,`"exit_code`":$scRc}" }
    return @{ Enabled = $true; ExitCode = $scRc; Output = $scOut; Json = $scJson }
}

$promptFile = Join-Path ([System.IO.Path]::GetTempPath()) "codex_prompt_$(Get-Random).txt"
Write-Utf8NoBom -Path $promptFile -Content $Prompt
$safePrompt = [System.IO.File]::ReadAllText($promptFile, $utf8NoBom)
Remove-Item $promptFile -ErrorAction SilentlyContinue

$codexArgs = @("exec", "--sandbox", $Sandbox, "-C", $Repo)
# Empty -Model = no -m flag, so codex uses its own configured default model.
if ($Model) { $codexArgs += @("-m", $Model) }
if ($Effort) { $codexArgs += @("-c", "model_reasoning_effort=$Effort") }
if ($ServiceTier) { $codexArgs += @("-c", "service_tier=`"$ServiceTier`"") }
$modelLabel = if ($Model) { "codex/$Model" } else { "codex/default" }
if ($OutputFile) { $codexArgs += @("-o", $OutputFile) }
if ($StdinPrompt) {
    $codexArgs += "-"
} else {
    $codexArgs += $safePrompt
}

$codexBin = if ($env:CODEX_PATH) { $env:CODEX_PATH } else { "codex" }
$launchExe = $codexBin
[string[]]$launchPrefix = @()
$codexCmd = Get-Command $codexBin -ErrorAction SilentlyContinue | Select-Object -First 1
if ($codexCmd -and $codexCmd.Source) {
    $shimDir = Split-Path -Parent $codexCmd.Source
    if ($shimDir) {
        $codexJs = Join-Path $shimDir "node_modules/@openai/codex/bin/codex.js"
        if (Test-Path -LiteralPath $codexJs -PathType Leaf) {
            $nodeExe = $null
            foreach ($localName in @("node.exe", "node")) {
                $localNode = Join-Path $shimDir $localName
                if (Test-Path -LiteralPath $localNode -PathType Leaf) {
                    $nodeExe = $localNode
                    break
                }
            }
            if (-not $nodeExe) {
                $nodeCmd = Get-Command "node" -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($nodeCmd -and $nodeCmd.Source) {
                    $nodeExe = $nodeCmd.Source
                }
            }
            if ($nodeExe) {
                $launchExe = $nodeExe
                $launchPrefix = @($codexJs)
            }
        }
    }
}

[string[]]$launchArgs = @($launchPrefix) + @($codexArgs)

# Snapshot the repo before the run so files_changed observes its path/content
# delta, including concurrent writers. Captured before Codex; log / sentinel /
# result files are written after the after-snapshot, so they never leak in.
$changedBefore = Get-GitStatusSnapshot -Path $Repo
$filesChanged = @()

try {
    $timedOut = $false
    $output = ""
    $exitCode = 0

    if (-not $StdinPrompt -and $timeoutSec -le 0) {
        # $null pipe gives codex a closed stdin (PowerShell has no </dev/null):
        # codex exec blocks forever reading an inherited open stdin (issue #20919).
        $output = $null | & $launchExe @launchArgs 2>&1 | Out-String
        $exitCode = $LASTEXITCODE
    } else {
        $procExe = $launchExe
        $procArgs = @($launchArgs)
        if ($launchPrefix.Count -eq 0 -and $codexCmd -and $codexCmd.Source) {
            $procExe = $codexCmd.Source
        }
        if ($procExe -match '\.ps1\z') {
            $psHost = (Get-Process -Id $PID).Path
            $procArgs = @("-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $procExe) + $procArgs
            $procExe = $psHost
        }

        $startInfo = New-Object System.Diagnostics.ProcessStartInfo
        $startInfo.FileName = $procExe
        $startInfo.UseShellExecute = $false
        $startInfo.RedirectStandardInput = $true
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true
        $startInfo.StandardOutputEncoding = $utf8NoBom
        $startInfo.StandardErrorEncoding = $utf8NoBom
        if ($startInfo.PSObject.Properties['ArgumentList']) {
            foreach ($arg in $procArgs) {
                [void]$startInfo.ArgumentList.Add([string]$arg)
            }
        } else {
            $startInfo.Arguments = ($procArgs | ForEach-Object { Format-ProcessArgument $_ }) -join " "
        }

        $process = New-Object System.Diagnostics.Process
        $process.StartInfo = $startInfo
        [void]$process.Start()

        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $timeoutMs = $timeoutSec * 1000
        $outTask = $process.StandardOutput.ReadToEndAsync()
        $errTask = $process.StandardError.ReadToEndAsync()

        if ($StdinPrompt) {
            $promptBytes = $utf8NoBom.GetBytes($Prompt)
            $stdinTask = $null
            if ($promptBytes.Length -gt 0) {
                $stdinTask = $process.StandardInput.BaseStream.WriteAsync($promptBytes, 0, $promptBytes.Length)
            }
            if ($null -ne $stdinTask) {
                if ($timeoutSec -gt 0) {
                    $remStdin = [Math]::Max(0, $timeoutMs - [int]$sw.ElapsedMilliseconds)
                    $stdinDone = $false
                    try {
                        $stdinDone = $stdinTask.Wait($remStdin)
                    } catch {
                        # Child may close stdin early; WaitForExit observes its real status.
                        $stdinDone = $true
                    }
                    if (-not $stdinDone) {
                        $timedOut = $true
                        Stop-ProcessTree -Process $process
                    }
                } else {
                    try { $stdinTask.Wait() } catch {}
                }
            }
            if (-not $timedOut) {
                try {
                    $process.StandardInput.BaseStream.Flush()
                    $process.StandardInput.BaseStream.Close()
                } catch {}
            }
        } else {
            try { $process.StandardInput.BaseStream.Close() } catch {}
        }

        if (-not $timedOut) {
            if ($timeoutSec -gt 0) {
                $remWait = [Math]::Max(0, $timeoutMs - [int]$sw.ElapsedMilliseconds)
                if ($remWait -le 0 -or -not $process.WaitForExit($remWait)) {
                    $timedOut = $true
                    Stop-ProcessTree -Process $process
                }
            } else {
                $process.WaitForExit()
            }
        }

        [void][System.Threading.Tasks.Task]::WaitAll(@($outTask, $errTask), 2000)
        $outStr = if ($outTask.IsCompleted) { $outTask.Result } else { "" }
        $errStr = if ($errTask.IsCompleted) { $errTask.Result } else { "" }
        $output = if ($outStr -and $errStr) { "$outStr`n$errStr" } elseif ($errStr) { $errStr } else { $outStr }
        $exitCode = if ($timedOut) { 124 } else { $process.ExitCode }
        $process.Dispose()
    }

    $changedAfter = Get-GitStatusSnapshot -Path $Repo
    $filesChanged = @(Get-FilesChanged -Before $changedBefore -After $changedAfter)
    $scopeResult = Invoke-PostScopeCheck
    $scopeCheckJson = $scopeResult.Json

    if ($timedOut) {
        [Console]::Error.WriteLine("Codex timed out after ${timeoutSec}s")
        $errText = if ($output) { "Timed out after ${timeoutSec}s`n$output" } else { "Timed out after ${timeoutSec}s" }
        Write-Utf8NoBom -Path $logPath -Content "[CODEX ERROR at $(Get-Date -Format o)]`n$errText"
        Write-Utf8NoBom -Path $errorPath -Content $errText
        Write-ResultJson -Status "error" -ModelUsed $modelLabel -Summary "Codex timed out after ${timeoutSec}s." -FilesChanged $filesChanged -ScopeCheckJson $scopeCheckJson
        exit 124
    }

    if (Test-QuotaError -Output $output -ExitCode $exitCode) {
        Write-Warning "Codex quota/rate-limit exceeded; creating .fallback_claude sentinel for Claude to handle"
        Write-Utf8NoBom -Path $logPath -Content "[CODEX QUOTA EXCEEDED at $(Get-Date -Format o)]`n$output"
        Write-Utf8NoBom -Path $errorPath -Content "ALL_QUOTA_EXCEEDED|$(Get-Date -Format o)"
        Write-Utf8NoBom -Path $fallbackPath -Content "FALLBACK_TO_CLAUDE|$(Get-Date -Format o)"
        Write-Utf8NoBom -Path $donePath -Content "FALLBACK|$(Get-Date -Format o)"
        Write-ResultJson -Status "fallback" -ModelUsed $modelLabel -Summary "Codex quota exceeded; Claude must take over." -FilesChanged $filesChanged -ScopeCheckJson $scopeCheckJson
        if ($StrictExit) { exit 4 }
        exit 0
    }

    if ($exitCode -ne 0) {
        Write-Utf8NoBom -Path $logPath -Content "[CODEX ERROR at $(Get-Date -Format o)]`n$output"
        Write-Utf8NoBom -Path $errorPath -Content $output
        Write-ResultJson -Status "error" -ModelUsed $modelLabel -Summary "Codex exited with a hard failure." -FilesChanged $filesChanged -ScopeCheckJson $scopeCheckJson
        exit 1
    }

    if ($ScopeCheck -and $scopeResult.ExitCode -ne 0) {
        [Console]::Error.WriteLine("Post-run scope check failed (exit $($scopeResult.ExitCode))")
        $scErr = "SCOPE_CHECK_FAILED|exit=$($scopeResult.ExitCode)`n$($scopeResult.Output)"
        $scLog = "[CODEX ERROR at $(Get-Date -Format o)]`n$output`n[SCOPE CHECK FAILED (exit $($scopeResult.ExitCode))]`n$($scopeResult.Output)"
        Write-Utf8NoBom -Path $logPath -Content $scLog
        Write-Utf8NoBom -Path $errorPath -Content $scErr
        Remove-Item $donePath -ErrorAction SilentlyContinue
        Write-ResultJson -Status "error" -ModelUsed $modelLabel -Summary "Codex completed, but post-run scope check failed (exit $($scopeResult.ExitCode))." -FilesChanged $filesChanged -ScopeCheckJson $scopeCheckJson
        exit 3
    }

    Write-Utf8NoBom -Path $logPath -Content "[MODEL_USED: $modelLabel]`n$output"
    Write-Utf8NoBom -Path $donePath -Content "DONE|$modelLabel|$(Get-Date -Format o)"
    Write-ResultJson -Status "success" -ModelUsed $modelLabel -Summary "Codex completed successfully. Claude must still review diff and run verification." -FilesChanged $filesChanged -ScopeCheckJson $scopeCheckJson
}
catch {
    $errMsg = $_.Exception.Message

    # Best-effort after-snapshot: a PowerShell-level exception may still have
    # left Codex edits on disk, so re-derive files_changed here too (the bash
    # wrapper's error path populates it for parity).
    $changedAfter = Get-GitStatusSnapshot -Path $Repo
    $filesChanged = @(Get-FilesChanged -Before $changedBefore -After $changedAfter)
    if (-not $scopeCheckJson -and $ScopeCheck) {
        try {
            $scopeResult = Invoke-PostScopeCheck
            $scopeCheckJson = $scopeResult.Json
        } catch {}
    }

    # -ExitCode 1: an exception IS a failure; the pre-gate dummy 0 would
    # now (correctly) suppress quota classification on success paths.
    if (Test-QuotaError -Output $errMsg -ExitCode 1) {
        Write-Utf8NoBom -Path $logPath -Content "[CODEX QUOTA EXCEPTION at $(Get-Date -Format o)]`n$errMsg"
        Write-Utf8NoBom -Path $errorPath -Content "ALL_QUOTA_EXCEEDED|$(Get-Date -Format o)"
        Write-Utf8NoBom -Path $fallbackPath -Content "FALLBACK_TO_CLAUDE|$(Get-Date -Format o)"
        Write-Utf8NoBom -Path $donePath -Content "FALLBACK|$(Get-Date -Format o)"
        Write-ResultJson -Status "fallback" -ModelUsed $modelLabel -Summary "Codex quota exception triggered fallback to Claude." -FilesChanged $filesChanged -ScopeCheckJson $scopeCheckJson
        if ($StrictExit) { exit 4 }
        exit 0
    }

    Write-Utf8NoBom -Path $logPath -Content "[CODEX ERROR at $(Get-Date -Format o)]`n$errMsg"
    Write-Utf8NoBom -Path $errorPath -Content $errMsg
    Write-ResultJson -Status "error" -ModelUsed $modelLabel -Summary "Codex exited with a hard failure." -FilesChanged $filesChanged -ScopeCheckJson $scopeCheckJson
    exit 1
}
finally {
    if ($scopeSnapDir -and (Test-Path -LiteralPath $scopeSnapDir)) {
        Remove-Item -LiteralPath $scopeSnapDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
