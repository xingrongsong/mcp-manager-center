# MCP Center

MCP Center 是一个面向 Windows、macOS 和 Linux 的本机 MCP 发现、状态检测与管理工具。它复刻 CC Switch 中有用的 MCP 发现、状态检查和客户端配置能力，但**不包含代理切换、供应商切换或网关接管功能**。

## 核心特性

- 扫描 Codex、Claude Code、Claude Desktop、Cursor、VS Code、Windsurf、Gemini CLI、GitHub Copilot、OpenCode、Hermes、Grok、MiniMax Code、Pi 及当前项目目录中的 MCP 配置。
- 读取 CC Switch 的 `mcp_servers` 清单和启用状态；管理操作会同步更新该清单。
- 合并不同来源的同名 MCP，展示 Claude、Codex、Gemini、OpenCode、Hermes、Grok、Minimax 和 Pi 的启用状态。
- 在“管理”窗口为每个 MCP 勾选或取消 Agent，也可以新增 MCP，或从全部受管 Agent 和 CC Switch 清单中彻底删除 MCP。
- 匹配当前运行进程并显示 PID、内存；也会列出未出现在配置中的运行 MCP 进程。
- 识别“本地 HTTP MCP 入口 → 被它拉起的 stdio MCP 子进程”的封装关系；没有 HTTP 封装时仍按独立进程展示。
- 对 HTTP MCP 执行 `initialize → notifications/initialized → tools/list` 握手，显示在线状态、工具数、协议和延迟。
- 对 `/sse` 端点做只读可达性探测。
- 读取 Docker MCP Profile 清单，展开查看 Profile 下的子服务。
- 默认手动刷新，可选 3 秒、5 秒、10 秒、30 秒或 1 分钟自动刷新；支持搜索过滤和脱敏 JSON 报告导出。
- 主列表中的地址、命令或路径被截断时，悬停可查看完整内容，单击或右键可复制。

## 管理与安全

- 管理操作只修改 MCP 配置和 CC Switch 清单，不修改 Magpie、系统代理或其他网关。
- 修改前必须先退出 CC Switch，避免两个程序同时改写同一数据库或客户端配置。
- 每次修改前自动备份 CC Switch 数据库和受影响的客户端配置，写入失败会回滚；最近 20 次备份保存在 `~/.mcp-center/backups`（Windows 对应用户目录下的 `.mcp-center\backups`）。
- 支持写入的原生格式包括 Claude Code JSON、Codex TOML、Gemini CLI settings、OpenCode JSON/JSONC、Hermes YAML、Grok Build TOML、MiniMax Code JSON 和 Pi MCP JSON。
- 未安装或未初始化的 Agent 在管理窗口中不可勾选，不会为不存在的客户端创建目录。
- 不主动启动 stdio MCP；未运行时只检查配置命令是否存在。
- 界面详情和导出报告不展示 Token、API Key、Cookie、Authorization Header、环境变量值和敏感命令参数；实际写入客户端和 CC Switch 时必须保留原始配置值。
- 不发送遥测数据。除对已配置的 HTTP MCP 做状态握手外，不访问其他网络地址。
- 运行不需要管理员权限；权限不足的进程可能无法显示完整命令行，这不会修改系统状态。

## 检测语义

- **在线**：HTTP MCP 握手并取得工具列表。
- **运行中**：在进程表中匹配到配置命令或运行中的 MCP 进程。
- **按需启动**：stdio 命令存在，但当前没有对应进程。
- **缺少命令**：配置中的命令在当前 `PATH` 或绝对路径中不存在。
- **需要关注**：离线、握手失败或缺少命令。

## 已知边界

- 不代替客户端执行 OAuth 登录；要求交互式登录的 HTTP MCP 可能显示握手失败。
- 为避免副作用，不会为检测而拉起 stdio MCP。
- Docker 子服务依赖本机 `docker mcp` 命令可用；命令不可用不影响其他 MCP 检测。
- Windows 优先通过原生进程快照筛选候选，macOS 和 Linux 使用 psutil 读取进程；没有通用运行时的自定义进程会结合已配置的命令文件名进行匹配。

## 启动说明

### 方式一：直接运行已打包程序（推荐）

Windows 发布产物为单文件 `MCPCenter.exe`：

1. 进入项目的 `dist` 目录，找到 `MCPCenter.exe`。
2. 双击 `MCPCenter.exe` 启动程序，无需安装 Python，也不需要管理员权限。
3. 首次启动时，单文件程序会将运行组件解压到系统临时目录，因此可能比后续启动稍慢，这是 PyInstaller 单文件应用的正常行为。
4. 如果 Windows 弹出 SmartScreen 提示，请确认文件来源后选择“更多信息 → 仍要运行”。

也可以在 PowerShell 中启动：

```powershell
.\dist\MCPCenter.exe
```

macOS 和 Linux 的 PyInstaller 产物必须在对应系统上构建。Linux 构建完成后可执行：

```bash
chmod +x ./dist/MCPCenter
./dist/MCPCenter
```

macOS 使用 `--windowed` 构建后，可打开生成的 `.app` 应用包：

```bash
open dist/MCPCenter.app
```

### 方式二：从源码启动

环境要求：Windows 10/11、macOS 或 Linux，Python 3.11 或更高版本，并确保 Python 自带 Tkinter：

```bash
python3 -c "import tkinter"
```

Debian/Ubuntu 如果缺少 Tkinter，可先安装系统组件：

```bash
sudo apt install python3 python3-venv python3-tk
```

如果界面中文显示为方框，可安装 Noto 中文字体：

```bash
sudo apt install fonts-noto-cjk
```

macOS 和 Linux 在项目根目录执行：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
```

Windows 在项目根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

以上命令不依赖激活虚拟环境。启动后主窗口会自动执行首次扫描，并读取当前系统对应的客户端配置目录。

### 重新打包（可选）

Windows 打包命令：

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name MCPCenter --icon assets\app.ico --add-data "assets\app.ico;assets" --paths src main.py
```

Linux 打包命令（`--add-data` 使用冒号分隔源路径和目标路径）：

```bash
.venv/bin/python -m pip install pyinstaller
.venv/bin/python -m PyInstaller --noconfirm --clean --onefile --windowed --name MCPCenter --add-data "assets/app.ico:assets" --paths src main.py
```

macOS 使用 `--onedir --windowed` 生成标准 `.app` 应用包：

```bash
.venv/bin/python -m pip install pyinstaller
.venv/bin/python -m PyInstaller --noconfirm --clean --onedir --windowed --name MCPCenter --add-data "assets/app.ico:assets" --paths src main.py
```

打包完成后，Windows 产物位于 `dist\MCPCenter.exe`，Linux 产物为 `dist/MCPCenter`，macOS 产物为 `dist/MCPCenter.app`。PyInstaller 不支持跨平台交叉打包，请分别在目标系统上执行对应命令。

## 使用流程

1. 首次扫描通常在一秒内完成；点击“立即检测”可手动刷新。
2. 点击“管理”选择该 MCP 要启用的 Agent；取消勾选会停用并从对应 Agent 移除，但保留 CC Switch 清单记录。
3. 点击“配置 MCP”新增 HTTP、SSE 或 stdio MCP，并选择要写入的 Agent。
4. 点击“详情”查看来源和脱敏配置；在详情页可进入“管理 Agent”或“删除 MCP”。
5. “删除 MCP”会从全部受管 Agent 和 CC Switch 清单中移除该记录；修改前会自动备份。
6. 使用“配置来源”查看所有候选扫描位置，使用“导出报告”保存脱敏 JSON 诊断文件。
