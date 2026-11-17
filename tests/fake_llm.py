"""Scripted OpenAI-compatible server: valid JSON for any schema (with one bad ref), streamed chat text."""
import json, threading, time
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

REQUESTS = []
TRUNCATE = {"times": 0}   # cut off the next N JSON answers mid-list (finish_reason=length)
CHAT_TEXT = "Models must be uploaded every Friday [p.3] and never emailed [p.3][p.99]."


def fill(schema):
    t = schema.get("type")
    if t == "object":
        return {k: fill(v) for k, v in schema.get("properties", {}).items()}
    if t == "array":
        return [fill(schema["items"]), fill(schema["items"])]
    if t == "boolean":
        return True
    if t == "integer":
        return 1
    return "value [p.2]"


async def completions(request):
    body = await request.json()
    REQUESTS.append(body)
    if body.get("response_format"):
        obj = fill(body["response_format"]["json_schema"]["schema"])
        if "summary" in obj:
            obj["summary"] = "Hospital BEP under ISO 19650 [p.2]. Invented ref [p.99]."
        def fix(o, n=[0]):
            if isinstance(o, dict):
                for k in o:
                    if k == "ref":
                        n[0] += 1
                        o[k] = "p.99" if n[0] == 1 else "3"
                    elif k == "lod":
                        o[k] = "Not specified"
                    else:
                        fix(o[k])
            elif isinstance(o, list):
                for x in o:
                    fix(x)
        fix(obj)
        text = json.dumps(obj)
        if TRUNCATE["times"] > 0:
            TRUNCATE["times"] -= 1
            return JSONResponse({"choices": [{"finish_reason": "length", "message": {"role": "assistant",
                                 "content": text[: int(len(text) * 0.8)]}}], "usage": {"completion_tokens": 2048}})
        return JSONResponse({"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})

    def gen():
        for i in range(0, len(CHAT_TEXT), 9):
            yield "data: " + json.dumps({"choices": [{"delta": {"content": CHAT_TEXT[i:i + 9]}}]}) + "\n\n"
        yield "data: [DONE]\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


def start(port):
    srv = uvicorn.Server(uvicorn.Config(Starlette(routes=[Route("/v1/chat/completions", completions, methods=["POST"])]),
                                        host="127.0.0.1", port=port, log_config=None))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.02)
