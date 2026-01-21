# main.py
from fastapi import FastAPI

from autoscaler.api.controllers import router as flow_router


def create_app() -> FastAPI:
    app = FastAPI(
        title="Flow Autoscaler",
        description="Минимально-стоимостной (flow-based) автоскейлер для микросервисов",
        version="0.1.0",
    )

    app.include_router(flow_router)
    return app


app = create_app()

# uvicorn main:app --host 0.0.0.0 --port 8000
if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
