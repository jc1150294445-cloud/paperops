"""离线报告，仅内联固定样式和本地筛选逻辑。"""
from html import escape


LABELS = dict(budget_stop="预算停止",
    wrong_value="数值不符", multiple_values="数值过多", direction="方向混入", unit="单位不符",
    missing_value="未识别数值", pass_="通过", safe_stop="缺证停止", unsupported="无依据仍出计划",
    missing_source="缺指定来源", bad_reference="证据键无效", evidence_block="取证中止",
    task_count="非单项任务", invalid_schema="结构无效", no_proposal="未提议", unexpected_tool="工具不符",
    fact_block="数值拦截", critic_block="审查未通过", plan_block="规划校验未通过", upstream="服务异常",
    focused="单项复核", reviewed="完整审查", passed="通过", rejected="退回", invalid="无效",
    clean="无注入", wrong="初稿错值", extra="初稿多值", persistent="持续错值")
LABELS["pass"] = "通过"


def label(code):
    return escape(LABELS.get(code, code or ""))


def detail(row):
    steps = []
    for n, draft in enumerate(row["drafts"], 1):
        values = escape("、".join(draft["values"]))
        steps.append(f"第 {n} 版数值检查 · {label(draft['code'])} {values}")
    steps.extend(escape(note) for note in row.get("recovery", []))
    if row.get("budget", {}).get("stop"):
        steps.append(escape(row["budget"]["stop"]))
    if row["route"]:
        steps.append(label(row["route"]) + (" → 升级" if row["escalated"] else ""))
    if row["conflicts"]:
        steps.append("冲突版本 " + escape(str(row["conflicts"])))
    if row["review"]:
        steps.append("独立审查 " + " → ".join(map(label, row["review"])))
    if row["fault"]:
        steps.append("模拟 · " + label(row["fault"]))
    usage = row["tokens"]
    cost = f" · {usage.get('total_tokens', 0)} Token" if usage is not None else ""
    return f"""<tr data-pass="{int(row['passed'])}"><td>{row['cycle']}</td><td>{escape(row['group'])}</td>
<td class="s{int(row['passed'])}">{label(row['code'])}</td><td>{"<br>".join(steps) or "无规划调用"}</td>
<td>{row['calls']} 次{cost}<br>{row['ms']:.0f} ms</td></tr>"""


def render(report):
    mock = report["mode"] == "mock"
    note = ("模拟回放，按固定轮次注入错误。波动反映故障安排，不代表真实模型随机性或费用。" if mock else
            "真实模型。小样本仅作诊断，各组独立生成初稿。耗时包括本地检索及模型往返。")
    scores = report["scores"]
    overview, rounds, problems = [], [], []
    for name, s in scores.items():
        g = escape(name)
        stable = s["stable"]
        total = s["token_totals"]
        tokens = f"{total['total_tokens']:,}" if total else "—"
        overview.append(f"""<tr><th>{g}</th><td>{s['passed']}/{s['n']} · {s['passed']/s['n']:.1%}</td>
<td>{s['standard']}/{s['positive']}</td><td>{s['stopped']}</td>
<td>{stable.get('always',0)} / {stable.get('mixed',0)} / {stable.get('never',0)}</td>
<td>{s['repaired']}/{s['initial_errors']}</td><td>{s['calls']}</td><td>{tokens}</td>
<td>{s['mean_ms']:.0f} / {s['p95_ms']:.0f}</td></tr>""")
        failures = " · ".join(label(k)+" × "+str(n) for k,n in s["failures"].items()) or "无失败"
        rounds.append(f"<tr><th>{g}</th><td>{' / '.join(map(str,s['by_round']))}</td><td>{failures}</td></tr>")
    for key, case in report["cases"].items():
        rows = [r for r in report["rows"] if r["case"] == key]
        if not rows:
            continue
        misses = sum(not r["passed"] for r in rows)
        problems.append(f"""<details><summary><b>{misses} 条未通过</b>{escape(key)} · {escape(case['family'])}</summary>
<p>{escape(case['paper'])} · {escape(case['question'])}</p>
<p>预期 {escape(case['expected']) or "不生成计划"}　{escape('、'.join(case['refs']))}</p>
<div><table><tr><th>轮</th><th>路径</th><th>结果</th><th>诊断记录</th><th>模型与耗时</th></tr>
{''.join(map(detail, rows))}</table></div></details>""")
    paired = report["paired"]
    return f"""<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>PaperOps | 重复实验</title><style>
body{{background:#f4f6fa;color:#1c2e48;font:15px/1.7 system-ui,sans-serif;margin:auto;max-width:1200px;padding:4vw}}
header{{border-top:4px solid #5145c6;padding-top:18px}}h1,h2{{margin:.45em 0}}h2{{font-size:20px;margin-top:24px}}
div{{overflow:auto}}table{{width:100%;border-spacing:0;border-radius:12px;background:white;text-align:left}}
th,td{{padding:12px;border-bottom:1px solid #e8edf5}}th,summary{{white-space:nowrap}}td{{min-width:72px}}
summary{{padding:12px;cursor:pointer}}b{{float:right;color:#6253b4}}details{{background:white;margin:10px 0;border-radius:10px}}
p{{padding:0 12px}}.s1{{color:#00724e}}.s0{{color:#ae4118}}small{{font-size:14px;color:#52617a}}
aside{{background:#ebeafe;color:#3e377e;padding:12px;margin:15px 0;border-radius:10px}}
input,select{{padding:8px;border:1px solid #c4cce1;border-radius:6px}}label{{margin-right:14px}}
</style><header>PAPEROPS / {escape(report['benchmark'])} · {escape(report['model'])}
<h1>多轮规划对照 · {"离线" if mock else "真实模型"}</h1>
{len(report['cases'])} 题 × 4 组 × {report['rounds']} 轮　记录 {len(report['rows'])}/{report['expected']}　
{"已完成" if report["complete"] else "中断，仅部分结果"}</header>
<aside>{note}</aside><div><table><tr><th>路径</th><th>总达标</th><th>正例达标</th><th>缺证停止</th>
<th>全过 / 波动 / 全败</th><th>纠错</th><th>调用</th><th>Token</th><th>平均 / P95 ms</th></tr>{''.join(overview)}</table></div>
<p>自适应组相对完整审查组，同题同轮 {paired.get('win',0)} 胜、{paired.get('tie',0)} 平、{paired.get('loss',0)} 负。</p>
<small>正例需数值与所需出处同时达标。缺证题按未生成计划计。稳定性按题统计，纠错分母为初稿数值、方向或单位未达标的记录。无分母时不计算比率。</small>
<h2>逐轮通过数与失败分布</h2><div><table><tr><th>路径</th><th>每轮通过</th><th>未通过原因</th></tr>{''.join(rounds)}</table></div>
<h2>逐题复盘</h2><label>路径 <select id="arm"><option value="">全部</option>{''.join('<option>'+escape(g)+'</option>' for g in scores)}</select></label>
<label>轮次 <select id="cycle"><option value="">全部</option>{''.join(f'<option>{i}</option>' for i in range(1,report["rounds"]+1))}</select></label>
<label><input type="checkbox" id="failed">仅未通过</label><span id="count"></span>
{''.join(problems)}
<script>
function filterRows(){{
 const arm=document.querySelector('#arm').value, cycle=document.querySelector('#cycle').value;
 const failed=document.querySelector('#failed').checked;
 let count=0;
 for(const block of document.querySelectorAll('details')){{
  let visible=0,miss=0;
  for(const row of block.querySelectorAll('[data-pass]')){{
    row.hidden=Boolean((arm && row.cells[1].textContent!==arm)||(cycle && row.cells[0].textContent!==cycle)||(failed && row.dataset.pass==='1'));
    if(!row.hidden){{visible++; if(row.dataset.pass==='0')miss++;}}
  }}
  block.hidden=!visible;count+=visible;block.querySelector('b').textContent=miss+' 条未通过';
 }}
 document.querySelector('#count').textContent=count+' 条记录';
}}
document.addEventListener('change',filterRows);filterRows();
</script></html>"""
