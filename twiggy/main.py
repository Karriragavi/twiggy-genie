import os,json,asyncio
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI,Depends,HTTPException,Request,Query
from fastapi.responses import JSONResponse,FileResponse,StreamingResponse,Response
from fastapi.security import HTTPBearer,HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from . import commerce as c,agent,groups,contextual,voice
from .models import *
from .mcp_server import mcp
mcp_app=mcp.streamable_http_app()
@asynccontextmanager
async def lifespan(app):
    c.init()
    async with mcp.session_manager.run():yield
app=FastAPI(title="Twiggy Commerce & Genie",version="1.3.1",lifespan=lifespan)
bearer=HTTPBearer(auto_error=False)
def auth(credentials:HTTPAuthorizationCredentials|None=Depends(bearer)):
    token=credentials.credentials if credentials else "";a=c.authenticate(token)
    if not a:raise HTTPException(401,"Invalid bearer token",headers={"WWW-Authenticate":"Bearer"})
    return a[0],token
@app.exception_handler(c.DomainError)
async def err(req,e):return JSONResponse({"detail":str(e)},status_code=e.status)
@app.get("/health")
def health():return {"status":"ok","restaurants":len(c.RESTAURANTS),"dishes":len(c.DISHES),"version":"1.3.1","persistent_volume":bool(os.getenv("RAILWAY_VOLUME_MOUNT_PATH")),"llm_configured":agent.llm_configured(),"llm_backend":agent.llm_backend(),"voice":voice.capabilities()}
@app.post("/api/eval/token")
def eval_token(p:Profile):
    if os.getenv("TWIGGY_EVAL_ENABLED","true").lower()!="true":raise HTTPException(404)
    return {"token":c.create_user(p)}
@app.post("/api/auth/signup")
def signup(a:Signup):return {"token":c.create_user(a.profile,a.email,a.password,a.name)}
@app.post("/api/auth/login")
def login(a:Login):return {"token":c.login(a.email,a.password)}
@app.post("/api/auth/logout")
def logout(a=Depends(auth)):c.logout(a[1]);return {"ok":True}
@app.get("/api/profile",response_model=Profile)
def profile(a=Depends(auth)):return c.get_profile(a[0])
@app.put("/api/profile",response_model=Profile)
def update(p:Profile,a=Depends(auth)):return c.update_profile(a[0],p)
@app.post("/api/restaurants/search",response_model=SearchResult)
def search(q:SearchArgs,a=Depends(auth)):return c.search(a[0],q)
@app.get("/api/restaurants/{restaurant_id}/menu",response_model=MenuResult)
def menu(restaurant_id:str,a=Depends(auth)):return c.menu(a[0],restaurant_id)
@app.get("/api/cart",response_model=Cart)
def cart(a=Depends(auth)):return c.view(a[0])
@app.post("/api/cart",response_model=Cart)
def add(i:AddArgs,a=Depends(auth)):return c.add(a[0],i)
@app.delete("/api/cart",response_model=Cart)
def remove(dish_id:str|None=None,a=Depends(auth)):return c.remove(a[0],dish_id)
class PreviewArgs(BaseModel):
    confirmation_id:str|None=None
    high_value_confirmed:bool=False
class PlaceArgs(BaseModel):confirmation_id:str
@app.post("/api/orders/preview",response_model=Preview)
def preview(p:PreviewArgs,a=Depends(auth)):return c.preview(a[0],p.confirmation_id,p.high_value_confirmed)
@app.post("/api/orders",response_model=Order)
def place(p:PlaceArgs,a=Depends(auth)):return c.place(a[0],p.confirmation_id)
@app.get("/api/orders",response_model=OrderList)
def orders(a=Depends(auth)):return c.orders(a[0])
@app.post("/api/orders/{order_id}/cancel",response_model=Order)
def cancel(order_id:str,a=Depends(auth)):return c.cancel(a[0],order_id)
locks={}
@app.post("/api/chat/reset")
async def reset_chat(a=Depends(auth)):
    async with locks.setdefault(a[0],asyncio.Lock()):c.set_chat_state(a[0],{})
    return {"ok":True}
@app.post("/api/chat")
async def chat(req:ChatRequest,a=Depends(auth)):
    async with locks.setdefault(a[0],asyncio.Lock()):return await agent.run(a[1],a[0],req.text)
def sse(e,d):return f"event: {e}\ndata: {json.dumps(d,ensure_ascii=False)}\n\n"
@app.post("/api/chat/stream")
async def stream_chat(req:ChatRequest,a=Depends(auth)):
    async def stream():
        yield sse("start",{"message":"Genie is checking your preferences…"})
        queue=asyncio.Queue()
        async def trace(event):await queue.put(("tool",event))
        async def work():
            try:
                async with locks.setdefault(a[0],asyncio.Lock()):r=await agent.run(a[1],a[0],req.text,trace)
                await queue.put(("result",r))
            except Exception:await queue.put(("error",{"message":"Genie couldn't complete the request. Check your cart and try again."}))
        task=asyncio.create_task(work())
        try:
            while True:
                e,d=await queue.get()
                if e=="result":
                    for i in range(0,len(d["text"]),28):
                        yield sse("delta",{"text":d["text"][i:i+28]});await asyncio.sleep(.01)
                    yield sse("done",{k:v for k,v in d.items() if k not in ("trace","text")});break
                yield sse(e,d)
                if e=="error":break
        finally:
            if not task.done():task.cancel()
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
@app.get("/api/orders/live")
async def live(a=Depends(auth)):
    async def stream():
        last=None
        while True:
            payload=c.orders(a[0]).model_dump()
            if payload!=last:yield sse("orders",payload);last=payload
            else:yield ": heartbeat\n\n"
            await asyncio.sleep(2)
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
@app.get("/api/orders/{order_id}",response_model=Order)
def track(order_id:str,a=Depends(auth)):return c.track(a[0],order_id)
@app.post("/api/groups",response_model=GroupView)
def group_create(p:GroupCreate,a=Depends(auth)):return groups.create(a[0],p.name)
@app.post("/api/groups/join",response_model=GroupView)
def group_join(p:GroupJoin,a=Depends(auth)):return groups.join(a[0],p.invite)
@app.get("/api/groups/{gid}",response_model=GroupView)
def group_view(gid:str,a=Depends(auth)):return groups.view(a[0],gid)
@app.post("/api/groups/{gid}/items",response_model=GroupView)
def group_add(gid:str,p:GroupAdd,a=Depends(auth)):return groups.add(a[0],gid,p.dish_id,p.quantity)
@app.post("/api/groups/{gid}/merge",response_model=Cart)
def group_merge(gid:str,a=Depends(auth)):return groups.merge(a[0],gid)
@app.post("/api/groups/{gid}/close",response_model=GroupView)
def group_close(gid:str,a=Depends(auth)):return groups.close(a[0],gid)
@app.get("/api/voice/capabilities")
def voice_capabilities(a=Depends(auth)):return voice.capabilities()
@app.post("/api/voice/transcribe")
async def voice_transcribe(request:Request,language:str=Query("en-IN",pattern=r"^(en-IN|hi-IN|en-US)$"),a=Depends(auth)):
    if request.headers.get("content-type","").split(";")[0].strip().lower() not in ("audio/wav","audio/wave","audio/x-wav"):
        raise HTTPException(415,"Upload PCM WAV audio.")
    payload=bytearray()
    async for chunk in request.stream():
        if len(payload)+len(chunk)>voice.MAX_AUDIO_BYTES:raise HTTPException(413,"Recording is too large (max 15 seconds).")
        payload.extend(chunk)
    return await asyncio.to_thread(voice.transcribe,bytes(payload),language)
class SpeechRequest(BaseModel):
    text:str=Field(min_length=1,max_length=1000)
    language:Literal["en-IN","hi-IN","en-US"]="en-IN"
@app.post("/api/voice/synthesize")
async def voice_synthesize(p:SpeechRequest,a=Depends(auth)):
    audio=await asyncio.to_thread(voice.synthesize,p.text,p.language)
    return Response(audio,media_type="audio/wav",headers={"Cache-Control":"no-store"})
@app.get("/api/suggestions",response_model=contextual.Suggestions)
def suggestions(a=Depends(auth)):return contextual.suggest(a[0])
web=Path(__file__).resolve().parents[1]/"web"
@app.get("/")
def index():return FileResponse(web/"index.html")
app.mount("/static",StaticFiles(directory=web),name="static")
app.mount("/",mcp_app)
