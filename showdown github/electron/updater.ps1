# Mise a jour d'IAASUKA Next : attend la fermeture de l'app, copie la nouvelle version, relance.
$cfg = Get-Content -Raw -Encoding UTF8 (Join-Path $PSScriptRoot "updater.json") | ConvertFrom-Json
$WaitPid = [int]$cfg.pid
$Source = [string]$cfg.source
$Dest = [string]$cfg.dest
$Exe = [string]$cfg.exe
$Version = [string]$cfg.version
$log = Join-Path $env:TEMP "iaasuka-update.log"
function Write-Log($m) { Add-Content -Path $log -Value ("{0:HH:mm:ss} {1}" -f (Get-Date), $m) -Encoding UTF8 }
Set-Content -Path $log -Value "Mise a jour IAASUKA vers $Version" -Encoding UTF8
Write-Log "Source $Source -> $Dest"

# 1. Attendre que l'application et ses sous-processus soient fermes
try { Wait-Process -Id $WaitPid -Timeout 60 -ErrorAction Stop } catch {}
$procName = [IO.Path]::GetFileNameWithoutExtension($Exe)
for ($i = 0; $i -lt 60; $i++) {
  $left = Get-Process -Name $procName -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($Dest, [StringComparison]::OrdinalIgnoreCase) }
  if (-not $left) { break }
  Start-Sleep -Milliseconds 500
}
# Showdown (node via l'exe) et le moteur Python lances depuis le dossier de l'app
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Dest, [StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 800

# 2. Copie (robocopy reessaie si un fichier est encore verrouille)
& robocopy $Source $Dest /E /R:10 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
$code = $LASTEXITCODE
Write-Log "robocopy code $code"

# 3. Version affichee dans "Applications installees"
if ($code -lt 8) {
  Get-ChildItem "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall" -ErrorAction SilentlyContinue | ForEach-Object {
    $p = Get-ItemProperty $_.PSPath
    if ($p.DisplayName -like "IAASUKA*") {
      Set-ItemProperty $_.PSPath -Name DisplayVersion -Value $Version
      Set-ItemProperty $_.PSPath -Name DisplayName -Value "IAASUKA Next $Version"
    }
  }
}

# 4. Relance
$target = Join-Path $Dest $Exe
if (Test-Path $target) { Start-Process -FilePath $target; Write-Log "Relance" } else { Write-Log "Executable introuvable : $target" }
