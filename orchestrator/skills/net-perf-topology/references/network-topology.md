# 拓扑图图元约定与模板

本文件是 `net-perf-topology` 的细节层：SKILL.md 只给硬约束，具体画法、示例、常见错误在这里。
所有 Mermaid 代码块都是 `flowchart`，可直接贴进 Markdown 渲染。

---

## 1. 图元约定

| 图元 | Mermaid 写法 | 约定 |
|---|---|---|
| 机箱 | `subgraph CH["Spirent 机箱 <IP>"]` … `end` | 标题固定前缀「Spirent 机箱 」+ IP；一个机箱一个 subgraph |
| 机箱端口 | `P1["<slot>/<port>/<index><br/><速率>"]` | 两段式，`<br/>` 前后不留空格；节点 id 用 `P1`、`P2`… |
| DUT | `subgraph DUT["DUT <型号/角色>"]` … `end` | 独立 subgraph；标题写清角色（交换机 / 路由器 / 防火墙） |
| DUT 端口 | `D1["port 1"]` | 用 DUT 自己的口名，不加速率，不用 location 格式 |
| 流量边 | `P1 -->|"流量 →"| D1` | 必须带文字；文字固定「流量 →」，方向由箭头表达 |
| 双向流 | 两条反向边 | 不用 `<-->`；两条边各自带 `|"流量 →"|` |
| 管理/控制面 | `MGMT -.->|"管理/控制"| CH` | 虚线**只**给管理面；不得用来表示流量 |
| 图例 | 图外 3–5 行文字 | 不塞进 Mermaid（会挤占布局） |

### 1.1 端口节点文案规则

固定格式：`<slot>/<port>/<index><br/><速率>`，例如：

```text
1/1/1<br/>1G          ✅ location 与速率两段
1/1/2<br/>速率未声明   ✅ 拿不到速率就明说
1/1/1                 ❌ 缺速率段
Port 1<br/>1G         ❌ 不是 Spirent location
1/1/1 <br/> 1G        ❌ <br/> 两侧有空格
1/1/1<br/>1G<br/>up   ❌ 多了一段，链路状态不进节点文案
```

速率的写法：`1G` / `10G` / `100G` / `25G` 这类链路速率，或 `rate_l2_bps=5000000000`、
`rate_pct=40`、`rate_fps=1488095` 这类 flow 速率。**两种不要混在同一张图里**：同一张图内统一口径。

---

## 2. 完整示例：10.132.238.189，端口 1/1/1 ↔ 1/1/2，双向流

场景：RFC 2889 forwarding rate / RFC 2544 throughput 常见两口对接，DUT 是 2 口交换机，
`stc_discover` 返回 `1/1/1`、`1/1/2` 两个 location，`stc_apply` 下发了双向两条 flow。

```mermaid
flowchart LR
  subgraph CH["Spirent 机箱 10.132.238.189"]
    direction TB
    P1["1/1/1<br/>1G"]
    P2["1/1/2<br/>1G"]
  end
  subgraph DUT["DUT 交换机（2 口，被测）"]
    direction TB
    D1["port 1"]
    D2["port 2"]
  end
  P1 -->|"流量 →"| D1
  D1 -->|"流量 →"| D2
  D2 -->|"流量 →"| P2
  P2 -->|"流量 →"| D2
  D2 -->|"流量 →"| D1
  D1 -->|"流量 →"| P1
```

配套图例（贴图下方）：

```text
实线箭头 = 测试流量方向（双向各一条路径）
1/1/1、1/1/2 = 机箱端口，文案为 <slot>/<port>/<index><br/><速率>
速率 1G 为本次 flow 的速率；若未声明则写「速率未声明」
```

### 2.1 为什么 DUT 内部也画箭头

`D1 -->|"流量 →"| D2` 表示帧从 port 1 进、port 2 出。用带文字的箭头而不是 `D1 --- D2`，
是因为无标签实线在评审时会被读成「连线」而不是「转发方向」，而本 skill 的验收点就是方向可读。
两条反向边在部分渲染器里会重叠成一条曲线，这是可接受的；不要为了好看把其中一条删掉。

### 2.2 单向流（RFC 2544 §6 的两口模型）

只发 `1/1/1 → 1/1/2` 时，反向路径不画，DUT 内部也只留一条边：

```mermaid
flowchart LR
  subgraph CH["Spirent 机箱 10.132.238.189"]
    direction TB
    P1["1/1/1<br/>1G"]
    P2["1/1/2<br/>1G"]
  end
  subgraph DUT["DUT 交换机（2 口，被测）"]
    direction TB
    D1["port 1"]
    D2["port 2"]
  end
  P1 -->|"流量 →"| D1
  D1 -->|"流量 →"| D2
  D2 -->|"流量 →"| P2
```

单向 / 双向必须在图例里写明，否则读者无法判断这是不是一次「双向满负载」测试——
这个差异会直接改变结果的解读（双向时每口既是 tx 也是 rx）。

---

## 3. 多机箱 / 多 DUT

一个测试用到两台机箱（或一台机箱两个模块）时，**每台机箱一个 subgraph**，标题各自带 IP；
DUT 侧保持一个 subgraph，内部按真实口数展开。

```mermaid
flowchart LR
  subgraph CH1["Spirent 机箱 10.132.238.189"]
    direction TB
    A1["1/1/1<br/>10G"]
    A2["1/1/2<br/>10G"]
  end
  subgraph CH2["Spirent 机箱 10.132.238.190"]
    direction TB
    B1["2/1/1<br/>10G"]
    B2["2/1/2<br/>10G"]
  end
  subgraph DUT["DUT 交换机（4 口，被测）"]
    direction TB
    D1["port 1"]
    D2["port 2"]
    D3["port 3"]
    D4["port 4"]
  end
  A1 -->|"流量 →"| D1
  D2 -->|"流量 →"| A2
  B1 -->|"流量 →"| D3
  D4 -->|"流量 →"| B2
```

注意 `2/1/1` 这类 location 必须来自**第二台机箱**的 `stc_discover` 返回；
两台机箱各调一次 `stc_discover`，各拿一个 `session_id`，不要把一个 session 的端口写到另一台机箱下。

---

## 4. 管理 / 控制面（唯一允许用虚线的地方）

管理面与测试流量是两回事：管理站的 SSH/HTTP 到机箱和 DUT，用虚线、用不同文字。

```mermaid
flowchart LR
  MGMT["管理站 10.132.238.50"]
  CH["Spirent 机箱 10.132.238.189"]
  DUT["DUT 交换机"]
  MGMT -.->|"管理/控制"| CH
  MGMT -.->|"管理/控制"| DUT
```

规则：

- 管理面节点用方括号矩形，不加端口文案；
- 文字用「管理/控制」，不要写「流量」；
- 管理面可以整块省略（大多数性能报告不需要），但**一旦画了就必须是虚线**；
- 反过来，流量边一律实线——包括反向那条。

---

## 5. 端口来源校验（T1 的落地方法）

`stc_discover` 的真实返回（fake 后端，字段名与 native 契约一致）：

```json
{
  "ok": true,
  "session_id": "sess-3f9c1a2b7d4e",
  "chassis": "10.132.238.189",
  "backend": "fake",
  "version": "5.18-fake",
  "ports": [
    {"location": "1/1/1", "reserved_by": null, "link": "up"},
    {"location": "1/1/2", "reserved_by": null, "link": "up"}
  ],
  "licenses": ["PACKET GENERATOR AND ANALYZER BASE PACKAGE A"],
  "port_count": 2
}
```

`licenses` 在 fake 后端实际返回 4 项（含 RFC-2544 / RFC-2889 包），上面截断展示；报告第 3 段要逐条抄全。

出图前按这个顺序做一次机械校验：

```text
locations = {p["location"] for p in discover["ports"]}          # 唯一端口白名单
for node in 图里的端口节点:
    assert node.location in locations                            # 逐字符相等，不做大小写/空格归一
for flow in apply_flows:
    assert flow["tx_port"] in locations
    assert set(flow["rx_ports"]) <= locations
assert discover["chassis"] == 图里机箱 subgraph 标题中的 IP
```

三条硬规则：

1. **不补端口**：`stc_discover` 只返回两个口，图里就不能出现第三个；需要更多口就先重新 discover。
2. **不改写法**：`1/1/1` 不能写成 `1/1/01`、`1-1-1`、`Port 1/1/1`。
3. **不跨 session**：换机箱/换 session 后要重新取 location，旧图作废。

如果 `stc_discover` 返回 `ok: false`（例如 `E_CHASSIS_INVALID`、`E_NATIVE_NOT_READY`），
**不要出图**：拓扑图的前提是有真实端口清单。此时向调用方报「无端口证据，无法出图」并附错误信封的
`error.code`。

---

## 6. 常见错误对照

| 错误写法 | 正确写法 | 为什么错 |
|---|---|---|
| `subgraph CH["机箱"]` | `subgraph CH["Spirent 机箱 10.132.238.189"]` | 标题缺 IP，多机箱时无法区分 |
| `P1["1/1/1"]` | `P1["1/1/1<br/>1G"]` | 缺速率段，违反 T3 |
| `P1 --> D1` | `P1 -->|"流量 →"| D1` | 无文字边，方向不可读 |
| `P1 -.->|"流量"| D1` | `P1 -->|"流量 →"| D1` | 虚线被保留给管理面（T6） |
| `P1 <--> P2` | 两条 `-->|"流量 →"|` | 双向必须能分别标注、分别核对 |
| `DUT["交换机"]` 直接写节点 | `subgraph DUT["DUT 交换机"]` | DUT 必须是 subgraph（T4） |
| `P3["1/1/3<br/>1G"]`（discover 没有） | 删掉，或先 discover | 编造端口（T1） |
| 把 `link: "up"` 当速率 | `速率未声明` 或 flow 的 `rate_*` | `link` 是链路状态不是速率（T7） |

---

## 7. Mermaid 语法注意

1. **节点文案里有特殊字符必须加双引号**：`P1["1/1/1<br/>1G"]`。`/`、`<`、`>`、`(`、`)`、`:` 在裸文案里
   会被解析成语法；本项目统一加引号，不冒险。
2. **subgraph 标题也加引号**：`subgraph CH["Spirent 机箱 10.132.238.189"]`；IP 里的 `.` 不加引号也能过，
   但统一加引号更稳。
3. **`end` 是关键字**：节点 id 不要叫 `end`、`subgraph`、`graph`。
4. **节点 id 与文案分离**：id 用 `P1`/`D1`，文案才是 location；不要把 location 直接当 id
   （`1/1/1["..."]` 非法）。
5. **`direction TB` 只写在 subgraph 内**：整体方向由第一行 `flowchart LR` 决定；混用会让布局抖动，
   但不影响正确性。
6. **中文字体**：Mermaid 渲染端需有中文字体，否则方框；这是渲染环境问题，不改图。
7. **不要用 `style` / `classDef` 上色**：颜色在不同主题下不可控，且报告要能黑白打印。
   需要区分元素时用文字（图例）而不是颜色。

---

## 8. 与报告章节的衔接

报告 skill 的「拓扑」章节只做三件事：

1. 贴 `topology.mmd` 的渲染结果（或代码块）；
2. 贴 §2 的图例文字；
3. 贴一张端口表（`location` / 角色 `tx|rx` / 对端 DUT 口 / 速率与来源）。

端口表的每一行都必须能对上 `stc_discover` 的 `ports[].location`，判定章节不得引用图里
没出现过的端口。图与报告的数字冲突时，**以 MCP 证据为准，改图**。
