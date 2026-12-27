# Compares two Horizon builds (old, new) on this PC. Everything it writes goes under -Root.
#   pc-test.ps1 -Root <new folder with old\ and new\ builds> -Resources <prepared 26.4.1 folder> [-Rounds 3] [-Distances 8,12] [-Gpu intel]
# No window, no sound. The player's own Horizon folders are only read (the resources).
param([Parameter(Mandatory)][string]$Root, [Parameter(Mandatory)][string]$Resources,
      [int]$Rounds = 3, [int[]]$Distances = @(8, 12), [int]$Width = 1280, [int]$Height = 720, [int]$FlySeconds = 30,
      # Which graphics chip: intel or nvidia (hides the other maker's Vulkan driver from the test game only), or any.
      [ValidateSet('intel', 'nvidia', 'any')][string]$Gpu = 'intel')
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path $Root).Path; $Resources = (Resolve-Path $Resources).Path
$ext = if ($env:OS -eq 'Windows_NT') { '.exe' } else { '' }
$csv = Join-Path $Root "results-$Gpu.csv"
if ($Gpu -ne 'any') {
    $env:HORIZON_GRAPHICS_API = 'vulkan'
    $env:VK_LOADER_DRIVERS_DISABLE = if ($Gpu -eq 'intel') { '*nv*' } else { '*igvk*,*intel*' }
}
$env:HORIZON_NO_AUDIO = '1'; $env:HORIZON_LAUNCHER_NO_SELF_UPDATE = '1'

function Ctl([string[]]$a) {
    $ErrorActionPreference = 'Continue'  # Windows PowerShell turns a program's stderr into an error otherwise
    $text = & $script:ctl --socket $script:sock @a 2>$null | Out-String
    try { $text | ConvertFrom-Json } catch { $null }
}
function WaitFor([scriptblock]$ok, [int]$seconds, [string]$what) {
    $end = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $end) { if (& $ok) { return }; Start-Sleep -Milliseconds 250 }
    throw "timeout: $what"
}
function Frames($r) {
    $f = @($r.frame_ms | ForEach-Object { [double]$_ } | Sort-Object)
    if ($f.Count -eq 0) { throw 'no frame times in the reply' }
    $sum = ($f | Measure-Object -Sum).Sum
    [ordered]@{ fps = [math]::Round(1000 * $f.Count / $sum, 1); p50 = $f[[int][math]::Floor(0.5 * ($f.Count - 1))]
        p99 = $f[[int][math]::Floor(0.99 * ($f.Count - 1))]; worst = $f[-1]
        over50 = @($f | Where-Object { $_ -gt 50 }).Count; frames = $f.Count }
}
function Run([string]$build, [int]$rd, [int]$round) {
    $dir = Join-Path $Root "run-$Gpu-$build-rd$rd-$round"
    $game = Join-Path $dir 'game'; New-Item -ItemType Directory $game | Out-Null
    foreach ($k in 'HORIZON_HOME', 'HORIZON_LAUNCHER_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME') {
        $p = Join-Path $dir $k.ToLower(); New-Item -ItemType Directory $p | Out-Null; Set-Item "env:$k" $p
    }
    $opts = "renderDistance:$rd", 'simulationDistance:5', 'maxFps:260', 'enableVsync:false', 'tutorialStep:none',
        'onboardAccessibility:false', 'pauseOnLostFocus:false', 'renderClouds:"false"', 'particles:2', 'entityShadows:false',
        'biomeBlendRadius:0', 'mipmapLevels:0', 'entityDistanceScaling:0.5', 'weatherRadius:3'
    [IO.File]::WriteAllText((Join-Path $game 'options.txt'), ($opts -join "`n") + "`n")
    $script:ctl = Join-Path $Root "$build/horizon-ctl$ext"; $script:sock = Join-Path $dir 'c.sock'
    $started = $null
    try {
        $started = Ctl @('launch', '--game', (Join-Path $Root "$build/horizon-client$ext"), '--offscreen', '--width', "$Width", '--height', "$Height",
            '--render-distance', "$rd", '--resources', $Resources, '--game-dir', $game)
        if (-not $started.pid) { throw "did not start: $($started | ConvertTo-Json -Compress)" }
        WaitFor { (Ctl 'status').screen -eq 'title' } 180 'title screen'
        $card = (Ctl 'status').renderer.gpu
        if ($Gpu -ne 'any' -and $card -notmatch $Gpu) { throw "wrong graphics chip: $card" }
        Ctl @('open', 'w', '1234', 'creative') | Out-Null
        WaitFor { $s = Ctl 'status'; $s.player -and $s.pending_chunks -eq 0 -and $s.chunks -gt 100 } 240 'world'
        Ctl @('command', 'gamemode spectator') | Out-Null; Ctl @('command', 'time set noon') | Out-Null
        Start-Sleep 15
        $still = Ctl 'memory'; $stand = Frames (Ctl @('bench', '10', 'raw'))
        $p = (Ctl 'status').player; $x = [math]::Floor($p.x); $z = [math]::Floor($p.z)
        $fly = Frames (Ctl @('fly', "$x", '120', "$z", "$($x + 600)", '120', "$z", "$FlySeconds", '20', 'raw'))
        Start-Sleep 5
        $flown = Ctl 'memory'
        $still | ConvertTo-Json -Depth 20 | Set-Content (Join-Path $dir 'memory-still.json')
        $flown | ConvertTo-Json -Depth 20 | Set-Content (Join-Path $dir 'memory-flown.json')
        Ctl 'status' | ConvertTo-Json -Depth 20 | Set-Content (Join-Path $dir 'status.json')
        $row = [ordered]@{ gpu = $card; build = $build; distance = $rd; round = $round }
        foreach ($k in $stand.Keys) { $row["stand_$k"] = $stand[$k] }
        foreach ($k in $fly.Keys) { $row["fly_$k"] = $fly[$k] }
        [pscustomobject]$row | Export-Csv $csv -Append -NoTypeInformation
        [pscustomobject]$row | Format-List | Out-String | Write-Output
    } finally {
        Ctl 'quit' | Out-Null
        if ($started.pid) {
            # Only the game this run started, by its own process id.
            $g = Get-Process -Id $started.pid -ErrorAction SilentlyContinue
            if ($g -and -not $g.WaitForExit(20000)) { $g.Kill() }
        }
    }
}
# One warm-up that is not counted (shader caches), then old/new in turns, the order swapped every round.
foreach ($b in 'old', 'new') { Run $b $Distances[0] 0 }
foreach ($rd in $Distances) {
    for ($i = 1; $i -le $Rounds; $i++) {
        $order = if ($i % 2) { 'old', 'new' } else { 'new', 'old' }
        foreach ($b in $order) { Run $b $rd $i }
    }
}
"done: $csv"
