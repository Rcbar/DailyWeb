from __future__ import annotations

import asyncio
import base64
import json
import logging
import socket
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import websockets

from backend.config import DATA_DIR, load_config

logger = logging.getLogger(__name__)

EXPORTS_DIR = DATA_DIR / "exports"

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def _find_browser_exe() -> str | None:
    for p in EDGE_CANDIDATES:
        if Path(p).exists():
            return p
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _cdp_call(ws: Any, msg_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"id": msg_id, "method": method}
    if params:
        payload["params"] = params
    await ws.send(json.dumps(payload))
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=35.0)
        data = json.loads(raw)
        if data.get("id") == msg_id:
            if "error" in data:
                raise RuntimeError(f"CDP {method} error: {data['error']}")
            return data.get("result") or {}


async def capture_newspaper_screenshot(
    digest_date: str | None = None,
    theme: str = "light",
    channel: str = "all",
    track: str = "all",
    scope: str = "full",
    width: int = 1480,
    scale: float = 1.5,
) -> dict[str, Any]:
    """
    Launch headless Microsoft Edge via local CDP to render DailyWeb in clean Newspaper Print Mode
    and capture a pixel-perfect full-page PNG screenshot.
    """
    browser = _find_browser_exe()
    if not browser:
        return {"ok": False, "error": "未找到本机 Microsoft Edge 或 Chrome 浏览器可执行文件。"}

    cfg = load_config()
    srv = cfg.get("server", {})
    host = srv.get("host", "127.0.0.1")
    port = int(srv.get("port", 18765))

    query = {
        "print_mode": "1",
        "theme": "dark" if theme == "dark" else "light",
        "channel": channel or "all",
        "track": track or "all",
        "scope": "hero" if scope == "hero" else "full",
    }
    if digest_date:
        query["date"] = digest_date
    target_url = f"http://{host}:{port}/?{urlencode(query)}"

    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    cdp_port = _pick_free_port()
    tmp_dir = tempfile.TemporaryDirectory(prefix="dailyweb_shot_")
    proc: subprocess.Popen[Any] | None = None

    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--hide-scrollbars",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={tmp_dir.name}",
            f"--window-size={width},1080",
            "about:blank",
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )

        # Wait for Edge DevTools endpoint to come up
        ws_url = ""
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            for _ in range(30):
                try:
                    r = await client.get(f"http://127.0.0.1:{cdp_port}/json/list")
                    if r.status_code == 200:
                        targets = r.json()
                        page_target = next(
                            (t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")),
                            None,
                        )
                        if page_target:
                            ws_url = page_target["webSocketDebuggerUrl"]
                            break
                except Exception:
                    pass
                await asyncio.sleep(0.2)

        if not ws_url:
            return {"ok": False, "error": "启动无头 Edge 截图服务超时，请重试。"}

        async with websockets.connect(ws_url, max_size=128 * 1024 * 1024) as ws:
            seq = 1
            await _cdp_call(ws, seq, "Page.enable"); seq += 1
            await _cdp_call(ws, seq, "Runtime.enable"); seq += 1
            await _cdp_call(
                ws,
                seq,
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": width,
                    "height": 1200,
                    "deviceScaleFactor": scale,
                    "mobile": False,
                },
            ); seq += 1

            await _cdp_call(ws, seq, "Page.navigate", {"url": target_url}); seq += 1

            # Wait until frontend finishes loading digest & all visible images settle
            for _ in range(60):
                ev = await _cdp_call(
                    ws,
                    seq,
                    "Runtime.evaluate",
                    {
                        "expression": """
                        (() => {
                            if (!window.__DAILYWEB_READY__) return 'loading';
                            const imgs = Array.from(document.querySelectorAll('img')).filter(el => {
                                const style = window.getComputedStyle(el);
                                return style.display !== 'none' && el.getAttribute('src');
                            });
                            const pending = imgs.filter(img => !img.complete).length;
                            return pending === 0 ? 'ready' : ('imgs:' + pending);
                        })()
                        """,
                        "returnByValue": True,
                    },
                )
                seq += 1
                val = (ev.get("result") or {}).get("value")
                if val == "ready":
                    break
                await asyncio.sleep(0.25)

            # Small settle pause for fonts & layout
            await asyncio.sleep(0.35)

            # Measure exact full document height
            dim_ev = await _cdp_call(
                ws,
                seq,
                "Runtime.evaluate",
                {
                    "expression": "Math.ceil(Math.max(document.body.scrollHeight, document.documentElement.scrollHeight))",
                    "returnByValue": True,
                },
            )
            seq += 1
            full_height = int((dim_ev.get("result") or {}).get("value") or 2400)
            full_height = max(800, min(full_height, 16000))

            # Resize virtual viewport to full height for clean layout without viewport seams
            await _cdp_call(
                ws,
                seq,
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": width,
                    "height": full_height,
                    "deviceScaleFactor": scale,
                    "mobile": False,
                },
            ); seq += 1
            await asyncio.sleep(0.25)

            shot = await _cdp_call(
                ws,
                seq,
                "Page.captureScreenshot",
                {
                    "format": "png",
                    "fromSurface": True,
                    "captureBeyondViewport": True,
                },
            )
            b64_data = shot.get("data") or ""
            if not b64_data:
                return {"ok": False, "error": "浏览器未返回截图数据。"}

        png_bytes = base64.b64decode(b64_data)
        date_tag = digest_date or datetime.now().strftime("%Y-%m-%d")
        ts_tag = datetime.now().strftime("%H%M%S")
        safe_ch = "".join(c for c in (channel or "all") if c.isalnum() or c == "_")
        filename = f"dailyweb_{date_tag}_{safe_ch}_{scope}_{theme}_{ts_tag}.png"
        out_path = EXPORTS_DIR / filename
        out_path.write_bytes(png_bytes)

        return {
            "ok": True,
            "filename": filename,
            "file_path": str(out_path),
            "download_url": f"/api/export/file/{filename}",
            "preview_url": f"/api/export/file/{filename}?inline=1",
            "size_kb": round(len(png_bytes) / 1024, 1),
            "width": int(width * scale),
            "height": int(full_height * scale),
        }

    except Exception as exc:
        logger.exception("Screenshot capture failed")
        return {"ok": False, "error": f"长截屏生成失败：{exc}"}
    finally:
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            tmp_dir.cleanup()
        except Exception:
            pass
