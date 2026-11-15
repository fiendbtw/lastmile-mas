"""FastAPI-бэкенд web-демо LastMile MAS.

Отдаёт снапшоты симуляции (карта, KPI, лог сообщений) и принимает команды
управления. Все обработчики async — выполняются в одном потоке event loop,
поэтому гонок при доступе к симуляции нет.
"""
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from mas.sim import Runner
from mas.world import Config

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"

app = FastAPI(title="LastMile MAS", version="0.1.0")
runner = Runner(Config(n_orders=80, mechanism="cnp"))

app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

ACTIONS = {"play", "pause", "speed", "mechanism", "env", "restart"}


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/state")
async def state():
    runner.tick()
    snap = runner.sim.snapshot()
    snap["playing"] = runner.playing
    snap["speed"] = runner.speed
    snap["env_up"] = runner.sim.env.up
    return snap


@app.get("/api/metrics")
async def metrics():
    return runner.sim.metrics()


@app.post("/api/command")
async def command(payload: dict):
    payload = dict(payload)
    action = payload.pop("action", "")
    if action not in ACTIONS:
        return JSONResponse({"ok": False, "error": f"unknown action: {action}"},
                            status_code=400)
    try:
        return runner.command(action, **payload)
    except (KeyError, ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)