param(
    [switch]$Check,
    [switch]$ImportExisting,
    [switch]$DryRun,
    [switch]$SkipAgents,
    [switch]$SkipConnector,
    [string]$EnvFile = ".env",
    [string]$Subscription,
    [string]$ResourceGroup
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $repoRoot

$argsList = @("scripts/deploy_solution.py", "--env-file", $EnvFile)
if ($ImportExisting) { $argsList += "--import-existing" }
if ($Check) { $argsList += "--check" }
if ($DryRun) { $argsList += "--dry-run" }
if ($SkipAgents) { $argsList += "--skip-agents" }
if ($SkipConnector) { $argsList += "--skip-connector" }
if ($Subscription) { $argsList += @("--subscription", $Subscription) }
if ($ResourceGroup) { $argsList += @("--resource-group", $ResourceGroup) }

python @argsList