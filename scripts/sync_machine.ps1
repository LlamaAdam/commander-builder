<#
.SYNOPSIS
  Bring a soak-runner machine fully current: latest code + latest decks.

.DESCRIPTION
  Run on a secondary soak machine to sync with the source machine:
    1. Stops if tracked files have local edits. With -DiscardLocal the
       edits are thrown away instead (e.g. a local forge_runner timeout
       hardcode), so the committed, configurable version wins and both
       machines run identical code.
    2. git pull --rebase the active branch. A failed fetch or pull stops
       the script; nothing after it runs.
    3. Copies any new / control decks the source staged in the shared
       inbox (\\<InboxHost>\soak_inbox\new_decks and \control_decks) into
       this machine's Forge deck dir. A deck that is already here with
       the same name and different content is NOT replaced: it is listed.
       With -Overwrite it is replaced after a copy of the local file was
       written beside it as <name>.bak-<yyyyMMddHHmmss>.
  Does NOT restart the soak (so it won't clobber an in-flight run): it
  prints the unified relaunch command at the end; run it when ready.

  Changed 2027-01-01. Before, a bare run discarded every local edit with
  no question, carried on after a failed pull and printed its success
  lines anyway, and replaced same-named decks in the real deck folder with
  no backup.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\sync_machine.ps1 -InboxHost <host>
  # Throw local edits away first, and take the inbox copy of changed decks:
  powershell -ExecutionPolicy Bypass -File scripts\sync_machine.ps1 -InboxHost <host> -DiscardLocal -Overwrite
#>
param(
  # The machine that shares \soak_inbox. No built-in default: pass it or
  # set COMMANDER_BUILDER_INBOX_HOST. Use the host name, not an address:
  # DHCP moves addresses and breaks UNC paths.
  [string]$InboxHost = $env:COMMANDER_BUILDER_INBOX_HOST,
  [string]$Branch = "master",
  # Throw away uncommitted edits to tracked files before pulling.
  [switch]$DiscardLocal,
  # Replace a local deck whose inbox copy differs (a backup is kept).
  [switch]$Overwrite
)
$ErrorActionPreference = "Stop"
if (-not $InboxHost) {
  throw "No inbox host: pass -InboxHost <name> or set COMMANDER_BUILDER_INBOX_HOST."
}
$repo = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repo
Write-Host "== sync_machine ==" -ForegroundColor Cyan

# A native command's exit code does not stop a script in Windows
# PowerShell 5.1, whatever $ErrorActionPreference says. Check each one.
function Assert-Git([string]$What) {
  if ($LASTEXITCODE -ne 0) { throw "git $What failed (exit $LASTEXITCODE). Nothing after it was run." }
}

# 1. Local edits: stop, or discard when asked to.
$dirty = git status --porcelain --untracked-files=no
Assert-Git "status"
if ($dirty) {
  if (-not $DiscardLocal) {
    Write-Host "Tracked files have local edits:" -ForegroundColor Yellow
    $dirty | ForEach-Object { Write-Host "  $_" }
    throw "Commit them, or run again with -DiscardLocal to throw them away. Nothing was changed."
  }
  Write-Host "Discarding local edits (-DiscardLocal):" -ForegroundColor Yellow
  $dirty | ForEach-Object { Write-Host "  $_" }
  git checkout -- .
  Assert-Git "checkout -- ."
}

# 2. Latest code.
git fetch origin
Assert-Git "fetch origin"
git pull --rebase origin $Branch
Assert-Git "pull --rebase origin $Branch"
$head = git rev-parse --short HEAD
Assert-Git "rev-parse"
Write-Host "code @ $head" -ForegroundColor Green

# 3. Pull staged decks from the shared inbox.
$deckDir = Join-Path $repo "vendor\forge\userdata\decks\commander"
if (-not (Test-Path -LiteralPath $deckDir)) { throw "Deck folder not found: $deckDir" }
$copied = 0; $same = 0; $replaced = 0
$kept = @()
$stamp = Get-Date -Format "yyyyMMddHHmmss"
foreach ($sub in @("new_decks", "control_decks")) {
  $src = "\\$InboxHost\soak_inbox\$sub"
  if (-not (Test-Path -LiteralPath $src)) {
    Write-Host "inbox folder not reachable, skipped: $src" -ForegroundColor Yellow
    continue
  }
  # -Filter, not a wildcard path: deck file names contain [ ], which a
  # wildcard path reads as a character class.
  $files = @(Get-ChildItem -LiteralPath $src -Filter "*.dck" -File -ErrorAction SilentlyContinue)
  foreach ($f in $files) {
    $dest = Join-Path $deckDir $f.Name
    if (Test-Path -LiteralPath $dest) {
      $a = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
      $b = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
      if ($a -eq $b) { $same++; continue }
      if (-not $Overwrite) { $kept += $f.Name; continue }
      $backup = "$dest.bak-$stamp"
      if (Test-Path -LiteralPath $backup) { throw "Backup already exists, not overwriting it: $backup" }
      Copy-Item -LiteralPath $dest -Destination $backup
      Copy-Item -LiteralPath $f.FullName -Destination $dest -Force
      $replaced++
      Write-Host "replaced $($f.Name) (local copy kept as $([IO.Path]::GetFileName($backup)))" -ForegroundColor Yellow
      continue
    }
    # -LiteralPath is REQUIRED: deck filenames contain [ ] which Copy-Item
    # otherwise treats as wildcard char-classes, silently matching nothing.
    Copy-Item -LiteralPath $f.FullName -Destination $dest
    $copied++
  }
}
Write-Host "decks synced: $copied new, $replaced replaced (backup kept), $same already identical, $($kept.Count) kept as they are here"
if ($kept.Count) {
  Write-Host "These decks differ from the inbox copy and were NOT replaced (run again with -Overwrite to take the inbox copy; the local file is backed up first):" -ForegroundColor Yellow
  $kept | ForEach-Object { Write-Host "  $_" }
}

# Count [USER] base+v2 pairs. NB: glob bracket-escaping is unreliable in
# Windows PowerShell 5.1 (the old "[[]USER[]]*" pattern matched 0), so
# filter by name instead.
$nPairs = @(Get-ChildItem -LiteralPath $deckDir -Filter "*.dck" -File -ErrorAction SilentlyContinue |
  Where-Object { $_.Name -like '`[USER`]* v2 *.dck' }).Count
Write-Host "user v2 pairs now present: $nPairs"

Write-Host "`nSynced. To (re)launch on the unified config writing to the shared inbox:" -ForegroundColor Yellow
Write-Host "  # stop any running soak_pool + java first, then:" -ForegroundColor DarkGray
Write-Host "  .\.venv\Scripts\python.exe scripts\soak_pool.py --mode gauntlet --games 40 --append ``"
Write-Host "    --hours 168 --label box2b ``"
Write-Host "    --out \\$InboxHost\soak_inbox\box2b_gauntlet.jsonl ``"
Write-Host "    --summary \\$InboxHost\soak_inbox\box2b_gauntlet_summary.json"
