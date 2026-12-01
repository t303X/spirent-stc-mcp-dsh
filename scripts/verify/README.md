# scripts/verify — 阶段 5 定向复测工具

在隔离的 DSH 运行环境里启动 TestCenter 预设，按题号复跑提示词，采集
session JSONL 证据，并检查最后一个 turn 的 `request.available_tools`
是否只暴露允许的工具。本目录是 `output/stage5-verify/` 的仓库化版本；
原运行产物仍留在 `output/stage5-verify/`（已被 gitignore，作为历史证据）。

新运行统一写入 `output/verify/`，不得覆盖 `output/stage5-verify/`。

## 文件

| 文件 | 作用 |
| --- | --- |
| `start.py` | 建 `output/verify/{dsh-home,GPT_TEST,web.yml}`，从本机 Cordis profile 抽 `TESTCENTER OFFLINE DESKTOP` 段，启动 DSH Web 宿主并等待 URL。 |
| `run_verify.cjs` | Playwright 驱动 Edge：逐题新建任务、选预设、发问、处理 ask 卡、轮询证据、断言工具面。 |
| `collect.py` | 从 `output/verify/dsh-home/sessions` 采集与 30 题精确匹配的会话，写 `evidence.json`。 |
| `session_evidence.py` | 解析库（从阶段 5 验收采集器精简），被 `collect.py` 引用。 |

## 运行前提

- Windows；仓库工作副本为 `D:\DSH_WORK\mcp_dev`（`start.py` 以脚本位置反推根目录）。
- DSH 桌面版位于 `D:\DSH\DeepSeek Harness.exe`；`dsh-desktop-host` 的
  `cli.js` 在 `app.asar` 内（`resources/app.asar/dsh/node_modules/
  @deepseek-ai/dsh-desktop-host/lib/cli.js`）。Python 无法 stat asar 内部路径，
  因此 `start.py` 只检查 exe，实际脚本路径由 Electron 解析。
- `~/.dsh/profiles/desktop/cordis.patch.yml` 含
  `# BEGIN TESTCENTER OFFLINE DESKTOP` / `# END TESTCENTER OFFLINE DESKTOP`
  段，段内提供 `stc-mcp`、`stc-skill-*`、`preset-testcenter`，并把
  `STC_SERVICE_REVISION` 指向当前仓库版本。
- `~/.dsh/.credentials.yaml` 的 `refs.OPENCODE_GO_API_KEY` 可解析到密钥。
- `py -3.10`（不是 `.venv`）已安装 `PyYAML` 与 `zstandard`。
- Node.js 18+ 与 `playwright-core`；在仓库根执行一次
  `npm install --no-save playwright-core`。浏览器使用系统 Edge
  （`channel: msedge`），不需要 `playwright install`。
- 不启动、不重启用户正在使用的 DSH 宿主；`start.py` 用独立 `DSH_HOME`
  和随机端口，`--no-open` 不会抢占前台。

## 用法

```powershell
cd D:\DSH_WORK\mcp_dev
py -3.10 scripts/verify/start.py
node scripts/verify/run_verify.cjs 06 15 22 24 26 29
```

`start.py` 打印 `PID` 与 `URL`，宿主日志在 `output/verify/host.log`。
当沙箱或权限不允许改写桌面 profile 时，可把已注册的 TESTCENTER 段导出到
工作区，再用 `--section-file` 启动（段内 `STC_SERVICE_REVISION` 仍会与当前
源码哈希比对，过期直接拒绝）：

```powershell
.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, r'scripts'); import register_dsh; open(r'output/verify/cordis.section.yml','w',encoding='utf-8',newline='').write(register_dsh.build_patch_section(''))"
py -3.10 scripts/verify/start.py --section-file output/verify/cordis.section.yml
```

`run_verify.cjs` 从该日志取 URL，用 `output/verify/edge-profile` 启动
Edge，默认选中 `TestCenter` 预设（`--preset` 可改），`--headed` 显示窗口。
每题结束会自动调用 `collect.py` 刷新证据；`ask_user_question` 卡片使用
`tests/data/stage5-prompts.json` 中该题的第二条文本作答。

结束宿主：

```powershell
Stop-Process -Id (Get-Content output/verify/host.pid)
```

## 断言与输出

每题完成后读取最后一个 turn 的 `request.available_tools`（`request` 缺失时回退
`inherited_request`）：

- 工具面（计入失败）：必须包含 10 个 `stc_*` 工具与 `ask_user_question`、`skill`。
  `mcp__stc__stc_api` 与 `stc_api` 由 `baseName()` 归一并同等接受；`available_tools`
  为空同样判失败。不得出现 `glob`、`grep`、`read`、`write`、`edit`、`pwsh`、
  `terminal*`、`subagent*`、`workflow`、`web_*`、`present`。
- 调用方作用域工具（告警，不计失败）：`working_directory` 与 3 个
  `list_mcp_resources` / `list_mcp_resource_templates` / `read_mcp_resource`。
  DSH 文档明确 `tools.restrict()` 的 allow/deny 掩码不作用于注册在调用方自身作用域
  的工具，这 4 个只读工具因此无法由预设移除；它们不含文件读写、Shell 或 glob 能力，
  单独列入告警并写入证据，不与真正泄漏的宿主工具混判。
- 预设（计入失败）：`collect.py` 从系统提示词中的 TestCenter persona
  （`You are a Spirent TestCenter offline network testing agent`）判定预设是否
  真正生效。会话头 `agentPreset` 是创建时写入的字段，切换预设后可能仍为
  `standard`；与 persona 冲突时只告警，不能单独作证。
- 版本（告警）：`collect.py` 从 `output/verify/web.yml` 采集
  `STC_SERVICE_REVISION`，写入 `evidence.json` 的 `service_revision`（并标注
  “本机配置值，非服务自报”）。采集不到时脚本告警，不声明结果绑定到某服务版本。
- 额外工具（告警）：既不在允许集、禁用集也不在调用方作用域名单中的名字（例如
  `read_image`）单独列出；不计入失败，但属于工具面未收敛的信号。

`evidence.json` 缺 `preset` 或 `service_revision` 时脚本只告警，不当作通过；
任一题工具面失败，脚本最终以退出码 1 汇总。历史 `output/stage5-verify/` 的 9 个
会话中，7 个实际跑的是标准编码预设（44 个工具），另 2 个 TestCenter 会话为
16 个工具 = 12 个允许工具 + 上述 4 个调用方作用域只读工具；该轮因此仍不能作为
“预设生效 / 工具面收敛”的完整证据，最终以新宿主复跑的 `evidence.json` 为准。

产物均在 `output/verify/`：`web.yml`、`host.log`、`host.pid`、`start.txt`、
`evidence.json`、`edge-profile/`。该目录已被 gitignore，证据提交前请另行
按需脱敏。

## 与阶段 5 评分的关系

本工具支持定向复测（如 7 题左右）与全量复跑（29/30 题），配合 `collect.py` 采集证据。历次评分文件、
口径差异与达标结论见 [`docs/stage5-acceptance.md`](../../docs/stage5-acceptance.md)；
30 题正文在 [`tests/data/stage5-prompts.json`](../../tests/data/stage5-prompts.json)，
真机边界见 [`docs/real-device-checklist.md`](../../docs/real-device-checklist.md)。
`#17` 已于 2026-12-01 在隔离宿主完成离线配置导出与 XML 回读验收，真机实测与判定见 [`docs/real-device-checklist.md`](../../docs/real-device-checklist.md)。
