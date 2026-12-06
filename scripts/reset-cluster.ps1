# Wipe everything (data is in memory anyway) and start fresh with an empty banking_db.
docker compose down -v
.\scripts\start-cluster.ps1
