# 万象游戏工厂 · OmniGame Factory

OmniGame Factory 是面向 **DGX Spark 128 GB** 的本地游戏原型工作台：输入游戏需求，经 Agent 讨论、图片与动作生成、人工审核，组装出可试玩的网页游戏。

四位 Agent 共用一个 Qwen 模型，由程序组织角色讨论和工具调用；Z-Image 负责图片，H3 负责视频。

<img src="docs/images/02_pipeline_flow.png" title="" alt="从需求到可试玩游戏" width="1176">

自有代码采用 [MIT](LICENSE)，模型及第三方组件遵循各自许可，见 [第三方声明](THIRD_PARTY_NOTICES.md)。仓库不附模型权重。公开版使用可再分发的几何占位角色和会议素材，替换方法见 [素材说明](docs/ASSETS.md)。

## 1. 部署前检查

### 1.1 设备与软件

目标系统为 DGX Spark（GB10、128 GB 统一内存）上的 Ubuntu ARM64。其他 GPU、x86 或小内存设备未验证。

以下命令供部署者在目标 DGX 上执行：

```bash
uname -m
cat /etc/os-release
python3.12 --version
python3.12 -m venv --help
python3.12 -m ensurepip --version
node --version
npm --version
git --version
ffmpeg -version
ffprobe -version
nvidia-smi
docker version
docker info --format '{{json .Runtimes}}'
systemctl --user show-environment
loginctl show-user "$(id -un)" -p Linger
ss -ltn '( sport = :18073 or sport = :18074 or sport = :8001 or sport = :8188 or sport = :8189 )'
```

| 检查项         | 预期结果与不满足时的处理                                                  |
| ----------- | ------------------------------------------------------------- |
| 系统架构        | `uname -m` 为 `aarch64`；系统为目标 Ubuntu ARM64 环境                  |
| Python      | Python 3.12，`venv` 与 `ensurepip` 可用；缺失时先按目标系统的软件源补齐           |
| Node、媒体工具   | Node 22 系列、npm、Git、FFmpeg、ffprobe 可执行；来源环境版本见下方链接             |
| NVIDIA 驱动   | `nvidia-smi` 正常识别 GB10；该结果不代表容器 GPU 已可用                       |
| Docker      | 当前用户可访问 Docker 服务；GPU 容器运行支持另需 NVIDIA Container Toolkit。      |
| 用户级 systemd | `show-environment` 正常返回，不能出现连接用户总线失败；不要通过改成 root 服务绕过         |
| 退出登录后运行     | `Linger=yes` 是用户服务跨登出运行的条件之一，不等于应用已开机自启；若为 `no`，先与管理员确认长期运行方式 |
| 端口          | `ss` 结果除标题外应为空；有占用时先确认所属程序，不直接杀进程或修改本包端口                      |

参考环境为 Python 3.12.3、Node 22.22.2、Docker 28.5.1、FFmpeg 6.1.1。依赖依据见 [环境版本](docs/ENVIRONMENT_VERSIONS.json) 和 [已知限制](docs/KNOWN_GAPS.md)。

### 1.2 存储与网络

建议至少预留 **200 GiB** 可用空间，并为下载缓存、容器解压、构建及持续增长的流程归档留出额外余量。Z-Image 权重约 20.69 GB，H3 组件约 44.43 GB，此外还有完整 Qwen 权重、两套 Python 环境和容器镜像。

```bash
df -hT "$HOME"
df -ih "$HOME"
docker info --format '{{.DockerRootDir}}'
```

对计划使用的数据盘和 Docker Root Dir 所在文件系统分别执行 `df -hT`，确认挂载点、空闲空间、inode 和当前用户写权限。

安装需要访问 GitHub、Python/PyTorch 软件源、npm、ModelScope、NVIDIA NGC 和 Microsoft 容器仓库，内网或代理环境应先确认这些来源可达。

## 2. 获取源码与配置路径

```bash
git clone https://github.com/zhangwanjie/OmniGameFactory.git "$HOME/omnigame-factory"
cd "$HOME/omnigame-factory"
cp configs/example.json configs/local.json
```

后续命令均在仓库根目录执行。`cp` 只用于首次安装；已有 `local.json` 时直接编辑，不覆盖本机配置。路径避免空格、逗号和引号，以免服务参数及容器挂载解析出错。

`configs/local.json` 的结构如下。默认可直接沿用；如使用其他位置，请在安装前调整 `paths`，其他字段保留示例值。

```json
{
  "schema": "ogf-dgx-deployment-1",
  "ports": {"workspace": 18074, "queue": 18073, "qwen": 8001, "zimage": 8188, "h3": 8189},
  "paths": {
    "data": "var",
    "models": "~/ogf-models",
    "zimage": "services/zimage",
    "h3": "services/h3"
  },
  "units": {
    "zimage_turbo": "ogf-share-zimage.service",
    "h3_ref2va_int8": "ogf-share-h3.service"
  },
  "qwen_container_name": "ogf-share-qwen-16k",
  "qwen_image": "nvcr.io/nvidia/vllm:26.01-py3",
  "comfy_commit": "7cee3ceb1a35503172e0dfb8dbdbdedee2aba8aa",
  "memory_floor_bytes": 4294967296
}
```

| 配置             | 实际用途                                               |
| -------------- | -------------------------------------------------- |
| `paths.data`   | 任务、素材、归档、日志及本机身份登记；默认 `var/`                       |
| `paths.models` | **仅 Qwen** 下载到其下的 `qwen-coder-16k/`                |
| `paths.zimage` | Z-Image 的 ComfyUI、venv、输入输出与 `modelscope-repo/` 权重 |
| `paths.h3`     | H3 的 ComfyUI、venv、输入输出与 `modelscope-repo/` 权重      |
| `units`        | 当前用户的两个 systemd 服务名称；必须与其他安装区分                     |
| `ports`        | 本版本固定为示例中的五个端口，改值会被配置校验拒绝                          |

例如，**确认 `/mnt/ogf-data` 是已挂载、可写的大容量磁盘后**，可以只将 `paths` 改为：

```json
"paths": {
  "data": "/mnt/ogf-data/ogf/var",
  "models": "/mnt/ogf-data/ogf/models",
  "zimage": "/mnt/ogf-data/ogf/services/zimage",
  "h3": "/mnt/ogf-data/ogf/services/h3"
}
```

该片段替换原 `paths` 对象，不能当作完整 JSON 文件。也可用 `OGF_CONFIG` 指定配置文件绝对路径，此后每次部署和启停都必须使用同一配置。

## 3. 分步安装

### 3.1 安装应用依赖

前置条件：基础环境检查通过，配置路径确定。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r deploy/requirements/app.txt
```

成功标志是虚拟环境创建、pip 安装正常结束。若缺少锁定版本或 ARM64 轮子，保存 pip 报错及失败包名询问AI解决，不要盲目整体升级依赖版本。

### 3.2 准备两个 ComfyUI 环境

```bash
.venv/bin/python deploy/setup.py prepare-services
```

脚本拉取固定 commit 的 ComfyUI，分别创建 venv，安装 PyTorch `2.11.0+cu130`、torchvision `0.26.0+cu130`、torchaudio `2.11.0+cu130` 及仓库内的约束依赖，然后写入 `~/.config/systemd/user/` 下的服务文件并执行 `daemon-reload`。

成功后可检查（默认服务名）：

```bash
systemctl --user cat ogf-share-zimage.service
systemctl --user cat ogf-share-h3.service
```

服务的 Python、WorkingDirectory 和输入输出路径应指向本机配置。工作流使用固定源码中的原生节点，启动参数禁用第三方 custom node 与 API 节点。

### 3.3 确定模型版本、下载并链接

下载前阅读 [模型清单](docs/MODELS.md)、[文件摘要清单](configs/model-files.json) 与模型许可。2026-12-03 已只读查询现有 DGX 的实际模型目录、ModelScope 缓存元数据及下载记录，结果如下：

| 模型      | DGX 使用的模型／组件                                                                                           | 仓库及版本依据 |
| ------- | ------------------------------------------------------------------------------------------------------ | ------- |
| Qwen    | `Qwen3-Coder-30B-A3B-Instruct-FP8`，本地配置为 FP8、E4M3、128×128 权重量化块                                        |         |
| Z-Image | Z-Image-Turbo BF16，含 DiT、Qwen 3 4B 编码器及 VAE                                                            |         |
| H3      | Ref2VA INT8 ConvRot DiT、Qwen3-VL 32B NVFP4/AWQ 编码器、FP16 视频 VAE、FP32 音频 VAE、Turbo 4-step LoRA v0.1 BF16 |         |

<details>
<summary>DGX 已记录的文件版本与来源证据</summary>

| H3 文件                                                        | ModelScope 文件 revision                     |
| ------------------------------------------------------------ | ------------------------------------------ |
| `minimax_h3_ref2va_pruned_int8_convrot.safetensors`          | `d51b9ec4bf7d7af1ce11bcbbd1a809aadb38011e` |
| `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`               | `160418ce87d04db418a33a0dbe904d5a2d774e3f` |
| `minimax_h3_video_vae_fp16.safetensors`                      | `76fce18cb387285747955c88756974596c9a5bb8` |
| `minimax_h3_audio_vae_fp32.safetensors`                      | `dcdcca14e93e72d8cba0b6312771cf0779e85cc1` |
| `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` | `ead3b01917a16b58d8a834d6a0076d70df091c06` |

</details>



```bash
python3.12 -m venv .download-venv
.download-venv/bin/python -m pip install modelscope==1.34.0

QWEN_REV=master
ZIMAGE_REV=master
H3_REV=master

# 每条成功后再执行下一条；master 下载结果仍以冻结文件 SHA 为准
.download-venv/bin/python deploy/download_models.py qwen --revision "$QWEN_REV"
.download-venv/bin/python deploy/download_models.py zimage --revision "$ZIMAGE_REV"
.download-venv/bin/python deploy/download_models.py h3 --revision "$H3_REV"
.venv/bin/python deploy/setup.py link-models
```

下载目录包含 `OGF_DOWNLOAD_SOURCE.json`；Z-Image/H3 权重通过软链接进入各自 `ComfyUI/models/<类别>/`。

### 3.4 准备 Qwen、构建工具与浏览器

前置条件：Qwen 完整仓库下载结束，没有同名容器；Docker 权限和网络正常。

```bash
.venv/bin/python deploy/setup.py create-qwen
(cd tooling/game-build && npm ci --ignore-scripts)
(cd tooling/browser-test && npm ci --ignore-scripts)
.venv/bin/python deploy/setup.py browser-image
```

逐条确认成功后再继续：

| 步骤              | 产物和成功标志                                                          | 失败检查                                                 |
| --------------- | ---------------------------------------------------------------- | ---------------------------------------------------- |
| `create-qwen`   | 创建停止状态容器 `ogf-share-qwen-16k`，不会加载权重                             | Docker 拉取输出、NGC 访问权限、GPU runtime、同名容器和模型路径；已有容器不自动替换 |
| 两次 `npm ci`     | 两个工具目录分别安装锁定依赖                                                   | npm 错误、Node 架构和 registry 访问；这不代表构建或玩法检查通过            |
| `browser-image` | 拉取固定 digest 的 ARM64 镜像，写入 `tooling/browser-test/image-lock.json` | 镜像可获取性及架构；已有锁文件会被该步骤写入，不在运行任务期间重跑                    |

Qwen 使用 `nvcr.io/nvidia/vllm:26.01-py3`，启动参数见 [Qwen 配置](configs/qwen-launch.json)：16K 上下文、`max-num-seqs=1`、`gpu-memory-utilization=0.5`、`enforce-eager`。

构建依赖锁定 Phaser `3.90.0`、esbuild `0.25.12`；浏览器依赖为 Playwright `1.64.1`。验收容器需要非 root、网络隔离、只读文件系统和有效 Chromium 沙箱。出现权限问题时保留具体错误，不添加 `--no-sandbox` 跳过检查。

创建 Qwen 容器后，可用以下命令检查**容器 GPU 可见性**：

```bash
docker run --rm --gpus all --network none --entrypoint nvidia-smi nvcr.io/nvidia/vllm:26.01-py3
```

预期识别 GB10 且无 GPU 驱动/runtime 错误。若失败，先修复主机容器 GPU 环境。

### 3.5 登记本机文件与配置

前置条件：Qwen 容器停止，两个 ComfyUI 服务未启动，模型和链接齐全；首次任务也要求不存在外部启动的大模型。下面命令只读取状态：

```bash
docker inspect --format '{{.State.Status}}' ogf-share-qwen-16k
systemctl --user show ogf-share-zimage.service ogf-share-h3.service -p ActiveState -p MainPID
.venv/bin/python deploy/setup.py register
```

预期 Qwen 为 `created` 或 `exited`，两个用户服务无运行进程。

`register` 成功生成 `<paths.data>/deployment-lock.json`，具体边界如下：

| 操作               | 实际含义                                         |
| ---------------- | -------------------------------------------- |
| Qwen 状态、上下文和端口检查 | 检查容器未运行、`max-model-len=16384` 和固定端口映射        |
| Qwen 配置记录        | 保存容器/镜像身份、命令、挂载及重启策略                         |
| ComfyUI 登记       | 检查源码 commit 和 Python 文件存在，记录计划启动参数与当前工作流 SHA |
| Z-Image/H3 文件校验  | 核对清单中八个文件的真实大小和 SHA256                       |
| Qwen 文件登记        | 检查权重/Tokenizer 文件存在并计算本机文件摘要                 |

## 4. 启动、访问与运行周期

```bash
.venv/bin/python deploy/app.py start
.venv/bin/python deploy/app.py status
```

启动器创建 18073 队列接口和 18074 工作台两个进程。`status` 中两个应用应为 `alive: true`。再打开 `http://127.0.0.1:18074/` 确认页面可访问；

首次使用不要手动提前启动三个模型。任务执行时由 ModelManager 按需加载、释放及恢复 Qwen。两个应用之一启动失败时，另一个可能仍在运行：先看 `status` 和日志，切勿反复执行 `start` 。

### 从其他电脑访问

远程电脑执行（将地址替换为实际值）：

```bash
ssh -N -o ExitOnForwardFailure=yes -L 18074:127.0.0.1:18074 your-user@your-dgx-address
```

保持隧道终端打开，在**远程电脑**浏览器访问 `http://127.0.0.1:18074/`。如本地 18074 已占用，可将 `-L` 改为 `28074:127.0.0.1:18074` 并访问本地 28074；DGX 服务端口不变。

| 操作          | 后台行为                                                                |
| ----------- | ------------------------------------------------------------------- |
| 关闭/刷新浏览器    | 不取消任务；应用仍运行时，重新打开恢复进度                                               |
| SSH 隧道断开    | 页面连接中断，不等同于任务失败；重新建立隧道后读取状态                                         |
| 退出 DGX 登录会话 | 应用使用独立会话启动，但是否持续运行还受主机登录策略影响；用户模型服务还依赖 systemd 用户会话及 linger，不能无条件保证 |
| 主机重启或应用崩溃   | 当前没有应用开机自启或崩溃自动重启。重新登录后先检查状态与中断任务；有运行中/未知结果记录时启动器可能拒绝重启，需人工核对       |

ComfyUI 服务使用 `Restart=no`，Qwen 容器使用 `--restart=no`。

### 日志与停止

以下路径使用默认 `paths.data=var`；改过路径时相应替换。服务名和容器名也应与本机配置一致。

```bash
tail -n 100 var/logs/queue.log
tail -n 100 var/logs/workspace.log
journalctl --user -u ogf-share-zimage.service -n 100 --no-pager
journalctl --user -u ogf-share-h3.service -n 100 --no-pager
docker logs --tail 100 ogf-share-qwen-16k
```

无在途任务时可请求停止应用：

```bash
.venv/bin/python deploy/app.py stop
.venv/bin/python deploy/app.py status
```

停止脚本检查部分活动/未知任务状态，向核实身份的应用 PID 发送 SIGTERM；不会等待确认所有进程退出，需用 `status` 复查。

## 5. 工作台使用与首次验收

1. **填写需求**：描述主角、服装、武器、场景、敌人和画风；留空提交会采用输入框示例。
2. **讨论与确认**：四位 Agent 分五轮使用 Qwen 讨论并汇总。查看系统对模板能力的调整，修改或确认方案。
3. **图片审核**：逐项审核主角设定图、站立图、敌人参考图、背景；设定图确认包括现有武器。地面、子弹使用模板素材。
4. **动作审核**：依次生成主角 Run、敌人 Run、主角滞空、Shoot。视频与精灵图/姿势图合审；Idle 使用静态图。Run 更新会使依赖其中间帧的滞空素材需要重新生成与审核。
5. **组装与验收**：审核通过后真实编译并执行最多十项组合玩法检查；通过后提供绿色试玩按钮和蓝色下载按钮。
6. **恢复与重置**：页面重新打开恢复当前阶段。重置清理本轮工作区，保留完整流程归档；在途或未知任务会阻止不安全删除。首次部署请逐阶段判断，不用“页面能打开”代替完整验收：



![讨论与方案确认](docs/images/ui_design_confirm.png)

![试玩与下载](docs/images/ui_final_delivery.png)

## 6. 内存调度与能力边界

![分段模型加载](docs/images/04_memory_lifecycle.png)

- **图片**：Qwen 提示词保存后释放 Qwen → Z-Image 生图 → 释放并恢复 Qwen，四类图片按此串行执行。
- **动作**：Qwen 准备四份提示词 → 释放其他模型 → H3 驻留并串行完成四段视频 → 释放 H3、恢复 Qwen。
- 系统通过统一租约、进程和端口状态及内存观测确认释放；不要在外部并行启动另一套大模型。
- 当前运行保护为 `MemAvailable < 4 GiB` 时停止（4,294,967,296 字节）。
- 本地模型仍可能返回不完整 JSON 或不合格画面。

组件关系见 [架构说明](docs/ARCHITECTURE.md)，媒体和组件规格见 [模型说明](docs/MODELS.md)。游戏动画采用 120×120 单格、3×3 九帧图集；Shoot 为单帧姿势图。

## 7. 排错、备份与待补齐能力

| 现象                                 | 先检查什么                                             |
| ---------------------------------- | ------------------------------------------------- |
| `Failed to connect to bus`         | 当前用户是否有正常 systemd 用户会话；安装用户与运行用户是否一致              |
| `Service directory already exists` | 环境是否部分安装；核对两套目录及服务文件，不能直接重跑或删除                    |
| 依赖版本/镜像无法获取                        | 记录包版本、平台、来源与完整错误；当前安装依据不保证公开源仍可重建                 |
| 模型找不到或 SHA 不符                      | repository revision、文件路径、大小、软链接及所在磁盘；不要用其他量化文件替代  |
| 网页连接中断                             | `app.py status`、两份应用日志及 SSH 隧道；无需先重启模型            |
| 首次讨论很慢                             | 页面阶段与 Qwen 日志；连接状态超时不等于整个模型加载/推理超时                |
| OOM 或可用内存不足                        | 停止提交新任务，查看模型进程、日志与系统 `MemAvailable`；不要降低门槛或清空租约   |
| 结果未知、重置/重启被阻断                      | 保留任务目录，核对请求是否发送、响应/视频是否落盘、SHA及服务恢复记录；当前没有通用一键恢复工具 |
| 缺少 H3 节点或算子失败                      | 固定 ComfyUI commit、安装输出、组件文件；不要随意安装同名第三方节点替换       |
| 浏览器沙箱失败或试玩黑屏                       | 构建日志、玩法报告、控制台及容器权限；不要关闭沙箱绕过                       |
| 图像白边、身份偏差或动作不自然                    | 查看原始图/视频及实际提示词，提交当前素材修改意见                         |
| Agent 是几何图形                        | 公开包的默认资源，不是加载失败；按素材说明替换                           |

### 数据与备份

运行记录在 `paths.data` 中，包括 `queue/`、`flow-archives/`、`lifecycle/` 和 `logs/`；模型服务还有各自的输入输出目录。备份前先停止新提交、确认任务排空，避免复制到一半的文件。保存本机配置、源码版本、部署锁、完整数据目录及需要保留的服务产物。归档会持续增长，重置不清理归档，应单独规划磁盘容量。

恢复到另一目录或机器后，容器 ID、路径和文件身份可能改变，不能直接把旧部署锁当作新机登记结果。用户输入、提示词和素材可能包含私有内容，运行数据不应整目录推送到公开仓库。更多说明见 [运维文档](docs/OPERATIONS.md)。

# 
