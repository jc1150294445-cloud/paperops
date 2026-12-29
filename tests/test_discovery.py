from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from app.agent import orchestrator
from app.agent.llm_client import Completion, ToolCall


@pytest.fixture(autouse=True)
def crossref(monkeypatch):
    calls = []

    def get(url, **kwargs):
        assert url == "https://api.crossref.org/works"
        calls.append(kwargs["params"])
        work = {"title": ["<i>Traffic</i> prediction"], "DOI": "10.1234/Traffic",
                "author": [{"family": "Li"}], "published": {"date-parts": [[2025]]}}
        rows = [work, dict(work, DOI="10.1234/traffic"), dict(work, DOI="javascript:abc")]
        return httpx.Response(200, request=httpx.Request("GET", url), json={"message": {"items": rows}})

    monkeypatch.setattr(httpx, "get", get)
    return calls


def test_lookup(client, crossref):
    result = client.post("/documents/literature", json={"query": "traffic", "from_year": 2022}).json()
    assert crossref[0]["filter"] == "from-pub-date:2022-01-01"
    assert result["total"] == 1
    assert result["items"][0]["url"] == "https://doi.org/10.1234/Traffic"
    assert result["items"][0]["title"] == "Traffic prediction"
    assert client.post("/documents/literature", json={"query": "traffic", "from_year": 2026}).json()["total"] == 0


@pytest.mark.parametrize("bad", [{"query": " "}, {"limit": 11}, {"from_year": 2**32}, {"url": "unknown"}])
def test_bad_lookup(client, crossref, bad):
    assert client.post("/documents/literature", json={"query": "traffic", **bad}).status_code == 422
    assert not crossref


def test_unavailable(client, monkeypatch):
    def fail(*a, **kw):
        raise httpx.ReadTimeout("private detail")
    monkeypatch.setattr(httpx, "get", fail)
    result = client.post("/documents/literature", json={"query": "traffic"})
    assert result.status_code == 503 and "private detail" not in result.text


@pytest.mark.parametrize("name", ["search_literature", "create_task"])
def test_discovery_agent(client, monkeypatch, crossref, name):
    class Mock:
        def close(self):
            pass

        def complete(self, messages, tools):
            assert len(messages) == 2 and messages[-1]["content"] == "找交通预测论文"
            assert [t["function"]["name"] for t in tools] == ["search_literature"]
            return Completion(tool_calls=(ToolCall("test", name, '{"query":"traffic"}'),))

    monkeypatch.setattr(orchestrator, "LLMClient", Mock)
    body = {"agent_mode": "literature", "message": "找交通预测论文", "paper_id": 1}
    result = client.post("/agent/chat/stream", json=body)
    assert "event: done" in result.text
    assert ("10.1234/Traffic" in result.text) == bool(crossref) == (name == "search_literature")
    assert "awaiting_confirmation" not in result.text


def test_console_and_preview(client):
    assert 'data-mode="literature"' in client.get("/console/").text
    before = client.get("/documents").json()
    response = client.post("/documents/preview?kind=md", content="## 方法\n图预测".encode())
    assert response.json()["sections"] == ["方法"]
    assert client.get("/documents").json() == before
    assert client.post("/documents/preview?kind=pdf", content=b"bad").status_code == 422


def test_docx_preview(client):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("word/document.xml",
                         '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body><w:p><w:r><w:t>PaperOps</w:t></w:r></w:p></w:body></w:document>')
    assert client.post("/documents/preview?kind=docx", content=data.getvalue()).json()["content"] == "PaperOps"


def test_pdf_preview(client):
    data = BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    font = DictionaryObject({NameObject(k): NameObject(v) for k, v in
                             [("/Type", "/Font"), ("/Subtype", "/Type1"), ("/BaseFont", "/Helvetica")]})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 140 Td (PaperOps) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(data)
    assert "PaperOps" in client.post("/documents/preview?kind=pdf", content=data.getvalue()).json()["content"]
