# AGY Hub

Google Antigravity 额度看板与 5 小时自动签到工具，支持 Windows 桌面端（托盘常驻）与 macOS / Linux 浏览器模式。

- **5 小时自动签到**：5h 额度处于 100% 未激活状态时，倒计时不会自动开始。后台会用低耗模型发一条极简指令触发新一轮重置计时。
- **额度折算**：结合本地对话日志计算周池 / 5h 池的等效美元价值、缓存命中率，以及各模型预计剩余 Token（支持 Gemini 4 Hydrogen / Helium / Neon / Carbon 与 3P 模型）。
- **单号开箱即用，多号按需扩展**：默认单号本机模式，支持随时添加多账号并开启自动错峰签到、5h 重置时钟分布与切号推荐。
- **纯本地运行**：所有数据保存在本地 SQLite，查额度与签到均调用官方 `agy` CLI，支持深色 / 浅色外观切换与邮箱打码。

下载 Windows 便携版：[Releases 最新版本](https://github.com/leoncc9/agy-hub/releases/latest)

---

## 快速开始（Windows）

需要 Windows 10 / 11，且本机可正常访问 Google。

### 1. 安装官方 `agy` CLI（仅需一次）

即使平时只使用桌面端 Antigravity App，也需要安装 `agy` CLI 作为查额度与签到的官方通道。装完后日常仍正常使用桌面端即可，桌面端的对话日志会自动纳入统计。

1. 按 `Win + X` 打开「终端」或「Windows PowerShell」。
2. 执行官方安装命令：
   ```powershell
   irm https://antigravity.google/cli/install.ps1 | iex
   ```
3. 重开一个新的 PowerShell 窗口，检查安装结果：
   ```powershell
   agy usage
   ```
   - 能看到 `Gemini Models ... Weekly Limit Remaining ...` 百分比即可继续下一步。
   - 若提示 `Please sign in`，运行 `agy` 按提示在浏览器登录账号，完成后按两次 `Ctrl + D` 退出，再运行 `agy usage` 确认。

### 2. 解压并启动

1. 前往 [Releases 最新版本](https://github.com/leoncc9/agy-hub/releases/latest) 下载 `AGYHub-v2.x.x-win-x64.zip`。
2. **解压到固定目录**（如 `D:\Tools\AGYHub`，不要在压缩包内直接双击运行）。
3. 双击 `AntigravityProHub.exe` 启动。若触发 Windows SmartScreen 提示，点「更多信息」→「仍要运行」。

### 3. 挂在托盘运行

- 首次启动默认为单号本机模式（`Pro #1`），会自动同步额度并扫描本地历史日志。
- 保持顶部 **「5h 自动签到」** 开启即可。点窗口关闭按钮会最小化到右下角系统托盘继续后台巡检，右键托盘图标可重新打开或彻底退出。
- 如需开机后台自动运行，可在右上角 **「设置 → 系统与定价」** 开启 **「Windows 开机自动启动」**。

---

## 界面说明

| 功能 | 说明 |
| :--- | :--- |
| **5h 自动签到** | 总开关。开启后当已启用账号的 5h 池未激活时自动触发签到。 |
| **同步全部 / 同步本机** | 立即拉取最新额度快照并扫描新增对话日志（快捷键 `R`）。 |
| **一键补签** | 对所有已启用且未进入 5h 倒计时的账号立即补签一次。 |
| **邮箱打码** | 默认开启，隐藏界面中的完整邮箱地址，方便截图（快捷键 `M`）。 |
| **深色 / 浅色外观** | 切换界面及 Windows 标题栏主题。 |
| **本机30天均线 / 当前窗口** | 切换容量表的缓存命中率折算口径，默认按本机近 30 天均值计算。 |
| **周池剩余 / 5h 池剩余** | 切换容量表最右列按周池或 5h 池剩余额度折算。 |
| **按日期查看消耗** | 在「每日消耗与计费结构」卡片右上角选择日期或直接点击柱状图，查看任意单日的费用、缓存命中率与模型分布。 |
| **同档 Pro 参考** | 新号或当前周期消耗很少时，先借用池内已校准的同档账号单价，样本充足后自动切换为实测校准。 |

---

## 常见问题

<details>
<summary><strong>只用桌面端 Antigravity，装完 agy CLI 后需要用命令行聊天吗？</strong></summary>

不需要。`agy` CLI 只用来查询额度和发送签到请求，平时照常用桌面端，本地对话日志（`~/.gemini/antigravity/brain`）会自动被统计。
</details>

<details>
<summary><strong>数据保存在哪里？会修改登录凭证吗？</strong></summary>

所有数据存在本地 `%LOCALAPPDATA%\AntigravityProHub\hub.db`，不上传到任何第三方服务器，也不读取或修改账号密码和登录凭据。
</details>

<details>
<summary><strong>刚打开时等效价值显示 <code>--</code> 或「初测估算」？</strong></summary>

等效价值由「真实对话费用 ÷ 扣减的额度比例」反推。当账号用量还很少（周池扣减不足 5% 或消费不足 $3）时样本不足，正常使用一段时间后会自动校准。
</details>

<details>
<summary><strong>额度偶尔多掉约 1%，过几分钟又涨回来？</strong></summary>

Google 后端在请求期间会有约 1% 的临时预扣，结束后几分钟退回。程序已对这类小幅回弹做净值处理，不会干扰统计。
</details>

<details>
<summary><strong>出现 <code>Please sign in</code> 或 <code>EOF</code> 报错？</strong></summary>

开机或切换代理节点时，若外网或 TUN 尚未连通，OAuth 刷新会暂时失败；网络恢复后会自动重试。若代理正常仍持续报 `Please sign in`，在 PowerShell 运行 `agy` 重新登录即可。
</details>

<details>
<summary><strong>macOS / Linux 如何使用？</strong></summary>

无需打包桌面端，安装官方 `agy` CLI 和 Python 3.10+ 即可（零第三方依赖）：
```bash
curl -fsSL https://antigravity.google/cli/install.sh | bash
git clone https://github.com/leoncc9/agy-hub.git
cd agy-hub
python3 server.py --host 127.0.0.1 --port 8787
```
浏览器打开 `http://127.0.0.1:8787`。
</details>

---

## 多账号配置（可选）

点击 **`+ 添加池账号`** 可将多个账号汇总到同一面板。由于官方 `agy` 在单个系统用户下只保留一个登录态，多账号支持以下接入方式：

| 方式 | 说明 | 切走本机后自动签到 |
| :--- | :--- | :---: |
| **仅本机 (`local_only`)** | 手动切换本机登录账号，带切号防串号保护 | 仅当前登录号 |
| **WSL 多用户 (`wsl`)** | Windows 单机通过 WSL 创建独立 Linux 用户隔离登录态（推荐） | 支持 |
| **SSH 远程主机 (`ssh`)** | 通过免密 SSH 连接远程 Linux / VPS 拉取 | 支持 |
| **InstaBox (`instabox`)** | 通过 `wsl ... ib exec <box>` 读取远程工作机 | 支持 |
| **Docker 容器 (`docker`)** | 使用 `docker/docker-compose.yml` 隔离多容器 | 支持 |
| **HTTP Pull / Push (`node_agent.py`)** | 零依赖单文件 Agent，适合跨机器或内网上报 | 支持 |

<details>
<summary><strong>Windows 单机 WSL 多用户配置步骤</strong></summary>

1. 确保已安装 WSL2 和 `Ubuntu-24.04`。
2. 在项目根目录运行脚本，安装共享 Linux `agy` 并按需创建隔离用户：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\setup_wsl_nodes.ps1 -Users agypro1,agypro2,agypro3
   ```
3. 为每个用户完成一次登录：
   ```powershell
   wsl -d Ubuntu-24.04 -u agypro2 -- /usr/local/bin/agy login --no-browser
   wsl -d Ubuntu-24.04 -u agypro3 -- /usr/local/bin/agy login --no-browser
   ```
4. 在面板点 **`+ 添加池账号`** → 后台节点方式选 **`WSL 多用户`** → 填入用户名 → 点击 **「测试连接」** 并保存。
</details>

---

## 源码运行与打包

<details>
<summary><strong>查看命令</strong></summary>

**Web 模式（Python 3.10+，无第三方依赖）**：
```powershell
git clone https://github.com/leoncc9/agy-hub.git
cd agy-hub
python server.py --host 127.0.0.1 --port 8787
```

**打包 Windows 桌面端（含桌面快捷方式）**：
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop_exe.ps1 -CreateDesktopShortcut
```

**运行测试与前端语法检查**：
```powershell
python -m unittest discover -s tests -v
node --check web\app.js
```
</details>

---

## License

[MIT](LICENSE)
