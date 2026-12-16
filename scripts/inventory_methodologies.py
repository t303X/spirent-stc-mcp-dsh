"""Build a local report from installed 5.18 Methodology files. No vendor calls."""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from html import escape
from pathlib import Path

from spirent_mcp.benchmark_xml import xml_root
from spirent_mcp.methodology import linked_nodes

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = (Path(os.environ.get("ProgramData", "C:/ProgramData")) / "Spirent"
            / "TestCenter 5.18" / "Methodology" / "Packages")


def inspect_sequence(path: Path) -> list[str]:
    (seq,) = xml_root(path).findall("Sequencer")
    loops = []
    for cmd in linked_nodes(seq):
        kind = cmd.tag.rsplit(".", 1)[-1]
        if cmd.get("IterMode") == "BINARY":
            name = "二分"
        elif kind == "RateIteratorCommand":
            name = "速率迭代"
        elif kind == "StabilityBackoffIteratorCommand":
            name = "稳定性回退"
        else:
            continue
        loops.append(f"{name} · {kind} #{cmd.attrib['id']}")
    return loops


def inventory(folder: Path):
    review = json.loads((ROOT / "capabilities/methodologies.json").read_text(encoding="utf-8"))
    packages = {}
    for file in sorted(folder.glob("*/meta.json")):
        meta = json.loads(file.read_text(encoding="utf-8-sig"))
        key = meta["methodology_key"]
        if key != file.parent.name:
            raise ValueError(f"{file}: unexpected methodology key {key}")
        packages[key] = meta
    if not packages:
        raise FileNotFoundError(f"No methodology metadata under {folder}")
    sequences = {}
    for key, meta in packages.items():
        base = meta.get("base_methodology", {}).get("methodology_key")
        source = base or key
        if source not in sequences:
            sequences[source] = inspect_sequence(folder / source / "sequencer.xml")
        groups = meta["port_groups"]
        ports = [p["location"] for g in groups for p in g.get("ports", [])]
        notes = review.get(key, {})
        if notes.get("base") != base or notes.get("title") != meta["display_name"]:
            notes = {}
        yield {
            "key": key, "source": source, "name": meta["display_name"],
            "version": meta["version"], "loops": sequences[source],
            "ports": [g["display_name"] for g in groups], "overlap": len(ports) > len(set(ports)),
            "group": notes.get("group", "待核对"), "use": notes.get("use", "待核对"),
            "scope": notes.get("scope", "本机条目与已审清单不一致。"),
            "cases": notes.get("cases", []),
        }


def card(item: dict, folder: Path) -> str:
    key, source = item["key"], item["source"]
    refs = [(folder / key / "meta.json", "参数"), (folder / key / "description.html", "说明"),
            (folder / source / "sequencer.xml", "执行序列"),
            (folder / source / "manifest.json", "映射")]
    links = " · ".join(f'<a href="{escape(p.resolve().as_uri())}">{label}</a>'
                       for p, label in refs if p.is_file())
    roles = " / ".join(item["ports"]) or "未列端口组"
    if item["overlap"]:
        roles += "（占位端口重复）"
    loops = "，".join(item["loops"]) or "未见指定的三类迭代器"
    origin = "复用 " + source if key != source else "独立序列"
    cases = " ".join("#" + n for n in item["cases"])
    return f"""<tr data-use="{item['use']}" data-group="{item['group']}" data-cases="{cases}">
    <td><strong>{escape(key)}</strong><small>{escape(item['name'])}</small>
    <small>{escape(item['group'])} · {escape(item['version'])}</small></td>
    <td><b>{item['use']}</b><small>{cases}</small></td>
    <td>{escape(item['scope'])}<small>{escape(roles)}</small></td>
    <td>{escape(origin)}<small>{escape(loops)}</small>{links}</td></tr>"""


def report(folder: Path) -> str:
    items = list(inventory(folder))
    own = sum(i["source"] == i["key"] for i in items)
    repeated = sum(i["overlap"] for i in items)
    stats = Counter(i["use"] for i in items)
    breakdown = "　".join(f"{k} {v}" for k, v in stats.items())
    rows = "".join(card(i, folder) for i in sorted(items, key=lambda i: (i["group"], i["key"])))

    def options(values):
        return "".join(f"<option>{escape(v)}</option>" for v in values)

    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>TestCenter 5.18 原厂方法清单</title><style>
*{{box-sizing:border-box}}body{{margin:3vw auto;width:95%;max-width:1500px;color:#19324a;
font:15px/1.6 "Microsoft YaHei",sans-serif;background:#f4f7f9}}
h1{{font-size:26px;margin:0}}b,a{{color:#076862}}strong{{font:600 14px Consolas,monospace}}
p{{margin:.6em 0}}small{{display:block;color:#506681;margin:4px 0;font-size:13px}}
form,header{{padding:16px;background:white}}header{{border-top:5px solid #087e74}}
input,select,button{{font:inherit;padding:5px 8px;border:1px solid #a9bac9;
border-radius:4px;background:white;margin:3px}}input{{width:min(330px,95%)}}
table{{width:100%;border-collapse:collapse;table-layout:fixed;background:white}}
th,td{{text-align:left;padding:12px;border-bottom:1px solid #dfe6ed;
vertical-align:top;overflow-wrap:anywhere}}th{{position:sticky;top:0;background:#16344b;color:white}}
td:first-child{{border-left:3px solid #accdce}}tr:hover{{background:#eff9f8}}
section{{overflow:auto;max-height:67vh}}@media(max-width:850px){{table{{min-width:865px}}}}
@media print{{form{{display:none}}section{{max-height:none;overflow:visible}}
tr{{break-inside:avoid}}}}
</style><header><h1>TestCenter 5.18　原厂方法清单</h1>
<p><b>{len(items)} 个包</b>　{own} 份独立序列　{len(items)-own} 个继承项　{breakdown}</p>
<small>按 30 道原题标注选型关系。同类方法也要核对字段与判定条件。
只查静态文件，未验证授权、实机或导出。
{repeated} 个包有重复的默认端口，占位值不能用于接线。</small>
<small>表中只列命令链上的二分、速率与稳定性回退迭代器，含条件分支。编号是序列对象 ID。
链接打开本机厂商文件。{escape(str(folder))}</small></header>
<form><input type="search" placeholder="查包名、协议、指标或限制" aria-label="关键字">
<select id="group" aria-label="类别"><option value="">全部类别</option>
{options(sorted(set(i['group'] for i in items)))}</select>
<select id="use" aria-label="用途"><option value="">全部用途</option>{options(stats)}</select>
<select id="cases" aria-label="原题"><option value="">全部题号</option>
{options(f'#{n:02}' for n in range(1,31))}</select>
<button type="reset">重置</button> <output></output></form>
<section><table><thead><tr><th style="width:25%">方法包</th><th style="width:13%">与原题关系</th>
<th style="width:35%">用途、限制与端口分组</th><th>序列来源与原厂依据</th></tr></thead>
<tbody>{rows}</tbody></table>
<p hidden>无匹配方法包。没有直接对应的题目仍可使用项目现有的自定义流或原生对象配置。</p></section>
<script>
const form=document.querySelector("form"), rows=[...document.querySelectorAll("tbody tr")];
function update(){{
 const q=form.querySelector("input").value.toLowerCase().trim();
 let n=0;
 for(const row of rows){{
  row.hidden=!row.textContent.toLowerCase().includes(q)||[...form.querySelectorAll("select")]
    .some(s=>s.value && !row.dataset[s.id].includes(s.value));
  if(!row.hidden)n++;
 }}
 form.querySelector("output").textContent=n+" / "+rows.length;
 document.querySelector("section p").hidden=n>0;
}}
form.oninput=update; form.onreset=()=>setTimeout(update,0);
form.onsubmit=e=>e.preventDefault();update();
</script></html>"""


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--packages", type=Path, default=PACKAGES)
    cli.add_argument("--output", type=Path, default=ROOT / "output/verify/methodologies.html")
    args = cli.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report(args.packages), encoding="utf-8")
    print(args.output)
