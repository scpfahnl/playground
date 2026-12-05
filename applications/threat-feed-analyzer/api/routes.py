import json
import os
import uuid

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from shared.models import Job
from schemas import JobResponse, SearchResult, SummarizeResponse

router = APIRouter()
EMBEDDING_URL = os.environ["EMBEDDING_URL"]
EMBEDDING_MODEL = os.environ["EMBEDDING_MODEL"]
SEARCH_INSTRUCT = "Given a search query, retrieve relevant security news stories"


def get_db(request: Request):
    with request.app.state.session_factory() as db:
        yield db


@router.post("/summarize", response_model=SummarizeResponse)
def summarize(request: Request, db: Session = Depends(get_db)):
    job = Job()
    try:
        db.add(job)
        db.commit()
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")

    try:
        request.app.state.sqs_client.send_message(QueueUrl=os.environ["QUEUE_URL"], MessageBody=json.dumps({"job_id": str(job.job_id)}))
    except Exception as e:
        job.status = "failed"
        job.error = str(e)
        job.completed_at = func.now()
        db.commit()
        raise HTTPException(status_code=503, detail="Failed to queue job")

    return SummarizeResponse(job_id=job.job_id)


@router.get("/jobs/latest", response_model=JobResponse)
def get_latest_job(db: Session = Depends(get_db)):
    job = db.scalars(select(Job).where(Job.status == "completed").order_by(Job.completed_at.desc()).limit(1)).first()
    if job is None:
        raise HTTPException(status_code=404, detail="No completed jobs")
    return job


@router.get("/jobs/{job_id}", response_model=JobResponse)
def get_job(job_id: uuid.UUID, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.get("/search", response_model=list[SearchResult])
def search(request: Request, q: str):
    resp = requests.post(f"{EMBEDDING_URL}/embeddings", json={
        "model": EMBEDDING_MODEL,
        "input": f"Instruct: {SEARCH_INSTRUCT}\nQuery: {q}",
    }, timeout=30)
    resp.raise_for_status()
    embedding = resp.json()["data"][0]["embedding"]

    hits = request.app.state.opensearch_client.search(index="stories-*", body={
        "size": 5,
        "_source": {"excludes": ["embedding"]},
        "query": {"knn": {"embedding": {"vector": embedding, "k": 5}}},
    })["hits"]["hits"]

    results = []
    for hit in hits:
        story = hit["_source"]
        results.append(SearchResult(score=hit["_score"], source=story["source"], title=story["title"], url=story["url"], summary=story["summary"], published=story["published"]))
    return results
