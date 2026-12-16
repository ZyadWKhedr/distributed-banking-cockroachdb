# Live evidence

Both runs used CockroachDB v23.1.30, HAProxy 2.8.15 and FastAPI on local processes with in-memory database stores. The event logs use UTC.

| Evidence | Files |
| --- | --- |
| First outage, stopping `roach1` with seven active SQL connections | [Timestamped events](live-failover.jsonl), [HAProxy before](haproxy-before.html), [HAProxy during](haproxy-during-outage.html), [rendered comparison](HAProxy_Backends.png) |
| Cluster status around the first outage | [Before](node-status-before.txt), [later sample](node-status-during.txt). The later CockroachDB liveness sample also flagged the surviving nodes unavailable. The earlier log records the successful write and ledger audit during the outage. |
| Follow-up on a fresh cluster, stopping `roach3` | [Replication before stop](follow-up/replication-before.txt), [timestamped events](follow-up/live-failover.jsonl), [HAProxy before](follow-up/haproxy-before.html), [HAProxy during](follow-up/haproxy-during-outage.html), [later direct survivor checks](follow-up/survivor-probes.txt), [later cluster status](follow-up/node-status-during.txt) |
| Concurrent account insertions and transfer races | [Console output](concurrency.txt), [structured results](concurrency-20261214-224830.json) |
| Eight-worker load test and per-node SQL activity | [Summary](load-20261214-224841.md), [structured metrics](load-20261214-224841.json) |
| Repository test suite | [Pytest results](pytest.txt) |
