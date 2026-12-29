@echo off
chcp 65001 >nul
set "SCRIPT_DIR=%~dp0"
echo 正在拉取本地 RSSHub Docker 镜像 (diygod/rsshub:latest)...
echo 请确认 Docker Desktop 已打开。拉取完成后，RSSHub 平时将自动休眠，仅在每日更新时短暂启动。
docker compose -f "%SCRIPT_DIR%..\docker\docker-compose.rsshub.yml" pull
echo 完成！如需立即测试启动并自动停止，可在网页点击「更新」。
pause
