# Antigravity Pro Hub (`agy-hub`)

面向单号或多 **Google AI Pro** 账号的本地桌面看板、等效容量分析引擎与 **5 小时智能错峰签到守护进程**。

- **单号开箱即用，多号无缝扩展**：首次启动默认创建 1 个本机账号（`Pro #1`），单号用户解压双击即可直接查看实时额度、等效 Token 容量与后台自动 5h 签到，无需配置 WSL / SSH / Docker；有多个 Pro 号时随时点 `+ 添加池账号` 扩展。
- **纯本地、零隐私上传**：所有快照、扣减流水、本地会话日志全部保存在本机 SQLite（`%LOCALAPPDATA%\AntigravityProHub\hub.db`）。
- **只走官方接口**：所有额度读取与签到均通过官方 `agy usage --json` 与 `agy -p ... --model gemini-4-hydrogen-low` 完成，不接触、不篡改任何系统凭证库或登录 Token。
- **开箱即用**：提供免 Python 环境的 Windows 桌面便携版（Edge WebView2 + 系统托盘 + Windows 11 暗色标题栏），也可直接以纯 Python 3.10+ 零依赖 Web 模式运行。

---

## 核心特性

### 1. 等效容量与计费结构分析面板
- **单号 100% 周池 / 5h 池等效价值**：基于本地及远端 `transcript.jsonl` 与实时额度快照自动校准，支持同周期 Google 预扣回弹净值修复与低样本保护，避免 1% 临时预扣扭曲估值。
- **窗口等效消耗与扣减**：支持 `当前 5h`、`当前周`、`24h`、`7 天`、`30 天`、`全部` 6 种时间窗口，并支持 **Gemini 池** 与 **3P (Claude/GPT) 池** 切换。
- **缓存命中率 & 双口径容量估算表**：支持在 **「本机 3 天均线」** 与 **「当前窗口」** 两种缓存结构之间一键切换，动态折算 `Gemini 4 Hydrogen / Neon / Carbon`（及 `Claude Sonnet / Opus / Fable`）加权单价、单号 100% 周/5h 容量和当前筛选范围预计剩余 Token。

### 2. 「本机当前使用」与「Pro 账号池」双栏解耦架构
- **本机独立识别与防串号保护**：退出重登切换账号后，通过 `weekly_reset` 时间戳指纹（及可选官方 `statusLine` 邮箱上报）自动识别当前归属槽位；遇到未见过的新账号会先隔离快照并提示一键确认，绝不污染原账号历史数据。
- **智能下个切入推荐**：综合 5h 临近重置余量与周池临近过期紧迫度，自动推荐最值得优先消耗的下一个 Pro 账号。

### 3. 5 小时智能自动签到（含错峰与防风控保护）
- **精准识别休眠周期**：同时识别 `1970-01-01` 纪元时间戳与 Google 在满血 `100%` 时返回的滚动占位 `now + 5h`，未进入倒计时即自动用最省额度的 `gemini-4-hydrogen-low` 激活新一轮 5h 重置周期。
- **多号错峰 + 随机抖动 + Prompt 池**：自动拉开多个账号的 5h 重置间距（默认 `≥ 60 分钟`），配合 `30–180s` 随机抖动与极短随机 Prompt 池，避免多号齐发。
- **安全护栏与异常告警**：支持低周池停签保护（默认 `≤ 5%` 停签）、可选静音时段、连续失败桌面托盘弹窗及多平台 Webhook 推送（飞书 / 钉钉 / 企业微信 / Telegram / Server酱 / 通用 JSON）。

---

## 快速开始

### 方式 A：直接运行 Windows 便携桌面版（推荐，无需装 Python）
1. 前往 [Releases](https://github.com/leoncc9/agy-hub/releases) 下载最新版 Windows 便携压缩包（`AntigravityProHub-*-win-x64.zip`）并解压到任意目录。
2. 双击 `AntigravityProHub.exe` 启动（需本机已安装官方 `agy` CLI）。
3. 点击窗口右上角 `×` 会最小化到系统托盘持续后台守护；在右上角 **设置** 中可一键开启 **Windows 开机自启**。

### 方式 B：从源码运行 / 自行打包桌面版

**纯 Web 模式（零第三方依赖，仅需 Python 3.10+）**：
```powershell
git clone https://github.com/leoncc9/agy-hub.git
cd agy-hub
python server.py --host 127.0.0.1 --port 8787
```
浏览器打开 `http://127.0.0.1:8787` 即可使用。

**自行打包 Windows 桌面应用（含可选桌面快捷方式）**：
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop_exe.ps1 -CreateDesktopShortcut
```

---

## 接入多 Pro 账号的 6 种官方隔离通道

由于官方 `agy` 在单个 OS 用户凭证库中仅保存 1 个登录态，本项目支持以下隔离方式汇总到同一面板：

| 通道 | 适用场景 | 切走本机后 24/7 自动签到 |
| :--- | :--- | :---: |
| **仅本机切换 (`local_only`)** | 手动退出重登切号，仅在切到本机时更新 | — |
| **WSL 多用户 (`wsl`)**（推荐） | 单台 Windows 通过 `Ubuntu-24.04` 多 Linux 用户共享 1 份 `/usr/local/bin/agy` | 支持 |
| **SSH 远程主机 (`ssh`)** | 免密 SSH 直连远端 Linux/VPS 执行官方 `agy` | 支持 |
| **InstaBox (`instabox`)** | 通过 `wsl ... ib exec <box>` 只读采集远程工作机额度与日志 | 支持 |
| **Docker 容器 (`docker`)** | 配套 `docker/docker-compose.yml` 一键隔离多容器 | 支持 |
| **HTTP Pull / Push (`node_agent.py`)** | 零依赖单文件 Agent，适配内网/NAT 机器主动上报或拉取 | 支持 |

### WSL 单机多开快速指引
```powershell
# 1. 在 Ubuntu-24.04 中安装一份共享原生 Linux agy 并创建隔离用户
powershell -ExecutionPolicy Bypass -File scripts\setup_wsl_nodes.ps1 -Users agypro1,agypro2,agypro3,agypro4

# 2. 分别为每个隔离用户完成一次官方 OAuth 登录
wsl -d Ubuntu-24.04 -u agypro2 -- /usr/local/bin/agy login --no-browser
wsl -d Ubuntu-24.04 -u agypro3 -- /usr/local/bin/agy login --no-browser
wsl -d Ubuntu-24.04 -u agypro4 -- /usr/local/bin/agy login --no-browser
```
随后在看板对应账号卡片点击 **配置 → 选择 `WSL` → 填入隔离用户名 → 测试连接 → 保存** 即可。

---

## 测试

```powershell
python -m unittest discover -s tests -v
node --check web\app.js
```

## License

[MIT](LICENSE)
