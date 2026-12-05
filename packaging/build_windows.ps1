<#
  Builds the BEP Assistant installer on Windows (PowerShell, from this folder):
      .\build_windows.ps1                 # Vulkan (GPU) llama.cpp engine, falls back to CPU at runtime
      .\build_windows.ps1 -LlamaFlavor cpu
  Needs: Inno Setup 6 (winget install JRSoftware.InnoSetup) and internet. No Python install needed.
  Output: ..\build\installer\BEP-Assistant-Setup-<version>.exe
#>
param(
    [string]$Version = "",          # default: the version in pyproject.toml
    [string]$PythonVersion = "3.12.10",
    [string]$LlamaTag = "latest",
    [ValidateSet("vulkan", "cpu")] [string]$LlamaFlavor = "vulkan"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$here = $PSScriptRoot
$root = Resolve-Path "$here\.."
$build = Join-Path $root "build"
New-Item -ItemType Directory -Force -Path $build | Out-Null
if (-not $Version) {
    $Version = (Select-String -Path "$root\pyproject.toml" -Pattern '^version\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
}
Write-Host "==> BEP Assistant $Version"

Write-Host "==> Build Python (NuGet) and the signed embeddable runtime (python.org)"
$builder = Join-Path $build "builder-python"
if (-not (Test-Path "$builder\python.exe")) {
    $nupkg = Join-Path $build "python.zip"
    Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/python/$PythonVersion/python.$PythonVersion.nupkg" -OutFile $nupkg
    $tmp = Join-Path $build "builder-extract"; Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    Expand-Archive $nupkg $tmp; Move-Item "$tmp\tools" $builder
}
$py = Join-Path $builder "python.exe"
$embed = Join-Path $build "python-$PythonVersion-embed-amd64.zip"
if (-not (Test-Path $embed)) {
    Invoke-WebRequest "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" -OutFile $embed
}

Write-Host "==> Tests"
& $py -m pip install --disable-pip-version-check -q "$root[dev]"
& $py -m pytest -q -p no:cacheprovider "$root\tests"
if ($LASTEXITCODE) { throw "tests failed" }

Write-Host "==> Runtime"
& $py "$here\build_runtime.py" --embed $embed --out "$build\runtime\python" --app $root
if ($LASTEXITCODE) { throw "runtime build failed" }
$sig = Get-AuthenticodeSignature "$build\runtime\python\pythonw.exe"
Write-Host "    pythonw.exe signature: $($sig.Status) ($($sig.SignerCertificate.Subject))"

Write-Host "==> AI engine (llama.cpp $LlamaTag, $LlamaFlavor)"
$engine = Join-Path $build "engine"
if (-not (Test-Path "$engine\llama-server.exe")) {
    # "latest" = the newest llama.cpp release that ships this Windows build. The regular bNNNN builds
    # are published as pre-releases; version-numbered releases (such as v1.1.1) carry no binaries.
    $headers = @{ "User-Agent" = "app-build" }
    if ($env:GH_TOKEN) { $headers["Authorization"] = "Bearer $env:GH_TOKEN" }   # avoids API rate limits on CI
    $pattern = "bin-win-$LlamaFlavor-x64\.zip$"
    $releases = if ($LlamaTag -eq "latest") {
        Invoke-RestMethod "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30" -Headers $headers
    } else {
        @(Invoke-RestMethod "https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/$LlamaTag" -Headers $headers)
    }
    $rel = $null; $asset = $null
    foreach ($r in $releases) {
        if ($r.draft) { continue }   # llama.cpp marks its regular bNNNN builds as pre-releases
        $a = $r.assets | Where-Object { $_.name -match $pattern } | Select-Object -First 1
        if ($a) { $rel = $r; $asset = $a; break }
    }
    if (-not $asset) { throw "No llama.cpp release with a bin-win-$LlamaFlavor-x64.zip ($LlamaTag)" }
    Write-Host "    llama.cpp $($rel.tag_name): $($asset.name)"
    $zip = Join-Path $build $asset.name
    Invoke-WebRequest $asset.browser_download_url -OutFile $zip
    $tmp = Join-Path $build "engine-extract"; Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    Expand-Archive $zip $tmp
    $srv = Get-ChildItem $tmp -Recurse -Filter "llama-server.exe" | Select-Object -First 1
    New-Item -ItemType Directory -Force -Path $engine | Out-Null
    Get-ChildItem $srv.DirectoryName -File | Where-Object { $_.Extension -eq ".dll" -or $_.Name -eq "llama-server.exe" -or $_.Name -like "LICENSE*" } |
        Copy-Item -Destination $engine
}

Write-Host "==> Smoke test"
& "$build\runtime\python\python.exe" -I -c "import bep_assistant.web, webview, pypdfium2, uvicorn; print('runtime OK')"
if ($LASTEXITCODE) { throw "smoke test failed" }

Write-Host "==> Inno Setup"
$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found (winget install JRSoftware.InnoSetup)" }
& $iscc "/DAppVersion=$Version" "/DPythonDir=$build\runtime\python" "/DEngineDir=$engine" "$here\installer.iss"
if ($LASTEXITCODE) { throw "Inno Setup failed" }
Write-Host "Installer ready: $build\installer\BEP-Assistant-Setup-$Version.exe" -ForegroundColor Green
