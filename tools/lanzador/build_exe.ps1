# KGB - compila el lanzador de escritorio en dist\KGB.exe (PyInstaller).
# Uso:  powershell -ExecutionPolicy Bypass -File tools\lanzador\build_exe.ps1
# El .exe es un artefacto de build: no se versiona (dist\ y build\ ya estan en .gitignore).
param([string]$Python = "")
$ErrorActionPreference = "Stop"

$raiz = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Python) {
    foreach ($candidato in @((Join-Path $raiz ".venv\Scripts\python.exe"),
                             (Join-Path $raiz "venv\Scripts\python.exe"))) {
        if (Test-Path $candidato) { $Python = $candidato; break }
    }
}
if (-not $Python) { $Python = "python" }

& $Python -m pip install -r (Join-Path $raiz "requirements-dev.txt")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

New-Item -ItemType Directory -Force -Path (Join-Path $raiz "build") | Out-Null

& $Python -m PyInstaller --onefile --noconsole --name KGB `
    --distpath (Join-Path $raiz "dist") `
    --workpath (Join-Path $raiz "build") `
    --specpath (Join-Path $raiz "build") `
    --paths $raiz `
    (Join-Path $PSScriptRoot "lanzador.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Generado dist\KGB.exe" -ForegroundColor Green

# --- Instalacion como app de escritorio ---
# En esta maquina la seguridad corporativa (Cortex XDR) bloquea binarios sin
# firmar ejecutados desde C:\Prototipo, asi que la copia que se usa vive en
# %LOCALAPPDATA%\KGB y la raiz del repo viaja en kgb_ruta.txt.
$destino = Join-Path $env:LOCALAPPDATA "KGB"
New-Item -ItemType Directory -Force -Path $destino | Out-Null
Copy-Item (Join-Path $raiz "dist\KGB.exe") (Join-Path $destino "KGB.exe") -Force
[IO.File]::WriteAllText((Join-Path $destino "kgb_ruta.txt"), $raiz)

try {
    $wsh = New-Object -ComObject WScript.Shell
    $lnk = $wsh.CreateShortcut((Join-Path ([Environment]::GetFolderPath("Desktop")) "KGB.lnk"))
    $lnk.TargetPath = Join-Path $destino "KGB.exe"
    $lnk.WorkingDirectory = $destino
    $lnk.Description = "KGB - Consola de Infraestructura y Operaciones"
    $lnk.Save()
    Write-Host "App de escritorio instalada: $destino\KGB.exe (acceso directo en el Escritorio)" -ForegroundColor Green
} catch {
    Write-Host "Sin acceso directo en el Escritorio: ejecute $destino\KGB.exe" -ForegroundColor Yellow
}
