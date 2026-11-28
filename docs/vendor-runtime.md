# TestCenter 5.18 本机配置运行环境

安装 Windows x64 版 Spirent TestCenter 5.18，包含 Automation Tcl 和 HltAPI。
运行程序从 TestCenter 的安装注册表读取 `tclsh86.exe` 和 Application 目录。
以运行 MCP 的 Windows 用户安装 Tcl 扩展。安装器把包和许可证复制到
`%USERPROFILE%\AppData\Local\SpirentSTCMCP\runtime\5.18`。

## 准备 Tcl 扩展

- tDOM 0.9.6 和 Tcllib 来自 Magicsplat Tcl/Tk **8.6.18-1.18.0 x64**。
  使用[发布方的下载目录](https://sourceforge.net/projects/magicsplat/files/magicsplat-tcl/)
  中的 `tcl-8.6.18-installer-1.18.0-x64.msi`。安装后选取包含 `lib` 和 `licenses` 的
  `Tcl8.6` 目录，也可以用 `msiexec /a` 解包到工作目录。
  验证的 Tcllib 提供 `json` 1.3.6、`rest` 1.8。
- TclX 使用 [TclX v8.6.3](https://github.com/flightaware/tclx/tree/v8.6.3) 的 x64
  构建，Tcl 包版本为 8.6。构建需要 [Tcl 8.6.10 源码](https://github.com/tcltk/tcl/tree/core-8-6-10)
  的头文件和 stub 源码，并使用 MSVC x64 构建工具。

在 x64 Developer PowerShell 中执行以下命令。示例使用独立的工作目录，
`C:\stc-deps` 须可写。

```powershell
New-Item -ItemType Directory -Path C:\stc-deps -Force | Out-Null
Set-Location C:\stc-deps
git clone --depth 1 --branch core-8-6-10 https://github.com/tcltk/tcl.git tcl8610
git clone --depth 1 --branch v8.6.3 https://github.com/flightaware/tclx.git tclx

cl -nologo -c -O2 -MD -DWIN32 -Itcl8610/generic -Itcl8610/win tcl8610/generic/tclStubLib.c
lib -nologo /OUT:tclstub-local.lib tclStubLib.obj
Set-Location tclx/win
nmake -nologo -f makefile.vc MACHINE=AMD64 TCLDIR=C:/stc-deps/tcl8610 TCLSTUBLIB=C:/stc-deps/tclstub-local.lib INSTALLDIR=C:/stc-deps/packages all install
```

## 安装及检查

在安装了本项目的 Python 环境运行以下命令，替换 Magicsplat 的目录。

```powershell
python -m spirent_mcp.vendor_runtime install `
  --tclx C:\stc-deps\packages\tclx8.6 `
  --tclx-license C:\stc-deps\tclx\license.terms `
  --magicsplat C:\stc-deps\magicsplat\Tcl8.6
python -m spirent_mcp.vendor_runtime check
```

`install` 使用 TestCenter 自带的 Tcl 确认扩展可加载后再发布目录。包就绪后，
可以从任意工作目录运行 `check`。它加载 TestCenter 和 HltAPI，确认本机 loopback
会话和版本。`check --packages-only` 仅检查解释器和 Tcl 扩展，可以用于定位初始化问题。

Magicsplat 1.18.0 的 `rest.tcl` 提供 1.8，但安装包索引登记的是 1.7。
安装器在本机副本中修正这条索引并检查加载结果。

TclX、tDOM 和 Tcllib 的许可证随本机副本保留。TestCenter 安装文件由使用方从厂商获取。
