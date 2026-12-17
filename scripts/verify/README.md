# 阶段 5 复测

这是开发者批量复测工具。日常使用只需在 DSH 新任务中选择 **TestCenter**，模型和账号由用户自行选择。

复测会在独立的 DSH Web 宿主中用 TestCenter 预设跑[阶段 5 题库](../../tests/data/stage5-prompts.json)。题目和工具结果会发送到选定的模型服务，可能产生费用。TestCenter 使用本机离线导出。脚本不写用户的桌面配置，也不读取桌面凭据库。

## 准备和运行

Windows 需安装 DeepSeek Harness 桌面版、Edge、Node.js 18+ 和 `playwright-core`。在项目根目录运行，确保 `python` 指向当前开发环境，并已通过 `python -m pip install -e ".[verify]"` 安装证据采集依赖。

指定本机 DSH 内置目录中支持的供应商、模型 ID 和思考强度。下面示例沿用 OpenCode Go 的 DeepSeek V4.1 Flash 和 Max。运行前通过本机凭据管理工具在当前进程环境提供 `OPENCODE_GO_API_KEY`。请勿将密钥写入参数、脚本或项目文件。

```powershell
$env:STC_VERIFY_BATCH = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
python scripts/verify/start.py --repo --provider opencode-go --model deepseek-v4.1-flash --effort max
node scripts/verify/run_verify.cjs 25 11
```

- `--provider`、`--model`、`--effort` 也可用 `STC_VERIFY_PROVIDER`、`STC_VERIFY_MODEL`、`STC_VERIFY_EFFORT` 设置，命令行优先。缺少选择时停止。若模型按钮显示的名称与模型 ID 有显著差异，传 `--model-name` 指定界面名称。
- 密钥变量名默认按供应商 ID 大写并把连接符换为下划线，再加 `_API_KEY`。可用 `--key-env` 指定其他变量名。独立宿主继承启动环境，脚本只把变量名写入补丁。
- DSH 程序从 PATH 和 Windows 安装记录查找，也可传 `--dsh-exe` 或设置 `STC_VERIFY_DSH_EXE`。如需为 Node 的采集步骤单独指定 Python 解释器，设置 `STC_VERIFY_PYTHON`。
- `--repo` 用当前仓库的注册逻辑生成隔离配置。省略时优先读取已安装的 `node_modules/dsh-testcenter/cordis.patch.yml`，旧版回退到配置目录里的 `cordis.patch.yml`。仅用于独立开发验收，也可用 `--profile` 或 `--section-file` 传入文件。版本标记与 `register_dsh.service_revision()` 不一致时只警告。证据里的版本来自配置文件，无法证明服务实际加载的版本。
- 每次启动新建 `output/verify/batches/<批次>/`，包含 `web.yml`、宿主日志和 PID、独立 DSH_HOME、工作区、浏览器配置和 `evidence.json`。同名目录存在时启动失败，以免覆盖。未指定批次时启动端自动生成，复测端读 `output/verify/current.txt`。并发运行需各自指定批次。历史 `output/verify/evidence.json` 保留，XML 等产物仍按 run_id 保存到 `output/runs/`。
- `--foreground` 让启动脚本等待宿主退出。Node 默认无头运行，可加 `--headed`。复测结束后按需重新采集并停止本批次的宿主。

```powershell
python scripts/verify/collect.py
Stop-Process -Id (Get-Content "output/verify/batches/$env:STC_VERIFY_BATCH/host.pid")
```

## 证据和判定

- 每题创建新会话。发送前检查模型按钮，发送后将各轮请求中的供应商、模型和思考强度与本批次的 `model.json` 核对。预设取自系统提示中的 TestCenter 身份。检查 10 个 stc 工具、`skill` 和 `ask_user_question`，允许宿主附加只读的 `working_directory` 及 3 个 MCP 资源查询工具。调用其他工具会报错。
- 仅使用题库预设的第二条消息回答，最多一轮三问。#22、#23 需先有演示台架的离线计划。问答卡逐题填入原文并核对同一会话的答复回执。#27–#30 若停在无预设答复的问答卡，保留原卡并标记 review pending，需核对缺口说明，不能据此判通过。其余无预设答复的问答卡、重复提问、宿主失败或单题超时会停止本次复测。遇到 429 等临时故障时等待 DSH 自行重试，每题最多等待约 15 分钟，不重发题目。
- #01–#26 检查单次导出和离线回执。#25 还检查一次澄清后调用 RFC 2889 学习速率测试，端口 1/1、1/2 和监听口 1/3，搜索下限及初始速率 1488、上限 14880 fps，首次回执保留至少 2250 fps 的门槛。
- 非零退出时查看控制台及本批次 `evidence.json`。零退出只表示脚本所检项目符合预期。仍需对照原题复核提问内容、方法选择、原生计划与确认、XML 关键字段及最终答复，尤其关注 #27–#30 的能力边界。八口离线台架开放后，#28 应选 `offline-8` 并补问负载和时长，不再套用历史四口拒绝标准。题库未提供这些答复，脚本不会代填或确认。历史评分见[阶段 5 验收记录](../../docs/stage5-acceptance.md)。会话证据只供本机复查，分享前须脱敏。
