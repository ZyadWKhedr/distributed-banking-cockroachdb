# Run from the project root: .\scripts\verify-cluster.ps1
function Sql($node, $db, $query) {
  if ($db) { docker exec roach1 ./cockroach sql --insecure --host="${node}:26257" -d $db -e $query }
  else     { docker exec roach1 ./cockroach sql --insecure --host="${node}:26257" -e $query }
}

Write-Host "=== 1. Node status (expect 3 nodes, is_live = true) ===" -ForegroundColor Cyan
docker exec roach1 ./cockroach node status --ranges --insecure --host=roach1:26257

Write-Host "`n=== 2. Replication factor ===" -ForegroundColor Cyan
Sql roach1 $null "SHOW ZONE CONFIGURATION FROM RANGE default;"

Write-Host "`n=== 3. Replicas and leaseholders for accounts ===" -ForegroundColor Cyan
Sql roach1 $null "SHOW RANGES FROM TABLE banking_db.accounts;"

Write-Host "`n=== 4. Under-replicated ranges (expect 0) ===" -ForegroundColor Cyan
Sql roach1 $null "SELECT count(*) AS under_replicated FROM crdb_internal.ranges WHERE array_length(replicas, 1) < 3;"

Write-Host "`n=== 5. Replication test: write on roach1, read on roach2 and roach3 ===" -ForegroundColor Cyan
Sql roach1 banking_db "INSERT INTO accounts (owner_name, balance) VALUES ('replication-test', 1.00);"
Write-Host "-- read via roach2:"
Sql roach2 banking_db "SELECT owner_name, balance FROM accounts WHERE owner_name = 'replication-test';"
Write-Host "-- read via roach3:"
Sql roach3 banking_db "SELECT owner_name, balance FROM accounts WHERE owner_name = 'replication-test';"
Sql roach1 banking_db "DELETE FROM accounts WHERE owner_name = 'replication-test';"
Write-Host "`nDone."
