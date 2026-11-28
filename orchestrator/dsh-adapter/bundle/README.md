# TestCenter 聊天回执和技能

包根目录的 `install.ps1 -RegisterDshDesktop` 会同时注册普通离线连接器和本适配器。
重启 DSH Desktop，在普通聊天中发送下列任一示例。

- “列出 TestCenter 的测试方法和演示台架。”
- “用 TestCenter 演示台架准备一个 64 字节零丢包吞吐用例，先给我看接线、测法和判断条件。”
- “用 TestCenter 演示台架跑一次 64 字节零丢包吞吐离线演练，并给我模拟报告。”

工具调用会在聊天中显示「TestCenter 工具回执」。可展开原始输出、查看调用详情，或在工具返回报告路径时复制路径。
命令行宿主可在普通测试会话请求调用 `stc_orch_list_methods` 查询方法和台架。

如果宿主已单独注册离线编排器，也可单独安装适配器。将本目录 `cordis.patch.yml` 中的
`config.skillsRoot` 指到安装目录下 `orchestrator/skills` 的绝对路径。在 DSH 的插件管理器调用
`plugin_manager`，参数为 `action=install_bundle`，`target` 为本目录的绝对路径。宿主需要
`ctx.skills` 服务和 Node.js 22 或更高版本。

适配器注册 `net-perf-testcase`、`net-perf-topology` 和 `net-perf-report`，沿用普通会话已经注册的编排器。
重启后可从启动日志核对技能来源。缺少技能文件时会记录路径并停止技能注册。

连接器、技能来源及其在实际会话中的配合见 [DSH 安装与验收](../README.md)。
