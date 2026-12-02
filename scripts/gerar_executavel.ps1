param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$pastaProjeto = Split-Path -Parent $PSScriptRoot
Push-Location $pastaProjeto
try {
    & $Python -m PyInstaller --noconfirm --onefile --windowed --name RemoteFileExplorerAgente --paths . agent/interface.py
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao gerar o executável gráfico.' }
    & $Python -m PyInstaller --noconfirm --onefile --console --name RemoteFileExplorerConsole --paths . agent/agent.py
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao gerar o executável de console.' }
    Write-Host 'Executáveis disponíveis em dist/. Execute instalador/instalar.ps1 para instalar.'
} finally {
    Pop-Location
}
