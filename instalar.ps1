& {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $origen = $env:BLACKBOARD_MCP_ORIGEN
    if (-not $origen) {
        $origen = "https://github.com/eldemee/blackboard-learn-mcp/releases/download/v1.1.0/blackboard_learn_mcp-1.1.0-py3-none-any.whl"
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

    Write-Host "Instalando el conector de Blackboard..."
    uv tool install --force --python 3.12 --from $origen blackboard-learn-mcp
    if ($LASTEXITCODE -ne 0) {
        Write-Host "No se pudo instalar el conector de Blackboard. Revisa tu acceso a internet y vuelve a intentarlo."
        return
    }
    $programa = Join-Path (uv tool dir --bin).Trim() "blackboard-learn-mcp.exe"
    & $programa instalar --comando $programa
}
