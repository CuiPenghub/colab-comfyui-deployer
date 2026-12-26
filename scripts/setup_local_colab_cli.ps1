param(
    [string]$VenvDir = $(if ($env:COLAB_CLI_VENV) { $env:COLAB_CLI_VENV } else { Join-Path $env:USERPROFILE ".local\share\google-colab-cli" }),
    [string]$BinDir = $(if ($env:COLAB_CLI_BIN_DIR) { $env:COLAB_CLI_BIN_DIR } else { Join-Path $env:USERPROFILE ".local\bin" }),
    [switch]$Help
)

$ErrorActionPreference = "Stop"
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

if ($Help) {
    Write-Output @"
Usage: setup_local_colab_cli.ps1 [OPTIONS]

Options:
  -VenvDir <path>   Virtual environment directory (default: %USERPROFILE%\.local\share\google-colab-cli)
  -BinDir <path>    Shim output directory (default: %USERPROFILE%\.local\bin)
  -Help             Show this help message
"@
    exit 0
}

function Invoke-NativeChecked {
    param(
        [string]$Exe,
        [string[]]$ArgList
    )
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @ArgList
        return $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prev
    }
}

function Find-NativePython {
    $candidates = @()

    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $candidates += ,@($pyLauncher.Source, @("-3"))
    }

    foreach ($name in @("python", "python3")) {
        $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
        foreach ($c in $cmds) {
            if ($c.Source -and ($c.Source -notlike "*\WindowsApps\*")) {
                $candidates += ,@($c.Source, @())
            }
        }
    }

    foreach ($cand in $candidates) {
        $exe = $cand[0]
        $prefixArgs = $cand[1]
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $resolved = & $exe @prefixArgs -X utf8 -c "import sys; assert sys.version_info >= (3, 10); print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $resolved) {
                $firstLine = ($resolved | Select-Object -First 1).ToString().Trim()
                if ($firstLine -and (Test-Path $firstLine)) {
                    return $firstLine
                }
            }
        }
        catch {
        }
        finally {
            $ErrorActionPreference = $prev
        }
    }

    Write-Error "Python 3.10+ not found. Please install Python 3.10+ from python.org or winget."
    exit 1
}

function Detect-LocalProxy {
    foreach ($varName in @("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")) {
        $val = [Environment]::GetEnvironmentVariable($varName)
        if (-not [string]::IsNullOrWhiteSpace($val)) {
            return $val.Trim()
        }
    }

    foreach ($port in @(7890, 7897, 6152, 1087, 10809)) {
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $iar = $client.BeginConnect("127.0.0.1", $port, $null, $null)
            if ($iar.AsyncWaitHandle.WaitOne(300, $false) -and $client.Connected) {
                $client.EndConnect($iar)
                return "http://127.0.0.1:$port"
            }
        }
        catch {
        }
        finally {
            $client.Close()
        }
    }
    return ""
}

$pyBin = Find-NativePython
$arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture
Write-Output "[setup] Host OS=Windows arch=$arch python=$pyBin"

$proxyUrl = Detect-LocalProxy
if ($proxyUrl) {
    $env:HTTP_PROXY = $proxyUrl
    $env:HTTPS_PROXY = $proxyUrl
    $env:http_proxy = $proxyUrl
    $env:https_proxy = $proxyUrl
    Write-Output "DETECTED_PROXY=$proxyUrl"
    Write-Output "[net] Using local proxy for pip & colab: $proxyUrl"
}
else {
    Write-Output "DETECTED_PROXY=NONE"
    Write-Output "[net] No local HTTP/mixed proxy port detected (direct network)."
}

New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $VenvDir) | Out-Null

$venvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Output "[setup] Creating venv at $VenvDir..."
    $rc = Invoke-NativeChecked -Exe $pyBin -ArgList @("-X", "utf8", "-u", "-m", "venv", $VenvDir)
    if ($rc -ne 0 -or -not (Test-Path $venvPython)) {
        Write-Error "Failed to create venv at $VenvDir."
        exit 1
    }
}

Write-Output "[setup] Installing/upgrading google-colab-cli & certifi..."
$rc = Invoke-NativeChecked -Exe $venvPython -ArgList @("-X", "utf8", "-u", "-m", "pip", "install", "-q", "--upgrade", "pip", "certifi", "google-colab-cli")
if ($rc -ne 0) {
    Write-Error "pip install google-colab-cli failed (exit code $rc)."
    exit 1
}

$venvColab = Join-Path $VenvDir "Scripts\colab.exe"
if (-not (Test-Path $venvColab)) {
    Write-Error "colab.exe not found at $venvColab after installation."
    exit 1
}

$shimPath = Join-Path $BinDir "colab.cmd"
$shimContent = "@echo off`r`n`"$venvColab`" %*`r`n"
[System.IO.File]::WriteAllText($shimPath, $shimContent, [System.Text.ASCIIEncoding]::new())

Write-Output "COLAB_BIN=$venvColab"
Write-Output "COLAB_SHIM=$shimPath"

$scriptsDir = Split-Path -Parent $venvColab
$pathEntries = @($env:Path -split ";" | Where-Object { $_ } | ForEach-Object { $_.Trim().TrimEnd("\").ToLowerInvariant() })
$binNorm = $BinDir.TrimEnd("\").ToLowerInvariant()
$scriptsNorm = $scriptsDir.TrimEnd("\").ToLowerInvariant()
if (($pathEntries -contains $binNorm) -or ($pathEntries -contains $scriptsNorm)) {
    Write-Output "[path] CLI directory is already in PATH."
}
else {
    Write-Output "[path] NOTICE: $BinDir is NOT in current PATH."
    Write-Output "       Run in this PowerShell session: `$env:Path = `"$BinDir;`$env:Path`""
    Write-Output "       Or persist for current user: [Environment]::SetEnvironmentVariable('Path', `"`$env:USERPROFILE\.local\bin;`" + [Environment]::GetEnvironmentVariable('Path', 'User'), 'User')"
}

$caPy = @'
import os, site, ssl

needs_fix = False
try:
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) == 0:
        needs_fix = True
except Exception:
    needs_fix = True

if not needs_fix:
    print("[ssl] Default CA trust store already populated.")
else:
    hook_code = (
        "import os\n"
        "try:\n"
        "    import certifi\n"
        "    ca = certifi.where()\n"
        "    if os.path.exists(ca):\n"
        "        os.environ.setdefault('SSL_CERT_FILE', ca)\n"
        "        os.environ.setdefault('REQUESTS_CA_BUNDLE', ca)\n"
        "except Exception:\n"
        "    pass\n"
    )
    targets = []
    for p in site.getsitepackages():
        if os.path.isdir(p) and os.access(p, os.W_OK):
            targets.append(p)
    user_sp = site.getusersitepackages()
    os.makedirs(user_sp, exist_ok=True)
    if os.access(user_sp, os.W_OK):
        targets.append(user_sp)

    for sp in dict.fromkeys(targets):
        with open(os.path.join(sp, "_certifi_ca_fix.py"), "w", encoding="utf-8") as f:
            f.write(hook_code)
        with open(os.path.join(sp, "_certifi_ca_fix.pth"), "w", encoding="utf-8") as f:
            f.write("import _certifi_ca_fix\n")
        print(f"[ssl] Installed non-invasive certifi hook in {sp}")
'@

$prev = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $caPy | & $venvPython -X utf8 -u -
    if ($LASTEXITCODE -ne 0) {
        Write-Error "SSL CA check failed (exit code $LASTEXITCODE)."
        exit 1
    }
}
finally {
    $ErrorActionPreference = $prev
}

Write-Output "[check] colab version:"
$rc = Invoke-NativeChecked -Exe $venvColab -ArgList @("version")
if ($rc -ne 0) {
    Write-Error "colab version failed (exit code $rc)."
    exit 1
}

function Show-LoginInstructions {
    param([string]$ColabExe, [string]$Proxy)
    $proxyPrefix = ""
    if ($Proxy) {
        $proxyPrefix = "`$env:HTTP_PROXY='$Proxy'; `$env:HTTPS_PROXY='$Proxy'; "
    }
    Write-Output ""
    Write-Output "[next] Please run ONE of the following commands in your OWN PowerShell terminal:"
    Write-Output "  1) Desktop (recommended, browser copy-paste code):"
    Write-Output "     ${proxyPrefix}& `"$ColabExe`" --auth=oauth2 sessions"
    Write-Output "     (Open the printed Google URL in your browser, approve, and paste the authorization code back.)"
    Write-Output "  2) Headless / alternative (gcloud ADC with 4 scopes):"
    Write-Output "     ${proxyPrefix}gcloud auth application-default login --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory"
    Write-Output "     ${proxyPrefix}& `"$ColabExe`" --auth=adc sessions"
}

Write-Output "[check] Checking existing credentials (non-blocking)..."
$credPy = @'
import os, subprocess, sys

colab_bin = sys.argv[1]
found = False
try:
    from colab_cli import auth as colab_auth
    fn = getattr(colab_auth, "_get_token_from_keyring", None)
    if callable(fn) and fn():
        found = True
except Exception:
    pass

tok_candidates = [
    os.path.expanduser("~/.config/colab-cli/token.json"),
    os.path.join(os.environ.get("APPDATA", ""), "colab-cli", "token.json") if os.environ.get("APPDATA") else "",
]
for tok in tok_candidates:
    if tok and os.path.isfile(tok) and os.path.getsize(tok) > 0:
        found = True

adc_candidates = [
    os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", ""),
    os.path.join(os.environ.get("APPDATA", ""), "gcloud", "application_default_credentials.json") if os.environ.get("APPDATA") else "",
    os.path.expanduser("~/.config/gcloud/application_default_credentials.json"),
]
for gac in adc_candidates:
    if gac and os.path.isfile(gac) and os.path.getsize(gac) > 0:
        found = True

if not found:
    print("AUTH_STATUS=NOT_SIGNED_IN")
    sys.exit(0)

r1 = subprocess.run([colab_bin, "whoami"], stdin=subprocess.DEVNULL)
if r1.returncode == 0:
    print("AUTH_STATUS=SIGNED_IN")
    sys.exit(0)

r2 = subprocess.run([colab_bin, "--auth=adc", "whoami"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if r2.returncode == 0:
    print("AUTH_STATUS=SIGNED_IN_ADC")
    print("[auth] ADC credentials valid (pass --auth=adc to colab commands).")
    sys.exit(0)

print("AUTH_STATUS=NEEDS_REAUTH")
'@

$prev = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$credOut = @()
try {
    $credOut = $credPy | & $venvPython -X utf8 -u - $venvColab
    $rc = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $prev
}

foreach ($line in $credOut) {
    Write-Output $line
}
if ($rc -ne 0) {
    Write-Error "Credential check failed (exit code $rc)."
    exit 1
}

if (($credOut -contains "AUTH_STATUS=NOT_SIGNED_IN") -or ($credOut -contains "AUTH_STATUS=NEEDS_REAUTH")) {
    Show-LoginInstructions -ColabExe $venvColab -Proxy $proxyUrl
}
