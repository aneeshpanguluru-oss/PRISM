param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("BuildImages", "StartSession", "RunRound", "StopSession")]
    [string]$Action,
    [ValidateSet("baseline", "dns_failure", "network_failure", "http_failure", "high_latency", "db_lock_contention")]
    [string]$Scenario = "baseline",
    [string]$SessionId,
    [ValidateRange(1, 10)]
    [int]$RoundIndex = 1
)

# Explicit session harness.  It never touches host networking and every
# session receives a distinct Compose project, network, and disposable volume.
$projectRoot = Split-Path -Parent $PSScriptRoot
$composeFile = Join-Path $projectRoot "docker-compose.experiments.yml"
if ($SessionId) {
    $safeSession = ($SessionId -replace "[^A-Za-z0-9]", "").ToLowerInvariant()
    $env:COMPOSE_PROJECT_NAME = "prism-session-$safeSession"
}

Push-Location $projectRoot
try {
    switch ($Action) {
        "BuildImages" {
            docker compose -f $composeFile build dns http-service controller lock-holder lock-waiter
            if ($LASTEXITCODE -ne 0) { throw "Failed to build controlled experiment images" }
        }
        "StartSession" {
            docker compose -f $composeFile up -d dns http-service postgres
            if ($LASTEXITCODE -ne 0) { throw "Failed to start isolated controlled session" }
            # `up` honours service_healthy dependencies; explicitly wait here so
            # failure is reported before any round or label can be produced.
            docker compose -f $composeFile up --wait --wait-timeout 45 dns http-service postgres
            if ($LASTEXITCODE -ne 0) { throw "Controlled session services were not healthy" }
        }
        "RunRound" {
            if ($Scenario -eq "db_lock_contention") {
                # A previous forced worker stop may have skipped Python's
                # finally handler.  Clear only this disposable session volume's
                # two synchronization markers before creating fresh workers.
                docker compose -f $composeFile --profile lock-contention run --rm --no-deps --entrypoint sh lock-holder -c "rm -f /state/lock-holder-acquired /state/lock-waiter-attempting"
                if ($LASTEXITCODE -ne 0) { throw "Failed to reset lock-worker markers" }
                # Workers are deliberately fresh per round.  Their bounded
                # transactions are independently checked by the controller.
                docker compose -f $composeFile --profile lock-contention up -d lock-holder lock-waiter
                if ($LASTEXITCODE -ne 0) { throw "Failed to start fresh lock workers" }
            }
            try {
                docker compose -f $composeFile --profile manual run --rm `
                    -e "PRISM_EXPERIMENT_SCENARIO=$Scenario" `
                    -e "PRISM_COLLECTION_SESSION_ID=$SessionId" `
                    -e "PRISM_COLLECTION_ROUND_INDEX=$RoundIndex" controller
                if ($LASTEXITCODE -ne 0) { throw "Controlled round failed" }
            }
            finally {
                if ($Scenario -eq "db_lock_contention") {
                    # Stop/remove workers so a subsequent round cannot inherit
                    # a transaction, marker, or wait state.
                    docker compose -f $composeFile --profile lock-contention rm -fsv lock-holder lock-waiter
                    if ($LASTEXITCODE -ne 0) { throw "Failed to remove lock workers" }
                    # A removed worker must not leave a backend transaction or
                    # wait event behind before the next observation begins.
                    $lockBackends = docker compose -f $composeFile exec -T postgres psql -U prism -d prism -tAc "SELECT count(*) FROM pg_stat_activity WHERE application_name IN ('prism-lock-holder', 'prism-lock-waiter');"
                    if ($LASTEXITCODE -ne 0 -or "$lockBackends".Trim() -ne "0") {
                        throw "Residual PostgreSQL lock-worker state detected"
                    }
                    docker compose -f $composeFile --profile lock-contention run --rm --no-deps --entrypoint sh lock-holder -c "test ! -e /state/lock-holder-acquired -a ! -e /state/lock-waiter-attempting"
                    if ($LASTEXITCODE -ne 0) { throw "Residual lock-worker marker state detected" }
                }
            }
        }
        "StopSession" {
            docker compose -f $composeFile --profile lock-contention --profile manual down -v --remove-orphans
            if ($LASTEXITCODE -ne 0) { throw "Controlled session cleanup failed" }
        }
    }
}
finally {
    Pop-Location
}
