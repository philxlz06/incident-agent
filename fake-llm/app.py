import asyncio

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

MODES = {"normal", "slow", "rate_limit", "error", "broken"}
state = {"mode": "normal"}
SLOW_SECONDS = 8

app = FastAPI()

class ModeIn(BaseModel):
    mode: str

@app.get("/admin/mode")
async def get_mode():
    return state

@app.post("/admin/mode")
async def set_mode(body: ModeIn):
    if body.mode not in MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {sorted(MODES)}")
    state["mode"] = body.mode
    return state

def canned_reply(question):
    q = question.lower()
    if "refund" in q:
        return "You can request a refund within 30 days of delivery."
    if "shipping" in q:
        return "Orders ship in 2-3 business days."
    return "Thanks for reaching out! A human will follow up soon."

@app.post("/v1/messages")
async def messages(body: dict):
    mode = state["mode"]
    if mode == "rate_limit":
        return JSONResponse(
            status_code=429,                       # "too many requests"
            content={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}},
            headers={"retry-after": "2"},
        )
    if mode == "error":
        return JSONResponse(
            status_code=500,                       # "the server broke"
            content={"type": "error", "error": {"type": "api_error", "message": "internal error"}},
        )
    if mode == "slow":
        await asyncio.sleep(SLOW_SECONDS)            # wait without blocking other requests
    if mode == "broken":
        return {"oops": "this is not the shape you expected"}

    question = body["messages"][-1]["content"]
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "text", "text": canned_reply(question)}],
    }