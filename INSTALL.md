# TestCenter 插件安装与使用

在 DeepSeek Harness 的插件列表开启 **TestCenter**，然后在新任务里选择同名模式。助手用你在 Harness 内选择的模型和账号理解需求，调用本机的 `stc` 服务生成配置。安装程序不需要模型密钥，默认只开放离线台架。

## 换电脑前先准备

1. Windows x64 版 DeepSeek Harness。建议使用已实测的 `0.3.0-rc.2`。先启动一次完成初始化，随后从托盘完全退出。
2. Spirent TestCenter 5.18 x64，含 Automation Tcl 和 HLTAPI。使用者自行安装并准备所需授权。离线生成 XML 也会调用这套软件。

**Full 完整包**内置 Python 3.11 x64、MCP 的 Python 依赖和 Tcl 扩展，安装插件时无需单独安装 Python 或联网下载依赖。模型账号、服务连接和仪表授权由目标电脑提供。包内没有原电脑的用户配置或真机台架。

使用源码或精简包时，若缺少 `runtime/python/python.exe`，须准备 Python 3.10 或更高的 x64 版本，带 Python Launcher 或在 PATH 中能找到 `python.exe`，并允许 pip 安装依赖。若缺少 `runtime/5.18`，请按 [Tcl 扩展安装说明](docs/vendor-runtime.md) 准备本机依赖。

## 双击安装

1. 完整解压到自己有写权限的固定目录，例如 `D:\STC`，打开里面的 `project` 文件夹。安装后保留该目录。换电脑时请复制原始 ZIP，在新电脑重新解压和注册。
2. 双击 **TestCenter.cmd**。安装器检查 Windows、Python、目录权限、Harness 宿主版本和 16 个组件。随后用本机 Harness 解析插件，并在回环会话加载 TestCenter 5.18、HLTAPI 和 Tcl 扩展。检查通过后注册插件。
3. 打开 Harness，在**插件**列表搜索 **TestCenter** 或 `dsh-testcenter`。首次安装默认启用。新建任务，点击输入框附近的 **标准模式 → TestCenter**。在设置里的 **Agent 预设** 也可以看到这个模式。
4. 暂时不用时先结束正在运行的测试，确认停流和端口释放，再关闭插件。开关一起控制模式、`testcenter` Skill 和 `stc` MCP 服务。开关不代替停流命令。再次启用后新建任务即可。客户端提示要重启时，从托盘完全退出再打开。

复制这句话试用。

> 列出离线台架。用 offline-demo 的 1/1 发到 1/2，离线配置 RFC 2544 单向二层吞吐测试，帧长 64 和 512 字节，负载从 50% 开始，在 10% 到 90% 之间搜索。输出 XML 和 Word，不连接机箱。

预期能看到 `offline-demo` 和 `offline-8`。导出成功后，`output/runs/<运行编号>/` 中会有 `config.xml`、`testcase.docx` 和 `results.json`。离线回执为 `exported`、`NOT_EVALUATED`、`traffic_sent=false`，只说明配置被接受。实测数据需另行开放台架并确认接线和发流参数。

## 添加本机台架

在 TestCenter 模式说「添加测试仪表 192.0.2.45，允许使用第二槽位的 1 到 16 口」，换成自己的地址和允许范围。添加只在本机保存，后续会话可直接选用。保存不会连接或预约仪表。卸载插件会保留 `%LOCALAPPDATA%\SpirentSTCMCP\labs` 里的台架。使用 `STC_LABS_FILE` 时只读指定清单。

## 检测、升级与卸载

在解压目录内打开 PowerShell，执行下列命令之一。

| 命令 | 作用 |
| --- | --- |
| `.\TestCenter.cmd check` | 检查 DSH、TestCenter、Tcl、Python 和注册状态，区分已禁用和未安装，保持 DSH 配置不变 |
| `.\TestCenter.cmd install` | 安装或原地更新，保留已选择的禁用状态。更换安装目录时先卸载旧版 |
| `.\TestCenter.cmd uninstall` | 退出 DSH 后执行。移除本插件的本地链接、依赖、启用记录和安装器创建的虚拟环境，保留实验结果、项目文件、自备环境和其他插件 |

安装和卸载后都要完全退出并重开 DSH。卸载后若不再需要文件，可先留存 `output` 中的实验结果，再自行移走解压目录。建议升级前先卸载旧目录的注册。

脚本默认使用当前用户的 `.dsh\profiles\desktop`，通过 `package.json` 的依赖和 `dsh.profile.bundles` 注册本地插件，目录联接指向解压目录下的 `dsh`。升级会移除旧版在 `cordis.patch.yml` 里直接插入的 TestCenter 段，保留其他插件与默认模式。使用独立配置目录时，在命令末尾加 `--profile "D:\Example\profiles\desktop"`，目标目录内应有 `package.json` 和 `cordis.yml`。选取顺序为显式参数、`DSH_PROFILE_DIR`、`DSH_HOME\profiles\desktop`、默认目录。每台电脑都要独立注册，请勿复制其他人的配置文件或凭据。

## Harness 兼容性

插件声明最低宿主为 `0.2.2-rc.1`，依据是本次验证的最早版本。新版会尝试用本机自带的加载器解析，能通过检查并不代表已经验证过完整桌面体验。

| 版本 | 核验范围 |
| --- | --- |
| 0.3.0-rc.2 | 在本机桌面程序附带的隔离宿主实测开启、关闭、再开启，以及创建 TestCenter 会话 |
| 0.2.2-rc.1 至 rc.5、0.2.3-alpha.2 至 alpha.4、0.3.0-alpha.1、0.3.0-rc.1 及 rc.3 | 验证了对应官方插件加载器解析、选择和取消选择，未分别运行这些版本的完整桌面客户端 |
| 0.2.3-alpha.1 | 默认 npm 依赖在宿主初始化时出错。改用官方同版本源码附带的依赖后，加载和切换验证通过，完整桌面端待测 |

## 常见问题

- **未识别 Harness 安装位置**。可用 `.\TestCenter.cmd check --dsh-exe "D:\Example\DeepSeek Harness.exe"` 指定可执行文件，安装时将 `check` 改成 `install`。
- **看不到 TestCenter**。先确认插件已开启。确认当前窗口是桌面版的新任务，检查所用配置目录，再运行 `.\TestCenter.cmd check`。若版本或路径不一致，重新安装并从托盘重启。
- **Python 依赖下载失败**。检查 pip 镜像。离线安装可预先准备与目标 Python、Windows 架构匹配的依赖和构建工具 wheel，设置 `PIP_NO_INDEX=1` 和 `PIP_FIND_LINKS` 后执行安装命令。
- **Tcl 或 HLTAPI 加载失败**。检查 TestCenter 5.18 的 Automation 组件和扩展目录。完整包可用 `.\runtime\python\python.exe -m spirent_mcp.vendor_runtime check --packages-only` 单独检查 Tcl 扩展，源码安装请使用 `.\.venv\Scripts\python.exe`。
- **目录有中文**。程序会优先用纯英文临时目录处理原厂文件，再把结果放回项目。如果项目路径和系统临时目录都含非 ASCII 字符，请解压到英文路径，或给当前进程的 `TEMP` 指定已存在且可写的英文目录。

对于独立 MCP 客户端，可在已满足 TestCenter 和 Tcl 依赖的电脑上安装 Python wheel 并运行 `python -I -m spirent_mcp`。普通 wheel 的结果写入 `%LOCALAPPDATA%\SpirentSTCMCP\output`。DSH 预设和 Skill 随完整交付包安装。服务通过本机标准输入输出通信，不会开放共享网络端口。
