# Golden 厂商 XML 回归样本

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
  `scratch/{1,2,3}.xml`（`SaveAsXml -Scope` 单对象导出，根元素即对象本身），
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
| `native/full-config.xml.gz` | 9,689 | `output/review/probe-native/full-config.xml` |
| `native/params.json` | 770 | `output/review/probe_native_readback.py plan` |
| `native/scoped/1.xml.gz` | 622 | `output/review/probe-native/scratch/1.xml` |
| `native/scoped/2.xml.gz` | 306 | `output/review/probe-native/scratch/2.xml` |
| `native/scoped/3.xml.gz` | 454 | `output/review/probe-native/scratch/3.xml` |
| `native/scoped/index.json` | 510 | `derived from scoped roots and the probe plan` |
| `rfc2544/back-to-back.params.json` | 294 | `output/review/fixtures/rfc2544-back-to-back.params.json` |
| `rfc2544/back-to-back.xml.gz` | 14,943 | `output/review/fixtures/rfc2544-back-to-back.xml` |
| `rfc2544/frame-loss.params.json` | 327 | `output/review/fixtures/rfc2544-frame-loss.params.json` |
| `rfc2544/frame-loss.xml.gz` | 14,902 | `output/review/fixtures/rfc2544-frame-loss.xml` |
| `rfc2544/latency.params.json` | 312 | `output/review/fixtures/rfc2544-latency.params.json` |
| `rfc2544/latency.xml.gz` | 14,893 | `output/review/fixtures/rfc2544-latency.xml` |
| `rfc2544/throughput-bidir.params.json` | 431 | `output/review/fixtures/rfc2544-throughput-bidir.params.json` |
| `rfc2544/throughput-bidir.xml.gz` | 15,019 | `output/review/fixtures/rfc2544-throughput-bidir.xml` |
| `rfc2889/addr-caching.params.json` | 421 | `output/review/fixtures/rfc2889-addr-caching.params.json` |
| `rfc2889/addr-caching.xml.gz` | 16,473 | `output/review/fixtures/rfc2889-addr-caching.xml` |
| `rfc2889/addr-learning.params.json` | 407 | `output/review/fixtures/rfc2889-addr-learning.params.json` |
| `rfc2889/addr-learning.xml.gz` | 16,401 | `output/review/fixtures/rfc2889-addr-learning.xml` |
| `rfc2889/forwarding-mesh.params.json` | 444 | `output/review/fixtures/rfc2889-forwarding-mesh.params.json` |
| `rfc2889/forwarding-mesh.xml.gz` | 16,097 | `output/review/fixtures/rfc2889-forwarding-mesh.xml` |
| `rfc2889/forwarding.params.json` | 470 | `output/review/fixtures/rfc2889-forwarding.params.json` |
| `rfc2889/forwarding.xml.gz` | 16,554 | `output/review/fixtures/rfc2889-forwarding.xml` |
| `rfc2889/max-forwarding.params.json` | 369 | `output/review/fixtures/rfc2889-max-forwarding.params.json` |
| `rfc2889/max-forwarding.xml.gz` | 16,501 | `output/review/fixtures/rfc2889-max-forwarding.xml` |

总计 157,609 字节。上面清单同时以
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

<!-- MANIFEST:BEGIN -->
{
  "budget_bytes": 204800,
  "files": [
    {
      "bytes": 9689,
      "path": "native/full-config.xml.gz",
      "sha256": "c1b7ff4d0242731fb46e301c8a76f8f88fd30e55d3c9955b08a98d0ff5e64080",
      "source": "output/review/probe-native/full-config.xml"
    },
    {
      "bytes": 770,
      "path": "native/params.json",
      "sha256": "200e0220e75cc133476e5f65eb3835e07a68169c9b14e0ddb655e4d21718776b",
      "source": "output/review/probe_native_readback.py plan"
    },
    {
      "bytes": 622,
      "path": "native/scoped/1.xml.gz",
      "sha256": "2803973dd54a5d8b9736f4a13be1fd1935cb8d57f7bb6bf5698706c752487f2e",
      "source": "output/review/probe-native/scratch/1.xml"
    },
    {
      "bytes": 306,
      "path": "native/scoped/2.xml.gz",
      "sha256": "0d818b9cd82bd586f1919bd82af8a875d4d5489ff5b2e2c560930e017bd51a1e",
      "source": "output/review/probe-native/scratch/2.xml"
    },
    {
      "bytes": 454,
      "path": "native/scoped/3.xml.gz",
      "sha256": "1751c390ae0fd42a8c86fcb2ba69a15643789393afa9de634b4068ed49c3fad4",
      "source": "output/review/probe-native/scratch/3.xml"
    },
    {
      "bytes": 510,
      "path": "native/scoped/index.json",
      "sha256": "df6e75ca7275c68663cb7c226c2600b62d6b3fd8148869200f3bc4d5a89fdb86",
      "source": "derived from scoped roots and the probe plan"
    },
    {
      "bytes": 294,
      "path": "rfc2544/back-to-back.params.json",
      "sha256": "d152229d4397fd87efe332883abc39d89974665d9bfc436d62c491aeb6a3ad34",
      "source": "output/review/fixtures/rfc2544-back-to-back.params.json"
    },
    {
      "bytes": 14943,
      "path": "rfc2544/back-to-back.xml.gz",
      "sha256": "e778c0e0bcdc2631ff92411410be6f06ed422e0cfb8a060b07f1aebea357ab1c",
      "source": "output/review/fixtures/rfc2544-back-to-back.xml"
    },
    {
      "bytes": 327,
      "path": "rfc2544/frame-loss.params.json",
      "sha256": "5642d2a89fb671cc6ef1b842951437623e64aca39e31b564863acbac913c09b6",
      "source": "output/review/fixtures/rfc2544-frame-loss.params.json"
    },
    {
      "bytes": 14902,
      "path": "rfc2544/frame-loss.xml.gz",
      "sha256": "9f0d3b83fa06e79c925b9ff65fa998307401b2113c2d594c5f000461b28319d3",
      "source": "output/review/fixtures/rfc2544-frame-loss.xml"
    },
    {
      "bytes": 312,
      "path": "rfc2544/latency.params.json",
      "sha256": "cc967b2e279c8662ce50211c59e9c2bf57e2b3492b4df10a3f14d1f836745792",
      "source": "output/review/fixtures/rfc2544-latency.params.json"
    },
    {
      "bytes": 14893,
      "path": "rfc2544/latency.xml.gz",
      "sha256": "8c777ac051e42ba6186398d5b34515f31a5dbb2127525c953949cb97775535a8",
      "source": "output/review/fixtures/rfc2544-latency.xml"
    },
    {
      "bytes": 431,
      "path": "rfc2544/throughput-bidir.params.json",
      "sha256": "f7533d5482e345a39ca77f7e5396ce0432f2eb5fbfd2842a243cd2fe459ea97b",
      "source": "output/review/fixtures/rfc2544-throughput-bidir.params.json"
    },
    {
      "bytes": 15019,
      "path": "rfc2544/throughput-bidir.xml.gz",
      "sha256": "d92393e5d193dad923834ac1ff6ba5baa95f0465470f6ecf0af71562369a9acb",
      "source": "output/review/fixtures/rfc2544-throughput-bidir.xml"
    },
    {
      "bytes": 421,
      "path": "rfc2889/addr-caching.params.json",
      "sha256": "d421e414fa64b10f1b9bebdcd0a86d1d34616642636ef90c6b15543c21da4930",
      "source": "output/review/fixtures/rfc2889-addr-caching.params.json"
    },
    {
      "bytes": 16473,
      "path": "rfc2889/addr-caching.xml.gz",
      "sha256": "538e371b804dfabb50fbcec12d78f5e4bfc717a256414d05566073159bf68580",
      "source": "output/review/fixtures/rfc2889-addr-caching.xml"
    },
    {
      "bytes": 407,
      "path": "rfc2889/addr-learning.params.json",
      "sha256": "d94454a83a12381d3efa0743927357cf2c30ab67c387ba643588fff9f405ef16",
      "source": "output/review/fixtures/rfc2889-addr-learning.params.json"
    },
    {
      "bytes": 16401,
      "path": "rfc2889/addr-learning.xml.gz",
      "sha256": "8158457fab3d1f001eaab024b27dcdbad992de13fc907b8241608e72da34d08a",
      "source": "output/review/fixtures/rfc2889-addr-learning.xml"
    },
    {
      "bytes": 444,
      "path": "rfc2889/forwarding-mesh.params.json",
      "sha256": "e9695ab84895c3e2ac8318c7f2aa720bde7f67322fec68ba5c22d46565c1cef9",
      "source": "output/review/fixtures/rfc2889-forwarding-mesh.params.json"
    },
    {
      "bytes": 16097,
      "path": "rfc2889/forwarding-mesh.xml.gz",
      "sha256": "a8ec3e11681ed828fd6bd5b2e3b9bdf7c6830d409c6b796636e69e579ec5102b",
      "source": "output/review/fixtures/rfc2889-forwarding-mesh.xml"
    },
    {
      "bytes": 470,
      "path": "rfc2889/forwarding.params.json",
      "sha256": "c45b8e1fcb24e44b420c7d1c6d329bbfa362f7f2f78c6caa1080034b923d169c",
      "source": "output/review/fixtures/rfc2889-forwarding.params.json"
    },
    {
      "bytes": 16554,
      "path": "rfc2889/forwarding.xml.gz",
      "sha256": "aa758b6faf529ad76aaee93b68d428993a0304d15a9d698702e4101d5d34aaaf",
      "source": "output/review/fixtures/rfc2889-forwarding.xml"
    },
    {
      "bytes": 369,
      "path": "rfc2889/max-forwarding.params.json",
      "sha256": "47675267e09a7d133aa89e22c1500e2a668c3ecf7f7ec7a2c44f5a85e8c7aa04",
      "source": "output/review/fixtures/rfc2889-max-forwarding.params.json"
    },
    {
      "bytes": 16501,
      "path": "rfc2889/max-forwarding.xml.gz",
      "sha256": "2b4f27edf19b5aa3077e528e862721dc87b2838d9dbd2ada6ee791eee01b4a7c",
      "source": "output/review/fixtures/rfc2889-max-forwarding.xml"
    }
  ],
  "normalization": "comments removed; attribute-gap whitespace collapsed; gzip mtime=0",
  "source": "output/review (real stc_* offline exports, not committed)",
  "source_commit": "774e94d"
}
<!-- MANIFEST:END -->
