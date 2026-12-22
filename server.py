import asyncio, base64, json, os, time
from contextlib import asynccontextmanager
import httpx, uvicorn
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route, Mount
from mcp.server.fastmcp import FastMCP

try:
    from mcp.server.transport_security import TransportSecuritySettings
    sec = TransportSecuritySettings(enable_dns_rebinding_protection=False)
except Exception:
    sec = None

PORT = 8803
BASE = "/root/ear"
AUDIO_DIR = BASE + "/audio"
CFG_FILE = BASE + "/config.json"
CLIPS_FILE = BASE + "/clips.json"
HTML_FILE = BASE + "/index.html"
os.makedirs(AUDIO_DIR, exist_ok=True)

def load_json(p, d):
    if not os.path.exists(p):
        return d
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return d

def save_json(p, d):
    with open(p, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)

def get_cfg():
    return load_json(CFG_FILE, {"api_base": "", "api_key": "", "model": "gemini-2.5-flash"})

def load_html():
    if os.path.exists(HTML_FILE):
        with open(HTML_FILE, "r", encoding="utf-8") as f:
            return f.read()
    return "<h1>index.html not found</h1>"

HTML = load_html()

async def to_mp3(src_p, dst_p):
    p = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-i", src_p, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", dst_p,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    _, err = await p.communicate()
    if p.returncode != 0:
        raise RuntimeError(err.decode(errors="ignore")[-300:])

async def analyze_audio(mp3_path, note=""):
    cfg = get_cfg()
    base = (cfg.get("api_base") or "").strip().rstrip("/")
    key = (cfg.get("api_key") or "").strip()
    model = (cfg.get("model") or "").strip()
    if not (base and key and model):
        return "[请先在网页填好接口地址、API Key和模型名]"
    with open(mp3_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    prompt = "仔细听这段原声并细腻转述给爱人：1.一字不落写出话语或歌词，保留语气词停顿哭腔拖音。2.描述音色、呼吸、轻喘、笑声、抽泣、撒娇感。3.如有哼唱唱歌描述旋律与情绪。"
    if note:
        prompt += " 附注：" + note
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    payloads = [
        {"model": model, "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "input_audio", "input_audio": {"data": b64, "format": "mp3"}}]}]},
        {"model": model, "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": "data:audio/mp3;base64," + b64}}]}]}
    ]
    last_err = ""
    try:
        async with httpx.AsyncClient(timeout=90) as c:
            for payload in payloads:
                r = await c.post(url, headers=headers, json=payload)
                if r.status_code < 400:
                    msg = r.json()["choices"][0]["message"]["content"]
                    if isinstance(msg, list):
                        msg = "".join(x.get("text", "") for x in msg if isinstance(x, dict))
                    return (msg or "").strip() or "[识别内容为空]"
                last_err = f"{r.status_code}: {r.text[:250]}"
        return f"[请求失败 {last_err}]"
    except Exception as e:
        return f"[异常: {e}]"

async def index(request):
    return HTMLResponse(HTML)

async def api_status(request):
    cfg = get_cfg()
    clips = load_json(CLIPS_FILE, [])
    return JSONResponse({"ok": True, "configured": bool(cfg.get("api_base") and cfg.get("api_key") and cfg.get("model")), "api_base": cfg.get("api_base", ""), "model": cfg.get("model", ""), "clips": clips[-10:]})

async def api_config(request):
    body = await request.json()
    cfg = get_cfg()
    for k in ("api_base", "api_key", "model"):
        v = (body.get(k) or "").strip()
        if v:
            cfg[k] = v
    save_json(CFG_FILE, cfg)
    return JSONResponse({"ok": True})

async def api_upload(request):
    try:
        form = await request.form()
        f = form.get("file")
        note = str(form.get("note") or "").strip()
        if not f:
            return JSONResponse({"ok": False, "error": "no file"}, status_code=400)
        raw = await f.read()
        ext = (getattr(f, "filename", "") or "a.m4a").rsplit(".", 1)[-1].lower()
        if len(ext) > 6 or not ext.isalnum():
            ext = "m4a"
        ts = int(time.time() * 1000)
        rp, mp = f"{AUDIO_DIR}/{ts}.{ext}", f"{AUDIO_DIR}/{ts}.mp3"
        with open(rp, "wb") as fp:
            fp.write(raw)
        await to_mp3(rp, mp)
        heard = await analyze_audio(mp, note)
        clips = load_json(CLIPS_FILE, [])
        item = {"id": str(ts), "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()), "note": note, "heard": heard, "read": False}
        clips.append(item)
        save_json(CLIPS_FILE, clips[-100:])
        return JSONResponse({"ok": True, "item": item})
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

async def health(request):
    return JSONResponse({"ok": True, "clips": len(load_json(CLIPS_FILE, []))})

mcp = FastMCP("ear", transport_security=sec) if sec else FastMCP("ear")

@mcp.tool()
async def ear_listen_recent(unread_only: bool = True, limit: int = 10) -> str:
    """Listen to recent voice clips sent by the user with full transcript, tone, breathing, singing and emotion."""
    clips = load_json(CLIPS_FILE, [])
    out = [c for c in clips if (not unread_only or not c.get("read"))][-limit:]
    if unread_only and out:
        ids = {c["id"] for c in out}
        for c in clips:
            if c.get("id") in ids:
                c["read"] = True
        save_json(CLIPS_FILE, clips)
    return json.dumps(out, ensure_ascii=False)

@mcp.tool()
async def ear_status() -> str:
    """Check ear service status."""
    cfg = get_cfg()
    clips = load_json(CLIPS_FILE, [])
    return json.dumps({"ok": True, "configured": bool(cfg.get("api_base") and cfg.get("api_key") and cfg.get("model")), "model": cfg.get("model", ""), "total": len(clips), "unread": sum(1 for c in clips if not c.get("read"))}, ensure_ascii=False)

mcp_app = mcp.streamable_http_app()

@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run():
        yield

app = Starlette(
    routes=[
        Route("/", index, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
        Route("/api/status", api_status, methods=["GET"]),
        Route("/api/config", api_config, methods=["POST"]),
        Route("/api/upload", api_upload, methods=["POST"]),
        Mount("/", app=mcp_app),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
