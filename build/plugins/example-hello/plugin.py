"""Пример серверной части плагина Playerok OS."""
from fastapi import APIRouter

router = APIRouter()


@router.get("/ping")
def ping():
    return {
        "ok": True,
        "plugin": "example-hello",
        "message": "Плагин работает. API доступен по /api/plugin/example-hello/",
    }


def register(app, ctx):
    """Вызывается панелью при включённом плагине."""
    ctx.config_path("seen.json").write_text('{"hello": true}\n', encoding="utf-8")
    app.include_router(router, prefix=ctx.prefix, tags=["example-hello"])
