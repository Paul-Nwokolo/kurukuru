# Installs or upgrades Kurukuru for the current Windows user. Run it with:
#
#   irm https://raw.githubusercontent.com/Paul-Nwokolo/kurukuru/main/install.ps1 | iex
#
# It downloads the latest Kurukuru-<version>-Setup.exe from GitHub, checks it
# against the SHA-256 published beside it, and runs it. Nothing else is needed
# first, and it never asks for an administrator.
#
# The checksum shows the file arrived as published. It does not show who
# published it: the installer is not code-signed. Windows only shows its
# SmartScreen warning for files a browser downloaded, so you will not see it
# here. docs/INSTALL.md explains what that warning is.
#
# Plain ASCII, and one script block: Windows PowerShell 5.1 has to read it, and
# a download cut short must fail to parse rather than run half of it.

& {
    $ErrorActionPreference = 'Stop'
    # Windows PowerShell's progress bar makes a large download many times slower.
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol =
        [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $releases = 'https://github.com/Paul-Nwokolo/kurukuru/releases'

    if ($env:OS -ne 'Windows_NT') {
        throw 'This installs the Windows build. For Linux, see docs/INSTALL-LINUX.md.'
    }
    if (-not [Environment]::Is64BitOperatingSystem) {
        throw 'Kurukuru needs 64-bit Windows.'
    }
    # The installer has to replace QEMU's files, so it ends every running QEMU.
    # To a VM that is the power being pulled.
    if (Get-Process -Name 'qemu-system-x86_64' -ErrorAction SilentlyContinue) {
        throw 'A virtual machine is running, and installing would cut its power. Stop your VMs, then run this again. Nothing has been changed.'
    }

    # /latest redirects to the newest release's page, whose address ends in its tag.
    $request = [Net.WebRequest]::Create("$releases/latest")
    $request.AllowAutoRedirect = $false
    $response = $request.GetResponse()
    $location = $response.Headers['Location']
    $response.Close()
    if ($location -notmatch '/tag/v(\d+\.\d+\.\d+)$') {
        throw "Could not find the latest release. Download it from $releases"
    }
    $version = $Matches[1]
    $name = "Kurukuru-$version-Setup.exe"

    $folder = Join-Path ([IO.Path]::GetTempPath()) ('kurukuru-' + [Guid]::NewGuid())
    New-Item -ItemType Directory -Path $folder | Out-Null
    try {
        $setup = Join-Path $folder $name
        Write-Host "Downloading Kurukuru $version (about 75 MB)..."
        Invoke-WebRequest "$releases/download/v$version/$name" -OutFile $setup -UseBasicParsing
        Invoke-WebRequest "$releases/download/v$version/$name.sha256" -OutFile "$setup.sha256" -UseBasicParsing

        $expected = ((Get-Content "$setup.sha256" -Raw).Trim() -split '\s+')[0]
        # Not Get-FileHash: Windows PowerShell loses it when it is started from
        # something running under PowerShell 7.
        $file = [IO.File]::OpenRead($setup)
        try { $actual = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($file)) -replace '-' }
        finally { $file.Dispose() }
        if ($expected -notmatch '^[0-9a-fA-F]{64}$' -or $actual -ne $expected) {
            throw 'The download does not match its published checksum. Nothing was installed. Try again; if it repeats, please report it.'
        }

        Write-Host 'Checksum matches. Installing...'
        $run = Start-Process $setup -ArgumentList '/SP-', '/SILENT', '/NORESTART' -Wait -PassThru
        if ($run.ExitCode -ne 0) {
            throw "The installer stopped with code $($run.ExitCode)."
        }
    }
    finally {
        Remove-Item $folder -Recurse -Force -ErrorAction SilentlyContinue
    }

    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{7B3E2F14-9C5A-4D71-A2E6-5F8B1C0D4A93}_is1'
    $app = (Get-ItemProperty $key).InstallLocation.TrimEnd('\')
    # New terminals get this from the installer; this one was already open.
    if (($env:Path -split ';') -notcontains $app) { $env:Path += ";$app" }

    Write-Host "Kurukuru $version is installed in $app"
    Write-Host 'Open it from the Start Menu, or run: kurukuru dashboard --wait'
    Write-Host 'To remove it: Settings > Apps > Installed apps > Kurukuru. That keeps your VMs unless you say otherwise.'
}
