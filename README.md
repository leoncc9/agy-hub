# Antigravity Pro Hub (`agy-hub`)

给 **Google Antigravity（反重力）** 用户做的本地桌面小助手——一眼看清剩余额度、折合多少 Token、缓存省了多少钱，还能**每 5 小时自动帮你“打卡签到”**，不错过每一轮免费刷新额度。

- **单号开箱即用，多号无缝扩展**：只有 1 个号解压双击就能用；有多个 Pro 号也能集中管理、自动错峰签到。
- **Windows 绿色免安装**：下载压缩包解压即用，无需装 Python；macOS / Linux 也支持浏览器模式。
- **纯本地、只走官方工具**：所有统计保存在你自己的电脑里，不上传任何数据，不碰密码和登录凭证，所有查额度与签到全部通过官方 `agy` 完成。

> **👉 前往下载最新 Windows 便携版：[Releases 最新版本](https://github.com/leoncc9/agy-hub/releases/latest)**

---

## 它能帮你解决什么问题？

1. **⏰ 5 小时自动签到（核心功能）**
   Antigravity 的 5 小时额度有个特点：**只要你不用（满血 100% 休眠），倒计时就不会开始**。本工具在后台发现额度处于休眠状态时，会自动用最省额度的 `Gemini 4 Hydrogen` 发一句极短的 `OK`（几乎不扣额度），帮你触发新一轮 5 小时重置倒计时。
2. **📊 看懂剩余额度到底能聊多久**
   光看“还剩 65%”很难有概念。工具会结合你自己的本地对话记录，自动算出一整个周池 / 5h 池的等效美元价值、缓存命中率，以及还能跑多少亿 `Gemini 4 Hydrogen / Neon / Carbon`（或 Claude/GPT）Token。
3. **🔒 隐私打码 & 挂托盘静音守护**
   右上角一键「邮箱打码」方便截图分享；关掉窗口自动缩到右下角系统托盘运行，后台操作完全隐藏、不弹黑框打扰。
4. **🔄 多号统一看板（单号用户可跳过）**
   如果你有多个 Pro 账号，可以把它们汇总到同一个面板里看总剩余容量，支持防串号保护、智能推荐下一个切哪个号，以及多号自动错峰签到。

---

## 小白 3 步快速上手（Windows 单号版）

> **准备条件**：Windows 10 / 11 电脑，能正常访问 Google（代理/梯子已开启）。

### 第 1 步：安装官方 `agy` 命令行（30 秒，仅需一次）

> **为什么需要这一步？**
> 即使你平时**只用桌面端 Antigravity App**，也必须补装这个官方命令行，因为本工具靠它查额度和自动签到。装完以后你**平时照常用桌面端就行**，完全不用在命令行里聊天——桌面端的对话记录会自动被统计进来。

1. 按键盘 **`Win + X`**，选择 **「终端」** 或 **「Windows PowerShell」**。
2. 复制下面这行官方安装命令，粘贴进去按 **回车**：
   ```powershell
   irm https://antigravity.google/cli/install.ps1 | iex
   ```
3. 装完后**关掉当前窗口，重新打开一个新的 PowerShell**，输入下面命令按回车检查：
   ```powershell
   agy usage
   ```
   - ✅ 如果直接显示了 `Gemini Models ... Weekly Limit Remaining ...` 百分比 → **成功！直接进入第 2 步。**
   - 🔑 如果提示 `Please sign in` → 输入 `agy` 回车，按提示在浏览器里登录你那个 Google 账号，登完后按两次 `Ctrl + D` 退出，再输入 `agy usage` 确认能看到额度即可。

### 第 2 步：下载并打开本工具

1. 打开 **[GitHub Releases 最新版页面](https://github.com/leoncc9/agy-hub/releases/latest)**，下载文件名类似 `AntigravityProHub-v1.x.x-win-x64.zip` 的压缩包。
2. 把压缩包**解压到一个固定文件夹**（例如 `D:\Tools\AntigravityProHub`）。
   > ⚠️ 不要在压缩包预览窗口里直接双击运行，一定要先解压！
3. 打开解压后的文件夹，双击 **`AntigravityProHub.exe`** 启动。
   > 💡 如果 Windows 弹出「Windows 已保护你的电脑」（SmartScreen 提示），点击 **「更多信息」→「仍要运行」** 即可（开源免费工具未购买商业签名，所有代码均在本仓库公开可查）。

### 第 3 步：挂在后台自动签到

- 首次打开默认就是干净的 **单号本机模式（`Pro #1`）**，软件会自动同步一次你的实时额度并扫描历史对话。
- 确认右上角 **「全局 5h 自动签到」** 开关处于开启状态即可。
- 点窗口右上角 **`×`** 不会退出，而是最小化到屏幕右下角**系统托盘**继续后台巡检（右键托盘图标可重新打开或彻底退出）。
- 建议点右上角 **「设置」→ 开启「Windows 开机自启」**，以后开机就会静默缩在托盘里帮你自动签到。

---

## 界面常用功能速览

| 位置 / 名称 | 作用说明 |
| :--- | :--- |
| **全局 5h 自动签到** | 总开关。开启后当任意已启用账号的 5h 池满血未激活时，会自动触发极简签到启动倒计时。 |
| **同步全部 / 同步本机** | 立即拉取最新剩余额度并扫描新的本地对话记录。 |
| **一键补签** | 立即检查所有休眠账号，马上补签一次（已在倒计时中的不会重复签）。 |
| **邮箱打码** | 默认开启，自动隐藏界面里的邮箱地址，方便截图分享。 |
| **本机 3 天均线 / 当前窗口** | 切换容量估算表的缓存命中率口径。推荐保持默认的 **「本机 3 天均线」**，数值更稳。 |
| **周池剩余 / 5h 池剩余** | 切换表格最右侧一列是按「周池剩余额度」还是「5h 池剩余额度」估算剩余 Token。 |
| **同档 Pro 参考** | 刚切新号或刚用了几个点时，为防误差会先借用池内已校准同档 Pro 的单价，用多了自动切换为实测校准。 |

---

## 常见问题（FAQ）

<details>
<summary><strong>Q1：我平时只用桌面端 Antigravity，装完 agy CLI 后需要用命令行聊天吗？</strong></summary>

不需要。装 `agy` CLI 只是给本工具提供官方的查额度与签到通道。你平时照常打开桌面端 Antigravity 聊天写代码，本工具会自动读取桌面端的对话日志（`~/.gemini/antigravity/brain`）来计算消耗和缓存命中率。
</details>

<details>
<summary><strong>Q2：安全吗？会盗号或导致封号吗？</strong></summary>

- **不碰账号密码**：软件 100% 运行在你自己电脑上，所有数据存在 `%LOCALAPPDATA%\AntigravityProHub\hub.db`，不会读取或篡改任何系统凭证，也不会向任何第三方服务器上传数据。
- **模拟正常轻度使用**：签到仅通过官方 `agy` 命令行触发，且默认开启 `30–180 秒` 随机抖动、随机极短提示词池、低周池保护（周池 `≤ 5%` 自动停签）以及多号错峰间距（默认 `≥ 60 分钟`）。
</details>

<details>
<summary><strong>Q3：为什么刚打开时「等效价值」显示 <code>--</code> 或提示「初测估算」？</strong></summary>

等效价值需要用「真实对话消费 ÷ 真实扣掉的额度比例」倒推出来。如果这个号还几乎没用过（例如周额度只扣了不到 5% 或消费不到 $3），就没有足够样本校准；你正常用上一段时间后数值会自动出现并越来越准。
</details>

<details>
<summary><strong>Q4：为什么偶尔看到额度多掉了约 1%，过几分钟又涨回来了？</strong></summary>

这是 Google 后端在对话运行期间的**临时预扣（约 1%）**，等本轮对话结束几分钟后会自动退回。属于正常现象，本工具已针对这种回弹做过净值与防失真处理。
</details>

<details>
<summary><strong>Q5：报错 <code>Please sign in</code> 或 <code>EOF</code> 怎么办？</strong></summary>

- 刚开机或刚切代理节点时，若外网 / TUN 代理还没完全连通，OAuth 令牌刷新会暂时失败并报这两个错；等代理恢复正常后，工具会自动重试恢复。
- 如果代理明明正常却一直报 `Please sign in`，打开 PowerShell 运行一次 `agy` 重新登录即可。
</details>

<details>
<summary><strong>Q6：macOS 或 Linux 电脑能用吗？</strong></summary>

可以！macOS / Linux 无需打包桌面端，只要装好官方 `agy` CLI 和 Python 3.10+（**不需要装任何第三方依赖包**）：
```bash
# 1. 安装官方 agy CLI（如未安装）
curl -fsSL https://antigravity.google/cli/install.sh | bash

# 2. 克隆并启动 Web 看板
git clone https://github.com/leoncc9/agy-hub.git
cd agy-hub
python3 server.py --host 127.0.0.1 --port 8787
```
浏览器打开 `http://127.0.0.1:8787` 即可使用全部功能。
</details>

---

## 多账号进阶玩法（可选，单号用户无需配置）

点击面板里的 **`+ 添加池账号`** 即可随时扩充多个 Pro 账号。官方 `agy` 在单个系统用户下只保留 1 个登录态，本项目支持以下几种官方隔离方式汇总到同一看板：

| 方式 | 适合谁 | 切走本机后能否 24/7 自动签到 |
| :--- | :--- | :---: |
| **仅本机切换 (`local_only`)** | 手动退出重登切号，最省事 | 仅当前登录号 |
| **WSL 多用户 (`wsl`)**（推荐） | Windows 单机挂多个号，在 Ubuntu 里给每个号建独立 Linux 用户 | 支持 |
| **SSH 远程主机 (`ssh`)** | 有多台 Linux 服务器 / VPS，免密 SSH 拉取 | 支持 |
| **InstaBox (`instabox`)** | 通过 `wsl ... ib exec <box>` 只读采集远程工作机额度与日志 | 支持 |
| **Docker 容器 (`docker`)** | 使用 `docker/docker-compose.yml` 隔离多容器 | 支持 |
| **HTTP Pull / Push (`node_agent.py`)** | 零依赖单文件 Agent，适合内网/跨机器上报 | 支持 |

<details>
<summary><strong>展开查看：Windows 单机 WSL 多开 4 个号的快速步骤</strong></summary>

1. 先确保 Windows 已安装 WSL2 及 `Ubuntu-24.04`。
2. 在项目根目录的 PowerShell 运行一键脚本，安装共享的原生 Linux `agy` 并创建隔离用户：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\setup_wsl_nodes.ps1 -Users agypro1,agypro2,agypro3,agypro4
   ```
3. 分别为每个隔离用户完成一次官方 OAuth 登录：
   ```powershell
   wsl -d Ubuntu-24.04 -u agypro2 -- /usr/local/bin/agy login --no-browser
   wsl -d Ubuntu-24.04 -u agypro3 -- /usr/local/bin/agy login --no-browser
   wsl -d Ubuntu-24.04 -u agypro4 -- /usr/local/bin/agy login --no-browser
   ```
4. 在看板里点 **`+ 添加池账号`**（或对应卡片的 **「配置」**）→ 通道选 **`WSL`** → 填入隔离用户名（如 `agypro2`）→ 点击 **「测试连接」→「保存」** 即可。
</details>

---

## 开发者：源码运行、自行打包与测试

<details>
<summary><strong>展开查看源码运行与打包命令</strong></summary>

**纯 Web 模式运行（零第三方依赖，仅需 Python 3.10+）**：
```powershell
git clone https://github.com/leoncc9/agy-hub.git
cd agy-hub
python server.py --host 127.0.0.1 --port 8787
```

**自行打包 Windows 桌面应用（含创建桌面快捷方式）**：
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop_exe.ps1 -CreateDesktopShortcut
```

**运行单元测试与前端语法检查**：
```powershell
python -m unittest discover -s tests -v
node --check web\app.js
```
</details>

---

## License

[MIT](LICENSE)
