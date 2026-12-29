# 晨阅 · DailyWeb

一个 100% 本地运行、由本地轻量大模型（Ollama `qwen3.5:4b` 等）驱动的**个人定制化电子报刊与浏览器主页**。

它旨在同时解决「信息过载」与「算法信息茧房」两大痛点：每个内容板块都严格遵循 **75% 无痕公共视野 + 25% 个人兴趣探索** 的物理双轨机制，既让你以“未登录的新设备视角”看见真实公共世界，又保留 25% 贴合你个人品味的深度探索。

---

## 效果预览

| 经典报刊浅色模式 | 深夜护眼深色模式 |
| :---: | :---: |
| ![浅色报刊预览](docs/preview-light.png) | ![深色护眼预览](docs/preview-dark.png) |

---

## 核心特性

- **75% 无痕公共视野 + 25% 个性探索（反信息茧房硬配额）**
  - **公共轨（75%）**：不带任何个人登录 Cookie、不向大模型注入个人画像，仅做客观去噪与中文要点提炼。
  - **个性轨（25%）**：基于个人兴趣画像定向召回与打分，并随日常 👍 / 👎 / 🔖 温和进化，永不污染公共轨。
- **全本地零成本 AI 内核（Ollama）**
  - 专为 4B 级本地小模型优化的小批次结构化 JSON 编排流水线（RTX 3060 Ti 实测全流程约 2 分钟）。
  - 定时更新自动唤醒本地 Ollama，支持在阅读抽屉内与本地模型进行**流式实时伴读问答**。
- **快资讯 + 慢文化，一页杂志排版**
  - 覆盖世界新闻、国内资讯、学术前沿（HF Daily Papers / OpenAlex / Semantic Scholar / Phys.org / Quanta）、科普与文史哲视频（B站高赞热评深读 + YouTube）、热议广场（微博热搜 / 知乎热榜 / Hacker News / V2EX）。
  - 内置校验古诗词/古文离线语料库（杜绝小模型编诗）、**内置可点播日推音乐播放器**（3 首公共破圈 + 1 首个人定制 + 专辑封面）、**每日 3 分钟神经网络中文语音早报**（Microsoft Edge Neural TTS，免费）。
  - 支持 **页内正文抽取阅读 + B站/YouTube 嵌入播放**、**深浅护眼主题（夜间自动深色）**、**一键整版报纸长截屏**（调用本机 Edge 无头渲染）。
- **中文个人资产冷启动导入**
  - 支持输入公开 B站 UID（自动全量遍历所有公开收藏夹）与 QQ音乐公开歌单分享链接，本地大模型自动归纳个人兴趣与乐风画像。
- **按需休眠的本地 RSSHub**
  - 内置 `docker/docker-compose.rsshub.yml`，仅在每日采集阶段自动启动，采集完毕立即 `stop` 休眠（平时占 0 内存 / 0 CPU）。
- **Edge 新标签页扩展 & 手机端 PWA 随身看**
  - 附带 Edge/Chrome MV3 新标签页扩展；支持局域网 / Tailscale 零服务器手机扫码直连、添加到手机主屏幕（PWA）与锁屏音频控制。

---

## 快速开始（Windows）

### 1. 环境准备
- 安装 [Ollama](https://ollama.com/) 并拉取模型：
  ```bash
  ollama pull qwen3.5:4b
  ```
- 安装 [uv](https://docs.astral.sh/uv/)（Python 包管理器）。

### 2. 初始化项目与配置
```powershell
git clone https://github.com/Rcbar/DailyWeb.git
cd DailyWeb

# 安装 Python 依赖
uv sync --python 3.12

# 复制示例配置（按需修改代理、模型或口令）
Copy-Item config.example.json config.json
```

### 3. 启动本地主页与首次更新
1. 双击 `run_server.bat` 启动本地服务，浏览器打开 `http://127.0.0.1:18765`。
2. 点击网页右上角 **「⚙ 设置」** 导入你的 B站 UID 或 QQ音乐歌单链接（可选），然后点击 **「↻ 更新」** 运行首次采集与 AI 编排。

### 4. 配置 Edge 新标签页 & 每天 07:00 自动更新
- **Edge 新标签页**：打开 `edge://extensions/` → 开启「开发人员模式」→「加载解压缩的扩展」→ 选择本项目的 `browser-extension` 目录。
- **每日 07:00 自动更新 & 开机静默自启**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File ".\scripts\setup_scheduler.ps1"
  ```
- **（可选）启用按需休眠本地 RSSHub**：打开 Docker Desktop 后双击一次 `scripts\init_rsshub.bat` 拉取镜像即可。
- **（可选）手机局域网访问放行防火墙**：右键管理员运行 `scripts\allow_firewall.ps1`，再点网页右上角「📱 手机」扫码即可。

---

## 隐私与安全说明

- `.gitignore` 默认排除了 `config.json`、SQLite 数据库（`data/daily_hub.db`）、个人兴趣画像（`data/taste_profile.json`）、原始收藏缓存、日志、语音与长截屏文件，所有个人数据仅保留在你本机硬盘。
- 面向局域网/远程手机访问时，可在网页「⚙ 设置」中配置访问口令（仅对非本机设备生效）。

## License

MIT
