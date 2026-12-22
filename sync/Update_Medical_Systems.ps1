$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
$engine = Join-Path $PSScriptRoot 'sync_systems.py'
if (-not (Test-Path -LiteralPath $python)) {
    Write-Host "Python environment is missing. Follow the setup in $PSScriptRoot\README.md."
    [void](Read-Host 'Press Enter to exit')
    exit 1
}

function Select-MedicalSystem {
    $systems = @(& $python -B $engine list)
    if ($LASTEXITCODE -ne 0) { return }
    for ($i = 0; $i -lt $systems.Count; $i++) {
        Write-Host ('  [{0}] {1}' -f ($i + 1), ($systems[$i] -split '\t', 2)[1])
    }
    $choice = 0
    if ([int]::TryParse((Read-Host 'Choose a system number or press Enter to cancel'), [ref]$choice) -and
        $choice -ge 1 -and $choice -le $systems.Count) {
        return ($systems[$choice - 1] -split '\t', 2)[0]
    }
}

do {
    Write-Host ''
    Write-Host 'Genes on a Fork | Update Medical Systems'
    Write-Host '[1] Check all registered documents for changes'
    Write-Host '[2] Preview and update an individual system'
    Write-Host '[3] Preview and update all changed systems'
    Write-Host '[4] View synchronization history'
    Write-Host '[5] Roll back a previous update'
    Write-Host '[6] Check or connect Google authentication'
    Write-Host '[7] Register and import a new Google Doc'
    Write-Host '[8] Exit'
    $option = Read-Host 'Choose an option'
    switch ($option) {
        '1' { & $python -B $engine check --all }
        '2' {
            $selected = Select-MedicalSystem
            if ($selected) {
                & $python -B $engine preview $selected
                if ($LASTEXITCODE -eq 0) {
                    $registry = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'registry.json') | ConvertFrom-Json
                    $id = $registry.PSObject.Properties[$selected].Value.lastPreview
                    $preview = Join-Path $PSScriptRoot "staging/$selected/$id/preview.html"
                    if ((Read-Host 'Open the preview? Type y') -eq 'y') { Invoke-Item -LiteralPath $preview }
                    $pilot = $registry.PSObject.Properties['genitourinary-system'].Value.lastSuccessfulSync
                    if (-not $pilot) {
                        Write-Host 'First publication requires the separate pilot approval and the command in README.md.'
                    } elseif ((Read-Host 'Continue to publication confirmation? Type y') -eq 'y') {
                        & $python -B $engine update $selected --preview $id
                    }
                }
            }
        }
        '3' { & $python -B $engine update --all-changed }
        '4' { & $python -B $engine history }
        '5' {
            $selected = Select-MedicalSystem
            if ($selected) {
                & $python -B $engine history $selected
                $version = Read-Host 'Enter a version ID or press Enter for the previous version'
                if ($version) { & $python -B $engine rollback $selected --version $version }
                else { & $python -B $engine rollback $selected }
            }
        }
        '6' { & $python -B $engine auth }
        '7' {
            $url = Read-Host 'Paste the Google Docs URL or press Enter to cancel'
            if (-not $url.Trim()) { continue }
            $name = Read-Host 'Enter the system name or press Enter to cancel'
            if (-not $name.Trim()) { continue }
            $result = @(& $python -B $engine preview-new "--url=$url" "--name=$name" |
                ForEach-Object { Write-Host $_; $_ })
            if ($LASTEXITCODE -eq 0 -and $result.Count -gt 0 -and
                $result[-1] -match '^([a-z0-9][a-z0-9-]*)\t([a-f0-9]{32})$') {
                $key = $Matches[1]
                $id = $Matches[2]
                Invoke-Item -LiteralPath (Join-Path $PSScriptRoot "staging/$key/$id/preview.html")
                & $python -B $engine install-new $key --preview $id
            }
        }
        '8' { break }
        default { Write-Host 'Choose a number from 1 through 8.' }
    }
} while ($option -ne '8')

