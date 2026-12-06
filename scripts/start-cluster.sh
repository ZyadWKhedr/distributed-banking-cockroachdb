#!/bin/bash
# Staggered start: nodes first, then init job + HAProxy. Run from the project root.
docker compose up -d roach1 roach2 roach3
echo "Waiting 20s for nodes to start..."; sleep 20
docker compose up -d
docker compose ps -a
echo; echo "If crdb-init shows Exited (0), run:  docker logs crdb-init   (expect 'Init complete.')"
