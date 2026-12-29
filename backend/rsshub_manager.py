from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from backend.config import PROJECT_ROOT

logger = logging.getLogger(__name__)

COMPOSE_FILE = PROJECT_ROOT / "docker" / "docker-compose.rsshub.yml"


def _run_cmd(args: list[str], timeout: float = 30.0) -> tuple[int, str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=creationflags,
        )
        return res.returncode, (res.stdout or "") + (res.stderr or "")
    except Exception as exc:
        return 1, str(exc)


class OnDemandRSSHub:
    """
    On-demand local RSSHub Docker manager:
    - If configured & Docker Desktop daemon is running, spins up `dailyweb-rsshub` ONLY during collection.
    - Automatically stops the container in `__aexit__` so it consumes 0% CPU and 0 MB RAM at rest.
    - Gracefully skips if Docker Desktop is asleep/not running so morning updates never fail.
    """

    def __init__(self, cfg: dict[str, Any]) -> None:
        net = cfg.get("network", {})
        self.configured_url = (net.get("rsshub_url") or "").strip().rstrip("/")
        self.auto_manage = bool(net.get("rsshub_auto_manage", True))
        self.started_by_us = False
        self.active_url = ""

    async def _is_rsshub_alive(self, url: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                r = await client.get(url)
                return r.status_code < 500
        except Exception:
            return False

    async def __aenter__(self) -> str:
        target = self.configured_url or "http://127.0.0.1:1200"

        # 1. If already running (user started manually or external instance), just use it
        if self.configured_url and await self._is_rsshub_alive(self.configured_url):
            self.active_url = self.configured_url
            return self.active_url

        if not self.auto_manage or not COMPOSE_FILE.exists():
            return ""

        docker_bin = shutil.which("docker")
        if not docker_bin:
            return ""

        # Check if Docker daemon is awake
        code, _ = await asyncio.to_thread(_run_cmd, [docker_bin, "info", "--format", "{{.ServerVersion}}"], 6.0)
        if code != 0:
            logger.info("[rsshub] Docker daemon is sleeping/not running; skipping on-demand RSSHub.")
            return ""

        # Start container on demand
        logger.info("[rsshub] Waking on-demand local RSSHub container…")
        up_code, up_out = await asyncio.to_thread(
            _run_cmd,
            [docker_bin, "compose", "-f", str(COMPOSE_FILE), "up", "-d"],
            60.0,
        )
        if up_code != 0:
            logger.warning("[rsshub] Failed to start RSSHub container: %s", up_out[:240])
            return ""

        self.started_by_us = True
        for _ in range(25):
            if await self._is_rsshub_alive(target):
                logger.info("[rsshub] Local RSSHub is ready at %s", target)
                self.active_url = target
                return self.active_url
            await asyncio.sleep(1.0)

        logger.warning("[rsshub] Timed out waiting for RSSHub at %s", target)
        return ""

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.started_by_us:
            docker_bin = shutil.which("docker")
            if docker_bin:
                logger.info("[rsshub] Putting local RSSHub container back to sleep (0 resource usage)…")
                await asyncio.to_thread(
                    _run_cmd,
                    [docker_bin, "compose", "-f", str(COMPOSE_FILE), "stop"],
                    20.0,
                )
