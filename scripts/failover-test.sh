#!/bin/bash
# Node-failure demo. Run from the project root: bash scripts/failover-test.sh
SQL="docker exec roach1 ./cockroach sql --insecure --host=haproxy:26257 -d banking_db"

gateways() {  # show which node each new connection lands on
  for i in 1 2 3 4 5 6; do
    $SQL --format=csv -e "SELECT crdb_internal.node_id() AS gateway_node;" | tail -n 1
  done | sort | uniq -c
}

echo "=== BEFORE: connections via HAProxy (count per gateway node) ==="
gateways

echo; echo ">>> Stopping roach3..."
docker stop roach3
sleep 10   # leases on roach3 need a few seconds to move

echo; echo "=== DURING: cluster still serves reads and writes with 2/3 nodes ==="
gateways
$SQL -e "INSERT INTO accounts (owner_name, balance) VALUES ('failover-test', 5.00);"
$SQL -e "SELECT count(*) AS accounts_total FROM accounts;"
docker exec roach1 ./cockroach node status --insecure --host=roach1:26257

echo; echo ">>> Restarting roach3..."
docker start roach3
sleep 20

echo; echo "=== AFTER: node rejoined ==="
docker exec roach1 ./cockroach node status --ranges --insecure --host=roach1:26257
$SQL -e "DELETE FROM accounts WHERE owner_name = 'failover-test';"
echo "Done."
