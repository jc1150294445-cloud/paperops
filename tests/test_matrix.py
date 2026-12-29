import pytest


def save(client, paper_id, text, title="文献甲", kind="reference"):
    result = client.post("/documents", json={
        "paper_id": paper_id, "doc_type": kind, "title": title, "content": text,
    })
    assert result.status_code == 201
    return result.json()["id"]


def compare(client, paper_id, ids):
    return client.post("/documents/compare", json={"paper_id": paper_id, "document_ids": ids})


def test_matrix_quotes_are_verbatim_ordered_and_traceable(client):
    paper = client.get("/papers").json()["items"][0]["id"]
    a = save(client, paper, """## 方法
使用图卷积建模相邻像素。
## 数据集
观测来自 240 张图片。
## 实验结果
南向 RMSE 提升 2.31% (ns)。
## 主要贡献
我们提出时空门控。
## 局限性
尚未验证跨城市迁移。""")
    b = save(client, paper, "## Methods\nWe use a transformer.\n## References\nDataset and limitations.", "乙")
    response = compare(client, paper, [b, a])
    assert response.status_code == 200
    second, first = response.json()["items"]
    assert [second["id"], first["id"]] == [b, a]
    assert second["cells"]["method"]["quote"] == "We use a transformer."
    assert second["cells"]["dataset"] is second["cells"]["limitations"] is None
    assert first["cells"]["results"]["quote"] == "南向 RMSE 提升 2.31% (ns)。"
    assert set(first["cells"]) == {"method", "dataset", "results", "contribution", "limitations"}
    for cell in first["cells"].values():
        index = cell["chunk_index"]
        passage = client.get(f"/documents/{a}/chunks?start_chunk={index}&end_chunk={index}").json()["items"][0]
        assert cell["section_title"] == passage["section_title"]
        assert cell["quote"] in passage["content"]


def test_matrix_cross_project_type_missing_and_overflow_fail_closed(client):
    paper, other = [p["id"] for p in client.get("/papers").json()["items"][:2]]
    a = save(client, paper, "正文")
    for bad in [save(client, other, "不可返回的原文"), save(client, paper, "草稿", kind="draft"),
                9999, 2**31, -(2**31) - 1]:
        response = compare(client, paper, [a, bad])
        assert response.status_code == 404
        assert "不可返回的原文" not in response.text
    assert compare(client, 2**31, [a, a+1]).status_code == 404


@pytest.mark.parametrize("ids", [[1], [1, 1], list(range(6)), [1, True]])
def test_matrix_invalid_selection(client, ids):
    assert compare(client, 1, ids).status_code == 422


def test_matrix_long_text_and_deletion(client):
    paper = client.get("/papers").json()["items"][0]["id"]
    a = save(client, paper, "甲" * 600 + "我们提出新的预测方法" + "乙" * 400)
    b = save(client, paper, "尚未验证。")
    cell = compare(client, paper, [a, b]).json()["items"][0]["cells"]["contribution"]
    assert "我们提出" in cell["quote"]
    assert len(cell["quote"]) <= 160 and cell["chunk_index"] > 1
    assert client.delete(f"/documents/{a}").status_code == 200
    assert compare(client, paper, [a, b]).status_code == 404
