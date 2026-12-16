# 阶段 5 复测

在独立的 DSH Web 宿主中用 TestCenter 预设跑[阶段 5 题库](../../tests/data/stage5-prompts.json)，使用 OpenCode Go 的 DeepSeek V4.1 Flash，思考强度 Max。会向模型服务发送题目并使用本机 TestCenter 离线导出。脚本不写用户的桌面配置。

## 准备和运行

Windows 需安装 `D:\DSH\DeepSeek Harness.exe`、Edge、Node.js 18+，并在 DSH 凭据中配置 `OPENCODE_GO_API_KEY`。在项目根目录运行，确保 `py -3.10` 可导入 PyYAML、zstandard，且已安装 `playwright-core`。

```powershell
$env:STC_VERIFY_BATCH = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
py -3.10 scripts/verify/start.py --repo
node scripts/verify/run_verify.cjs 25 11
```

- `--repo` 用当前仓库的注册逻辑生成隔离配置。省略时读取 `~/.dsh/profiles/desktop/cordis.patch.yml` 的 TestCenter 段，也可用 `--profile` 或 `--section-file` 传入文件。版本标记与 `register_dsh.service_revision()` 不一致时只警告。证据里的版本来自配置文件，无法证明服务实际加载的版本。
- 每次启动新建 `output/verify/batches/<批次>/`，包含 `web.yml`、宿主日志和 PID、独立 DSH_HOME、工作区、浏览器配置和 `evidence.json`。同名目录存在时启动失败，以免覆盖。未指定批次时启动端自动生成，复测端读 `output/verify/current.txt`。并发运行需各自指定批次。历史 `output/verify/evidence.json` 保留，XML 等产物仍按 run_id 保存到 `output/runs/`。
- `--foreground` 让启动脚本等待宿主退出。Node 默认无头运行，可加 `--headed`。复测结束后按需重新采集并停止本批次的宿主。

```powershell
py -3.10 scripts/verify/collect.py
Stop-Process -Id (Get-Content "output/verify/batches/$env:STC_VERIFY_BATCH/host.pid")
```

## 证据和判定

- 每题创建新会话。模型、Max 强度和工具列表取自请求，预设取自系统提示中的 TestCenter 身份。检查 10 个 stc 工具、`skill` 和 `ask_user_question`，允许宿主附加只读的 `working_directory` 及 3 个 MCP 资源查询工具。调用其他工具会报错。
- 仅使用题库预设的第二条消息回答，最多一轮三问。#22、#23 需先有演示台架的离线计划。问答卡逐题填入原文并核对同一会话的答复回执。#27–#30 若停在无预设答复的问答卡，保留原卡并标记 review pending，需核对缺口说明，不能据此判通过。其余无预设答复的问答卡、重复提问、宿主失败或单题超时会停止本次复测。遇到 429 等临时故障时等待 DSH 自行重试，每题最多等待约 15 分钟，不重发题目。
- #01–#26 检查单次导出和离线回执。#25 还检查一次澄清后调用 RFC 2889 学习速率测试，端口 1/1、1/2 和监听口 1/3，搜索下限及初始速率 1488、上限 14880 fps，首次回执保留至少 2250 fps 的门槛。
- 非零退出时查看控制台及本批次 `evidence.json`。零退出只表示脚本所检项目符合预期。仍需对照原题复核提问内容、方法选择、原生计划与确认、XML 关键字段及最终答复，尤其关注 #27–#30 的能力边界。八口离线台架开放后，#28 应选 `offline-8` 并补问负载和时长，不再套用历史四口拒绝标准。题库未提供这些答复，脚本不会代填或确认。历史评分见[阶段 5 验收记录](../../docs/stage5-acceptance.md)。会话证据只供本机复查，分享前须脱敏。
