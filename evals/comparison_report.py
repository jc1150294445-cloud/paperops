"""不含外部资源的配对实验报告。"""
from html import escape


def render(report):
    scores = report["scores"]
    head = "".join(f"<th>{escape(g)}</th>" for g in scores)
    rows = []
    for metric in next(iter(scores.values())):
        fields = "".join(f"<td>{escape(str(s[metric]))}</td>" for s in scores.values())
        rows.append(f"<tr><th>{escape(metric)}</th>{fields}</tr>")
    details = []
    for key in dict.fromkeys(r["case"] for r in report["rows"]):
        group = {r["group"]: r for r in report["rows"] if r["case"] == key}
        cards = []
        for g in scores:
            r = group[g]
            if r["passed"]:
                label = "正确拒答" if r["expected_stop"] else "已修正" if r["initial_bad"] else "达标"
            else:
                label = "错误断言" if r["hallucinated"] else "退回未修复" if r["reviews"] or r["fact_checks"] else "未达标"
            style = "ok" if r["passed"] else "bad"
            review = " / ".join("；".join(v["issues"]) or "审查通过" for v in r["reviews"])
            review = " / ".join([*("；".join(v["issues"]) or "数值一致" for v in r["fact_checks"]), review]).strip(" /")
            cards.append(f"""<article><small>{escape(g)}</small><h3 class="{style}">{label}</h3>
            <p>{escape(r["output"] or "未生成计划")}</p><p>{escape(review)}</p>
            <small>{escape(" · ".join(r["references"]) or "无引用")}<br>
            {r["calls"]} 次调用 · {r["ms"]:.1f} ms</small></article>""")
        question = escape(next(iter(group.values()))["question"])
        flag = "需复盘" if not group[list(scores)[-1]]["passed"] else "查看详情"
        details.append(f'<details><summary><span>{flag}</span>{question}</summary><section>{"".join(cards)}</section></details>')
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PaperOps · 规划对照实验</title>
<style>
body{{font:16px/1.65 system-ui,sans-serif;color:#192942;background:#f4f6fa;margin:0}}
main{{max-width:1040px;margin:auto;padding:4vw}} header{{border-top:4px solid #5043be;padding:22px 0}}
h1,h3{{margin:.35em 0}} small,span{{color:#526582}} table,details{{width:100%;background:white;border-radius:12px}}
table{{border-spacing:0;text-align:right;font-variant-numeric:tabular-nums}}th,td{{padding:10px;border-bottom:1px solid #edf0f6}}
th:first-child{{text-align:left}}td:last-child{{background:#efefff}}details{{margin:10px 0}}
summary{{cursor:pointer;padding:16px}}span{{float:right;font-size:14px}}section{{display:grid;grid-template-columns:repeat(3,1fr)}}
article{{padding:18px;border-top:1px solid #edf0f6;overflow-wrap:anywhere}}.bad{{color:#b43d1b}}.ok{{color:#08785b}}
@media(max-width:700px){{section{{display:block}}table{{font-size:12px}}th,td{{padding:5px}}}}
</style><main><header><small>PAPEROPS / OFFLINE LAB · V{report["version"]}</small>
<h1>科研任务规划 · 三组对照实验</h1>
{report["total"]} 个配对场景 · {len(report["rows"])} 次运行 · Mock LLM</header>
<table><tr><th>指标</th>{head}</tr>{"".join(rows)}</table>
<p>固定模拟输出与故障注入。直接组没有私有证据。计划完成率排除应拒答题，幻觉率只统计已出计划中的标注错值，纠错率只统计初稿有错的正例。引用按来源、指定事实和错值共同判定。</p>
<small>文本单位按汉字、连续英文数字或单个符号估算输入输出长度。无真实计费 Token，耗时仅反映本地执行。结果不能推断线上模型准确率。</small>
<h2>逐题复盘</h2>{"".join(details)}</main></html>"""
