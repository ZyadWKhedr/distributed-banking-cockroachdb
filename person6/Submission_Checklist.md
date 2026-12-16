# University submission checklist

This checklist uses the Distributed Database Systems assignment text provided for the project.

| University requirement | Where to verify it |
| --- | --- |
| Team of 4–6 members and one topic | Banking transfer topic implemented; confirm all six names and IDs on the official submission form. |
| Schema designed for a distributed database | [SQL schema](../schema/01_init.sql), [ERD](../docs/erd.md), and [design decisions](../docs/design-decisions.md), and [range distribution experiment](DISTRIBUTION_LAB.md) |
| CockroachDB v23.1 with 2–4 nodes and a CLI or REST API | [Three-node Compose configuration](../docker-compose.yml), [cluster setup](../docs/cluster-setup.md), and [REST API instructions](../docs/backend.md) |
| Failed transaction handling, serialization retries, idempotent sends, and connection failover | [Backend](../docs/backend.md), [reliability](../docs/reliability.md), and [integration evidence](evidence/README.md) |
| Load test and evidence that all nodes are utilized | Historical runs show positive SQL query deltas on all three nodes. [Current main load verification](https://github.com/LaraaMohamed/distributed-banking-cockroachdb/actions/runs/49489573439) is running an 8-worker, 30-second test on 200 accounts and asserts positive query deltas, zero unexpected errors, balance conservation and equal transfer debits and credits. Consult the run for the final outcome. |
| Stop a node while the app is running and demonstrate continued operation | [Demo procedure](README.md) and [integration evidence](evidence/README.md) |
| Attempt multiple simultaneous insertions | The parallel-insertions scenario in [concurrency tests](../loadtest/concurrency_tests.py), with results in the [live evidence](evidence/) |
| GitHub repo with code and documentation | [Team repository](https://github.com/ZyadWKhedr/distributed-banking-cockroachdb). [Integrated fork main](https://github.com/LaraaMohamed/distributed-banking-cockroachdb/tree/main) contains the full implementation and updated reports; the original team repository has not been modified. Confirm which repository URL the team will submit. |
| PDF report documenting the process | [Existing team report](../docs/Final_Report.pdf). [Updated unified report](../docs/Final_Report_Updated.pdf) covers all six roles and the integrated evidence. |
| Submit the team roster and code by December 21 | Confirm the form link and required fields with the team. The supplied assignment excerpt did not include the link. |

For the final upload, confirm that the instructors can open the GitHub link, render the ERD in the repository or PDF, and access the outage evidence from the submitted revision.

## Verification record, 15 December 2026

- [Integrated application, Chromium and outage CI](https://github.com/LaraaMohamed/distributed-banking-cockroachdb/actions/runs/49488873582): completed successfully. 71 application tests (one warning), three distribution helper tests, all six concurrency scenarios, both browser interfaces and real Docker single-node failure verification passed. The range experiment verified 8,000 inserts. A new transfer and same-key replay succeeded with roach3 stopped; USD 200.00 conserved across both accounts.
- [Current main load verification](https://github.com/LaraaMohamed/distributed-banking-cockroachdb/actions/runs/49489573439): new full integration run including an asserted load test. Check its final outcome and download evidence before submitting.
- Administrative items remain: confirm roster, submission form, access to the intended repository and final submission. The original assignment document was not available for independent reinspection during this review; this checklist follows the previously transcribed requirements.
