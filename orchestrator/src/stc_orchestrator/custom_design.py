"""Course-specific draft designs for unimplemented measurement contracts."""

import re
from typing import Any

MIXED_FORWARDING = re.compile(
    r"(?=.*(?:1\s*对\s*1|一对一))(?=.*多对多)(?=.*(?:fully?\s*mesh|全互联|全网状))"
)
IP_FORWARDING = re.compile(r"(?<![a-z0-9])ip(?:v[46])?\s*转发功能(?:测试)?")
MAC_LEARNING = re.compile(r"(?<![a-z0-9])mac(?![a-z0-9])\s*(?:地址\s*)?(?:表\s*)?"
                          r"(?:学习|learning\b)", re.I)
MAC_LEARNING_FUNCTION = "mac_learning_function"

# Each example describes simulated evidence, with invented values used only to illustrate
# the decision rule. Product thresholds belong to the actual case.
_DESIGNS = (
    (r"ospf", r"\bfib\b|路由表容量|转发表容量|"
               r"(?:装|学|收)(?:入|下|到)?\s*(?:几|多少)\s*(?:条|个)?\s*(?:路由|前缀)",
     "ospf_fib", (
        "确认容量口径是 DUT 控制面的 RIB、硬件转发项 FIB，还是实际可达的目的前缀数。"
        "若关注设备真正能往哪转，还需说明应验证哪些目的前缀和预期出口。",
        "确认 OSPFv2（IPv4）或 OSPFv3（常见为 IPv6，另可支持 IPv4 地址族）、"
        "测试地址族和区域、路由宣告端与入口探测端、唯一前缀范围、台阶和目标前缀数。",
        "确认如何读取 DUT 已安装且归属于测试批次的 FIB 项，以及每批目的地址、预期出口与允许丢包。",
    ), (
        "用 OSPF 发生端接 DUT 路由口，另设探测入口；按台阶宣告前缀并等路由稳定。",
        "每台阶获取 DUT 权威的实际 FIB 安装计数或条目，按测试前缀与基线核对；"
        "RIB 与仪表宣告计数单独记录。再按前缀探测预期出口。",
        "若只探测样本，只报告各样本的可达性和已验证可达前缀数的下界。"
        "即使样本全部通过，也不能外推总可转发容量；单列 DUT FIB 安装数量与测试上界。",
        "按批撤销新增前缀，停止探测，并复查 FIB 回到基线。",
    ), (
        "目标 1000 条，确认安装 1000 条且 1000 个网段的探测全部从预期出口接收。",
        "健康基线下稳定后只安装 900 条，且未安装前缀探测不通。",
        "仪表回执显示宣告了 1000 条，缺少 DUT FIB 和目的地址的实际接收证据。",
    )),
    (r"ospf", r"震荡|振荡|\bflap", "ospf_flap", (
        "确认要反复变化的链路或前缀、每次撤销和恢复的间隔、循环次数和提前停止条件。",
        "确认预期主备路径、允许丢包或中断、使用的时间源及各循环的验收门槛。",
    ), (
        "通过可控的主路径接 DUT，另设备用路径和持续探测的出入口。",
        "记录各循环撤销与恢复的实际时间戳、DUT 路由状态、正确出口和逐流丢包。",
        "达到循环上限或停止条件时终止变化，恢复初始路由状态，再确认停流和清理。",
    ), (
        "预定 5 轮均出现可验证的撤销与恢复，各轮数据面中断均低于约定上限。",
        "实测第 3 轮路由未恢复并达到预定中止门槛。",
        "只有发生器发出的 5 次命令，缺少 DUT 路由状态和逐轮流量证据。",
    )),
    (r"ospf", r"收敛|convergence", "ospf_convergence", (
        "确认触发事件（例如撤销前缀或断开主链路）、备用路径、探测频率和连续恢复判据。",
        "确认轮次、控制面与数据面各自的时间上限，以及能对齐事件和探测的时钟。",
    ), (
        "主、备路径接入 DUT；事件前先验证探测流从主路径接收，持续采样至稳定恢复。",
        "保存实际事件时间、DUT 路由或下一跳变更时间、最后正常收包与首个持续正确出口的时间。",
        "从实际事件分别计算控制面变化与数据面恢复耗时，注明采样分辨率；恢复基线并停流。",
    ), (
        "数据面门槛 500 ms，事件至备路持续接收 320 ms，控制面时间另列。",
        "路由在 280 ms 更新，但实测数据面至 640 ms 才恢复，超过 500 ms 门槛。",
        "仅见邻居进入 Full，缺事件时戳或事件前后的带时戳流量。",
    )),
    (r"ospf", r"路由仿真|route simulation", "ospf_simulation", (
        "确认 OSPF 版本、区域、端口和邻居角色，以及接受仅建邻还是还需宣告并验证指定前缀。",
        "若需要宣告，确认前缀范围、下一跳、预期 DUT 安装项与可达性观察点。",
    ), (
        "用仪表路由端口接 DUT。IPv4 OSPFv2 单邻居可先用现有 HLT 建邻配方验证邻接。",
        "完整设计另需保存宣告前缀、DUT 已学习的前缀与下一跳，以及约定的数据面可达证据。",
        "撤销实验路由并停止邻接，复查新增前缀清除。",
    ), (
        "邻居 Full，指定的 2 个前缀及下一跳与 DUT 路由记录一致，探测经预期出口接收。",
        "邻接稳定，但 DUT 缺少请求宣告的其中一个前缀。",
        "只有邻居 Full 和仪表配置成功，缺 DUT 前缀或约定的转发接收证据。",
    )),
    (r"交换机|(?<![a-z0-9])mac(?![a-z0-9])", r"(?:mac\s*(?:地址)?|地址)\s*学习功能|"
     r"(?:能不能|能否|是否)\s*(?:学到|学会|学习|学)\s*mac\s*(?:地址)?", "mac_learning", (
        "确认学习口、反向探测口、应不接收的泛洪观察口，以及 VLAN、源 MAC 和老化时窗。",
        "确认可否清理目标条目或用新 MAC 建立未知基线，并约定应收与误收阈值。",
    ), (
        "同 VLAN 内接三种角色端口，记录目标 MAC 学习前基线。",
        "先由学习口发送带指定源 MAC 的学习帧；再从探测口向该 MAC 发送唯一可识别流。",
        "逐口比较学习前后探测接收，保存正确出口和泛洪观察口计数；停流并复原。",
    ), (
        "学习前探测是未知单播，学习后 100 帧只到学习口，观察口 0 帧。",
        "学习刺激和基线有效，学习后探测仍出现在应为零的观察口。",
        "只有应收口计数，缺不应收口观测，无法排除仍然泛洪。",
    )),
    (r"", MIXED_FORWARDING.pattern, "mixed_forwarding", (
        "确认是否依次执行全部三种拓扑。请给出各子用例的实际端口分组、配对方向和验收门槛。",
    ), (
        "一对一逐方向列源口和唯一目的口，记录对应发送和期望接收。",
        "多对多列两组端口和允许配对矩阵，逐流核对应收与非目的观察口。",
        "全互联列每个活跃端口到其他端口的有向配对，共 N×(N−1) 对；逐对核对正确接收。",
        "每个子用例分别保存输入和结果，停流确认后再切换拓扑。",
    ), (
        "三种场景中全部指定配对均有匹配的发送和正确出口计数，禁收端口为零。",
        "多对多场景的某条流只在非预期端口接收。",
        "只有一对一结果或整机汇总计数，缺多对多、全互联的逐对结果。",
    )),
    (r"", IP_FORWARDING.pattern, "ip_forwarding", (
        "确认 IPv4 或 IPv6、源和目标 IP/子网、入方向 DUT 网关 MAC、预期出口和允许丢包。",
        "确认固定单向可达性是否足够，或还需双向、逐包 TTL 或更多路由/出口验证。",
    ), (
        "在 DUT 两侧使用不同三层子网，探测包的目的 IP 属于对端子网，入方向帧发给 DUT 网关。",
        "固定流以流标识关联发端与预期收口。若明确要求逐包 TTL 或改写，另取出口报文证据。",
        "记录 IP、下一跳 MAC、发包与定向收包及丢包，确认停流与恢复。",
    ), (
        "1000 个标记 IP 包均在预期的另一侧接口收到，满足约定丢包上限。",
        "基线路由与发包有效，但预期出口未收到探测流。",
        "只有总收包计数或裸二层流量，缺 IP 头配置或预期出口的流级接收。",
    )),
)


def course_design(requirement: str, answers: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return design guidance when the request matches a course scenario."""
    raw = requirement.lower()
    supplied = answers or {}
    choices = [supplied.get("metric"), *supplied.get("requirements", {}).get("metrics", [])]
    function_selected = any(
        isinstance(choice, str) and choice.strip().lower() == MAC_LEARNING_FUNCTION
        for choice in choices)
    for context, scenario, name, questions, procedure, examples in _DESIGNS:
        text_matches = re.search(context, raw) and re.search(scenario, raw)
        confirmed_function = (name == "mac_learning" and function_selected
                              and MAC_LEARNING.search(raw))
        if text_matches or confirmed_function:
            return {
                "scenario": name,
                **({"protocol_references": [
                    "https://www.rfc-editor.org/rfc/rfc2328.html",
                    "https://www.rfc-editor.org/rfc/rfc5340.html",
                    "https://www.rfc-editor.org/rfc/rfc5838.html",
                ]} if name == "ospf_fib" else {}),
                "design_questions": list(questions),
                "topology_and_evidence": list(procedure),
                "simulated_examples": dict(zip(("pass", "fail", "insufficient"),
                                               examples, strict=True)),
                "next": "按下列问题补齐方案和可观测证据，保留原始需求。用 prepare 保存草案。",
            }
    return {}


def relative_loss_design(increase_pct: float | None, note: str) -> dict[str, Any]:
    """Describe the engineering procedure without emitting executable device steps."""
    questions = [
        "确认地址族与源/目的 IP、DUT 路由和网关 MAC、发/收端口、帧长、线速与采样窗口。",
        "确认基线细化精度、第二阶段允许的发送速率偏差，以及是否有丢包验收上限。",
    ]
    if increase_pct is None:
        questions.insert(0, "相对实测零丢包吞吐增加多少百分比？补答 relative_load_increase_pct。")
    load = (f"x = {increase_pct:g}，目标负载为实测吞吐的 {100 + increase_pct:g}%。"
            if increase_pct is not None else "x 取用户确认的实测吞吐增幅。")
    return {
        "scenario": "relative_throughput_loss",
        "relative_load_increase_pct": increase_pct,
        "design_questions": questions,
        "topology_and_evidence": [
            "固定同一地址族、地址、端口、方向、DUT 路径和帧长。两阶段使用同一计数口径和稳定时窗。",
            "阶段一搜索零丢包可持续负载。每点以同流同窗 Tx 和预期出口 Rx 计数配对，"
            "使用实际发送时长。重复核实最高零丢包点并记录 TP_fps = Tx / 实际发送秒数。",
            f"阶段二目标 target_fps = TP_fps × (1 + x/100)。{load}",
            "对以太网帧长 L（含 FCS）及实际线速 B_bps，物理上限为"
            " B_bps / (8 × (L + 20)) fps。额外 20 字节包含前导/SFD 及最小帧间隔。",
            "若目标超过发口物理上限或仪表能力，在阶段一停流后终止第二阶段为未完成；"
            "记录目标和上限。若启动后实际发送负载超出允许偏差，也停止并记录未完成。",
            "第二阶段保存同流同窗 Tx、预期出口 Rx、发送起止时戳和窗口，核实实际 Tx fps。"
            "若计数有效且负载达标，报告 (Tx − Rx) / Tx × 100% 丢包率。",
            "每次试验切换前以及结束时都读取并确认 STOPPED；保留停止回执，确认后释放预约。",
        ],
        "simulated_examples": {
            "pass": "TP 为 80,000 fps，x 为 10，实际发送 88,000 fps，丢包 0.2%，满足示例上限 1%。",
            "fail": "实际负载符合目标，同窗有效 Tx 880,000、Rx 862,400，丢包 2%，超过示例上限 1%。",
            "insufficient": "目标 110,000 fps 高于现场上限 100,000 fps，第二阶段未完成，保留缺口。",
        },
        "next": note + "可调用 prepare 保存两阶段工程方案。",
    }
