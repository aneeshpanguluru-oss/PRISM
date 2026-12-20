param(
    [Parameter(Mandatory = $true)]
    [ValidateSet(
        "baseline",
        "dns_failure",
        "network_failure",
        "http_failure",
        "high_latency",
        "db_lock_contention"
    )]
    [string]$Scenario,

    [string]$SessionId = [guid]::NewGuid().ToString(),

    [ValidateRange(1, 10)]
    [int]$RoundIndex = 1
)

$projectRoot = Split-Path -Parent $PSScriptRoot
$composeFile = Join-Path $projectRoot "docker-compose.experiments.yml"

Push-Location $projectRoot
try {
    # `docker compose run` does not rebuild images automatically. Build the
    # local experiment images first so the controller always executes the
    # checked-out diagnostic and validation code.
    docker compose -f $composeFile build dns http-service controller lock-holder lock-waiter
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to build controlled experiment images"
    }

    docker compose -f $composeFile up -d dns http-service postgres

    if ($Scenario -eq "db_lock_contention") {
        docker compose -f $composeFile --profile lock-contention up -d lock-holder lock-waiter
    }

    docker compose -f $composeFile --profile manual run --rm `
        -e "PRISM_EXPERIMENT_SCENARIO=$Scenario" `
        -e "PRISM_COLLECTION_SESSION_ID=$SessionId" `
        -e "PRISM_COLLECTION_ROUND_INDEX=$RoundIndex" `
        controller
}
finally {
    # Include profile-scoped lock workers, otherwise Compose leaves their
    # stopped containers attached to the project network after lock tests.
    docker compose -f $composeFile --profile lock-contention --profile manual down -v --remove-orphans
    Pop-Location
}
