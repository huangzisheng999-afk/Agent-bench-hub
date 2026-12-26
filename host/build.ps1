# Build an x64 WinForms host using the framework compiler included with Windows.
$ErrorActionPreference = 'Stop'
$version = '1.0.3179.45'
$hash = '70bd381c5d67f97a6a80294001cde125ab5b24b6d36098ad901d8e15efd752d0'
$build = Join-Path (Split-Path $PSScriptRoot) 'build'
$package = Join-Path $build 'webview2.nupkg'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $csc)) { throw 'Requires .NET Framework 4.8 on 64-bit Windows.' }
New-Item -ItemType Directory -Path $build -Force | Out-Null
if (!(Test-Path -LiteralPath $package)) {
    $url = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $package
}
if ((Get-FileHash -LiteralPath $package -Algorithm SHA256).Hash -ne $hash) {
    throw 'WebView2 SDK hash mismatch. Verify build/webview2.nupkg before retrying.'
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($package)
try {
    foreach ($entry in @('lib/net462/Microsoft.Web.WebView2.Core.dll',
                          'lib/net462/Microsoft.Web.WebView2.WinForms.dll',
                          'runtimes/win-x64/native/WebView2Loader.dll')) {
        $file = $zip.GetEntry($entry)
        [IO.Compression.ZipFileExtensions]::ExtractToFile($file, (Join-Path $PSScriptRoot $file.Name), $true)
    }
} finally { $zip.Dispose() }
$repoRoot = Split-Path $PSScriptRoot
$iconArgs = @()
foreach ($candidate in @(
    (Join-Path $repoRoot 'app\agent-bench.ico'),
    (Join-Path $repoRoot 'AgentBench.ico'),
    (Join-Path $repoRoot 'installer\AgentBench.ico')
)) {
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        $iconArgs = @("/win32icon:$candidate")
        break
    }
}
Push-Location $PSScriptRoot
try {
    & $csc /nologo /codepage:65001 /target:winexe /platform:x64 /optimize+ @iconArgs /out:BenchWebViewHost.exe /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Web.Extensions.dll /r:Microsoft.Web.WebView2.WinForms.dll /r:Microsoft.Web.WebView2.Core.dll BenchWebViewHost.cs
    if ($LASTEXITCODE -ne 0) { throw 'Host compilation failed.' }
} finally { Pop-Location }
