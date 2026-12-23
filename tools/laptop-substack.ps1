# Back Announce: gather the Substack and YouTube sources from this laptop.
#
# Substack and YouTube refuse requests from GitHub's servers, so this script
# runs on Angus's laptop as a scheduled task (see install-laptop-task.ps1). It
# keeps its own clone of the repository under %LOCALAPPDATA%\BackAnnounce\repo,
# gathers only the sources whose address contains "substack.com" or
# "youtube.com", commits
# and pushes. If the push is rejected because GitHub or an app pushed first,
# it starts again from the newest commit. Then it starts GitHub's gather of
# every other source, if that hasn't run yet today. Everything it does is
# logged to %LOCALAPPDATA%\BackAnnounce\laptop-substack.log.
#
# It also reads the inbox: Bandcamp turns automated readers away, so Angus saves
# the Bandcamp Daily and Bandcamp Radio pages from his own browser into the
# Bandcamp folder of his Cowork copy of the project (Documents\Claude Cowork\
# back-announce\Bandcamp, since 14 Dec 2026; git ignores it), and this script
# publishes what the saved pages hold (gather.py --inbox, which never touches the
# network): the first of each page at once, the rest over the next week. Pages
# waiting there are published even when the day's run has already happened.

param([switch]$Force)
$ErrorActionPreference = 'Continue'
$base = Join-Path $env:LOCALAPPDATA 'BackAnnounce'
$repo = Join-Path $base 'repo'
$log = Join-Path $base 'laptop-substack.log'
$marker = Join-Path $base 'last-ok.txt'
$remote = 'https://github.com/angusthomaspaterson/back-announce.git'
New-Item -ItemType Directory -Force $base | Out-Null

function Log($m) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m" | Add-Content -Path $log -Encoding utf8 }

# The task also starts when Angus signs in or unlocks the laptop, because Windows doesn't
# always catch up a 5:30 run missed while asleep (20 Nov 2026). A day starts at 3 am, and
# once a run has succeeded in a day, later starts that day stop here. -Force runs anyway.
$today = (Get-Date).AddHours(-3).ToString('yyyy-MM-dd')
$ranToday = (Test-Path $marker) -and ((Get-Content $marker -ErrorAction SilentlyContinue) -eq $today)
# Saved pages waiting in the inbox (its shortcuts and notes don't count).
$inbox = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Claude Cowork\back-announce\Bandcamp'
function Get-Waiting { @(Get-ChildItem $inbox -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -notin '.url', '.cmd', '.lnk', '.txt', '.ini', '.tmp', '.crdownload' }) }
if (-not $Force -and $ranToday -and -not (Get-Waiting).Count) { exit 0 }
# The day's gather is done: only the inbox needs publishing.
$inboxOnly = (-not $Force) -and $ranToday

function Find-Tool($name, $candidates) {
    foreach ($c in $candidates) {
        $hit = Get-Item $c -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notmatch 'WindowsApps') { return $cmd.Source }
    return $null
}

$python = Find-Tool 'python' @("$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:ProgramFiles\Python3*\python.exe")
$git = Find-Tool 'git' @("$env:LOCALAPPDATA\GitHubDesktop\app-*\resources\app\git\cmd\git.exe", "$env:ProgramFiles\Git\cmd\git.exe")
if (-not $python -or -not $git) { Log "ERROR cannot find python ($python) or git ($git)"; exit 1 }

if (-not (Test-Path (Join-Path $repo '.git'))) {
    Log "cloning $remote"
    & $git clone -q $remote $repo 2>&1 | ForEach-Object { Log "  $_" }
    if (-not (Test-Path (Join-Path $repo '.git'))) { Log "ERROR clone failed"; exit 1 }
}
Set-Location $repo
& $git config user.name 'Back Announce laptop' | Out-Null
& $git config user.email 'angusthomaspaterson@users.noreply.github.com' | Out-Null
& $git config core.autocrlf false | Out-Null

$done = $false
$read = @(); $skipped = @()
for ($attempt = 1; $attempt -le 3 -and -not $done; $attempt++) {
    & $git fetch -q origin 2>&1 | ForEach-Object { Log "  fetch: $_" }
    & $git reset -q --hard origin/main 2>&1 | ForEach-Object { Log "  reset: $_" }
    $read = @(); $skipped = @()
    if ((Get-Waiting).Count) {
        $in = & $python gatherer/gather.py --data data --inbox $inbox 2>&1
        foreach ($line in $in) {
            if ("$line" -match '^READ (.+): [a-z0-9-]+, \d+ items$') { $read += $Matches[1]; Log "  inbox: $line" }
            elseif ("$line" -match '^SKIP (.+?): ') { $skipped += $Matches[1]; Log "  inbox: $line" }
            elseif ("$line" -match '^(OK|done)') { Log "  inbox: $line" }
        }
    }
    if (-not $inboxOnly) {
        $out = & $python gatherer/gather.py --data data --match substack.com,youtube.com 2>&1
        $out | Where-Object { "$_" -match '^(FAIL|done)' } | ForEach-Object { Log "  $_" }
    }
    $what = if ($inboxOnly) { 'Bandcamp pages from the inbox' } elseif ($read.Count) { 'Substack, YouTube and the Bandcamp inbox' } else { 'Substack and YouTube' }
    & $git add data/feed 'data/best-*.json' data/status.json data/bundle.json data/glance.json
    # Commit only when an item or a source's result changed, not just the run times.
    & $git diff --cached --quiet -- data/feed
    $feedChanged = ($LASTEXITCODE -ne 0)
    $statusChanged = @(& $git diff --cached -U0 -- data/status.json | Where-Object { $_ -match '^[+-]\s+"' -and $_ -notmatch '"(at|lastRun)":' }).Count -gt 0
    if (-not $feedChanged -and -not $statusChanged) { Log 'nothing changed'; $done = $true; break }
    $stamp = (Get-Date).ToString('ddd d MMM HH:mm', [Globalization.CultureInfo]::InvariantCulture) + ' AWST'
    $verb = if ($inboxOnly) { 'feed:' } else { 'feed: refresh' }
    & $git commit -q -m "$verb $what $stamp (laptop)" 2>&1 | ForEach-Object { Log "  commit: $_" }
    & $git push -q 2>&1 | ForEach-Object { Log "  push: $_" }
    if ($LASTEXITCODE -eq 0) { Log "pushed: $verb $what $stamp (laptop)"; $done = $true }
    else { Log "push rejected (attempt $attempt), starting again from the newest commit" }
}
if (-not $done) { Log 'ERROR gave up after 3 attempts' }
elseif (-not $inboxOnly) { Set-Content -Path $marker -Value $today -Encoding ascii }

# Saved pages are cleared out of the inbox only once their items are safely published:
# read ones into Done, anything else into Not recognised, so nothing is read twice.
if ($done -and ($read.Count -or $skipped.Count)) {
    $stampFile = Get-Date -Format 'yyyy-MM-dd HHmm'
    foreach ($pair in @(@($read, 'Done'), @($skipped, 'Not recognised'))) {
        foreach ($name in $pair[0]) {
            $from = Join-Path $inbox $name
            if (-not (Test-Path -LiteralPath $from)) { continue }
            $to = Join-Path $inbox $pair[1]
            New-Item -ItemType Directory -Force $to | Out-Null
            Move-Item -LiteralPath $from -Destination (Join-Path $to "$stampFile $name") -Force
            # "Webpage, Complete" leaves a folder of the page's pictures and scripts beside it.
            $assets = Join-Path $inbox ([IO.Path]::GetFileNameWithoutExtension($name) + '_files')
            if (Test-Path -LiteralPath $assets) { Remove-Item -LiteralPath $assets -Recurse -Force }
        }
    }
    # Keep the last dozen read pages.
    Get-ChildItem (Join-Path $inbox 'Done') -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -Skip 12 | Remove-Item -Force
    Log "inbox: $($read.Count) page(s) published, $($skipped.Count) not recognised"
}

# Start GitHub's daily gather of everything else, unless it has already started today.
# GitHub runs its own schedule (3:17 am) hours late, so this gets the full feed ready
# before breakfast whenever the laptop is on by then. When the laptop is off, GitHub's
# own run still happens; when the laptop comes on later, this sees that run and skips.
$gh = Find-Tool 'gh' @("$env:LOCALAPPDATA\Microsoft\WinGet\Packages\GitHub.cli_*\bin\gh.exe", "$env:ProgramFiles\GitHub CLI\gh.exe")
$slug = 'angusthomaspaterson/back-announce'
if ($inboxOnly) { }   # an inbox-only run: the day's gather has already been seen to
elseif (-not $gh) { Log 'no gh: GitHub gather not started (it will run on its own schedule)' }
else {
    $since = (Get-Date).Date.AddHours(3)      # today's 3 am, local (Perth) time
    if ((Get-Date) -lt $since) { $since = $since.AddDays(-1) }
    $json = & $gh run list -R $slug -w gather.yml -L 10 --json createdAt,status,conclusion 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $json) { Log 'could not read GitHub runs: gather not started' }
    else {
        # Windows PowerShell hands back the whole JSON array as one object; storing it first unrolls it.
        $list = ($json | Out-String | ConvertFrom-Json)
        $runs = @($list | Where-Object { ([datetime]$_.createdAt).ToLocalTime() -ge $since -and $_.conclusion -ne 'failure' -and $_.conclusion -ne 'cancelled' })
        if ($runs.Count) { Log "GitHub gather already ran or is running since $($since.ToString('d MMM HH:mm')): not started again" }
        else {
            & $gh workflow run gather.yml -R $slug 2>&1 | ForEach-Object { Log "  gh: $_" }
            if ($LASTEXITCODE -eq 0) { Log 'started GitHub gather' } else { Log 'ERROR could not start GitHub gather' }
        }
    }
}

# Keep the log to its last 400 lines.
$lines = Get-Content $log -ErrorAction SilentlyContinue
if ($lines -and $lines.Count -gt 400) { $lines | Select-Object -Last 400 | Set-Content -Path $log -Encoding utf8 }
exit $(if ($done) { 0 } else { 1 })
