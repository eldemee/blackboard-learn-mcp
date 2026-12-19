& {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $origen = $env:BLACKBOARD_MCP_ORIGEN
    if (-not $origen) {
        $origen = "https://github.com/eldemee/blackboard-learn-mcp/releases/download/v1.3.4/blackboard_learn_mcp-1.3.4-py3-none-any.whl"
    }

    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host "Preparando el equipo..."
        $ps = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
        & $ps -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
        $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
        if ($LASTEXITCODE -ne 0 -or -not (Get-Command uv -ErrorAction SilentlyContinue)) {
            Write-Host "No se pudo instalar uv. Revisa tu acceso a internet y vuelve a intentarlo."
            return
        }
    }

    if (Get-Process -Name "blackboard-learn-mcp" -ErrorAction SilentlyContinue) {
        Write-Host "El conector está abierto en alguna IA (Claude, Codex, VS Code...). Cierra esas apps y vuelve a ejecutar el comando."
        return
    }

    Write-Host "Instalando el conector de Blackboard..."
    uv tool install --force --python 3.12 --from $origen blackboard-learn-mcp
    if ($LASTEXITCODE -ne 0) {
        Write-Host "No se pudo instalar el conector de Blackboard. Cierra tus IAs, revisa tu conexión a internet y vuelve a ejecutar el comando."
        return
    }
    $programa = Join-Path (uv tool dir --bin).Trim() "blackboard-learn-mcp.exe"
    & $programa instalar --comando $programa
}
