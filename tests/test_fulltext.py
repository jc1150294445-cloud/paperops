import httpx
import pytest

from app.services import fulltext_service as service


URL = "/documents/literature/import"
BODY = {"paper_id": 1, "approved": True, "doi": "10.1234/Traffic"}
PDF = "https://arxiv.org/pdf/1810.04805"


@pytest.fixture
def provider(client, monkeypatch):
    config = {"is_oa": True, "pdf_url": PDF}
    requests = []

    def respond(request):
        requests.append(request.url.host)
        if request.url.host == "api.openalex.org":
            return httpx.Response(200, json={"doi": "https://doi.org/10.1234/traffic", "title": "Traffic",
                                             "locations": [config]})
        assert str(request.url) == PDF
        return httpx.Response(config.get("status", 200), content=config.get("content", b"%PDF-test"),
                              headers={"Location": "http://localhost/"})

    original = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(service.file_service, "preview", lambda kind, raw: {
        "content": "## Method\nTraffic forecasting GraphNetwork", "skipped_pages": []})
    return config, requests


def test_import_retrieve_deduplicate_and_scope(client, provider):
    result = client.post(URL, json=BODY).json()
    assert result["created"] and result["chunk_count"] == 1
    assert result["source_url"] == PDF
    again = client.post(URL, json=dict(BODY, doi=BODY["doi"].lower())).json()
    assert not again["created"] and again["id"] == result["id"]
    assert provider[1] == ["api.openalex.org", "arxiv.org"]
    hits = client.post("/documents/search", json={"query": "GraphNetwork", "paper_id": 1}).json()
    assert hits["items"][0]["document_id"] == result["id"]
    assert client.post(URL, json=dict(BODY, paper_id=2)).json()["created"]


@pytest.mark.parametrize("changes,status", [
    ({"approved": False}, 403), ({"paper_id": 2**35}, 404), ({"paper_id": -1}, 404),
    ({"doi": "http://localhost"}, 422), ({"url": PDF}, 422), ({"approved": 1}, 422),
])
def test_no_network_before_approval_and_validation(client, provider, changes, status):
    assert client.post(URL, json={**BODY, **changes}).status_code == status
    assert not provider[1]


@pytest.mark.parametrize("change", [
    {"pdf_url": "https://arxiv.org.example.com/pdf/1810.04805"},
    {"pdf_url": "http://127.0.0.1/"}, {"is_oa": False}, {"status": 302}, {"content": b"<html>"},
])
def test_unsafe_or_closed_source(client, provider, change):
    provider[0].update(change)
    assert client.post(URL, json=BODY).status_code == 422
    if "is_oa" in change or "pdf_url" in change:
        assert provider[1] == ["api.openalex.org"]
    assert not client.get("/documents?doc_type=reference").json()["items"]


def test_rollback(client, provider, monkeypatch):
    create = service.document_service.create_document

    def interrupt(*args, **kw):
        create(*args, **kw)
        raise service.ImportFailure("模拟保存中断")

    monkeypatch.setattr(service.document_service, "create_document", interrupt)
    assert client.post(URL, json=BODY).status_code == 422
    assert not client.get("/documents?doc_type=reference").json()["items"]
