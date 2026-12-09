# KGB - estado del servicio, de la consola y del endpoint de alertas.
param(
    [string]$Nombre = "KGB",
    [int]$Puerto = 8501,
    [int]$PuertoAlertas = 8502
)
$ErrorActionPreference = "Continue"

$servicio = Get-Service -Name $Nombre -ErrorAction SilentlyContinue
if ($servicio) {
    Write-Host "Servicio $Nombre : $($servicio.Status)" -ForegroundColor Cyan
} else {
    Write-Host "Servicio $Nombre : no instalado" -ForegroundColor Yellow
}

try {
    $salud = Invoke-WebRequest -Uri "http://127.0.0.1:$Puerto/_stcore/health" -UseBasicParsing -TimeoutSec 5
    Write-Host "Consola :$Puerto -> HTTP $($salud.StatusCode)" -ForegroundColor Green
} catch {
    Write-Host "Consola :$Puerto -> sin respuesta" -ForegroundColor Red
}

try {
    $estado = Invoke-WebRequest -Uri "http://127.0.0.1:$PuertoAlertas/estado" -UseBasicParsing -TimeoutSec 5
    Write-Host "Alertas :$PuertoAlertas -> HTTP $($estado.StatusCode) $($estado.Content)" -ForegroundColor Green
} catch {
    $respuesta = $_.Exception.Response
    if ($respuesta) {
        Write-Host "Alertas :$PuertoAlertas -> HTTP $([int]$respuesta.StatusCode) (dependencia caida)" -ForegroundColor Yellow
    } else {
        Write-Host "Alertas :$PuertoAlertas -> sin respuesta (ALERT_PORT=0 o servicio no arrancado)" -ForegroundColor Yellow
    }
}
