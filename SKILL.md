---
name: colab-comfyui-deployer
description: 面向首次接触 Antigravity 与 Google Colab 的用户，从零部署可运行的 ComfyUI 环境：首次启用时主动发送上手使用说明与全部 Colab 机型消耗及每月 1,000 CU 折算对照表，并在本机尚未安装 Colab CLI 时主动询问是否一键安装；随后自动处理代理/CA 坑、挂载 Google Drive 并建立本地高速盘与 drive/ 前缀视图分层、开启官方 --enable-assets 持久化资产索引、建立 SSH -C -L 最低延迟本地转发、仅锁定目标官方模板再多文件并发直拉精确权重，最后引导用户顺利生成第一张图片。触发词：Colab 部署 ComfyUI、云端 ComfyUI、colab 生图、从零搭 ComfyUI、Colab GPU 跑图、恢复 ComfyUI 环境。
---

# Colab ComfyUI 一键部署与首图生成 Skill

本 Skill 沉淀了在 Google Colab 上从零部署稳定、高速、可持久化 ComfyUI 环境的最佳实践，专门针对**初次使用 Antigravity（反重力）和 Google Colab** 的用户设计。

> **路径、命令与环境约定（必读）**：
> - **`<SKILL_DIR>`**：本 `SKILL.md` 所在目录的绝对路径（无论用户安装于全局 `~/.gemini/config/skills/colab-comfyui-deployer` 还是项目 `.agents/skills/colab-comfyui-deployer`，请一律先定位此目录再拼接脚本路径）。
> - **`COLAB_BIN`**：
>   - **macOS / Linux / WSL2**：默认指向 `$HOME/.local/bin/colab`（建议在执行各阶段命令前先设置 `COLAB_BIN="${COLAB_BIN:-$HOME/.local/bin/colab}"`）；
>   - **Windows 原生 PowerShell**：默认指向 `$env:USERPROFILE\.local\share\google-colab-cli\Scripts\colab.exe`（并在 `$env:USERPROFILE\.local\bin\colab.cmd` 生成快捷入口；执行前可先设置 `$COLAB_BIN = if ($env:COLAB_BIN) { $env:COLAB_BIN } else { "$env:USERPROFILE\.local\share\google-colab-cli\Scripts\colab.exe" }`）。
> - **适用平台与自包含性**：支持 **macOS（Apple Silicon / Intel）、Linux、Windows 原生 PowerShell 与 Windows WSL2**；本 Skill 完全自包含，不依赖用户提前安装其他 Colab 相关 Skill。
> - 遇到本机报错、网络代理断连、内核卡死、Drive 限速或回环代理拦截，查阅 [故障排查与避坑手册](./references/troubleshooting.md)。
> - 帮新手选 GPU 档位或推荐第一套生图模型时，查阅 [GPU 选型、模型推荐与首图生成指南](./references/model-presets-and-gpu-guide.md)。

---

## 六条核心铁律（务必遵守）

1. **绝不覆盖 Colab 原生 CUDA PyTorch**：安装 ComfyUI 及所有 `custom_nodes` 依赖前，必须过滤 `torch`、`torchvision`、`torchaudio`，否则会破坏预装 CUDA 环境或浪费数分钟重装 wheel。
2. **只拉目标模板，绝不盲猜或贪多降级**：用户选定模型后，先在 VM 上运行 [inspect_official_templates.py](./scripts/inspect_official_templates.py) 用 `TEMPLATE_KEYWORDS` 浏览族内可选模板，再用 `TEMPLATE_EXACT=<目标模板.json>` 精确锁定只拉用户真正要跑的那 1 个目标模板（避免顺带拉下未请求的 base / int8 / ControlNet 变体），严格按 `properties.models` 声明的**精确文件名和 URL** 下载（ComfyUI 已启用 `comfy-aimdo` DynamicVRAM，常见 16–24 GB 显存可直接加载模板默认的 BF16/INT8 权重）。
3. **“本地盘多文件并发直拉 + `drive/` 前缀视图”双层架构**：
   - 实测 Colab 机房通过 [pull_models_fast.py](./scripts/pull_models_fast.py)（默认 3 文件并发 × `aria2c -x 8 -s 8`）直连 HuggingFace（GCP CDN）总吞吐极高，而 Google Drive FUSE（`/content/drive`）回读仅 **45–60 MiB/s**（高负载时更会跌到 `<5 MiB/s`）。
   - 因此：**公开大模型默认按需直拉到本地 `/content/ComfyUI/models/`**（保留**无前缀原文件名**，100% 自动命中官方模板且零 FUSE 卡顿）；**Google Drive 挂载通过 `/content/ComfyUI/drive_models_view/<类别>/drive` 符号链接 + `is_default: false` 实现**，让 Drive 模型在下拉框中统一显示 `drive/<文件名>` 前缀一眼区分，且不抢占本地模型优先级。
   - **SQLite 数据库与管理器状态留本地，成图与工作流放 Drive**：`output/`、`input/` 与 `user/default/workflows/` 软链到 Drive 持久化；`user/`（含 `comfyui.db`）和 `user/__manager/` 保留在本地 SSD，避免 DriveFS 文件锁导致 SQLite 损坏或卡死。
4. **SSH `-C -L` 本地转发优先，`trycloudflare` 仅作兜底**：实测加载 `/object_info`（~2.3 MB），`trycloudflare.com` 耗时 ~20s，而使用 [setup_ssh_config.sh](./scripts/setup_ssh_config.sh) 配好 `ssh -C -N -L 127.0.0.1:8188:127.0.0.1:8188` 压缩隧道仅 **0.4–0.6s**（模型列表 API **~150ms**）。注意 Colab 限制单运行时并发 SSH 连接（常见上限为 1，第二条连接会返回 `HTTP 429`），因此 SSH 连接专留给端口转发守护进程，脚本执行走 `colab exec`。
5. **交互命令交由用户，长下载必须 Detached 后台运行**：
   - `colab drivemount`、`oauth2` 复制粘贴授权以及 `gcloud auth` 需要 TTY/浏览器授权，必须提供准确命令让用户在自己的终端运行，Agent 不得代跑阻塞。
   - 所有大文件下载必须上传 [pull_models_fast.py](./scripts/pull_models_fast.py) 并使用 [launch_pull_detached.py](./scripts/launch_pull_detached.py) 以 `start_new_session=True` 脱离内核后台运行并写独立日志文件，用定时器检查日志进度；严禁在 `colab exec` 中用 `while True` 死等或 `sleep`。
   - 每次调用 `colab exec` 时始终设置合理等待与超时通知（例如 `--timeout 60`）；如主机开启 TUN Fake-IP 代理（如 FlClash/Clash）导致 TLS 握手失败，显式注入 `HTTP_PROXY`/`HTTPS_PROXY`。
6. **Gated 授权合规与 Token 零留存**：遇到 HuggingFace 受限模型，绝不绕过鉴权；引导用户在网页申请权限并生成短期只读 Token，通过临时文件传给 [pull_models_fast.py](./scripts/pull_models_fast.py)，`finally` 中双端物理删除，完成后提醒用户立即吊销，并将 Gated 模型额外备份一份到 Drive，避免下次开机再输 Token。

---

## 标准执行流程（Phase 0 → Phase 7）

### Phase 0：首次启用使用说明、CLI 只读检测与需求摸底
> **重要**：在执行任何安装、建机或配置操作**之前**，必须先完成以下 3 步（对初次安装或触发本 Skill 的用户尤其重要）：

1. **只读检测本机是否已安装 `colab` CLI**（此时绝不私自执行安装）：
   ```bash
   # macOS / Linux / WSL2
   [ -x "$HOME/.local/bin/colab" ] || command -v colab >/dev/null 2>&1
   ```
   ```powershell
   # Windows 原生 PowerShell
   (Test-Path "$env:USERPROFILE\.local\share\google-colab-cli\Scripts\colab.exe") -or [bool](Get-Command colab -ErrorAction SilentlyContinue)
   ```
2. **主动向用户发送一条《Colab ComfyUI 快速使用说明》并附上完整全机型折算表**：
   - **简明流程 5 步**：
     1. **本机准备与登录**：安装独立环境 `google-colab-cli` 并在终端完成 Google 账号授权；
     2. **选机与挂载 Drive**：选好 GPU 开机并由用户在终端完成 Google Drive 挂载（保存成图、工作流与恢复脚本）；
     3. **一键部署 & 极速入口**：自动部署 ComfyUI + `Crystools` + `--enable-assets`，配置 `ssh -C -L` 压缩本地隧道（浏览器访问 `127.0.0.1:8188`，界面与模型列表秒级加载）；
     4. **仅拉目标模板 & 首图生成**：只锁定目标官方模板、多文件并发直拉到本地 SSD（本地盘命中模板，`drive/` 前缀作备份视图），打开模板点击运行即出首图；
     5. **备份关机 & 极速恢复**：用完运行备份并停机清零计费，下次开机 2 分钟还原全部工作环境。
   - **完整附上全机型与每月 1,000 CU 折算表**：直接从 [GPU 选型、模型推荐与首图生成指南](./references/model-presets-and-gpu-guide.md) 完整贴出「Colab 全机型规格与每月 1,000 CU 折算一览表」（必须包含全部 8 种机型及 `消耗速率（CU/hr）`、`1,000 CU 总时长`、`24h 满开折算天数`、`按 30 天均摊（每天可用）` 等全部列，不得省略）。
   - 同时可参考该指南简述模型推荐（新手首推 **Z-Image-Turbo**，公开免 Token、热出图约 10 秒/张；另有 MOSS-Image / Krea 2 / Qwen-Image-2.1 / FLUX.3 Klein / MiniMax-H3-Image）。
3. **根据 CLI 检测结果给出明确下一步询问**：
   - **若本机尚未安装 `colab` CLI**：**必须主动明确询问用户**——
     > “检测到你本机尚未安装 Google Colab CLI，是否现在由我帮你一键安装？（会自动创建独立虚拟环境、修复 macOS 证书问题并探测本机代理）”
     待用户确认同意后，再进入 Phase 1 执行安装脚本。
   - **若本机已安装 `colab` CLI**：告知已检测到本机 CLI，请用户确认以下 **2 项选择**即可开始（注：**Google Drive 挂载为必选步骤**，用于持久化保存生成素材 `output/`、工作流 `workflows/`、第三方插件清单、设置与恢复脚本）：
     1. **选机器（GPU 型号）**（日常推荐 **L4**）；
     2. **目标生图模型模板**（默认推荐 `Z-Image-Turbo`）。

---

### Phase 1：本机安装与校验 `colab` CLI
运行一键安装与安全自检脚本（macOS / Linux / WSL2 使用 [setup_local_colab_cli.sh](./scripts/setup_local_colab_cli.sh)；Windows 原生 PowerShell 使用 [setup_local_colab_cli.ps1](./scripts/setup_local_colab_cli.ps1)），自动前置探测代理端口、处理 Apple Silicon 下 Rosetta `uv` 架构错配、免 `sudo` 根证书修复，并在未登录时免阻塞检查凭据：

```bash
# macOS / Linux / WSL2
bash "<SKILL_DIR>/scripts/setup_local_colab_cli.sh"
COLAB_BIN="${COLAB_BIN:-$HOME/.local/bin/colab}"
```
```powershell
# Windows 原生 PowerShell
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\setup_local_colab_cli.ps1"
$COLAB_BIN = if ($env:COLAB_BIN) { $env:COLAB_BIN } else { "$env:USERPROFILE\.local\share\google-colab-cli\Scripts\colab.exe" }
```

1. **代理处理**：若脚本输出 `DETECTED_PROXY=http://127.0.0.1:<port>`，后续执行本机 `colab` 命令前记得注入（bash：`export HTTP_PROXY=... HTTPS_PROXY=...`；PowerShell：`$env:HTTP_PROXY="..."; $env:HTTPS_PROXY="..."`）。
2. **首次登录引导**：
   - 脚本会自动以非阻塞方式检查凭据并输出 `AUTH_STATUS=...`。
   - 若为 `AUTH_STATUS=NOT_SIGNED_IN` 或 `AUTH_STATUS=NEEDS_REAUTH`，**Agent 不得代跑阻塞登录**，请把脚本末尾输出的那条完整命令直接发给用户，让用户在**自己电脑的终端**里执行并按浏览器提示粘贴授权码（个人桌面推荐 `--auth=oauth2 sessions`；WSL2 / 无桌面密钥环环境可改用 `gcloud auth application-default login` + `--auth=adc`）。
3. **验收配额与清理旧机**：用户确认已登录（或脚本已输出 `AUTH_STATUS=SIGNED_IN` / `SIGNED_IN_ADC`）后执行：
   ```bash
   # macOS / Linux / WSL2
   "$COLAB_BIN" whoami </dev/null
   "$COLAB_BIN" usage
   "$COLAB_BIN" sessions
   ```
   ```powershell
   # Windows 原生 PowerShell
   & $COLAB_BIN whoami < NUL
   & $COLAB_BIN usage
   & $COLAB_BIN sessions
   ```
   若存在未清理的旧测试会话或 `[?]` 孤儿会话（按 [troubleshooting.md](./references/troubleshooting.md) 处理），先征得用户确认再清理停机以免白烧 Compute Units。

---

### Phase 2：创建 GPU 会话与挂载 Google Drive
1. 始终显式指定会话名 `-s comfyui`（避免生成随机 6 位 ID 引起后续歧义）：
   ```bash
   # macOS / Linux / WSL2
   "$COLAB_BIN" new -s comfyui --gpu L4
   ```
   ```powershell
   # Windows 原生 PowerShell
   & $COLAB_BIN new -s comfyui --gpu L4
   ```
   *(若账号暂无 L4 配额报 400，回退尝试 `--gpu T4` 或提示升级 Colab Pro。)*
2. 验收 GPU、显存、CPU 与磁盘：
   ```bash
   # macOS / Linux / WSL2
   echo '!nvidia-smi; df -h /' | "$COLAB_BIN" exec -s comfyui --timeout 30
   ```
   ```powershell
   # Windows 原生 PowerShell
   '!nvidia-smi; df -h /' | & $COLAB_BIN exec -s comfyui --timeout 30
   ```
3. **挂载 Google Drive（必选步骤，由用户亲自交互完成）**：
   Google Drive 是保存你配置、第三方插件清单、工作流与生成素材的核心持久化存储；请用户在自己电脑的终端执行以下命令，按浏览器弹窗完成授权后回复“已挂载”（**必须完成此步并验收通过才可进入 Phase 3**）：
   ```bash
   # macOS / Linux / WSL2
   "$COLAB_BIN" drivemount -s comfyui
   ```
   ```powershell
   # Windows 原生 PowerShell
   & $COLAB_BIN drivemount -s comfyui
   ```
   *(注：如果本机需要代理环境变量或绝对路径，把带代理前缀和完整 `colab` 路径的单行命令直接写全给用户复制。)*
4. 验证 Drive 已就绪且可写：
   ```bash
   # macOS / Linux / WSL2
   echo 'import os; assert os.path.isdir("/content/drive/MyDrive"); print("DRIVE_MOUNT_OK")' | "$COLAB_BIN" exec -s comfyui --timeout 30
   ```
   ```powershell
   # Windows 原生 PowerShell
   'import os; assert os.path.isdir("/content/drive/MyDrive"); print("DRIVE_MOUNT_OK")' | & $COLAB_BIN exec -s comfyui --timeout 30
   ```

---

### Phase 3：一键部署最优 ComfyUI 环境
直接执行 [deploy_comfyui_vm.py](./scripts/deploy_comfyui_vm.py)（通过 `colab exec -s comfyui -f` 运行；脚本会先前置强制校验 `/content/drive/MyDrive` 已挂载可写，未挂载时立即中止报错）：

```bash
# macOS / Linux / WSL2
"$COLAB_BIN" exec -s comfyui --timeout 180 -f "<SKILL_DIR>/scripts/deploy_comfyui_vm.py"
```
```powershell
# Windows 原生 PowerShell
& $COLAB_BIN exec -s comfyui --timeout 180 -f "<SKILL_DIR>\scripts\deploy_comfyui_vm.py"
```

该脚本会自动完成以下全套部署与架构配置：
- 前置校验 Google Drive 已挂载且可写；
- 克隆最新版 ComfyUI 至 `/content/ComfyUI`，过滤 `torch`/`torchvision`/`torchaudio` 后用 `uv pip install --system` 装齐依赖；
- 安装系统监控插件 `ComfyUI-Crystools` 与最新版 `nvidia-ml-py`，并验证 `pynvml` 可读到 GPU；
- 建立 `/content/drive/MyDrive/ComfyUI_Storage/` 目录结构，软链 `output/`、`input/` 和 `user/default/workflows/` 至 Drive；合并保留 `custom_nodes.txt` 并写入 `extra_model_paths.yaml`（`is_default: false`，本地优先 + Drive 带 `drive/` 前缀显示）；生成 `restore_comfyui.sh`、`backup_comfyui.sh`、`sync_model_to_local.sh`、`toggle_drive_models.sh`；
- 开启 `--enable-manager --enable-assets` 启动 ComfyUI（监听 `127.0.0.1:8188`，保护现有 `cloudflared` 进程不掉线，不开启 `--enable-asset-hashing` 保持扫库零负担），并生成备用 `cloudflared` 公网链接写入 `/content/comfyui_url.txt`。

---

### Phase 4：配置最低延迟连接（SSH `-C -L` 本地端口转发）
1. 一键运行 SSH 配置脚本（macOS / Linux / WSL2 用 [setup_ssh_config.sh](./scripts/setup_ssh_config.sh)；Windows 原生 PowerShell 用 [setup_ssh_config.ps1](./scripts/setup_ssh_config.ps1)）自动创建免密专用密钥 `~/.ssh/colab_ed25519`、安全更新 `~/.ssh/config`（保留已有其他 Host，自动写入绝对路径与本地代理，Windows 自动适配 `UserKnownHostsFile NUL` 与代理包装器）并检测 `8188` 端口是否空闲：
   ```bash
   # macOS / Linux / WSL2
   bash "<SKILL_DIR>/scripts/setup_ssh_config.sh" --session comfyui --port 8188
   ```
   ```powershell
   # Windows 原生 PowerShell
   powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\setup_ssh_config.ps1" -Session comfyui -Port 8188
   ```
   *(若输出 `PORT_STATUS=IN_USE`，先停掉旧隧道或改传 `--port 8189` / `-Port 8189` 重新运行。)*
2. 按脚本输出的 `TUNNEL_CMD`，以后台守护进程方式启动唯一一条端口转发隧道：
   ```bash
   ssh -C -N -L 127.0.0.1:8188:127.0.0.1:8188 -o ExitOnForwardFailure=yes colab-comfyui
   ```
3. 实测验证转发已通（务必加 `--noproxy '*'` 避免本机代理劫持回环地址；PowerShell 下务必调用 `curl.exe` 而非 `Invoke-WebRequest` 别名 `curl`）：
   ```bash
   # macOS / Linux / WSL2
   curl --noproxy '*' -fsS --retry 5 --retry-delay 2 --retry-connrefused http://127.0.0.1:8188/system_stats
   ```
   ```powershell
   # Windows 原生 PowerShell
   curl.exe --noproxy '*' -fsS --retry 5 --retry-delay 2 --retry-connrefused http://127.0.0.1:8188/system_stats
   ```
   *(备用方案：仅当客户机无 SSH 或策略禁止本地监听时，回退读取 VM 上 `/content/comfyui_url.txt` 的 `trycloudflare.com` 公网地址。)*

---

### Phase 5：只审目标模板、多文件并发高速拉取模型
1. **两步精确锁定目标官方模板清单**：先按家族关键字浏览可用模板，确定用户唯一要跑的具体模板后，再用 **`TEMPLATE_EXACT=<目标模板.json>`** 生成最小纯净清单 JSON（绝不把同系列未用到的 base / int8 / ControlNet / Upscaler 变体全部拉满磁盘）：
   ```bash
   # 第一步：浏览同系列官方模板（Windows PowerShell 将 "$COLAB_BIN" 改为 & $COLAB_BIN 即可）
   "$COLAB_BIN" exec -s comfyui --timeout 30 --env TEMPLATE_KEYWORDS=z_image -f "<SKILL_DIR>/scripts/inspect_official_templates.py"
   # 第二步：精确锁定用户选定的唯一目标模板（示例：只拉 Z-Image-Turbo）
   "$COLAB_BIN" exec -s comfyui --timeout 30 --env TEMPLATE_EXACT=image_z_image_turbo.json -f "<SKILL_DIR>/scripts/inspect_official_templates.py"
   ```
   检查清单内精确模型路径、URL 与末尾打印的 `[DISK] / free:` 剩余磁盘空间（`pull_models_fast.py` 也会在并发下载前自动核对全部待拉取文件的总大小 + 10 GB 余量）。
2. **上传下载器并脱离内核多文件并发直拉**：
   ```bash
   "$COLAB_BIN" upload -s comfyui "<SKILL_DIR>/scripts/pull_models_fast.py" /content/pull_models_fast.py
   "$COLAB_BIN" exec -s comfyui --timeout 30 \
     --env MANIFEST_PATH=/tmp/official_models_manifest.json \
     --env PULL_CONCURRENCY=3 \
     --env BACKUP_DRIVE=0 \
     -f "<SKILL_DIR>/scripts/launch_pull_detached.py"
   ```
   - **默认多文件并发**：`PULL_CONCURRENCY=3` 会同时并发拉取最多 3 个模型文件（每个文件内部 `aria2c -x 8 -s 8`），充分吃满 Colab 机房到 HuggingFace CDN 的外网带宽，末尾输出 `PULL_SUMMARY` 总耗时与平均吞吐；
   - **公开模型**：默认直接拉入 `/content/ComfyUI/models/`（`BACKUP_DRIVE=0`）；若用户明确想留冷备份到 Drive 可改传 `BACKUP_DRIVE=1`（Drive 写入会自动串行加锁，不影响本地并发拉取）；
   - **Gated 模型**：先让用户在官网点同意协议并给出临时只读 Token，在 VM 上写入 `0600` 权限 `/tmp/hf_token` 后追加 `--env HF_TOKEN_FILE=/tmp/hf_token --env BACKUP_DRIVE=1`；脚本会在 `finally` 自动销毁双端凭证，完成后务必立刻通知用户去 HuggingFace 吊销该 Token。
3. **非阻塞等待与监控**：通过短命令查看 `/content/pull_models.log` 末尾并用定时器轮询（不要用 shell `sleep`，也不要阻塞 Jupyter 内核），直到日志出现 `PULL_MODELS_ALL_DONE`。

---

### Phase 6：端到端验收与首图生成引导
1. 在 VM 上与本机分别运行 [verify_first_image_ready.py](./scripts/verify_first_image_ready.py) 完成最终体检：
   ```bash
   # macOS / Linux / WSL2
   # VM 侧校验（全新子进程校验 folder_paths 优先解析本地路径 + comfyui.db + Crystools + cloudflared）
   "$COLAB_BIN" exec -s comfyui --timeout 30 --env CHECK_MODE=vm -f "<SKILL_DIR>/scripts/verify_first_image_ready.py"
   # 本机侧校验（自动绕过代理测速 127.0.0.1:8188 的 /system_stats、/models/*、/api/assets、/object_info）
   python3 "<SKILL_DIR>/scripts/verify_first_image_ready.py" --mode local --base-url http://127.0.0.1:8188
   ```
   ```powershell
   # Windows 原生 PowerShell
   & $COLAB_BIN exec -s comfyui --timeout 30 --env CHECK_MODE=vm -f "<SKILL_DIR>\scripts\verify_first_image_ready.py"
   python -X utf8 -u "<SKILL_DIR>\scripts\verify_first_image_ready.py" --mode local --base-url http://127.0.0.1:8188
   ```
   确认全部接口返回 HTTP 200（`~150–600 ms`）、所选模型均解析为 `/content/ComfyUI/models/...` 无前缀本地路径、无节点报错。
2. **用清晰的新手步骤引导用户生成第一张图**：
   - 在浏览器打开：**http://127.0.0.1:8188**（若之前已开着页面，按 **`R`** 键或 **`Cmd+R` / `Ctrl+R`** 刷新节点与模型列表）。
   - 点击左上角菜单 **工作流（Workflow）→ 浏览模板（Browse Templates）**，选择刚才已下好模型的官方默认模板（例如 `image_z_image_turbo`）。
   - 检查无缺模型弹窗后，直接点击右上角蓝色 **运行（Queue / Run）** 按钮。
   - **提前建立合理预期**：
     - 第一次运行（冷加载）会把模型首次从虚拟盘读入内存与显存，通常耗时 **30–90 秒**（属正常现象）；
     - 模型热缓存后，后续连续出图仅需 **~10–18 秒/张**；
     - 在左侧 **媒体资产 → 已生成** 以及 Google Drive 的 `ComfyUI_Storage/output/` 文件夹中均可随时查看与保存高清原图。

---

### Phase 7：安全关机与下次 2–5 分钟极速恢复
Colab GPU 按小时持续计费，结束使用后务必引导安全关机：
1. 执行备份脚本保存最新工作流、自定义节点清单与界面设置：
   ```bash
   # macOS / Linux / WSL2
   echo '!/content/drive/MyDrive/ComfyUI_Storage/backup_comfyui.sh' | "$COLAB_BIN" exec -s comfyui --timeout 30
   ```
   ```powershell
   # Windows 原生 PowerShell
   '!/content/drive/MyDrive/ComfyUI_Storage/backup_comfyui.sh' | & $COLAB_BIN exec -s comfyui --timeout 30
   ```
2. **核对 DriveFS 云端同步完成**：若刚向 Drive 传入大模型或大量成图，确认云端已同步完毕后再停机，防止缓存未上传完成丢失。
3. 释放机器并关闭本机转发隧道：
   ```bash
   # macOS / Linux / WSL2
   "$COLAB_BIN" stop -s comfyui
   "$COLAB_BIN" usage
   ```
   ```powershell
   # Windows 原生 PowerShell
   & $COLAB_BIN stop -s comfyui
   & $COLAB_BIN usage
   ```
   确认 `Active assignments: 0`、`Usage rate: 0.00/hr`。
4. **告知用户下次开机 3 步恢复（约 2 分钟恢复环境，单个模型按需直拉 35–45 秒）**：
   1. `"$COLAB_BIN" new -s comfyui --gpu L4`（PowerShell 用 `& $COLAB_BIN new ...`，换高配机器改对应 `--gpu A100` / `G4`）
   2. `"$COLAB_BIN" drivemount -s comfyui`（PowerShell 用 `& $COLAB_BIN drivemount -s comfyui`）
   3. `echo '!/content/drive/MyDrive/ComfyUI_Storage/restore_comfyui.sh' | "$COLAB_BIN" exec -s comfyui --timeout 300`（PowerShell 用 `'!...' | & $COLAB_BIN exec ...`）+ 重启本地 `ssh -C -N -L 127.0.0.1:8188:127.0.0.1:8188 colab-comfyui`。
