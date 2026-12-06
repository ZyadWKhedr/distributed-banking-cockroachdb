# Staggered start: nodes first, then init job + HAProxy. Run from the project root.
docker compose up -d roach1 roach2 roach3
Write-Host "Waiting 20s for nodes to start..."
Start-Sleep -Seconds 20
docker compose up -d
docker compose ps -a
Write-Host "`nIf crdb-init shows Exited (0), run:  docker logs crdb-init   (expect 'Init complete.')"
