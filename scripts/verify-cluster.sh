#!/bin/bash
# Run from the project root on your machine: bash scripts/verify-cluster.sh
SQL="docker exec roach1 ./cockroach sql --insecure"

echo "=== 1. Node status (expect 3 nodes, is_live = true) ==="
docker exec roach1 ./cockroach node status --ranges --insecure --host=roach1:26257

echo; echo "=== 2. Replication factor ==="
$SQL --host=roach1:26257 -e "SHOW ZONE CONFIGURATION FROM RANGE default;"

echo; echo "=== 3. Replicas and leaseholders for the accounts table ==="
$SQL --host=roach1:26257 -e "SHOW RANGES FROM TABLE banking_db.accounts;"

echo; echo "=== 4. Under-replicated ranges (expect 0) ==="
$SQL --host=roach1:26257 -e "SELECT count(*) AS under_replicated FROM crdb_internal.ranges WHERE array_length(replicas, 1) < 3;"

echo; echo "=== 5. Replication test: write on roach1, read on roach2 and roach3 ==="
$SQL --host=roach1:26257 -d banking_db -e "INSERT INTO accounts (owner_name, balance) VALUES ('replication-test', 1.00);"
echo "-- read via roach2:"
$SQL --host=roach2:26257 -d banking_db -e "SELECT owner_name, balance FROM accounts WHERE owner_name = 'replication-test';"
echo "-- read via roach3:"
$SQL --host=roach3:26257 -d banking_db -e "SELECT owner_name, balance FROM accounts WHERE owner_name = 'replication-test';"
$SQL --host=roach1:26257 -d banking_db -e "DELETE FROM accounts WHERE owner_name = 'replication-test';"
echo; echo "Done."
