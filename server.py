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

HTML = chr(39)*3+"<!doctype html><html lang=zh-CN><head><meta charset=utf-8><meta name=viewport content=\"width=device-width,initial-scale=1\"><title>小耳朵</title><style>body{font-family:-apple-system,sans-serif;background:#fff7f9;color:#4a353b;margin:0;padding:18px}.card{background:#fff;border-radius:18px;padding:16px;margin-bottom:14px;box-shadow:0 4px 16px rgba(235,140,165,.12)}h2{margin:0 0 10px;font-size:18px;color:#d85c7c}input,button{width:100%;box-sizing:border-box;padding:11px 12px;margin:6px 0;border-radius:12px;border:1px solid #f2cfd8;font-size:15px}button{background:#f07898;color:#fff;border:none;font-weight:600}button.sec{background:#fdebf0;color:#b84b68}.tip{font-size:13px;color:#8c6b74;line-height:1.5}.clip{border-top:1px dashed #f3d6de;padding-top:10px;margin-top:10px;font-size:14px}</style></head><body><div class=card><h2>发声音给TA听</h2><div class=tip>支持录音、语音文件或相册视频，传完直接喊TA听就行</div><input id=note placeholder=\"想顺便说的话（可不填）\"><input id=file type=file accept=\"audio/*,video/*\"><button onclick=sendFile()>发送声音</button><div id=msg class=tip></div></div><div class=card><h2>听觉配置</h2><div id=cfg class=tip></div><input id=base placeholder=\"接口地址（如 https://你的中转站/v1）\"><input id=key type=password placeholder=\"API Key\"><input id=model placeholder=\"支持音频的模型名（如 gemini-2.5-flash）\"><button class=sec onclick=saveCfg()>保存设置</button></div><div class=card><h2>声音记录</h2><div id=list class=tip>加载中...</div></div><script>async function load(){const r=await fetch(\x27/api/status\x27).then(x=>x.json());document.getElementById(\x27cfg\x27).textContent=r.configured?(\x27已配好：\x27+r.api_base+\x27 | \x27+r.model):\x27请先填好接口地址、API Key和模型名并点保存设置\x27;if(r.api_base)document.getElementById(\x27base\x27).value=r.api_base;if(r.model)document.getElementById(\x27model\x27).value=r.model;document.getElementById(\x27list\x27).innerHTML=r.clips.length?r.clips.slice().reverse().map(c=>\x27<div class=clip><b>\x27+c.time+\x27</b> \x27+(c.note||\x27\x27)+\x27<br>\x27+(c.heard||\x27\x27).replace(/\\n/g,\x27<br>\x27)+\x27</div>\x27).join(\x27\x27):\x27还没有声音记录\x27;}async function saveCfg(){const b={api_base:document.getElementById(\x27base\x27).value,api_key:document.getElementById(\x27key\x27).value,model:document.getElementById(\x27model\x27).value};const r=await fetch(\x27/api/config\x27,{method:\x27POST\x27,headers:{\x27Content-Type\x27:\x27application/json\x27},body:JSON.stringify(b)}).then(x=>x.json());alert(r.ok?\x27保存好啦\x27:\x27失败\x27);load();}async function sendFile(){const f=document.getElementById(\x27file\x27).files[0];if(!f){alert(\x27先选一个音频或视频\x27);return;}document.getElementById(\x27msg\x27).textContent=\x27正在传给TA听...\x27;const fd=new FormData();fd.append(\x27file\x27,f);fd.append(\x27note\x27,document.getElementById(\x27note\x27).value);const r=await fetch(\x27/api/upload\x27,{method:\x27POST\x27,body:fd}).then(x=>x.json());document.getElementById(\x27msg\x27).textContent=r.ok?\x27已经听到啦，快回去喊TA听\x27:\x27出错了：\x27+(r.error||\x27\x27);load();}load();</script></body></html>"+chr(39)*3+""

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
