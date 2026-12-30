"""
LightRAG E2E Smoke Tests

Tests the full workflow against a running LightRAG server:
  ingest -> poll until complete -> query (hybrid mode) -> assert entity presence

Set LIGHTRAG_URL to the server's address first. There is no default: the address
is new after each terraform destroy and apply, and an old one can belong to someone
else, who would then receive LIGHTRAG_API_KEY.

Each run adds one short document to the server, so every run tests loading as well
as answering.

Requirements: TEST-01 through TEST-05
"""

import os
import time
import json
import uuid
import requests
import pytest

# TEST-05: Target the running server on port 9621
BASE_URL = os.environ.get("LIGHTRAG_URL", "").rstrip("/")
if not BASE_URL:
    pytest.exit(
        "Set LIGHTRAG_URL to the running server, e.g. the endpoint_url from terraform output.",
        returncode=2,
    )
API_KEY = os.environ.get("LIGHTRAG_API_KEY", "")
HEADERS = {"x-api-key": API_KEY, "Content-Type": "application/json"}

# LightRAG skips a name or a text it already holds, so each run uses new ones
RUN_ID = uuid.uuid4().hex[:12]

# Module-level storage for cross-test data sharing
_test_response = {}


# TEST-05: Health check -- verify LightRAG is accessible
def test_health_check():
    """TEST-05: Verify the /health endpoint returns HTTP 200."""
    resp = requests.get(f"{BASE_URL}/health", timeout=30)
    assert resp.status_code == 200, f"Health check failed: {resp.status_code} {resp.text}"


# TEST-01: Ingest a document about the Sydney Harbour Bridge
def test_ingest_document():
    """TEST-01: POST /documents/text with sample text and keep the track_id."""
    payload = {
        "text": (
            "The Sydney Harbour Bridge is an iconic Australian landmark connecting "
            "the city of Sydney to the North Shore. It was opened in 1932 and spans "
            "504 metres across the harbour. The bridge is made of steel and features "
            f"a distinctive arch design. Smoke test run {RUN_ID}."
        ),
        "file_source": f"smoke-test-{RUN_ID}.txt",
    }
    resp = requests.post(
        f"{BASE_URL}/documents/text",
        json=payload,
        headers=HEADERS,
        timeout=30,
    )
    assert resp.status_code == 200, f"Ingest failed: {resp.status_code} {resp.text}"
    data = resp.json()
    # Capture track_id for use by the polling test
    _test_response["track_id"] = data.get("track_id")
    assert _test_response["track_id"], f"No track_id in response: {data}"


# TEST-02: Poll until ingestion is complete (max 60s, every 5s)
def test_ingestion_complete():
    """TEST-02: Poll GET /documents/track_status/{track_id} until the text is processed."""
    track_id = _test_response.get("track_id")
    assert track_id, "track_id not found -- run test_ingest_document first"

    max_wait = 60
    interval = 5
    elapsed = 0

    while elapsed < max_wait:
        resp = requests.get(
            f"{BASE_URL}/documents/track_status/{track_id}",
            headers=HEADERS,
            timeout=30,
        )
        assert resp.status_code == 200, f"Status check failed: {resp.status_code} {resp.text}"
        data = resp.json()

        # The list is empty until the server has queued the text
        statuses = [str(doc["status"]).lower() for doc in data["documents"]]
        assert "failed" not in statuses, f"Ingestion failed: {data}"
        if statuses and all(status == "processed" for status in statuses):
            print(f"[Poll] Ingestion complete after {elapsed}s")
            return

        time.sleep(interval)
        elapsed += interval

    pytest.fail(f"Ingestion did not complete within {max_wait}s. Last response: {data}")


# TEST-03: Query in hybrid mode
def test_query_hybrid():
    """TEST-03: POST /query with mode=hybrid and assert non-empty result."""
    payload = {
        "query": "Tell me about the Sydney Harbour Bridge",
        "mode": "hybrid",
    }
    resp = requests.post(
        f"{BASE_URL}/query",
        json=payload,
        headers=HEADERS,
        timeout=60,
    )
    assert resp.status_code == 200, f"Query failed: {resp.status_code} {resp.text}"
    data = resp.json()

    # Assert the response has a non-empty result/answer field
    result = (
        data.get("result")
        or data.get("answer")
        or data.get("response")
        or (data.get("data", {}).get("result") if isinstance(data.get("data"), dict) else "")
    )
    assert result and len(str(result)) > 0, f"Empty result in response: {data}"
    _test_response["query_data"] = data
    print(f"[Query] Result length: {len(str(result))} chars")


# TEST-04: Assert entities from the ingested document appear in the query response
def test_entity_in_response():
    """TEST-04: Assert the query response contains entities related to the ingested text."""
    data = _test_response.get("query_data")
    assert data, "No query data -- run test_query_hybrid first"

    # Serialize to string for keyword matching
    response_text = json.dumps(data).lower()

    # Entities and keywords from the ingested Sydney Harbour Bridge text
    expected_keywords = [
        "sydney",
        "harbour bridge",
        "sydney harbour bridge",
        "1932",
        "landmark",
        "arch",
        "australian",
    ]

    found = [kw for kw in expected_keywords if kw in response_text]

    # Also accept if structured entity/relation arrays exist and are non-empty
    has_structured_entities = False
    if isinstance(data, dict):
        for key in ("entities", "relations", "results"):
            val = data.get(key)
            if isinstance(val, (list, dict)) and len(val if isinstance(val, list) else val) > 0:
                has_structured_entities = True
                break
        # Or check nested data field
        nested = data.get("data", {})
        if isinstance(nested, dict):
            for key in ("entities", "relations"):
                val = nested.get(key)
                if isinstance(val, (list, dict)) and len(val if isinstance(val, list) else val) > 0:
                    has_structured_entities = True
                    break

    assert found or has_structured_entities, (
        f"No expected keywords found in response and no structured entities present. "
        f"Found keywords: {found}, Response: {data}"
    )
    print(f"[Entity] Found keywords: {found}")
