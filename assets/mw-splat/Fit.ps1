[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$InputPath,
    [Parameter(Mandatory)][string]$OutputPath,
    [ValidateRange(1, 100000)][int]$Splats = 80,
    [ValidateRange(0, 8192)][int]$DisplayWidth = 0,
    [switch]$PreserveInnerDetail,
    [string]$FocusPath,
    [ValidateRange(2, 8)][int]$Attempts = 4,
    [ValidateRange(1, 10000000)][int]$Iterations = 4200,
    [ValidateRange(0, 10000000)][int]$Refine = 1600,
    [string]$PythonPath,
    [switch]$SkipLowCount,
    [switch]$NativeShapes,
    [switch]$RequireCleanEdges,
    [switch]$AutoBudget,
    [ValidateRange(1, 100000)][int]$StartSplats,
    [switch]$SplitParts,
    [switch]$LineArt,
    [switch]$PaintedArt,
    [switch]$Illustration,
    [string]$CompressNativePath,
    [ValidateRange(2,100000)][int]$WorkingSplats,
    [switch]$NoRequireCleanEdges
)

$ErrorActionPreference = 'Stop'
if ($PSBoundParameters.ContainsKey('RequireCleanEdges') -and $PSBoundParameters.ContainsKey('NoRequireCleanEdges')) {
    throw 'Choose either RequireCleanEdges or NoRequireCleanEdges.'
}
if ($PaintedArt -and -not $Illustration) {
    if ($LineArt) { throw 'Choose PaintedArt for colour artwork or LineArt for two flat paints.' }
    if ($NoRequireCleanEdges -or ($PSBoundParameters.ContainsKey('RequireCleanEdges') -and -not $RequireCleanEdges)) {
        throw 'PaintedArt requires strict edge and material checks.'
    }
    $NativeShapes = $true
    $PreserveInnerDetail = $true
}
if (-not $Illustration -and $PreserveInnerDetail -and $DisplayWidth -eq 0) {
    throw 'PreserveInnerDetail requires DisplayWidth.'
}
if (-not $PythonPath) {
    $PythonPath = (Get-Command python -ErrorAction Stop).Source
}

if ($Illustration) {
    foreach ($other in @('LineArt','PaintedArt','CompressNativePath','WorkingSplats','AutoBudget','StartSplats','FocusPath','SkipLowCount','SplitParts','NativeShapes','RequireCleanEdges','NoRequireCleanEdges','PreserveInnerDetail','Attempts')) {
        if ($PSBoundParameters.ContainsKey($other) -and $PSBoundParameters[$other]) {
            throw "Illustration fits the input directly. The option $other belongs to the other fitting modes."
        }
    }
    $illustrationArgs = @(
        (Join-Path $PSScriptRoot 'illustration_fit.py'),
        '--input', (Resolve-Path -LiteralPath $InputPath).Path,
        '--output', $OutputPath, '--splats', $Splats, '--sprite-width', $DisplayWidth
    )
    if ($PSBoundParameters.ContainsKey('Iterations')) { $illustrationArgs += @('--iters', $Iterations) }
    if ($PSBoundParameters.ContainsKey('Refine')) { $illustrationArgs += @('--refine', $Refine) }
    & $PythonPath @illustrationArgs
    if ($LASTEXITCODE -ne 0) { throw "Illustration fitting exited with code $LASTEXITCODE." }
    return
}
if ($AutoBudget -and -not $PSBoundParameters.ContainsKey('Splats')) { $Splats = 128 }
if ($LineArt -and $CompressNativePath) {
    throw 'LineArt starts from the input image. Choose either LineArt or CompressNativePath.'
}
if ($PSBoundParameters.ContainsKey('WorkingSplats') -and (($CompressNativePath) -or (-not $LineArt -and -not $PaintedArt))) {
    throw 'WorkingSplats sets the initial budget when fitting a PNG with LineArt or PaintedArt.'
}
if ($LineArt -or $CompressNativePath) {
    $paintArgs = @(
        (Join-Path $PSScriptRoot 'compress_art.py'),
        '--input', (Resolve-Path -LiteralPath $InputPath).Path,
        '--output', $OutputPath, '--splats', $Splats, '--sprite-width', $DisplayWidth
    )
    if ($CompressNativePath) { $paintArgs += @('--model', (Resolve-Path -LiteralPath $CompressNativePath).Path) }
    if ($FocusPath) { $paintArgs += @('--focus', (Resolve-Path -LiteralPath $FocusPath).Path) }
    if ($PSBoundParameters.ContainsKey('WorkingSplats')) { $paintArgs += @('--seed-splats', $WorkingSplats) }
    if ($AutoBudget) { $paintArgs += '--auto' }
    if ($PreserveInnerDetail) { $paintArgs += '--preserve-inner-detail' }
    & $PythonPath @paintArgs
    if ($LASTEXITCODE -ne 0) { throw "原生图元优化未导出。上方输出给出了诊断信息，退出码 $LASTEXITCODE。" }
    return
}
$fitArgs = @(
    (Join-Path $PSScriptRoot 'fit_edges.py'),
    '--learn', (Join-Path $PSScriptRoot 'win64/learn.exe'),
    '--input', (Resolve-Path -LiteralPath $InputPath).Path,
    '--output', $OutputPath,
    '--splats', $Splats,
    '--attempts', $Attempts,
    '--iters', $Iterations,
    '--refine', $Refine
)
if ($DisplayWidth -gt 0) { $fitArgs += @('--sprite-width', $DisplayWidth) }
if ($PreserveInnerDetail) { $fitArgs += '--preserve-inner-detail' }
if ($SkipLowCount) { $fitArgs += '--skip-low-count' }
if ($NativeShapes) { $fitArgs += '--native-shapes' }
if ($PaintedArt) { $fitArgs += '--painted-art' }
if ($PSBoundParameters.ContainsKey('WorkingSplats')) { $fitArgs += @('--working-splats', $WorkingSplats) }
if ($AutoBudget) { $fitArgs += '--auto-budget' }
if ($SplitParts) { $fitArgs += '--split-parts' }
if ($PSBoundParameters.ContainsKey('StartSplats')) { $fitArgs += @('--start-splats', $StartSplats) }
if ($NoRequireCleanEdges) { $fitArgs += '--no-require-clean-edges' }
elseif ($PSBoundParameters.ContainsKey('RequireCleanEdges')) {
    if ($RequireCleanEdges) { $fitArgs += '--require-clean-edges' }
    else { $fitArgs += '--no-require-clean-edges' }
}
if ($FocusPath) { $fitArgs += @('--focus', (Resolve-Path -LiteralPath $FocusPath).Path) }

& $PythonPath @fitArgs
if ($LASTEXITCODE -eq 3) {
    throw "边缘检查未通过。诊断预览的位置见上方输出。"
}
if ($LASTEXITCODE -eq 4) {
    throw "原图材质或细节复核未通过。诊断预览的位置见上方输出。"
}
if ($LASTEXITCODE -ne 0) {
    throw "mw_splat exited with code $LASTEXITCODE"
}
