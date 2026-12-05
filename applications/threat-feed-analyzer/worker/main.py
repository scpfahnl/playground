import hashlib
import html
import json
import os
import re
import signal
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

import boto3
import feedparser
import requests
from opensearchpy import OpenSearch, helpers
from sqlalchemy import func

from shared.db import create_db_engine
from shared.models import Job

db_engine, SessionLocal = create_db_engine()
sqs = boto3.client("sqs")
opensearch = OpenSearch(os.environ["OPENSEARCH_URL"])
QUEUE_URL = os.environ["QUEUE_URL"]
EMBEDDING_URL = os.environ["EMBEDDING_URL"]
EMBEDDING_MODEL = os.environ["EMBEDDING_MODEL"]
CHAT_URL = os.environ["CHAT_URL"]
CHAT_MODEL = os.environ["CHAT_MODEL"]
running = True
FEEDS = {
    "bleepingcomputer": "https://www.bleepingcomputer.com/feed/",
    "thehackernews": "https://feeds.feedburner.com/TheHackersNews",
    "securityweek": "https://www.securityweek.com/feed/",
    "darkreading": "https://www.darkreading.com/rss.xml",
    "therecord": "https://therecord.media/feed",
    "krebsonsecurity": "https://krebsonsecurity.com/feed/",
    "infosecurity-magazine": "https://www.infosecurity-magazine.com/rss/news/",
    "cyberscoop": "https://cyberscoop.com/feed/",
    "helpnetsecurity": "https://www.helpnetsecurity.com/feed/",
    "securityaffairs": "https://securityaffairs.com/feed",
    "cybersecuritydive": "https://www.cybersecuritydive.com/feeds/news/",
    "theregister": "https://www.theregister.com/security/headlines.atom",
    "arstechnica": "https://arstechnica.com/security/feed/",
    "techcrunch": "https://techcrunch.com/category/security/feed/",
    "zdnet": "https://www.zdnet.com/topic/security/rss.xml",
    "wired": "https://www.wired.com/feed/category/security/latest/rss",
    "hackread": "https://hackread.com/feed/",
    "databreaches": "https://databreaches.net/feed/",
    "theverge-security": "https://www.theverge.com/rss/cyber-security/index.xml",
    "schneier": "https://www.schneier.com/feed/atom/",
    "grahamcluley": "https://grahamcluley.com/feed/",
    "siliconangle": "https://siliconangle.com/category/security/feed/",
    "industrialcyber": "https://industrialcyber.co/feed/",
}
SYSTEM_PROMPT = (
    "You are a security news analyst. You are given news stories from different sites about the same security event. "
    "Write a short headline and a 2-3 sentence summary of the event."
)
CHAT_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary_title": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["summary_title", "summary"],
}
SIMILARITY_SCORE = 0.875


@dataclass
class Story:
    source: str
    id: str
    title: str
    url: str
    summary: str
    published: str
    tags: list[str]


def stop(signum, frame):
    global running
    running = False

def fetch_feed(source: str, url: str) -> list[Story] | None:
    try:
        resp = requests.get(url, timeout=10, headers={"User-Agent": "threat-feed-analyzer/0.1"})
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
        if feed.bozo and not feed.entries:
            raise ValueError(f"invalid feed: {feed.bozo_exception}")
    except Exception as err:
        # TODO update with logging when implemented
        print(f"feed {source} failed: {err}", flush=True)
        return None

    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    stories = []
    for entry in feed.entries:
        if not entry.get("published_parsed") or not entry.get("title") or not entry.get("link"):
            continue
        published = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
        if published < cutoff:
            continue
        stories.append(Story(
            source=source,
            id=entry.get("id", entry.link),
            title=entry.title,
            url=entry.link,
            summary=" ".join(html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<p>The post .*? appeared first on .*?</p>", "", entry.get("summary", "")))).split()),
            published=published.isoformat(),
            tags=[tag.term for tag in entry.get("tags", [])],
        ))
    return stories


def fetch_feeds() -> list[Story]:
    stories = []
    failed = 0
    with ThreadPoolExecutor(max_workers=len(FEEDS)) as pool:
        for result in pool.map(fetch_feed, FEEDS.keys(), FEEDS.values()):
            if result is None:
                failed += 1
            else:
                stories.extend(result)

    if failed == len(FEEDS):
        raise RuntimeError("all feeds failed")
    return stories


def index_stories(stories: list[Story]) -> list[dict]:
    opensearch_docs = []
    embedding_inputs = []
    for story in stories:
        year = story.published[:4]
        opensearch_docs.append({"_index": f"stories-{year}", "_id": hashlib.sha256(story.url.encode()).hexdigest(), "_source": asdict(story)})
        embedding_inputs.append(story.title + "\n" + story.summary)

    resp = requests.post(f"{EMBEDDING_URL}/embeddings", json={"model": EMBEDDING_MODEL, "input": embedding_inputs}, timeout=120)
    resp.raise_for_status()
    data = resp.json()["data"]
    for i in range(len(opensearch_docs)):
        opensearch_docs[i]["_source"]["embedding"] = data[i]["embedding"]
    helpers.bulk(opensearch, opensearch_docs, refresh=True)
    return opensearch_docs


def group_stories(opensearch_docs: list[dict]) -> list[dict]:
    top_stories = []
    seen = set()
    for doc in opensearch_docs:
        if doc["_id"] in seen:
            continue
        hits = opensearch.search(index="stories-*", body={
            "min_score": SIMILARITY_SCORE,
            "query": {"knn": {"embedding": {"vector": doc["_source"]["embedding"], "k": 20, "filter": {"range": {"published": {"gte": "now-24h"}}}}}},
        })["hits"]["hits"]
        story_group = {"sources": [], "titles": [], "stories": [], "links": []}
        for hit in hits:
            if hit["_id"] not in seen:
                seen.add(hit["_id"])
                story_group["sources"].append(hit["_source"]["source"])
                story_group["titles"].append(hit["_source"]["title"])
                story_group["stories"].append(hit["_source"]["title"] + "\n" + hit["_source"]["summary"])
                story_group["links"].append(hit["_source"]["url"])
        if len(set(story_group["sources"])) > 1:
            top_stories.append(story_group)
    top_stories.sort(key=lambda story_group: len(set(story_group["sources"])), reverse=True)
    return top_stories[:5]


def summarize_group(story_group: dict) -> dict:
    resp = requests.post(f"{CHAT_URL}/chat/completions", json={
        "model": CHAT_MODEL,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(story_group["stories"])},
        ],
        "response_format": {"type": "json_schema", "json_schema": {"name": "top_story", "schema": CHAT_RESPONSE_SCHEMA}},
    }, timeout=120)
    resp.raise_for_status()
    return json.loads(resp.json()["choices"][0]["message"]["content"])


def run_job(job_id: uuid.UUID):
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.status in ("completed", "failed"):
            return

        job.status = "running"
        db.commit()

        stories = fetch_feeds()
        opensearch_docs = index_stories(stories)
        top_stories = group_stories(opensearch_docs)
        for story_group in top_stories:
            story_group.update(summarize_group(story_group))

        job.result = {"top_stories": top_stories}
        job.status = "completed"
        job.completed_at = func.now()
        db.commit()


def fail_job(job_id: uuid.UUID, error: str):
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        job.status = "failed"
        job.error = error
        job.completed_at = func.now()
        db.commit()


def main():
    signal.signal(signal.SIGTERM, stop)
    while running:
        try:
            resp = sqs.receive_message(QueueUrl=QUEUE_URL, MaxNumberOfMessages=1, WaitTimeSeconds=20)
            for msg in resp.get("Messages", []):
                job_id = None
                try:
                    job_id = uuid.UUID(json.loads(msg["Body"])["job_id"])
                    run_job(job_id)
                except Exception as e:
                    if job_id:
                        fail_job(job_id, str(e))
                    else:
                        # TODO: replace print with logging when logging is added
                        print(f"bad message: {msg['Body']}", flush=True)
                sqs.delete_message(QueueUrl=QUEUE_URL, ReceiptHandle=msg["ReceiptHandle"])
        except Exception as e:
            # TODO: replace print with logging when logging is added
            print(f"worker error: {e}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
