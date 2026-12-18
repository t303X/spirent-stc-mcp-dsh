# TestCenter 5.18 本机配置运行环境

安装 Windows x64 版 Spirent TestCenter 5.18，包含 Automation Tcl 和 HltAPI。
运行程序从 TestCenter 的安装注册表读取 `tclsh86.exe` 和 Application 目录。
完整交付包优先加载项目内 `runtime/5.18` 的 Tcl 扩展，许可说明在其中的 `licenses` 目录。
已有该目录的用户可直接运行 `TestCenter.cmd`。源码或精简包缺少此目录时，
使用当前 Windows 用户的 `%USERPROFILE%\AppData\Local\SpirentSTCMCP\runtime\5.18`。
下面介绍如何准备这份本机副本。

## 准备 Tcl 扩展

- tDOM 0.9.6 和 Tcllib 来自 Magicsplat Tcl/Tk **8.6.18-1.18.0 x64**。
  使用[发布方的下载目录](https://sourceforge.net/projects/magicsplat/files/magicsplat-tcl/)
  中的 `tcl-8.6.18-installer-1.18.0-x64.msi`。安装后选取包含 `lib` 和 `licenses` 的
  `Tcl8.6` 目录，也可以用 `msiexec /a` 解包到工作目录。
  验证的 Tcllib 提供 `json` 1.3.6、`rest` 1.8。
  tDOM 源码可从[上游下载目录](https://tdom.org/downloads/)获取
  [tDOM 0.9.6 源码包](https://tdom.org/downloads/tdom-0.9.6-src.tar.gz)，
  授权说明见 [Mozilla Public License 2.0](https://www.mozilla.org/MPL/2.0/)。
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

在项目根目录打开 PowerShell。若还没有 Python 环境，先运行以下两条命令。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

再运行以下命令，替换 Magicsplat 的目录。单独使用 wheel 时，改用已安装该包的解释器。

```powershell
.\.venv\Scripts\python.exe -m spirent_mcp.vendor_runtime install `
  --tclx C:\stc-deps\packages\tclx8.6 `
  --tclx-license C:\stc-deps\tclx\license.terms `
  --magicsplat C:\stc-deps\magicsplat\Tcl8.6
.\.venv\Scripts\python.exe -m spirent_mcp.vendor_runtime check
```

`install` 使用 TestCenter 自带的 Tcl 确认扩展可加载后再发布目录。包就绪后，
可以从任意工作目录运行 `check`。它加载 TestCenter 和 HltAPI，确认本机 loopback
会话和版本。`check --packages-only` 仅检查解释器和 Tcl 扩展，可以用于定位初始化问题。

Magicsplat 1.18.0 的 `rest.tcl` 提供 1.8，但安装包索引登记的是 1.7。
安装器在本机副本中修正这条索引并检查加载结果。

TclX、tDOM 和 Tcllib 的许可证随本机副本保留。TestCenter 安装文件由使用方从厂商获取。

## Full 包的 Python 环境

本版使用 [Python 3.11.9 Windows x64 嵌入版](https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip)。解释器许可在 `runtime/python/LICENSE.txt`，Python 依赖的版本和许可信息随 `Lib/site-packages` 下各项目的 `.dist-info` 目录提供。包内 `python311._pth` 采用相对路径，加入本项目源码、安装脚本和依赖。安装不修改系统 PATH。
