# Node-failure demo. Run from the project root: .\scripts\failover-test.ps1
function SqlHA($query, $extra) {
  docker exec roach1 ./cockroach sql --insecure --host=haproxy:26257 -d banking_db $extra -e $query
}
function Gateways {
  1..6 | ForEach-Object {
    docker exec roach1 ./cockroach sql --insecure --host=haproxy:26257 -d banking_db --format=csv -e "SELECT crdb_internal.node_id() AS gateway_node;" | Select-Object -Last 1
  } | Group-Object | ForEach-Object { "{0} connection(s) -> node {1}" -f $_.Count, $_.Name }
}

Write-Host "=== BEFORE: connections via HAProxy ===" -ForegroundColor Cyan
Gateways

Write-Host "`n>>> Stopping roach3..." -ForegroundColor Yellow
docker stop roach3
Start-Sleep -Seconds 10

Write-Host "`n=== DURING: cluster still serves reads and writes with 2/3 nodes ===" -ForegroundColor Cyan
Gateways
SqlHA "INSERT INTO accounts (owner_name, balance) VALUES ('failover-test', 5.00);"
SqlHA "SELECT count(*) AS accounts_total FROM accounts;"
docker exec roach1 ./cockroach node status --insecure --host=roach1:26257

Write-Host "`n>>> Restarting roach3..." -ForegroundColor Yellow
docker start roach3
Start-Sleep -Seconds 20

Write-Host "`n=== AFTER: node rejoined ===" -ForegroundColor Cyan
docker exec roach1 ./cockroach node status --ranges --insecure --host=roach1:26257
SqlHA "DELETE FROM accounts WHERE owner_name = 'failover-test';"
Write-Host "Done."
