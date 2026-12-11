$ErrorActionPreference = "Stop"
$fecha = Get-Date -Format "yyyyMMdd_HHmm"
$destino = "C:\dev\Git\proyectos\sial_control_app\backups\sial_control_$fecha.dump"
docker exec sial_control_db pg_dump -U sial_admin -d sial_control -F c -f /tmp/sial_backup.dump
docker cp sial_control_db:/tmp/sial_backup.dump $destino
docker exec sial_control_db rm -f /tmp/sial_backup.dump
Get-ChildItem "C:\dev\Git\proyectos\sial_control_app\backups\*.dump" | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } | Remove-Item -Force
