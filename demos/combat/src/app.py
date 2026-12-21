"""Current isolated combat demo entry: story loader and combat director."""
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
import argparse
import sqlite3
from fastapi import FastAPI,Request,Response
from fastapi.responses import FileResponse,JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from demos.combat.src.contracts import RELEASE,VERSION,TOOLS,TOOL_SETS,Command,NewSession,DemoError
from demos.combat.src.storage import Store
from demos.combat.src.runtime import Agent,Combat
from demos.combat.src import weapons, setup, loading, opening

BASE=Path(__file__).resolve().parents[1]
DEFAULT_DATABASE=BASE / "results/local" / ("combat-"+RELEASE+".sqlite3")
COOKIE_NAME="combat_demo_"+RELEASE.replace(".","_")

def create_app(path=None,*,agent_factory=None,randbelow=None,catalogue=None):
    store=Store(path or DEFAULT_DATABASE)
    catalogue=catalogue or weapons.mysql_catalogue()
    combat=Combat(store,agent=agent_factory(store) if agent_factory else None,randbelow=randbelow,catalogue=catalogue)
    app=FastAPI(title="CoC Combat Demo",docs_url=None,redoc_url=None)
    app.state.combat=combat
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=["127.0.0.1","localhost","testserver"])

    @app.middleware("http")
    async def local_only(request,call_next):
        if request.client and request.client.host not in ("127.0.0.1","::1","testclient"):
            return JSONResponse({"detail":"仅限本机演练。"},status_code=403)
        if request.method=="POST":
            origin=request.headers.get("origin")
            if origin and origin!=f"{request.url.scheme}://{request.headers.get('host')}":
                return JSONResponse({"detail":"请求来源不匹配。"},status_code=403)
        response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        response.headers["X-Content-Type-Options"]="nosniff"
        return response

    @app.exception_handler(DemoError)
    async def demo_error(request,error):
        return JSONResponse({"detail":error.message},status_code=error.status)

    @app.exception_handler(sqlite3.Error)
    async def database_error(request,error):
        return JSONResponse({"detail":"保存暂未完成；重新读取并接续同一操作，已保存骰点保持。"},status_code=503)

    def owner(request):
        return store.authenticate(request.cookies.get(COOKIE_NAME,""))

    @app.get("/healthz")
    def health():
        return {"ready":True,"framework":"boardgame.io@0.50.2","mode":"isolated-demo",
            "protocol":VERSION,"model_available":combat.agent.available,
            "profile":combat.agent.profile,
            "weapon_catalogue":combat.catalogue.metadata(),
            "setup_tools":[t["function"]["name"] for t in setup.TOOLS],
            "opening_tools":[opening.ASSESS["function"]["name"]],
            "tools":[t["function"]["name"] for t in TOOLS],
            "request_tools":{kind:[t["function"]["name"] for t in items] for kind,items in TOOL_SETS.items()}}

    @app.get("/")
    def index():
        return FileResponse(BASE / "src/web/index.html")

    @app.post("/api/new")
    def new(body:NewSession,response:Response):
        sid,token=combat.new(body.mode,body.opening,body.scenario,body.loadout)
        response.set_cookie(COOKIE_NAME,token,httponly=True,samesite="strict",max_age=7*86400)
        return combat.public(sid)

    @app.post("/api/story")
    def from_story(body:setup.Story,response:Response):
        sid,token=loading.create(combat,body,"model")
        response.set_cookie(COOKIE_NAME,token,httponly=True,samesite="strict",max_age=7*86400)
        return combat.public(sid)

    @app.get("/api/state")
    @app.get("/api/combat/state")
    def state(request:Request):
        return combat.public(owner(request))

    @app.post("/api/action")
    @app.post("/api/combat/input")
    def action(request:Request,body:Command):
        return combat.submit(owner(request),body)

    @app.post("/api/question")
    @app.post("/api/combat/question")
    def question(request:Request,body:Command):
        if body.action!="message" or body.request_kind!="question":
            raise DemoError("询问入口仅接受标记为question的文字问题。",422)
        return combat.submit(owner(request),body)

    def controlled(route,kind):
        def endpoint(request:Request,body:Command):
            if body.action!=kind:
                raise DemoError("入口与操作类型不一致。",422)
            return combat.submit(owner(request),body)
        app.post(route)(endpoint)
    for kind in ("confirm","modify","continue"):
        controlled("/api/"+kind,kind)
        controlled("/api/combat/"+kind,kind)

    app.mount("/assets",StaticFiles(directory=BASE / "src/web"))
    return app

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=15830)
    parser.add_argument("--database",type=Path,default=DEFAULT_DATABASE)
    args=parser.parse_args()
    import uvicorn
    uvicorn.run(create_app(args.database),host="127.0.0.1",port=args.port,access_log=False)
