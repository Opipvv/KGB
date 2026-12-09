# KGB - retira el servicio Windows instalado con instalar_servicio.ps1.
# El codigo de la consola y data\ no se tocan.
param(
    [string]$Nombre = "KGB"
)
$ErrorActionPreference = "Continue"

$identidad = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identidad)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Se requiere una consola elevada (Administrador)." -ForegroundColor Red
    exit 1
}

$nssm = Join-Path $PSScriptRoot "nssm.exe"
if (-not (Test-Path $nssm)) {
    Write-Host "No hay nssm.exe en servicio\: el servicio no se puede retirar desde aqui." -ForegroundColor Red
    exit 1
}

if (-not (Get-Service -Name $Nombre -ErrorAction SilentlyContinue)) {
    Write-Host "El servicio '$Nombre' no esta instalado."
    exit 0
}

& $nssm stop $Nombre 2>$null | Out-Null
Stop-Service -Name $Nombre -Force -ErrorAction SilentlyContinue
& $nssm remove $Nombre confirm | Out-Null
Write-Host "Servicio '$Nombre' retirado. data\ conserva la configuracion y los datos." -ForegroundColor Green
