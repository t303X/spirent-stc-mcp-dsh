"""Load catalog references and validate installed HLT execution recipes.

Catalog recipes describe common toolkit call sequences for reference. The
orchestrator compiles installed HLT recipes into scoped execution plans, and
the internal HLT runner gates execution on site evidence.
"""
from __future__ import annotations

import json
import re
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
RECIPES_DIR = REPO_ROOT / "toolkit" / "recipes"


class RecipeError(ValueError):
    """Recipe lookup/build failure with a stable error code."""

    def __init__(self, message: str, code: str = "E_API_RECIPE_UNKNOWN"):
        super().__init__(message)
        self.code = code


def _load_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RecipeError(f"无法读取配方 {path.name}: {exc}",
                          "E_API_RECIPE_INVALID") from exc
    if not isinstance(data, dict) or not data.get("name"):
        raise RecipeError(f"配方 {path.name} 缺少 name 字段",
                          "E_API_RECIPE_INVALID")
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RecipeError(f"配方 {path.name} 的 steps 不能为空",
                          "E_API_RECIPE_INVALID")
    return data



def vendor_recipe(name: str) -> dict[str, Any]:
    """Load one locally installed HLT recipe with a scoped protocol lifecycle."""
    recipe = get(load_recipes(), name)
    invalid = RecipeError(f"无效 HLT 配方 {name}", "E_API_RECIPE_INVALID")
    if (recipe.get("kind") != "hlt" or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name)
            or type(recipe.get("revision")) is not int or recipe["revision"] < 1):
        raise invalid
    steps = recipe["steps"]
    if not all(isinstance(step, dict) for step in steps):
        raise invalid
    if len(steps) < 4 or steps[0].get("id") != "config" or [
            step.get("id") for step in steps[-3:]] != ["start", "stop", "state"]:
        raise invalid
    config, *dependencies, start, stop, state = steps
    command = config.get("command")
    match = (re.fullmatch(r"emulation_([a-z][a-z0-9_]*)_config", command)
             if isinstance(command, str) else None)
    if not match:
        raise invalid
    control = f"emulation_{match[1]}_control"
    if (start.get("command") != control or stop.get("command") != control
            or not all(_scoped_scalars(step.get("attrs")) and step["attrs"]
                       for step in (start, stop))
            or start["attrs"] == stop["attrs"]
            or not all(_identifier(state.get(field)) for field in ("object_type", "field"))
            or (bool(state.keys() & {"ready", "stopped"}) if dependencies
                else not vendor_readback_valid(state, state))):
        raise invalid
    if not _config_valid(config) or "handle_refs" in config:
        raise invalid
    known = {"config"}
    for step in dependencies:
        step_id, command, refs = step.get("id"), step.get("command"), step.get("handle_refs")
        if (not _identifier(step_id) or step_id in known | {"start", "stop", "state"}
                or not isinstance(command, str)
                or not re.fullmatch(rf"emulation_{match[1]}_[a-z0-9_]+_config", command)
                or not _config_valid(step) or step["attrs"].get("mode") not in {"add", "create"}
                or "action" in step["attrs"] or "action" in step["parameters"]
                or not isinstance(refs, dict) or "handle" not in refs
                or any(not re.fullmatch(r"(?:[A-Za-z][A-Za-z0-9_]*_)?handle", key)
                       or key == "port_handle" or not isinstance(ref, str) or ref not in known
                       for key, ref in refs.items())):
            raise invalid
        known.add(step_id)
    if not isinstance(recipe.get("source"), str) or not recipe["source"].strip():
        raise invalid
    coverage = recipe.get("coverage", {})
    if (not isinstance(coverage, dict)
            or coverage.keys() - {"protocols", "address_family", "metrics", "topology"}
            or coverage.get("protocols", [match[1]]) != [match[1]]
            or coverage.get("metrics", ["adjacency"]) != ["adjacency"]
            or coverage.get("topology", "single_port") != "single_port"
            or ("address_family" in coverage
                and coverage["address_family"] not in ("ipv4", "ipv6", "l2"))):
        raise invalid
    return {
        **recipe,
        "coverage": {"protocols": [match[1]], "metrics": ["adjacency"],
                     "topology": "single_port", **coverage},
    }


def vendor_readback_valid(contract: dict[str, Any], readback: Any) -> bool:
    """Match the installed state field and require distinct observed values."""
    return (isinstance(readback, dict)
            and all(readback.get(key) == contract[key] for key in ("object_type", "field"))
            and all(isinstance(readback.get(key), str) and readback[key].strip()
                    for key in ("ready", "stopped"))
            and readback["ready"] != readback["stopped"])


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value) is not None


def _config_valid(step: dict[str, Any]) -> bool:
    attrs, fields = step.get("attrs"), step.get("parameters")
    return (_identifier(step.get("handle_field")) and _scoped_scalars(attrs)
            and isinstance(fields, dict) and not set(attrs) & set(fields)
            and all(_scoped_field(key) and isinstance(spec, dict)
                    and spec.get("type") in ("str", "int", "float", "bool")
                    and ("values" not in spec or isinstance(spec["values"], list))
                    and ("format" not in spec or (spec["type"] == "str"
                                                 and spec["format"] == "ipv4"))
                    and all(type(spec[key]) in (float, int) for key in spec.keys() & {"min", "max"})
                    for key, spec in fields.items()))


def _scoped_field(key: str) -> bool:
    return (_identifier(key)
            and re.search(r"handle|port_?list|device|file|path", key, re.I) is None)


def _scoped_scalars(attrs: Any) -> bool:
    return isinstance(attrs, dict) and all(
        _scoped_field(key) and type(value) in (str, int, float, bool)
        for key, value in attrs.items())

def vendor_parameters(config: dict[str, Any], params: Any) -> dict[str, Any]:
    """Validate user scalar values against one installed HLT config step."""
    fields = config["parameters"]
    if not isinstance(params, dict) or params.keys() != fields.keys():
        raise RecipeError(f"HLT {config['id']} 参数必须匹配 {sorted(fields)}", "E_HLT_ARGS")
    types = {"str": str, "int": int, "float": float, "bool": bool}
    for key, value in params.items():
        spec = fields[key]
        expected = types[spec["type"]]
        if type(value) is not expected and not (expected is float and type(value) is int):
            raise RecipeError(f"{key} 需要 {spec['type']} 类型", "E_HLT_ARGS")
        if "values" in spec and value not in spec["values"]:
            raise RecipeError(f"{key} 不符合配方允许的值", "E_HLT_ARGS")
        if spec.get("format") == "ipv4":
            try:
                IPv4Address(value)
            except ValueError as exc:
                raise RecipeError(f"{key} 需要 IPv4 地址", "E_HLT_ARGS") from exc
        low, high = spec.get("min", -1e18), spec.get("max", 1e18)
        if expected in {float, int} and not low <= value <= high:
            raise RecipeError(f"{key} 超出配方的有效范围", "E_HLT_ARGS")
    return {**config["attrs"], **params}


def vendor_step_options(recipe: dict[str, Any], params: Any) -> dict[str, dict[str, Any]]:
    """Validate the complete staged input before reservation or configuration."""
    config = recipe["steps"][:-3]
    if not isinstance(params, dict) or params.keys() != {step["id"] for step in config}:
        raise RecipeError("HLT 参数必须按已安装配置步骤分组", "E_HLT_ARGS")
    return {step["id"]: vendor_parameters(step, params[step["id"]]) for step in config}

def load_recipes(directory: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Load all recipes from *directory* (default: the bundled recipe folder)."""
    base = Path(directory) if directory is not None else RECIPES_DIR
    if not base.is_dir():
        raise RecipeError(f"配方目录不存在：{base}", "E_API_RECIPE_DIR_MISSING")
    recipes: dict[str, dict[str, Any]] = {}
    for path in sorted(base.glob("*.json")):
        recipe = _load_file(path)
        recipes[recipe["name"]] = recipe
    if not recipes:
        raise RecipeError(f"配方目录为空：{base}", "E_API_RECIPE_DIR_MISSING")
    return recipes


def get(recipes: dict[str, dict[str, Any]], name: str) -> dict[str, Any]:
    """Return one recipe by name, or raise ``E_API_RECIPE_UNKNOWN``."""
    key = name.strip()
    if key in recipes:
        return recipes[key]
    lowered = {recipe_name.lower(): recipe
               for recipe_name, recipe in recipes.items()}
    if key.lower() in lowered:
        return lowered[key.lower()]
    known = ", ".join(sorted(recipes))
    raise RecipeError(f"未知配方 {name}；可用配方: {known}", "E_API_RECIPE_UNKNOWN")


def _score(recipe: dict[str, Any], name: str, tokens: list[str]) -> int:
    title = str(recipe.get("title", "")).lower()
    summary = str(recipe.get("summary", "")).lower()
    tags = [str(tag).lower() for tag in recipe.get("tags", [])]
    score = 0
    for token in tokens:
        if token in name.lower():
            score += 4
        if token in title:
            score += 2
        if any(token in tag for tag in tags):
            score += 2
        if token in summary:
            score += 1
    return score


def search(recipes: dict[str, dict[str, Any]], query: str,
           limit: int = 10) -> list[dict[str, Any]]:
    """Rank recipes against a free-text query."""
    tokens = [token for token in query.lower().split() if token]
    if not tokens:
        return []
    hits: list[tuple[int, dict[str, Any]]] = []
    for name, recipe in recipes.items():
        score = _score(recipe, name, tokens)
        if score:
            hits.append((score, recipe))
    hits.sort(key=lambda item: (-item[0], item[1]["name"]))
    rows = []
    for score, recipe in hits[:max(1, min(int(limit), 20))]:
        rows.append({
            "name": recipe["name"],
            "title": recipe.get("title", ""),
            "tags": recipe.get("tags", []),
            "summary": recipe.get("summary", ""),
            "step_count": len(recipe.get("steps", [])),
            "kind": recipe.get("kind", "catalog"),
            "score": score,
        })
    return rows
