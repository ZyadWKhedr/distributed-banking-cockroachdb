#!/bin/bash
# Stop the node that holds the lease on the accounts table (the hard case), then bring it back.
# Run while tools/recovery_test.py is running in another terminal. Default (insecure) cluster only.
set -eu
query="SELECT n.address FROM [SHOW RANGES FROM TABLE banking_db.accounts WITH DETAILS] r
       JOIN crdb_internal.gossip_nodes n ON n.node_id = r.lease_holder LIMIT 1"
address=$(docker exec roach1 /cockroach/cockroach sql --insecure --host=roach1:26257 --format=csv -e "$query" | tail -n 1)
node=${address%%:*}
echo "Leaseholder of accounts is $node. Stopping it."
docker stop "$node"
sleep 30
echo "Starting $node again."
docker start "$node"
