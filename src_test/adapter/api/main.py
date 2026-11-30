"""Official API: durable room use cases and explicit legacy retirement."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src_test.adapter.api.retired_routes import retired_router
from src_test.adapter.api.runtime_app import create_runtime_app


def create_app(runtime_app=None):
    app = FastAPI(title="COC Backend API", description="房间、回合、受众消息补读与客户端接收确认。")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"])
    app.include_router(retired_router())
    app.mount("/runtime", runtime_app if runtime_app is not None else create_runtime_app())

    @app.get("/health")
    def health():
        return {"status":"ok", "game_api":"/runtime"}

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=5780)
