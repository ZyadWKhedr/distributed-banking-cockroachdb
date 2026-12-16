#!/bin/bash
# One-shot init job (runs inside the "init" container). Safe to re-run.
set -u
CRDB=/cockroach/cockroach
HOST=roach1:26257
AUTH=${CRDB_AUTH:---insecure}

ok=0
for i in $(seq 1 60); do
  out=$($CRDB init $AUTH --host=$HOST 2>&1) && { echo "Cluster initialized."; ok=1; break; }
  if echo "$out" | grep -qi "already been initialized"; then
    echo "Cluster was already initialized."; ok=1; break
  fi
  echo "Waiting for roach1 ($i/60)..."; sleep 2
done
[ "$ok" = "1" ] || { echo "ERROR: could not initialize cluster"; exit 1; }

ready=0
for i in $(seq 1 90); do
  if err=$($CRDB sql $AUTH --host=$HOST -e "SELECT 1" 2>&1 >/dev/null); then ready=1; break; fi
  echo "Waiting for SQL layer ($i/90): $(echo "$err" | head -n 1)"; sleep 2
done
[ "$ready" = "1" ] || { echo "ERROR: SQL layer never became ready"; exit 1; }

echo "Applying Person 1 schema (stripping UTF-8 BOM if present)..."
sed '1s/^\xEF\xBB\xBF//' /schema/01_init.sql | $CRDB sql $AUTH --host=$HOST || { echo "ERROR: schema failed"; exit 1; }

echo "Setting replication factor to 3..."
$CRDB sql $AUTH --host=$HOST -e "ALTER RANGE default CONFIGURE ZONE USING num_replicas = 3;" || exit 1
$CRDB sql $AUTH --host=$HOST -e "ALTER DATABASE banking_db CONFIGURE ZONE USING num_replicas = 3;" || exit 1

echo "Init complete."
