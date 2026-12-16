# Person 6 — distributed data layout experiment

Run from the repo root with the existing three-node local cluster and Python dependencies installed.

Read-only inspection of the banking tables:

    python person6/distribution_lab.py --evidence person6/evidence/layout.json

Controlled, isolated UUID insert experiment (does not change the banking schema):

    python person6/distribution_lab.py --benchmark --cleanup --rows 2000 --workers 8 --seed 2026 --evidence person6/evidence/layout-2026.json
    python person6/distribution_lab.py --benchmark --cleanup --rows 2000 --workers 8 --seed 2027 --evidence person6/evidence/layout-2027.json

Offline helper tests:

    python -m unittest discover -s person6 -p 'test_distribution_lab.py'

The experiment compares default automatic splitting against seven manual UUID
split points plus SCATTER, with the same insert count, UUIDs and concurrency.
JSON includes actual range IDs, replica membership, leaseholders, insert
throughput, p50/p95/p99 latency, errors and verified row counts. The workload
uses isolated synthetic tables, not the live banking transactions. SCATTER is
best effort; actual lease placement may be uneven. Repeat experiments and
compare observed distributions; do not claim speedup or balanced leases unless
the measured evidence supports it. Use a disposable local cluster. Without
--cleanup, the uniquely named experiment database is retained for inspection.

SQL syntax: https://www.cockroachlabs.com/docs/v23.1/show-ranges

## Recorded results (15 December 2026)

[Three-node Docker CI run](https://github.com/LaraaMohamed/distributed-banking-cockroachdb/actions/runs/49484655084) passed three helper tests and two 2,000-insert-per-layout experiments. All 8,000 inserts were acknowledged and stored with no errors or retries.

| Seed | Baseline (inserts/s) | Split (inserts/s) | Baseline p95 (ms) | Split p95 (ms) |
| --- | ---: | ---: | ---: | ---: |
| 2026 | 2899.92 | 3229.56 | 3.732 | 3.835 |
| 2027 | 3320.04 | 2743.00 | 3.707 | 3.992 |

The observed range counts were one and eight respectively. Three replicas per observed range were present; leases were not necessarily balanced. Performance changed in opposite directions, so a general speedup is not established. These runs precede the merge of reliability fixes. See [merged CI](https://github.com/LaraaMohamed/distributed-banking-cockroachdb/actions/runs/49487705425) for the integrated revision's status.

### Integrated revision verification (15 December 2026)

[GitHub Actions run 49488022236](https://github.com/LaraaMohamed/distributed-banking-cockroachdb/actions/runs/49488022236) completed successfully on a real three-node Docker cluster: 69 application tests passed (one warning), three distribution helper tests passed, all six concurrency scenarios passed, and the targeted Docker outage audit passed with roach3 stopped. The fresh transfer and same-key replay returned the same receipt; three unique transfers, six transfer ledger entries and balances of USD 96.25 and 103.75 preserved USD 200.00. Opening entries are separate.

The repeated distribution experiment verified 8,000 inserts. Seed 2026: 3,464.66 vs 3,493.93 inserts/s (+0.84%); seed 2027: 3,447.67 vs 3,102.05 inserts/s (-10.02%), baseline vs split. The earlier run 49487705425 failed at a script import; the command was corrected and the repeat passed every stage.
