"""Compatibility tombstones: never initialize the old Agent or read its logs."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse


def retired_router():
    router = APIRouter()

    def health():
        return {"status":"ok", "game_api":"/runtime", "legacy_gameplay":"retired"}

    router.add_api_route("/chat/health", health, methods=["GET"])
    router.add_api_route("/api/health", health, methods=["GET"])

    def retired():
        return JSONResponse({"error":"legacy_endpoint_retired", "replacement":"/runtime",
            "message":"旧版游戏入口已停用，请通过正式房间继续。"}, status_code=410,
            headers={"Cache-Control":"no-store"})

    for prefix in ("chat", "auth", "api"):
        for path in (f"/{prefix}", f"/{prefix}/{{retired_path:path}}"):
            router.add_api_route(path, retired, methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                include_in_schema=False)
    return router
