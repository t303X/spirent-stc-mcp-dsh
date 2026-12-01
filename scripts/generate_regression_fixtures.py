"""Build and check the golden RFC XML fixtures under docs/regression.

The sources are real Spirent TestCenter offline exports produced after baseline
774e94d through the public ``stc_*`` tools (``stc_rfc2544`` / ``stc_rfc2889``) and a
three-step native objects plan. They live outside the repository history in
``output/review``; this script copies them in a deterministic, repository-friendly
form:

* XML comments are removed.
* Whitespace between attributes inside a start tag is collapsed to one space.
  Attribute values and element text are preserved byte for byte.
* The document is re-encoded with its declared encoding and gzipped with mtime=0
  and no stored filename.

Because the canonical XML infoset is unchanged, ``ElementTree`` and the XML
checkers read exactly the same fields as the vendor originals. ``--check`` verifies
the committed files against the manifest embedded in ``docs/regression/README.md``
without reading ``output/``.

Usage::

    python scripts/generate_regression_fixtures.py
    python scripts/generate_regression_fixtures.py --check

Exit status is non-zero when generation cannot find a source or when ``--check``
detects a missing, extra, resized or re-hashed file.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "output" / "review"
DEFAULT_DEST = ROOT / "docs" / "regression"
SOURCE_COMMIT = "774e94d"
BUDGET_BYTES = 200 * 1024
MANIFEST_START = "<!-- MANIFEST:BEGIN -->"
MANIFEST_END = "<!-- MANIFEST:END -->"

# source stem in output/review/fixtures -> (group, destination stem)
RFC_CASES = {
    "rfc2544-back-to-back": ("rfc2544", "back-to-back"),
    "rfc2544-frame-loss": ("rfc2544", "frame-loss"),
    "rfc2544-latency": ("rfc2544", "latency"),
    "rfc2544-throughput-bidir": ("rfc2544", "throughput-bidir"),
    "rfc2889-addr-caching": ("rfc2889", "addr-caching"),
    "rfc2889-addr-learning": ("rfc2889", "addr-learning"),
    "rfc2889-forwarding": ("rfc2889", "forwarding"),
    "rfc2889-forwarding-mesh": ("rfc2889", "forwarding-mesh"),
    "rfc2889-max-forwarding": ("rfc2889", "max-forwarding"),
}

# Same plan as output/review/probe_native_readback.py: node + MAC + IPv4 interface.
NATIVE_PARAMS = {
    "kind": "objects",
    "ports": ["1/1", "1/2"],
    "steps": [
        {
            "name": "node",
            "object_type": "EmulatedDevice",
            "parent": "project",
            "attributes": {"Name": "probe-node"},
            "targets": {"AffiliationPort": ["port1"]},
        },
        {
            "name": "eth",
            "object_type": "EthIIIf",
            "parent": "node",
            "attributes": {"SourceMac": "02:00:AB:00:00:01"},
            "targets": {},
        },
        {
            "name": "ip",
            "object_type": "Ipv4If",
            "parent": "node",
            "attributes": {"Address": "192.0.2.10", "PrefixLength": 24},
            "targets": {"StackedOnEndpoint": ["eth"]},
        },
    ],
}


def _declared_encoding(raw: bytes) -> str:
    match = re.search(rb'encoding\s*=\s*["\']([^"\']+)', raw[:100])
    return match[1].decode("ascii") if match else "utf-8"


def _collapse_tag_whitespace(tag: str) -> str:
    """Collapse whitespace between attributes, leaving quoted values untouched."""
    out: list[str] = []
    quote: str | None = None
    pending_space = False
    for char in tag:
        if quote:
            out.append(char)
            if char == quote:
                quote = None
        elif char in "\"'":
            if pending_space and out and out[-1] != "<":
                out.append(" ")
            pending_space = False
            quote = char
            out.append(char)
        elif char.isspace():
            pending_space = True
        else:
            if pending_space and out and out[-1] != "<":
                out.append(" ")
            pending_space = False
            out.append(char)
    return "".join(out)


def minify_xml(raw: bytes) -> bytes:
    """Remove comments and attribute-gap whitespace while preserving the infoset."""
    encoding = _declared_encoding(raw)
    text = re.sub(r"<!--.*?-->", "", raw.decode(encoding), flags=re.S)
    out: list[str] = []
    index = 0
    while index < len(text):
        if text[index] == "<" and index + 1 < len(text) and text[index + 1] not in "!?/":
            end = index + 1
            quote = None
            while end < len(text):
                char = text[end]
                if quote:
                    if char == quote:
                        quote = None
                elif char in "\"'":
                    quote = char
                elif char == ">":
                    break
                end += 1
            out.append(_collapse_tag_whitespace(text[index:end + 1]))
            index = end + 1
        else:
            out.append(text[index])
            index += 1
    compact = "".join(out).encode(encoding)
    if ET.canonicalize(text) != ET.canonicalize(compact.decode(encoding)):
        raise RuntimeError("Minification changed the XML infoset")
    return compact


def gzip_bytes(data: bytes) -> bytes:
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, compresslevel=9, mtime=0) as handle:
        handle.write(data)
    return buffer.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def add_file(files: list[dict], path: Path, data: bytes, source: str) -> None:
    files.append(
        {"path": path.as_posix(), "sha256": sha256(data), "bytes": len(data), "source": source}
    )


def native_index(source: Path) -> tuple[dict, bytes]:
    scoped = {}
    for number, step in enumerate(NATIVE_PARAMS["steps"], 1):
        raw = (source / "probe-native" / "scratch" / f"{number}.xml").read_bytes()
        root = ET.fromstring(minify_xml(raw).decode(_declared_encoding(raw)))
        scoped[number] = {
            "file": f"native/scoped/{number}.xml.gz",
            "index": number,
            "alias": step["name"],
            "object_type": step["object_type"],
            "id": root.attrib.get("id"),
        }
    index = {"source": "output/review/probe-native/scratch", "objects": list(scoped.values())}
    return index, (json.dumps(index, indent=2, sort_keys=True) + "\n").encode()


def build(source: Path) -> tuple[dict[Path, bytes], dict, list[dict]]:
    """Return destination-relative path -> bytes, parsed scoped index, manifest files."""
    outputs: dict[Path, bytes] = {}
    files: list[dict] = []

    fixtures = source / "fixtures"
    for source_stem, (group, stem) in RFC_CASES.items():
        xml_source = fixtures / f"{source_stem}.xml"
        params_source = fixtures / f"{source_stem}.params.json"
        for required in (xml_source, params_source):
            if not required.is_file():
                raise SystemExit(f"missing vendor export: {required}")
        xml_data = gzip_bytes(minify_xml(xml_source.read_bytes()))
        params_data = params_source.read_bytes()
        if not params_data.endswith(b"\n"):
            params_data += b"\n"
        xml_path = Path(group) / f"{stem}.xml.gz"
        params_path = Path(group) / f"{stem}.params.json"
        outputs[xml_path] = xml_data
        outputs[params_path] = params_data
        files.append(
            {"path": xml_path.as_posix(), "sha256": sha256(xml_data),
             "bytes": len(xml_data), "source": f"output/review/fixtures/{xml_source.name}"}
        )
        files.append(
            {"path": params_path.as_posix(), "sha256": sha256(params_data),
             "bytes": len(params_data),
             "source": f"output/review/fixtures/{params_source.name}"}
        )

    native = source / "probe-native"
    full_source = native / "full-config.xml"
    if not full_source.is_file():
        raise SystemExit(f"missing vendor export: {full_source}")
    full_data = gzip_bytes(minify_xml(full_source.read_bytes()))
    outputs[Path("native/full-config.xml.gz")] = full_data
    files.append(
        {"path": "native/full-config.xml.gz", "sha256": sha256(full_data),
         "bytes": len(full_data), "source": "output/review/probe-native/full-config.xml"}
    )

    params_data = (json.dumps(NATIVE_PARAMS, indent=2) + "\n").encode()
    outputs[Path("native/params.json")] = params_data
    files.append(
        {"path": "native/params.json", "sha256": sha256(params_data), "bytes": len(params_data),
         "source": "output/review/probe_native_readback.py plan"}
    )

    index, index_data = native_index(source)
    outputs[Path("native/scoped/index.json")] = index_data
    files.append(
        {"path": "native/scoped/index.json", "sha256": sha256(index_data),
         "bytes": len(index_data), "source": "derived from scoped roots and the probe plan"}
    )

    for number in range(1, len(NATIVE_PARAMS["steps"]) + 1):
        xml_source = native / "scratch" / f"{number}.xml"
        if not xml_source.is_file():
            raise SystemExit(f"missing vendor export: {xml_source}")
        data = gzip_bytes(minify_xml(xml_source.read_bytes()))
        xml_path = Path(f"native/scoped/{number}.xml.gz")
        outputs[xml_path] = data
        files.append(
            {"path": xml_path.as_posix(), "sha256": sha256(data), "bytes": len(data),
             "source": f"output/review/probe-native/scratch/{number}.xml"}
        )

    files.sort(key=lambda entry: entry["path"])
    manifest = {
        "source_commit": SOURCE_COMMIT,
        "source": "output/review (real stc_* offline exports, not committed)",
        "normalization": "comments removed; attribute-gap whitespace collapsed; gzip mtime=0",
        "budget_bytes": BUDGET_BYTES,
        "files": files,
    }
    return outputs, index, manifest


def readme_text(manifest: dict) -> str:
    rows = "\n".join(
        f"| `{entry['path']}` | {entry['bytes']:,} | `{entry['source']}` |"
        for entry in manifest["files"]
    )
    payload = json.dumps(manifest, indent=2, sort_keys=True)
    return f"""# Golden 厂商 XML 回归样本

本目录保存 774e94d 基线之后由真实 Spirent TestCenter 离线会话导出的 XML，
用于在不启动 tclsh、不依赖 `output/` 的前提下回归 `benchmark_xml` 与
`native_xml` 的厂商字段校验。所有 XML 均来自 `stc_rfc2544` / `stc_rfc2889` /
原生 objects 真实提交后 `state=exported` 的 `SaveAsXml` 产物。RFC 用例的
命令参数、端口与序列绑定、原生对象属性已与 params 逐项核对；生成流的帧头与
帧长是向导默认值（由 RFC 命令覆盖），不在核对范围内，见
`benchmark_xml.check_generated_stream_bindings` 的说明。

## 来源

- RFC 2544：`output/review/fixtures/rfc2544-*.xml`，由 `output/review/gen_fixtures.py`
  调用 `runs.run(method, "offline-demo", params, "offline")` 生成，共 4 个用例
  （throughput 双向、latency、frame-loss、back-to-back）。
- RFC 2889：同目录 `rfc2889-*.xml`，共 5 个用例（forwarding pair/mesh、
  max-forwarding、addr-caching、addr-learning）。
- 原生 objects：`output/review/probe-native/full-config.xml`（整机导出）与
  `scratch/{{1,2,3}}.xml`（`SaveAsXml -Scope` 单对象导出，根元素即对象本身），
  对应 `probe_native_readback.py` 的三步 plan（EmulatedDevice / EthIIIf / Ipv4If）。
- 每个用例的 `*.params.json` 是当时提交给 MCP 的结构化参数；`native/params.json`
  是同一 native plan 的可重放参数；`native/scoped/index.json` 由 scoped 根元素
  的 `tag`/`id` 与 plan 别名派生。

## 规范化与压缩

为控制体积（总计远低于 200 KiB 预算），XML 经过**不改变 infoset** 的规范化：
删除 XML 注释、把开始标签内属性之间的空白折叠为一个空格；属性值与文本节点
逐字保留，仍按原声明编码（GBK）编码，再以 `gzip -9`（mtime=0）压缩。生成脚本
用 `ElementTree.canonicalize` 对比规范化前后文本，若 infoset 有任何变化即失败。
因此压缩包内的字段、顺序与厂商原始导出完全一致，只是标签间排版被压缩。

## 清单

| 文件 | gzip 字节 | 来源 |
| --- | ---: | --- |
{rows}

总计 {sum(entry['bytes'] for entry in manifest['files']):,} 字节。上面清单同时以
JSON manifest 形式嵌在文末，`--check` 用它校验 SHA256 与大小。

## 生成与更新

```powershell
python scripts/generate_regression_fixtures.py           # 从 output/review 重新生成
python scripts/generate_regression_fixtures.py --check   # 只校验入库文件
```

`--check` 只读本目录，不读 `output/`：逐项校验存在性、大小、SHA256，拒绝多余
文件，并断言总量不超过 200 KiB。更新厂商样本时，先在离线台架重跑对应
`stc_*` 用例，把新的 XML/params 放回 `output/review/` 原路径，再运行生成脚本；
`--check` 与 `tests/test_regression_fixtures.py` 必须同时通过。

## 测试对应

- `tests/test_regression_fixtures.py`：解压每个样本，调用
  `benchmark_xml.check_export`（RFC）或 `native_xml.check_objects_export`（native），
  断言无错误、`verified_scope` 与预期一致、XML 根/测试类型与 params 一致。
  `traffic_xml` 的厂商字段校验沿用 `tests/test_exports.py` 中的既有真实样例，
  不重复放入本目录。
- `tests/test_native_readback.py`：用 `native/scoped/*.xml.gz` 复现 scoped 回读，
  并覆盖缺失文件、无根 `id`、包裹根等错误路径。

{MANIFEST_START}
{payload}
{MANIFEST_END}
"""


def generate(source: Path, dest: Path) -> int:
    outputs, _index, manifest = build(source)
    for relative, data in outputs.items():
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (dest / "README.md").write_text(readme_text(manifest), encoding="utf-8")
    total = sum(entry["bytes"] for entry in manifest["files"])
    print(f"wrote {len(outputs)} files + README to {dest} ({total:,} bytes)")
    return 0


def check(dest: Path) -> int:
    readme = dest / "README.md"
    if not readme.is_file():
        print(f"FAIL: missing {readme}", file=sys.stderr)
        return 1
    text = readme.read_text(encoding="utf-8")
    match = re.search(
        re.escape(MANIFEST_START) + r"\n(.*?)\n" + re.escape(MANIFEST_END), text, re.S
    )
    if match is None:
        print("FAIL: README manifest block is missing", file=sys.stderr)
        return 1
    manifest = json.loads(match[1])
    errors: list[str] = []
    if manifest.get("source_commit") != SOURCE_COMMIT:
        errors.append(
            f"source_commit is {manifest.get('source_commit')!r}, expected {SOURCE_COMMIT!r}"
        )
    listed = {entry["path"]: entry for entry in manifest["files"]}
    actual = {
        path.relative_to(dest).as_posix()
        for path in dest.rglob("*")
        if path.is_file() and path.name != "README.md"
    }
    for missing in sorted(set(listed) - actual):
        errors.append(f"missing file {missing}")
    for extra in sorted(actual - set(listed)):
        errors.append(f"unlisted file {extra}")
    total = readme.stat().st_size
    for relative, entry in sorted(listed.items()):
        path = dest / relative
        if not path.is_file():
            continue
        data = path.read_bytes()
        total += len(data)
        if len(data) != entry["bytes"]:
            errors.append(f"size mismatch {relative}: {len(data)} != {entry['bytes']}")
        if sha256(data) != entry["sha256"]:
            errors.append(f"sha256 mismatch {relative}")
    if total > manifest.get("budget_bytes", BUDGET_BYTES):
        errors.append(f"total {total} exceeds budget {manifest.get('budget_bytes')}")
    if errors:
        for error in errors:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print(f"OK: {len(listed)} files, {total:,} bytes, manifest matches {readme}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="verify committed files only")
    parser.add_argument("--source-root", type=Path, default=DEFAULT_SOURCE,
                        help="directory holding fixtures/ and probe-native/")
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST,
                        help="golden fixture directory (default: docs/regression)")
    args = parser.parse_args(argv)
    if args.check:
        return check(args.dest)
    return generate(args.source_root, args.dest)


if __name__ == "__main__":
    raise SystemExit(main())
