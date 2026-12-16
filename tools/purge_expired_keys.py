"""Free the stored replies of expired idempotency keys.

The key rows stay (transfers reference them, and a kept row means an old key can never
run a second time); only the response body is cleared. Run it daily, for example from cron:

    DATABASE_URL=postgresql://root@localhost:26257/banking_db?sslmode=disable \\
        python tools/purge_expired_keys.py
"""
import os
import sys

import psycopg


def main() -> int:
    url = os.environ.get("DATABASE_URL", "postgresql://root@localhost:26257/banking_db?sslmode=disable")
    with psycopg.connect(url) as link:
        cleared = link.execute(
            "UPDATE idempotency_keys SET response_body = NULL "
            "WHERE expires_at <= now() AND response_body IS NOT NULL"
        ).rowcount
    print(f"cleared {cleared} expired replies")
    return 0


if __name__ == "__main__":
    sys.exit(main())
