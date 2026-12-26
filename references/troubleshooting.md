# Colab + ComfyUI 部署故障排查与避坑手册

以下条目全部来自真实 Colab 部署、传输与运行过程，按 **症状 → 根因 → 解决方案** 排列。

---

## 一、本机 CLI 与网络环境问题

### 1. Apple Silicon (`arm64`) 上通过 `uv` 安装后导入 C 扩展报错
- **症状**：运行 `colab` 报 `ImportError`（常见于 `cryptography` / `pydantic_core` 架构不匹配，例如 `mach-o file, but is an incompatible architecture (have 'x86_64', need 'arm64')`）。
- **根因**：旧版或 Rosetta 转译的 `uv`（`x86_64`）拉取了 `x86_64` Python/wheel，与 `arm64` 宿主环境冲突。
- **方案**：使用 [setup_local_colab_cli.sh](../scripts/setup_local_colab_cli.sh) 自动筛选原生 `arm64` 的 `python3` 重建独立虚拟环境 `$HOME/.local/share/google-colab-cli`。

### 2. macOS Python 3.x 执行 `colab whoami` / API 请求报 `CERTIFICATE_VERIFY_FAILED`
- **症状**：`ssl.SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED]`，且 `/Library/Frameworks/Python.framework/.../etc/openssl` 归属 `root:wheel`，无 `sudo` 权限运行官方 `Install Certificates.command`。
- **根因**：macOS 官方 Python pkg 未自动链接系统根证书。
- **方案**：在有写权限的 venv 及用户 `site-packages` 写入 `_certifi_ca_fix.py` + `_certifi_ca_fix.pth`（设 `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` 指向 `certifi.where()`），免 `sudo` 且不污染系统目录。`setup_local_colab_cli.sh` 已内置此逻辑。

### 3. 开启 Clash / FlClash TUN 模式时，请求 `*.r.colab.dev` 报 `SSLEOFError` 或超时
- **症状**：开启系统增强模式 / TUN Fake-IP 后，命令行直连 `colab` 偶发或稳定 TLS 握手失败。
- **根因**：TUN Fake-IP 拦截流量但部分 Go/Python CLI 需走本地 HTTP 代理端口。
- **方案**：**所有 `colab` 命令及 `~/.ssh/config` 的 `ProxyCommand` 显式注入本地混合代理**：
  ```bash
  export HTTP_PROXY=http://127.0.0.1:7890
  export HTTPS_PROXY=http://127.0.0.1:7890
  ```
  （端口号按本机实际代理工具端口替换，如 `7890`、`7897`、`6152` 等。）

### 4. `colab exec` 遭遇偶发 `WebSocketConnectionClosedException` 并长期挂起
- **症状**：`RuntimeError: Connection was lost.` 或 `SSLError(UNEXPECTED_EOF_WHILE_READING)`，且 CLI 底层线程未退出导致终端工具一直阻塞。
- **根因**：经过代理的长连接偶尔丢包断开，底层等待线程未自动释放。
- **方案**：
  1. 调工具执行时务必配置较短超时提醒（例如 30–45 秒），超时即中止挂起进程并重试；
  2. `colab exec` 本身的 `--timeout` 仅控制“无输出等待秒数”（长任务如果每隔 15s `print(..., flush=True)` 就不会触发）；
  3. 耗时超过 30 秒的任务一律 `start_new_session=True` 后台脱离执行，不要一直挂着 `colab exec` WebSocket。

---

## 二、Colab 会话、内核与 SSH 隧道问题

### 5. `colab sessions` 出现 `[?]` 孤儿会话，`colab stop` 无法关闭
- **症状**：账号后台有在运行的实例（消耗 CU），但本地 `~/.config/colab-cli/sessions.json` 没记录，执行 `colab stop` 报找不到会话。
- **方案**：通过 `colab_cli.common.state` 调用后端 API 清理指定 `endpoint`：
  ```python
  from colab_cli.common import state
  state.client.unassign("<endpoint-id>")
  ```

### 6. `colab exec` 执行 `subprocess.run(["df", "-h"])` 看不到输出
- **症状**：命令成功退出 0，但屏幕空空如也。
- **根因**：不带 `capture_output=True` 时，子进程 stdout 直接写往 Jupyter 内核的 OS fd 1，而不是 IPython 流管道。
- **方案**：改用 `print(subprocess.check_output(..., text=True), flush=True)` 或直接用 IPython `!df -h`。

### 7. 在 `colab exec -f` 下用 `argparse` 报 `unrecognized arguments: -f /root/.../kernel-*.json`
- **根因**：`colab exec -f` 将脚本送到 IPython 内核执行时，`sys.argv` 带上了内核自身的 `-f <kernel.json>` 参数，`parser.parse_args()` 会拒绝未知参数导致报错退出。
- **方案**：在需要同时兼容 `colab exec -f` 和终端 CLI 的脚本中改用 `args, _ = parser.parse_known_args()`，并通过 `--env KEY=VALUE` 传递参数。

### 8. Jupyter 内核被耗时循环占满，后续 `colab exec` 一直排队等待
- **症状**：在笔记本内核里跑了 `while True` 轮询或同步拷贝后，所有新的 `colab exec` 全部阻塞。
- **方案**：**不要重启整个 VM**，通过 Colab Proxy 的 Jupyter REST API 中断指定内核（不触碰独立启动的 `ComfyUI`、`cloudflared` 与 DriveFS 内核）：
  ```python
  import requests
  from colab_cli.common import state
  s = state.get_session("comfyui")
  hdrs = {"X-Colab-Runtime-Proxy-Token": s.token, "X-Colab-Client-Agent": "colab-cli"}
  requests.post(f"{s.url}/api/kernels/{s.kernel_id}/interrupt", headers=hdrs, timeout=15)
  ```
  注意：**绝对不要中断第二个由 `drivemount` 创建的内核**，否则 `/content/drive` 会断开！

### 9. 开启多个 `ssh` 连接报 `HTTP 429: Already-active SSH session`
- **症状**：本机已经开着 `ssh -C -N -L 8188:...` 端口转发时，再执行 `ssh colab-comfyui -- ...` 失败并提示 HTTP 429。
- **根因**：多数 Colab 套餐对同一运行时限制并发 SSH 连接数（最低 1 条）。
- **方案**：将唯一的 SSH 连接专留给端口转发守护进程；日常跑远端脚本和运维检查走 `colab exec`。

### 10. 网页刷节点/打开模板极慢（`trycloudflare.com` 限速 ~110 KB/s）
- **症状**：VM 本地接口耗时不到 1 秒，但浏览器按 `R` 刷新和加载官方模板要等 20 秒以上。
- **根因**：`trycloudflare.com` 免费临时隧道传输未压缩的 2.3 MB `/object_info` JSON 吞吐极低。
- **方案**：使用 SSH 压缩本地端口转发 `ssh -C -N -L 127.0.0.1:8188:127.0.0.1:8188 colab-comfyui`，浏览器访问 `http://127.0.0.1:8188`，实测可将 `/object_info` 耗时从 ~20.9s 降至 **~0.47–0.63s**（提速 30+ 倍）。

---

## 三、ComfyUI、Google Drive 与模型下载问题

### 11. Google Drive FUSE 回读慢（`45–60 MiB/s`），甚至拖慢 `/models/*` 到超时
- **症状**：从 `/content/drive` 拷大模型仅 5–60 MiB/s，后台正在往 Drive 传新文件时回读会跌破 5 MiB/s；若配置了 `is_default: true` 还会优先从 Drive 加载模型，并可能造成 ComfyUI 列表请求超时。
- **根因**：`/content/drive` 是消费级 Drive API + FUSE 用户态中转，非高吞吐对象存储；而 Colab 访问 HuggingFace 走 Google Cloud 内部 CDN（实测 `us.gcp.cdn.hf.co` + `aria2c -x 8 -s 8` 可达 **300–500 MiB/s**）。
- **方案**：
  1. 公开大模型一律通过 HF 直拉本地 `/content/ComfyUI/models/`；
  2. Drive 通过 `drive_models_view/<类别>/drive` + `is_default: false` 挂载（仅呈现 `drive/` 前缀作备份与按需回退）；
  3. 下载完一批大文件若发现页面偶发慢，是因为 DriveFS 后台进程还在将缓存文件上传云端；关机前务必核对云端同步配额涨齐后再停机。

### 12. 留空 `extra_model_paths.yaml` 导致 ComfyUI 启动崩溃
- **症状**：想禁用 Drive 扫描时把 `extra_model_paths.yaml` 清空成 0 字节文件，重启直接 `TypeError: 'NoneType' object is not iterable`。
- **根因**：`utils/extra_config.py` 对空 YAML 解析返回 `None`，未做空值跳过。
- **方案**：**删除** `/content/ComfyUI/extra_model_paths.yaml`（并将备份留为 `extra_model_paths.drive.yaml`），或用 `toggle_drive_models.sh off --restart` 自动处理。

### 13. 修改 `extra_model_paths.yaml` 后在同个 `colab exec` 内测试优先级似乎“没生效”
- **症状**：明明改了 `is_default: false`，但 `colab exec` 跑 `folder_paths.get_folder_paths(...)` 仍然看到旧顺序。
- **根因**：`colab exec` 复用了同一个常驻 IPython 内核，`folder_paths` 模块在内存中被缓存，旧顺序已经插在列表首位。
- **方案**：永远通过**全新 Python 子进程**（`subprocess.check_output([sys.executable, "-c", ...])`）验证 `folder_paths` 解析顺序。

### 14. 安装 `ComfyUI-Crystools` 时系统监控 GPU 曲线为空
- **根因**：缺少适配当前驱动的 `nvidia-ml-py`，或使用了已废弃的 `pynvml` 兼容包。
- **方案**：安装/升级 `nvidia-ml-py` 并运行 `pynvml.nvmlInit()` 校验能读出 GPU 名称。

### 15. 热重启 ComfyUI 后左侧“媒体资产 → 已生成”只剩重启后的新图
- **根因**：未加 `--enable-assets` 时，界面只显示内存 `/history` 队列里的本次运行记录，重启清空。
- **方案**：启动参数加上 **`--enable-assets`**（不加 `--enable-asset-hashing`），会在本地 SSD 建轻量 `/content/ComfyUI/user/comfyui.db`，重启或恢复环境后自动把 `output/` 目录里全部历史成图索引出来（实测不影响模型列表耗时，`/api/assets` 响应仅 ~150 ms）。注意**不要**把 `comfyui.db` 或 `user/__manager/` 放进 Google Drive，避免 FUSE 上 SQLite 锁库损坏。

### 16. 本机开启代理后，访问或 `curl` 检查 `127.0.0.1:8188` 报错或 502
- **症状**：终端设置了 `HTTP_PROXY` / `HTTPS_PROXY`，或代理客户端开启系统代理后，SSH 隧道明明正常但 `curl http://127.0.0.1:8188/system_stats` 或浏览器打不开页面。
- **根因**：本机代理把发往 `127.0.0.1` 的回环请求也转发给了远端代理节点（远端找不到你本机上的 `8188` 隧道口）。
- **方案**：
  1. 终端验收一律加 `--noproxy '*'`（`curl --noproxy '*' -fsS http://127.0.0.1:8188/system_stats`）；
  2. 确认代理客户端的绕过/直连（Bypass / Ignore）列表包含 `127.0.0.1` 和 `localhost`；
  3. [verify_first_image_ready.py](../scripts/verify_first_image_ready.py) 与 [deploy_comfyui_vm.py](../scripts/deploy_comfyui_vm.py) 的本机回环请求已内置 `ProxyHandler({})` 自动绕过代理。

### 17. 无桌面密钥环环境（WSL2 / 无头 Linux）下 `oauth2` 登录无法持久化保存凭据
- **症状**：完成浏览器授权码粘贴后提示 `Warning: Could not save the OAuth token to the OS keyring`，下次执行 `colab` 又要求重新登录。
- **根因**：Linux 无桌面环境默认缺少已解锁的 D-Bus Secret Service / GNOME Keyring。
- **方案**：在本地先安装 Google Cloud CLI，并用带齐 4 个必备 scope 的命令生成应用默认凭据（ADC），之后在 `colab` 命令传 `--auth=adc`：
  ```bash
  gcloud auth application-default login \
    --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory
  "$HOME/.local/bin/colab" --auth=adc sessions
  ```
  [setup_local_colab_cli.sh](../scripts/setup_local_colab_cli.sh) 已自动兼容检测 ADC 凭据并输出对应指令。
