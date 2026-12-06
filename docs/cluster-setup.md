# 2: CockroachDB Cluster & Infrastructure

**Database:** CockroachDB v23.1 (`cockroachdb/cockroach:v23.1.30`) | **Runtime:** Docker Compose | **Load balancer:** HAProxy 2.8

## 1. Architecture

```
 App (Person 3)  --->  HAProxy :26257  --->  roach1 :26257
                          |             -->  roach2 :26257
                          |             -->  roach3 :26257
                    stats :8404            (all on Docker network crdb-net)
```

| Component | Role | Host ports |
| :--- | :--- | :--- |
| roach1 / roach2 / roach3 | CockroachDB nodes | SQL 26258 / 26259 / 26260, DB Console 8081 / 8082 / 8083 |
| haproxy | Single SQL entry point, health-checked | SQL 26257, stats 8404 |
| init | One-shot job: `cockroach init`, applies `schema/01_init.sql`, sets 3 replicas | none |

## 2. Networking and node communication
- All containers share the bridge network `crdb-net`; nodes reach each other by container hostname (`roach1:26257`).
- Each node uses `--advertise-addr=<hostname>:26257` and `--join=roach1,roach2,roach3`, so any node can bootstrap gossip and Raft traffic.
- The cluster runs in `--insecure` mode (local course project; no TLS or passwords). Do not expose it publicly.

## 3. HAProxy connection routing
- TCP mode on port 26257, `balance leastconn`.
- Health check: `GET /health?ready=1` on each node's HTTP port (8080). A node that is down or not ready is removed within about 4 seconds (`inter 2s fall 2`).
- `on-marked-down shutdown-sessions` closes connections to a dead node so the app reconnects, and `option redispatch` plus `retries 3` retry failed connection attempts on another node.

## 4. Replication
- Replication factor is 3 (`num_replicas = 3`) for the default range and `banking_db`. Every range is replicated by Raft on all 3 nodes.
- A write commits when 2 of 3 replicas acknowledge it (quorum). Losing 1 node keeps the cluster fully available; losing 2 stops writes.
- Each range has one leaseholder serving reads. When a node dies, leaseholders on it move to a surviving node within a few seconds.

## 5. Storage decision: in-memory store
Nodes run with `--store=type=mem,size=700MiB` (CockroachDB's minimum store size is 640 MiB) and `--cache=256MiB --max-sql-memory=256MiB`.
- **Why:** on the development machine (Docker Desktop on Windows) disk fsync latency was so high that node liveness heartbeats took 3-7 s and the cluster never became ready. In-memory storage removes the fsync cost.
- **Unchanged:** Raft replication (3 replicas), quorum, leaseholder failover, HAProxy routing and SQL behaviour.
- **Trade-off:** data is lost when all nodes stop or `docker compose down` is run; the init job re-creates the schema on every fresh start. A single stopped node rejoins empty and re-copies its data from the other two replicas (it appears as a new node ID).
- **Production note:** a real deployment would use a persistent store on SSD.

## 6. Verification results
Paste your own output here after running the scripts:
- `scripts/verify-cluster` (node status, zone config, replicas, under-replicated ranges, cross-node read).
- `scripts/failover-test` (gateway distribution before / during / after stopping roach3).
- Screenshots: HAProxy stats page (http://localhost:8404) and DB Console (http://localhost:8081).
