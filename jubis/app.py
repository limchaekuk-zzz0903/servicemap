"""쥬비스 서버.

- /hub     : Nest Hub(1024x600)에 띄우는 화면. 터치로 조작하고 소리를 낸다.
- /remote  : 가족 각자의 휴대폰에서 여는 마이크 리모컨.
- /api/ask : 질문 → 쥬비스 답변 (모든 화면에 WebSocket 으로 함께 방송)
- /api/tts : 문장을 음성(mp3)으로 변환
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from collections import OrderedDict
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

try:  # .env 파일이 있으면 읽는다 (services/assistant 가 import 시점에 환경변수를 읽으므로 먼저)
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

import services  # noqa: E402
from assistant import Jubis  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("jubis")

STATIC = Path(__file__).parent / "static"
TTS_VOICE = os.getenv("JUBIS_VOICE", "ko-KR-InJoonNeural")  # 남성. 여성은 ko-KR-SunHiNeural
TTS_RATE = os.getenv("JUBIS_VOICE_RATE", "+5%")
ACCESS_TOKEN = os.getenv("JUBIS_ACCESS_TOKEN", "")  # 설정하면 ?key= 가 있어야 접속 가능

app = FastAPI(title="쥬비스", version="0.1.0")
jubis = Jubis()


# ── 간단한 접근 제한 (인터넷에 올릴 때 가족만 쓰도록) ──────────────────────────
def _check_key(key: Optional[str]) -> None:
    if ACCESS_TOKEN and key != ACCESS_TOKEN:
        raise HTTPException(status_code=401, detail="접속 키가 필요해요")


# ── 화면에 방송 ──────────────────────────────────────────────────────────────
class Hub:
    def __init__(self) -> None:
        self.sockets: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.sockets.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.sockets.discard(ws)

    async def broadcast(self, payload: dict) -> None:
        text = json.dumps(payload, ensure_ascii=False)
        dead = []
        for ws in list(self.sockets):
            try:
                await ws.send_text(text)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


hub = Hub()


# ── 페이지 ───────────────────────────────────────────────────────────────────
@app.get("/", include_in_schema=False)
async def index(key: Optional[str] = None):
    suffix = f"?key={key}" if key else ""
    return RedirectResponse(f"/remote{suffix}")


@app.get("/hub", include_in_schema=False)
async def hub_page(key: Optional[str] = None):
    _check_key(key)
    return FileResponse(STATIC / "hub.html", headers={"Cache-Control": "no-cache"})


@app.get("/remote", include_in_schema=False)
async def remote_page(key: Optional[str] = None):
    _check_key(key)
    return FileResponse(STATIC / "remote.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/ping")
async def ping():
    return {"ok": True, "ai": jubis.ai_enabled, "hubs": len(hub.sockets)}


# ── 질문 ─────────────────────────────────────────────────────────────────────
class AskReq(BaseModel):
    text: str = Field(..., max_length=500)
    speaker: str = Field("", max_length=20)
    source: str = Field("remote", max_length=20)  # remote | hub


@app.post("/api/ask")
async def ask(req: AskReq, key: Optional[str] = None):
    _check_key(key)
    await hub.broadcast({"type": "thinking", "user": req.text, "speaker": req.speaker, "source": req.source})
    result = await jubis.ask(req.text, req.speaker)
    payload = {
        "type": "turn",
        "user": req.text,
        "speaker": req.speaker,
        "source": req.source,
        "reply": result["reply"],
        "cards": result["cards"],
    }
    await hub.broadcast(payload)
    return payload


@app.post("/api/reset")
async def reset(key: Optional[str] = None):
    _check_key(key)
    jubis.reset()
    await hub.broadcast({"type": "reset"})
    return {"ok": True}


# ── 대시보드 데이터 (Hub 대기화면) ──────────────────────────────────────────────
@app.get("/api/dashboard")
async def dashboard(key: Optional[str] = None):
    _check_key(key)
    weather, events, news = await asyncio.gather(
        services.safe(services.get_weather, 1),
        services.safe(services.get_family_events, "", 1),
        services.safe(services.get_news, "", 6),
    )
    return {"weather": weather, "events": events, "news": news, "ai": jubis.ai_enabled}


# ── 오늘우리집 연동 설정 ───────────────────────────────────────────────────────
@app.get("/setup", include_in_schema=False)
async def setup_page(key: Optional[str] = None):
    _check_key(key)
    return FileResponse(STATIC / "setup.html", headers={"Cache-Control": "no-cache"})


class TohJoinReq(BaseModel):
    code: str = Field(..., max_length=20)


@app.get("/api/setup/toh")
async def toh_status(key: Optional[str] = None):
    _check_key(key)
    return services.toh_status()


@app.post("/api/setup/toh")
async def toh_join(req: TohJoinReq, key: Optional[str] = None):
    _check_key(key)
    try:
        result = await services.toh_join_family(req.code)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001
        log.warning("오늘우리집 합류 실패: %s", e)
        raise HTTPException(status_code=502, detail="오늘우리집 서버와 연결하지 못했어요") from e
    return {"ok": True, **result, **services.toh_status()}


# ── 음성 합성 ────────────────────────────────────────────────────────────────
_tts_cache: "OrderedDict[str, bytes]" = OrderedDict()
TTS_CACHE_MAX = 64


async def _synthesize(text: str) -> bytes:
    import edge_tts  # 서버에서만 필요

    audio = bytearray()
    async for chunk in edge_tts.Communicate(text, TTS_VOICE, rate=TTS_RATE).stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
    return bytes(audio)


@app.get("/api/tts")
async def tts(text: str = Query(..., max_length=1500), key: Optional[str] = None):
    _check_key(key)
    h = hashlib.sha1(f"{TTS_VOICE}|{TTS_RATE}|{text}".encode()).hexdigest()
    if h in _tts_cache:
        _tts_cache.move_to_end(h)
        audio = _tts_cache[h]
    else:
        try:
            audio = await _synthesize(text)
        except Exception as e:  # noqa: BLE001
            log.warning("TTS 실패: %s", e)
            raise HTTPException(status_code=503, detail="음성 변환에 실패했어요") from e
        if not audio:
            raise HTTPException(status_code=503, detail="음성 변환 결과가 비었어요")
        _tts_cache[h] = audio
        if len(_tts_cache) > TTS_CACHE_MAX:
            _tts_cache.popitem(last=False)
    return Response(audio, media_type="audio/mpeg", headers={"Cache-Control": "public, max-age=86400"})


# ── WebSocket ────────────────────────────────────────────────────────────────
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, key: Optional[str] = None):
    if ACCESS_TOKEN and key != ACCESS_TOKEN:
        await ws.close(code=4401)
        return
    await hub.connect(ws)
    try:
        while True:
            await ws.receive_text()  # 연결 유지용 ping
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(ws)
