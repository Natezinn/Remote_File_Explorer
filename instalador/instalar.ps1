param([switch]$Desinstalar)
$ErrorActionPreference = 'Stop'
$pastaDestino = Join-Path $env:LOCALAPPDATA 'Programs\RemoteFileExplorer'
$atalho = Join-Path ([Environment]::GetFolderPath('Programs')) 'Remote File Explorer - Agente.lnk'
$nomes = @('RemoteFileExplorerAgente.exe', 'RemoteFileExplorerConsole.exe')
if ($Desinstalar) {
    foreach ($nome in $nomes) {
        $arquivo = Join-Path $pastaDestino $nome
        if (Test-Path -LiteralPath $arquivo) { Remove-Item -LiteralPath $arquivo }
    }
    if (Test-Path -LiteralPath $atalho) { Remove-Item -LiteralPath $atalho }
    Write-Host 'Executáveis e atalho removidos. A configuração e a pasta compartilhada foram preservadas.'
    return
}
$origem = Join-Path (Split-Path -Parent $PSScriptRoot) 'dist'
foreach ($nome in $nomes) {
    if (-not (Test-Path -LiteralPath (Join-Path $origem $nome))) {
        throw 'Gere os executáveis com scripts/gerar_executavel.ps1 antes de instalar.'
    }
}
New-Item -ItemType Directory -Path $pastaDestino -Force | Out-Null
foreach ($nome in $nomes) {
    Copy-Item -LiteralPath (Join-Path $origem $nome) -Destination (Join-Path $pastaDestino $nome) -Force
}
$shellWindows = New-Object -ComObject WScript.Shell
$novoAtalho = $shellWindows.CreateShortcut($atalho)
$novoAtalho.TargetPath = Join-Path $pastaDestino 'RemoteFileExplorerAgente.exe'
$novoAtalho.WorkingDirectory = $pastaDestino
$novoAtalho.Description = 'Agente autorizado do Remote File Explorer'
$novoAtalho.Save()
Write-Host 'Instalado para o usuário atual. Abra Remote File Explorer - Agente no menu Iniciar.'
