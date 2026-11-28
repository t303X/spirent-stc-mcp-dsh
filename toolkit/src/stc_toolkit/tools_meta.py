"""Offline discovery tools: catalog search/describe/help, samples, recipes, lint."""
from __future__ import annotations

from typing import Any

from spirent_mcp.core.errors import MCPError

from . import gate, lint, recipes, samples
from .backend import TRAFFIC_COMMANDS
from .runtime import audit, catalog, guard, mcp, verified_ops


@mcp.tool()
@guard
def stc_api_search(query: str, kind: str = "any", limit: int = 20) -> dict:
    """在完整 TestCenter API 目录中搜索命令/配置类型（离线，不需要机箱）。

    kind: any|command|config_type；query 匹配名称、描述和可写属性名。
    """
    rows = catalog().search(query, kind, limit)
    return {"ok": True, "query": query, "kind": kind,
            "count": len(rows), "results": rows}


@mcp.tool()
@guard
def stc_api_describe(name: str, kind: str = "any",
                     child_offset: int = 0) -> dict:
    """查看一个命令/配置类型的属性、父子关系和枚举值（离线）。

    children 每页最多 60 个；用 next_child_offset 取下一页（None 表示取完）。
    """
    info = catalog().describe(name, kind, child_offset)
    verified = verified_ops()
    required_ops = ["commands"] if info.get("kind") == "command" else ["objects"]
    if info.get("kind") == "command" and info.get("name") in TRAFFIC_COMMANDS:
        required_ops.append("traffic")
    entry = catalog().entry(name, kind)
    return {"ok": True, **info, "relations": entry.get("relations", []),
            "required_op": required_ops[0],
            "required_ops": required_ops,
            "executable": all(op in verified for op in required_ops),
            "verified_ops": sorted(verified),
            "verification_file": str(gate.verification_path())}


@mcp.tool()
@guard
def stc_api_help(name: str) -> dict:
    """读取任意 TestCenter 类/命令的官方帮助（本地 Tcl 包，离线可用）。

    协议头类（如 EthernetII、Vlan、IPv4）不在 catalog 中，先用本工具查属性，
    再用 stc_api_create 以 ``ethernet:EthernetII`` 这类前缀类型创建。
    EthernetII 的 5.18 帮助列出 cSrcMac/cDstMac，运行时使用 srcMac/dstMac。
    """
    backend = _backend_if_any()
    text = backend.help(name)
    audit("stc_api_help", {"name": name})
    return {"ok": True, "name": name, "help": text[:20000],
            "chars": len(text), "truncated": len(text) > 20000}


@mcp.tool()
@guard
def stc_api_examples(query: str, limit: int = 5,
                     refresh: bool = False) -> dict:
    """在 TestCenter 自带 Tcl 样例/HLTAPI 源码中检索真实调用序列（离线）。

    样例索引从已安装产品本地生成（output/samples_index.json），不提交第三方
    脚本文本；refresh=true 强制重建。写复杂流程前先看官方脚本怎么调。
    """
    index = samples.load_index(refresh=refresh)
    hits = index.search(query, limit=max(1, min(int(limit), 20)))
    audit("stc_api_examples", {"query": query, "count": len(hits)})
    return {"ok": True, "query": query, "count": len(hits),
            "results": hits, "source": str(index.root),
            "cache": str(index.cache_path)}


@mcp.tool()
@guard
def stc_api_recipe(name: str = "", query: str = "") -> dict:
    """查看内置配方（常用任务的调用顺序骨架，离线）。

    name 给定时返回完整配方；query 给定时按关键词排序返回摘要；都为空时列出全部。
    配方只是顺序骨架：属性名/取值仍要用 stc_api_help 和 dry_run 复核。
    """
    try:
        available = recipes.load_recipes()
        if name:
            recipe = recipes.get(available, name)
            if recipe.get("kind") == "hlt":
                recipe = recipes.vendor_recipe(recipe["name"])
            audit("stc_api_recipe", {"name": recipe["name"]})
            return {"ok": True, "recipe": recipe, "count": 1}
        if query:
            hits = recipes.search(available, query, limit=10)
            audit("stc_api_recipe", {"query": query, "count": len(hits)})
            return {"ok": True, "query": query, "count": len(hits),
                    "results": hits}
        rows = [{"name": recipe_name,
                 "title": recipe.get("title", ""),
                 "tags": recipe.get("tags", [])}
                for recipe_name, recipe in available.items()]
        return {"ok": True, "count": len(rows), "recipes": rows}
    except recipes.RecipeError as exc:
        raise MCPError(exc.code, str(exc), stage="api") from exc


@mcp.tool()
@guard
def stc_api_lint(tcl: str) -> dict:
    """静态检查一段 Tcl 的生命周期错误（离线，不需要机箱）。

    检查：句柄未创建就使用、apply 前启动、apply 后改配置却没再次 apply、
    create 缺少 -under。返回警告列表；警告不是结论，不阻止执行。
    """
    findings = lint.lint_tcl(tcl)
    audit("stc_api_lint", {"lines": len(tcl.splitlines()),
                           "warnings": len(findings)})
    return {"ok": True, "warning_count": len(findings),
            "warnings": findings}


def _backend_if_any() -> Any:
    """Use the live backend when connected, else a throwaway one (offline help)."""
    from . import runtime
    return runtime.BACKEND if runtime.BACKEND is not None else runtime.new_backend()
