#!/usr/bin/env python3
"""OpenClaw Gateway smoke test for the CheckR demo provider.

Runs three read-only checks against the configured Gateway:

1. ``GET /v1/models`` with the bearer token.
2. A tiny text prompt through ``POST /v1/chat/completions``.
3. A small *synthetic* page image through the CheckR OCR path.

It never sends real student scripts. Run from the repository root:

    python scripts/checkr_openclaw_smoke.py
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

import httpx  # noqa: E402

from app.ai.openclaw import OpenClawProvider  # noqa: E402
from app.core.config import settings  # noqa: E402


def synthetic_page() -> bytes:
    """A small generated page with known text (no real student data)."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (800, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 40), "Q1. The TCP handshake uses SYN, SYN-ACK, ACK.", fill="black")
    draw.text((40, 80), "Q2. A /26 network has 62 usable hosts.", fill="black")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def main() -> int:
    token = (settings.openclaw_api_key or "").strip()
    base = settings.openclaw_base_url.rstrip("/")
    print(f"Gateway: {base}")
    print(f"Agent target: openclaw/{settings.openclaw_agent}")
    print(f"Models: OCR={settings.openclaw_ocr_model} "
          f"evaluation={settings.openclaw_evaluation_model} "
          f"extraction={settings.openclaw_extraction_model}")
    if not token:
        print("FAIL: OPENCLAW_API_KEY is not set.")
        return 1

    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=settings.openclaw_timeout_seconds) as client:
        started = time.perf_counter()
        models = await client.get(f"{base}/models", headers=headers)
        elapsed = int((time.perf_counter() - started) * 1000)
        print(f"\n[1] GET /v1/models -> HTTP {models.status_code} ({elapsed} ms)")
        if models.status_code != 200:
            print(models.text[:500])
            return 1
        ids = [item.get("id") for item in models.json().get("data", [])]
        print("    agent targets:", ids)
        if f"openclaw/{settings.openclaw_agent}" not in ids:
            print(f"FAIL: openclaw/{settings.openclaw_agent} is not listed.")
            return 1

        body = {
            "model": f"openclaw/{settings.openclaw_agent}",
            "messages": [
                {"role": "user", "content": 'Return only valid JSON: {"ok": true}'}
            ],
            "temperature": 0,
            "stream": False,
        }
        started = time.perf_counter()
        chat = await client.post(
            f"{base}/chat/completions",
            headers={**headers, "x-openclaw-model": settings.openclaw_evaluation_model},
            json=body,
        )
        elapsed = int((time.perf_counter() - started) * 1000)
        print(f"\n[2] POST /v1/chat/completions -> HTTP {chat.status_code} ({elapsed} ms)")
        if chat.status_code != 200:
            print(chat.text[:500])
            return 1
        content = chat.json()["choices"][0]["message"].get("content")
        print("    content:", content)

    provider = OpenClawProvider()
    try:
        started = time.perf_counter()
        ocr = await provider.transcribe_page(synthetic_page(), page_number=1)
        elapsed = int((time.perf_counter() - started) * 1000)
        print(f"\n[3] OCR of a synthetic page -> {elapsed} ms")
        print(f"    model: {ocr.model}")
        print(f"    confidence: {ocr.confidence}")
        print(f"    text: {json.dumps(ocr.text[:300], ensure_ascii=False)}")
        print(f"    regions: {len(ocr.regions)}")
    finally:
        await provider.aclose()
    print("\nOK: OpenClaw smoke test completed (synthetic data only).")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
