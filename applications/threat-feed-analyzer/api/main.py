import os
from contextlib import asynccontextmanager

import boto3
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from opensearchpy import OpenSearch
from prometheus_fastapi_instrumentator import Instrumentator

from routes import router
from shared.db import create_db_engine


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.sqs_client = boto3.client("sqs")
    app.state.opensearch_client = OpenSearch(os.environ["OPENSEARCH_URL"])
    app.state.db_engine, app.state.session_factory = create_db_engine()
    yield
    app.state.opensearch_client.close()
    app.state.db_engine.dispose()


app = FastAPI(lifespan=lifespan)
app.include_router(router)
Instrumentator().instrument(app).expose(app)


@app.get("/health")
def health():
    return {"status": "healthy"}


app.mount("/", StaticFiles(directory="static", html=True), name="static")
