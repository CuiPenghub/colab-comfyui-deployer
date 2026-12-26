param(
    [string]$Session = "comfyui",
    [int]$Port = 8188,
    [int]$RemotePort = 8188,
    [string]$ColabBin = $env:COLAB_BIN,
    [string]$Proxy = $(if ($env:PROXY_MODE) { $env:PROXY_MODE } else { "auto" }),
    [switch]$Help
)

$ErrorActionPreference = "Stop"
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

if ($Help) {
    Write-Output @"
Usage: setup_ssh_config.ps1 [OPTIONS]

Options:
  -Session <name>        Colab session name (default: comfyui)
  -Port <local_port>     Local forwarded port (default: 8188)
  -RemotePort <port>     Remote ComfyUI port on VM (default: 8188)
  -ColabBin <path>       Path to colab.exe (default: %USERPROFILE%\.local\share\google-colab-cli\Scripts\colab.exe or PATH)
  -Proxy <auto|none|URL> Proxy setting for ProxyCommand (default: auto)
  -Help                  Show this help message
"@
    exit 0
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

    Write-Error "Python 3.10+ not found in PATH."
    exit 1
}

function Detect-LocalProxy {
    foreach ($varName in @("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")) {
        $val = [Environment]::GetEnvironmentVariable($varName)
        if (-not [string]::IsNullOrWhiteSpace($val)) {
            return $val.Trim()
        }
    }

    foreach ($portNum in @(7890, 7897, 6152, 1087, 10809)) {
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $iar = $client.BeginConnect("127.0.0.1", $portNum, $null, $null)
            if ($iar.AsyncWaitHandle.WaitOne(300, $false) -and $client.Connected) {
                $client.EndConnect($iar)
                return "http://127.0.0.1:$portNum"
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

foreach ($cmdName in @("ssh", "ssh-keygen")) {
    if (-not (Get-Command $cmdName -ErrorAction SilentlyContinue)) {
        Write-Error "Required command '$cmdName' not found in PATH."
        exit 1
    }
}

$pyBin = Find-NativePython

$resolvedColab = ""
$defaultVenvColab = Join-Path $env:USERPROFILE ".local\share\google-colab-cli\Scripts\colab.exe"

if (-not [string]::IsNullOrWhiteSpace($ColabBin)) {
    if (Test-Path $ColabBin) {
        $resolvedColab = (Resolve-Path $ColabBin).Path
    }
    else {
        $cmdObj = Get-Command $ColabBin -ErrorAction SilentlyContinue
        if ($cmdObj) { $resolvedColab = $cmdObj.Source }
    }
}
elseif (Test-Path $defaultVenvColab) {
    $resolvedColab = (Resolve-Path $defaultVenvColab).Path
}
else {
    $cmdExe = Get-Command colab.exe -ErrorAction SilentlyContinue
    if ($cmdExe) {
        $resolvedColab = $cmdExe.Source
    }
    else {
        $cmdAny = Get-Command colab -ErrorAction SilentlyContinue
        if ($cmdAny) { $resolvedColab = $cmdAny.Source }
    }
}

# If resolved to colab.cmd shim, prefer the underlying colab.exe for Win32-OpenSSH ProxyCommand
if ($resolvedColab -and $resolvedColab.EndsWith(".cmd", [System.StringComparison]::OrdinalIgnoreCase)) {
    if (Test-Path $defaultVenvColab) {
        $resolvedColab = (Resolve-Path $defaultVenvColab).Path
    }
}

if (-not $resolvedColab -or -not (Test-Path $resolvedColab)) {
    Write-Error "colab CLI executable not found. Run setup_local_colab_cli.ps1 first or pass -ColabBin."
    exit 1
}

$proxyUrl = ""
switch -Regex ($Proxy) {
    "^(none|off)$" { $proxyUrl = "" }
    "^auto$"       { $proxyUrl = Detect-LocalProxy }
    default        { $proxyUrl = $Proxy }
}

$sshDir = Join-Path $env:USERPROFILE ".ssh"
$keyPath = Join-Path $sshDir "colab_ed25519"
$cfgPath = Join-Path $sshDir "config"
$sshHost = "colab-$Session"

New-Item -ItemType Directory -Force -Path $sshDir | Out-Null

if (-not (Test-Path $keyPath)) {
    # Invoke ssh-keygen via Python so an empty passphrase (-N "") is never stripped by PowerShell 5.1
    $keygenPy = @'
import subprocess, sys
key_path, ssh_host = sys.argv[1:3]
subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", key_path, "-C", ssh_host], check=True, stdout=subprocess.DEVNULL)
'@
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $keygenPy | & $pyBin -X utf8 -u - $keyPath $sshHost
        if ($LASTEXITCODE -ne 0) {
            Write-Error "ssh-keygen failed (exit code $LASTEXITCODE)."
            exit 1
        }
    }
    finally {
        $ErrorActionPreference = $prev
    }
    Write-Output "[ssh] Generated new dedicated key: $keyPath"
}
else {
    Write-Output "[ssh] Reusing existing dedicated key: $keyPath"
}

# Best-effort NTFS ACL hardening for private key
try {
    $currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & icacls.exe $keyPath /inheritance:r /grant:r "${currentUser}:(F)" | Out-Null
    }
    finally {
        $ErrorActionPreference = $prev
    }
}
catch {
}

$cfgPy = @'
import os
import re
import shutil
import sys

cfg_path, session, ssh_host, key_path, colab_bin, proxy_url, py_bin = sys.argv[1:8]
ssh_dir = os.path.dirname(cfg_path)

def fwd(p):
    return p.replace("\\", "/")

def quote_if_needed(p):
    p_fwd = fwd(p)
    return f'"{p_fwd}"' if " " in p_fwd else p_fwd

key_fwd = fwd(key_path)
colab_fwd = fwd(colab_bin)

if proxy_url:
    proxy_py = os.path.join(ssh_dir, f"colab_proxy_{session}.py")
    proxy_script = (
        "import os, subprocess, sys\n"
        "env = os.environ.copy()\n"
        f"proxy_url = {proxy_url!r}\n"
        "for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):\n"
        "    env[k] = proxy_url\n"
        f"cmd = [{colab_bin!r}, 'ssh', '--proxy-mode', '-s', {session!r}, '--identity', {key_path!r}]\n"
        "sys.exit(subprocess.call(cmd, env=env))\n"
    )
    with open(proxy_py, "w", encoding="utf-8", newline="\n") as f:
        f.write(proxy_script)

    sibling_py = os.path.join(os.path.dirname(colab_bin), "python.exe")
    py_for_proxy = sibling_py if os.path.isfile(sibling_py) else py_bin
    proxy_cmd = f'"{fwd(py_for_proxy)}" -X utf8 -u "{fwd(proxy_py)}"'
else:
    proxy_cmd = f'"{colab_fwd}" ssh --proxy-mode -s {session} --identity "{key_fwd}"'

begin_marker = f"# BEGIN colab-comfyui-deployer:{session}"
end_marker = f"# END colab-comfyui-deployer:{session}"

block = "\n".join([
    begin_marker,
    f"Host {ssh_host}",
    "  HostName colab-runtime",
    "  User root",
    f"  IdentityFile {quote_if_needed(key_path)}",
    "  IdentitiesOnly yes",
    "  Compression yes",
    "  StrictHostKeyChecking no",
    "  UserKnownHostsFile NUL",
    "  LogLevel ERROR",
    "  ServerAliveInterval 30",
    "  ServerAliveCountMax 3",
    f"  ProxyCommand {proxy_cmd}",
    end_marker,
]) + "\n"

existing = ""
if os.path.exists(cfg_path):
    shutil.copy2(cfg_path, f"{cfg_path}.bak.colab-comfyui")
    with open(cfg_path, encoding="utf-8", errors="replace") as f:
        existing = f.read()

lines = existing.splitlines(keepends=True)

cleaned = []
in_managed = False
for line in lines:
    stripped = line.strip()
    if stripped == begin_marker:
        in_managed = True
        continue
    if stripped == end_marker:
        in_managed = False
        continue
    if not in_managed:
        cleaned.append(line)

final_lines = []
skip_host_stanza = False
host_exact_re = re.compile(r"^\s*Host\s+" + re.escape(ssh_host) + r"(?:\s*(?:#.*)?)?$", re.IGNORECASE)
any_stanza_re = re.compile(r"^\s*(Host|Match)\s+", re.IGNORECASE)

for line in cleaned:
    if skip_host_stanza:
        if any_stanza_re.match(line):
            skip_host_stanza = False
        else:
            continue
    if host_exact_re.match(line):
        skip_host_stanza = True
        continue
    final_lines.append(line)

body = "".join(final_lines).rstrip("\r\n")
new_content = f"{body}\n\n{block}" if body else block

with open(cfg_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(new_content)
print(f"[ssh] Updated {cfg_path} cleanly for Host {ssh_host}")
'@

$prev = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $cfgPy | & $pyBin -X utf8 -u - $cfgPath $Session $sshHost $keyPath $resolvedColab $proxyUrl $pyBin
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to update SSH config (exit code $LASTEXITCODE)."
        exit 1
    }
}
finally {
    $ErrorActionPreference = $prev
}

$portPy = @'
import socket, sys
port = int(sys.argv[1])
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(("127.0.0.1", port))
    print("FREE")
except OSError:
    print("IN_USE")
finally:
    s.close()
'@

$prev = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $portStatus = ($portPy | & $pyBin -X utf8 -u - $Port | Select-Object -First 1).ToString().Trim()
    if ($LASTEXITCODE -ne 0 -or -not $portStatus) {
        $portStatus = "UNKNOWN"
    }
}
finally {
    $ErrorActionPreference = $prev
}

Write-Output "SSH_HOST=$sshHost"
Write-Output "LOCAL_PORT=$Port"
Write-Output "REMOTE_PORT=$RemotePort"
Write-Output "DETECTED_PROXY=$(if ($proxyUrl) { $proxyUrl } else { 'NONE' })"
Write-Output "PORT_STATUS=$portStatus"
if ($portStatus -ne "FREE") {
    Write-Output "[warn] Local port 127.0.0.1:$Port is already in use!"
    Write-Output "       Free it (e.g. kill existing SSH tunnel) or re-run with: -Port $($Port + 1)"
}
Write-Output "TUNNEL_CMD=ssh -C -N -L 127.0.0.1:${Port}:127.0.0.1:${RemotePort} -o ExitOnForwardFailure=yes ${sshHost}"
