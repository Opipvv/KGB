# KGB - wrapper en primer plano para NSSM.
# NSSM exige que el proceso supervisado no termine, por eso este script lanza
# Streamlit en primer plano y devuelve su codigo de salida.
# Resuelve el venv del repo (mismo orden que run_app.ps1), inyecta .env y arranca.
$ErrorActionPreference = "Continue"

$raiz = Split-Path -Parent $PSScriptRoot
Set-Location $raiz

# 1. Inyectar .env (NSSM no lo lee). Solo se pinta lo que aun no este definido.
$rutaEnv = Join-Path $raiz ".env"
if (Test-Path $rutaEnv) {
    foreach ($linea in Get-Content $rutaEnv) {
        $t = $linea.Trim()
        if (-not $t -or $t.StartsWith("#")) { continue }
        $i = $t.IndexOf("=")
        if ($i -lt 1) { continue }
        $k = $t.Substring(0, $i).Trim()
        $v = $t.Substring($i + 1).Trim().Trim('"').Trim("'")
        if ($k -and -not (Test-Path "env:$k")) {
            Set-Item -Path "env:$k" -Value $v
        }
    }
}

# 2. Interprete del repo; si no hay venv, el python del sistema.
$python = $null
foreach ($candidato in @(
    (Join-Path $raiz ".venv\Scripts\python.exe"),
    (Join-Path $raiz "venv\Scripts\python.exe"),
    (Join-Path (Split-Path -Parent $raiz) "env\Scripts\python.exe")
)) {
    if (Test-Path $candidato) { $python = $candidato; break }
}
if (-not $python) { $python = "python" }

# 3. Puerto de la consola (APP_PORT del .env o 8501).
$puerto = "8501"
if ($env:APP_PORT -and $env:APP_PORT -match '^\d+$') { $puerto = $env:APP_PORT }

Write-Host "KGB: consola en el puerto $puerto con $python"
& $python -m streamlit run app.py --server.port=$puerto --server.headless=true --browser.gatherUsageStats=false
exit $LASTEXITCODE
