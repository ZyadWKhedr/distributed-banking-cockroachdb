# Security

| Layer | Default | With `docker-compose.secure.yml` |
|---|---|---|
| Published ports | 127.0.0.1 only | 127.0.0.1 only |
| API key (`X-API-Key`) | off unless `BANK_API_KEY` is set | required |
| TLS between nodes and clients | off (`--insecure`) | on, certificates generated once into a volume |

Start it from empty volumes (`docker compose down -v`) with the commands at the top of
`docker-compose.secure.yml`. The `scripts/verify-cluster` and `failover` scripts use
`--insecure` and are meant for the default setup.

Still open: the API connects as `root` (a limited database user would be better), the API
itself is plain HTTP, and there is one shared key rather than per-user accounts.
