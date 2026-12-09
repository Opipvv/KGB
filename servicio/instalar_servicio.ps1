# KGB - instala la consola como servicio de Windows 24/7 con NSSM.
# Uso (consola elevada):
#   powershell -ExecutionPolicy Bypass -File servicio\instalar_servicio.ps1
#   powershell -ExecutionPolicy Bypass -File servicio\instalar_servicio.ps1 -Cuenta "DOMAIN\kgb_svc" -Password "..."
param(
    [string]$Nombre = "KGB",
    [string]$Cuenta = "LocalSystem",
    [string]$Password = ""
)
$ErrorActionPreference = "Stop"

# 1. Requiere elevacion: instalar servicios es operacion de administrador.
$identidad = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identidad)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Se requiere una consola elevada (Administrador) para instalar el servicio." -ForegroundColor Red
    exit 1
}

$raiz = Split-Path -Parent $PSScriptRoot
$scriptArrancar = Join-Path $PSScriptRoot "arrancar.ps1"
if (-not (Test-Path $scriptArrancar)) {
    Write-Host "No existe servicio\arrancar.ps1." -ForegroundColor Red
    exit 1
}

# 2. NSSM: binario local o descarga de nssm.cc (no se versiona).
$nssm = Join-Path $PSScriptRoot "nssm.exe"
if (-not (Test-Path $nssm)) {
    Write-Host "Descargando NSSM desde nssm.cc ..."
    $zip = Join-Path $PSScriptRoot "nssm.zip"
    $url = "https://nssm.cc/release/nssm-2.24-101-g897c7ad.zip"
    try {
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        Expand-Archive -Path $zip -DestinationPath $PSScriptRoot -Force
        Remove-Item $zip -Force -ErrorAction SilentlyContinue
        $origen = Get-ChildItem -Path $PSScriptRoot -Recurse -Filter "nssm.exe" |
            Where-Object { $_.FullName -match "win64|win32" } | Select-Object -First 1
        if (-not $origen) { throw "No se encontro nssm.exe dentro del paquete." }
        Copy-Item $origen.FullName $nssm -Force
        Get-ChildItem -Path $PSScriptRoot -Directory -Filter "nssm-*" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    } catch {
        Write-Host "No se pudo descargar NSSM ($($_.Exception.Message))." -ForegroundColor Red
        Write-Host "Coloque manualmente nssm.exe en servicio\ y vuelva a ejecutar este script." -ForegroundColor Yellow
        exit 1
    }
}

# 3. Servicio previo: se retira para reconstruirlo con la configuracion actual.
$existente = Get-Service -Name $Nombre -ErrorAction SilentlyContinue
if ($existente) {
    Write-Host "El servicio '$Nombre' ya existe: se reconfigura."
    Stop-Service -Name $Nombre -Force -ErrorAction SilentlyContinue
    & $nssm remove $Nombre confirm | Out-Null
}

# 4. Instalacion: powershell ejecuta el wrapper en primer plano.
$powershellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
& $nssm install $Nombre $powershellExe "-NoProfile -ExecutionPolicy Bypass -File `"$scriptArrancar`""
if ($LASTEXITCODE -ne 0) {
    Write-Host "NSSM no pudo instalar el servicio (codigo $LASTEXITCODE)." -ForegroundColor Red
    exit 1
}

$logs = Join-Path $raiz "data\logs\servicio"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

& $nssm set $Nombre AppDirectory $raiz
& $nssm set $Nombre AppExit Default Restart
& $nssm set $Nombre AppRestartDelay 10000
& $nssm set $Nombre AppThrottle 5000
& $nssm set $Nombre AppStdout (Join-Path $logs "salida.log")
& $nssm set $Nombre AppStderr (Join-Path $logs "error.log")
& $nssm set $Nombre AppRotateFiles 1
& $nssm set $Nombre AppRotateOnline 1
& $nssm set $Nombre AppRotateBytes 10485760
& $nssm set $Nombre Start SERVICE_AUTO_START

if ($Cuenta -and $Cuenta -ne "LocalSystem") {
    if ($Password) {
        & $nssm set $Nombre ObjectName $Cuenta $Password
    } else {
        & $nssm set $Nombre ObjectName $Cuenta
    }
    Write-Host "Cuenta de servicio: $Cuenta (debe leer .venv\, data\ y, si usa Docker, el socket de Docker)."
}

& $nssm start $Nombre
if ($LASTEXITCODE -ne 0) {
    Write-Host "El servicio quedo instalado pero no arranco. Revise data\logs\servicio\error.log" -ForegroundColor Yellow
    exit 1
}

Write-Host "Servicio '$Nombre' instalado y en marcha (arranque automatico)." -ForegroundColor Green
Write-Host "Estado:   servicio\estado.ps1"
Write-Host "Retiro:   servicio\desinstalar_servicio.ps1"
