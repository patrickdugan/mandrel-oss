param(
  [string]$MandrelUrl = $(if ($env:MANDREL_URL) { $env:MANDREL_URL } else { "http://localhost:8080" }),
  [string]$ActorId = $(if ($env:MANDREL_ACTOR_ID) { $env:MANDREL_ACTOR_ID } else { "goose" }),
  [string]$GooseConfigDir = $(if ($env:GOOSE_CONFIG_DIR) { $env:GOOSE_CONFIG_DIR } else { Join-Path $env:APPDATA "Block\goose\config" })
)

$ErrorActionPreference = "Stop"

$trimmed = $MandrelUrl.TrimEnd("/")
$mcpUri = if ($trimmed.EndsWith("/mcp")) { $trimmed } else { "$trimmed/mcp" }
$configFile = Join-Path $GooseConfigDir "config.yaml"

if (-not (Test-Path $GooseConfigDir)) {
  New-Item -ItemType Directory -Path $GooseConfigDir -Force | Out-Null
}

$existing = if (Test-Path $configFile) { Get-Content -Path $configFile -Raw } else { "" }
if ($existing -match "(?m)^  mandrel:") {
  Write-Host "Mandrel extension is already present in $configFile"
  exit 0
}

$block = @"
  mandrel:
    enabled: true
    type: streamable_http
    name: mandrel
    display_name: Mandrel Memory Graph
    description: Persistent typed-edge knowledge graph, decisions, tasks, and story recall (Treewalker)
    uri: $mcpUri
    timeout: 60
    headers:
      Authorization: "Bearer `${MANDREL_TOKEN}"
      X-Actor-ID: "$ActorId"
    bundled: false
"@

if ($existing -notmatch "(?m)^extensions:") {
  $block = "extensions:`n$block"
}

Add-Content -Path $configFile -Value "`n$block"
Write-Host "Registered Mandrel MCP extension ($mcpUri) in $configFile"
Write-Host "Set MANDREL_TOKEN in your environment before launching Goose."
