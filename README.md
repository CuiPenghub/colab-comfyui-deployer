# colab-comfyui-deployer — Google Colab ComfyUI 一键部署与首图生成 Skill

面向**初次使用 Antigravity 与 Google Colab** 的用户设计，帮助你在无需复杂折腾的前提下，从零自动完成本机 CLI 环境搭建、Google Drive 分层持久化、低延迟 SSH 本地访问、官方模板精确审计与高速直拉模型，并一步步产出第一张图片。

## 核心亮点

- **首次启用贴心引导**：用户安装并首次触发时，Agent 会主动发送一份清晰的使用说明及 **Colab 全机型消耗与每月 1,000 CU 折算对照表**（含 CPU / T4 / L4 / A100 / G4 / H100 / TPU），并在检测到本机未安装 `colab` CLI 时先询问是否代为一键安装。
- **本机零门槛自检**：自动处理 Apple Silicon (`arm64`) 架构错配、macOS Python 3.x 免 `sudo` 根证书修复、本地代理自动探测，并在首次未登录时安全引导而不卡死终端。
- **本地 SSD 多文件并发直拉 + `drive/` 前缀视图**：公开大模型默认通过多文件并发（默认 3 路 × `aria2c -x 8 -s 8`）直连 HuggingFace 拉入本地盘命中官方模板；Google Drive 模型通过 `drive/` 前缀视图只作分层可见备份，告别慢速 FUSE 卡死与 SQLite 锁库。
- **只拉目标模板，精确零浪费**：严格按 ComfyUI 官方内置模板 JSON 声明并通过 `TEMPLATE_EXACT` 仅锁定用户真正要跑的目标模板，不额外拉取未用到的变体权重；配合 DynamicVRAM 让常见 16–24 GB 显存直接运行高质量默认权重。
- **极速 SSH 压缩转发**：一键自动化写入专属密钥与 `~/.ssh/config`，通过 `ssh -C -N -L 127.0.0.1:8188:127.0.0.1:8188` 把节点与模板加载延迟从 ~20 秒压缩至 0.4–0.6 秒。
- **2 分钟极速恢复与资产索引**：默认开启 `--enable-assets` 自动索引全部历史生成图；关机后下次开机只需 3 步恢复全部工作流、节点与设置。

## 前置条件

- **本机系统**：macOS（Apple Silicon / Intel）、Linux、Windows 原生 PowerShell 或 Windows WSL2
- **基础工具**：Python 3.10+、OpenSSH（`ssh` / `ssh-keygen`，Windows 10/11 默认内置 OpenSSH 客户端）
- **Google 账号**：已开通 Google Colab（推荐 Colab Pro / Pay-As-You-Go 以获得 L4 / A100 等 GPU 配额）与足够的 Google Drive 存储空间（**挂载 Google Drive 为必选步骤**，用于持久化保存生成素材、工作流、插件清单与恢复配置）

## 安装方式

将收到的 `colab-comfyui-deployer.zip` 解压到以下任意一个 Antigravity Skill 扫描目录（二选一）：

### 方式一：全局安装（推荐，所有对话直接可用）

```bash
mkdir -p ~/.gemini/config/skills
unzip -q colab-comfyui-deployer.zip -d ~/.gemini/config/skills/
```

解压后最终路径为 `~/.gemini/config/skills/colab-comfyui-deployer/SKILL.md`。

### 方式二：仅在当前项目中使用

```bash
mkdir -p .agents/skills
unzip -q colab-comfyui-deployer.zip -d .agents/skills/
```

解压后最终路径为 `<你的项目>/.agents/skills/colab-comfyui-deployer/SKILL.md`。

## 开箱即用对话示例

安装并刷新或新开一个 Antigravity 对话后，直接发送如下提示词即可触发本 Skill：

1. **首次启用 / 从零部署并出图（推荐先让 Agent 给说明和机型表）**
   > 我刚装好 colab-comfyui-deployer 技能，请先发我使用说明和 Colab 各机型费用折算表，检查我本机环境并引导我从零部署 ComfyUI。
2. **在已装好环境中拉取新模型**
   > 请先核对 ComfyUI 官方模板需要的精确文件，再高速下载 `krea2` / `moss` / `qwen_image_2` 所需的全套模型到本地盘。
3. **关机后快速恢复上次环境**
   > 我之前按这个 Skill 部署过 Colab ComfyUI，请帮我重新开机并恢复上次的 ComfyUI 环境和工作流。

## 目录结构说明

- [SKILL.md](./SKILL.md) — Skill 主指令与 Phase 0 → Phase 7 完整部署流程
- [setup_local_colab_cli.sh](./scripts/setup_local_colab_cli.sh) / [setup_local_colab_cli.ps1](./scripts/setup_local_colab_cli.ps1) — 本机 `google-colab-cli` 安装、CA 证书修复、代理探测与非阻塞登录检测（分别为 macOS/Linux/WSL2 与 Windows 原生 PowerShell 版本）
- [setup_ssh_config.sh](./scripts/setup_ssh_config.sh) / [setup_ssh_config.ps1](./scripts/setup_ssh_config.ps1) — 幂等创建 Colab 专用 SSH 密钥与 `~/.ssh/config`（自动保留已有配置与权限保护，分别对应 Unix/WSL2 与 Windows 原生 PowerShell）
- [deploy_comfyui_vm.py](./scripts/deploy_comfyui_vm.py) — Colab VM 一键部署 ComfyUI、Crystools、Drive 分层目录及运维脚本
- [inspect_official_templates.py](./scripts/inspect_official_templates.py) — 扫描官方模板 JSON、支持 `TEMPLATE_EXACT` 只锁定目标模板并生成精确清单
- [pull_models_fast.py](./scripts/pull_models_fast.py) — HuggingFace Range 与总空间预检、多文件并发直拉本地盘（`--concurrency 3`）及可选串行 Drive 备份
- [launch_pull_detached.py](./scripts/launch_pull_detached.py) — 在 VM 上以 `start_new_session=True` 脱离 Jupyter 内核启动后台模型下载
- [verify_first_image_ready.py](./scripts/verify_first_image_ready.py) — VM 侧与本机隧道侧双端延迟与路径解析验收脚本
- [troubleshooting.md](./references/troubleshooting.md) — 17 条实战故障排查与避坑手册
- [model-presets-and-gpu-guide.md](./references/model-presets-and-gpu-guide.md) — GPU 选型、6 大模型家族对比与新手出图 5 步指南

## 隐私与安全声明

- 本技能包完全开源透明，**不包含任何预设账号、个人路径、SSH 私钥、Cloudflare 隧道或 HuggingFace Token**；
- [setup_ssh_config.sh](./scripts/setup_ssh_config.sh) 使用专用 `~/.ssh/colab_ed25519` 并仅通过标记区块维护 `colab-<session>`，修改前会自动备份原有 `~/.ssh/config`（`~/.ssh/config.bak.colab-comfyui`），绝不覆盖你现有的其他服务器密钥与配置；
- 若你后续拉取 HuggingFace 受限（Gated）模型，临时只读 Token 仅通过 `0600` 临时文件传参并在脚本 `finally` 中双端物理删除，拉取完成后会提醒你第一时间在网页吊销。
