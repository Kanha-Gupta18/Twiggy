"""Genie chat endpoint: POST /api/chat -> text/event-stream of agent events."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agent import genie
from app.api.deps import current_user_id
from app.security import parse_bearer

router = APIRouter(prefix="/api")


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=64)


class ResetIn(BaseModel):
    conversation_id: str


@router.post("/chat")
async def chat(body: ChatIn, uid: int = Depends(current_user_id), authorization: str | None = Header(default=None)):
    token = parse_bearer(authorization) or ""

    async def gen():
        async for ev in genie.stream_turn(token, uid, body.conversation_id, body.message):
            yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/chat/reset")
def reset(body: ResetIn, uid: int = Depends(current_user_id)):
    genie.store.reset(body.conversation_id, uid)
    return {"ok": True}
