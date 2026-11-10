[CmdletBinding(SupportsShouldProcess=$true)]
param(
    [string]$TargetRoot = 'B:\Git\PW146RUUnpackedAssets\gfx',
    [string]$TranslationRoot = (Join-Path $PSScriptRoot 'gfx_translation_bundle'),
    [switch]$Overwrite
)
$ErrorActionPreference = 'Stop'
$TargetRoot = [IO.Path]::GetFullPath($TargetRoot)
$TranslationRoot = [IO.Path]::GetFullPath($TranslationRoot)
if (-not (Test-Path -LiteralPath $TargetRoot -PathType Container)) { throw "Target folder not found: $TargetRoot" }
if (-not (Test-Path -LiteralPath $TranslationRoot -PathType Container)) { throw "Translation bundle not found: $TranslationRoot" }
$utf8 = New-Object System.Text.UTF8Encoding($false)
$files = @(Get-ChildItem -LiteralPath $TranslationRoot -Filter 'tr.txt' -File -Recurse -Force)
if ($files.Count -eq 0) { throw "No tr.txt files found in bundle: $TranslationRoot" }
$operations = @()
foreach ($file in $files) {
    $relative = $file.FullName.Substring($TranslationRoot.TrimEnd('\').Length).TrimStart('\')
    $relativeDir = Split-Path -Parent $relative
    $destinationDir = if ([string]::IsNullOrEmpty($relativeDir)) { $TargetRoot } else { Join-Path $TargetRoot $relativeDir }
    $destination = Join-Path $destinationDir 'tr.txt'
    $resolvedTarget = [IO.Path]::GetFullPath($destination)
    if (-not $resolvedTarget.StartsWith($TargetRoot.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -and $resolvedTarget -ne (Join-Path $TargetRoot 'tr.txt')) { throw "Refusing destination outside target: $resolvedTarget" }
    if (-not (Test-Path -LiteralPath $destinationDir -PathType Container)) { throw "Source directory no longer exists: $destinationDir" }
    if ((Test-Path -LiteralPath $destination) -and -not $Overwrite) { throw "File already exists (use -Overwrite to replace): $destination" }
    $operations += [pscustomobject]@{ Source = $file.FullName; Destination = $destination }
}
foreach ($operation in $operations) {
    if ($PSCmdlet.ShouldProcess($operation.Destination, 'Write translation file')) {
        [IO.File]::WriteAllText($operation.Destination, [IO.File]::ReadAllText($operation.Source, [Text.Encoding]::UTF8), $utf8)
    }
}
Write-Host "Processed $($operations.Count) translation files."
