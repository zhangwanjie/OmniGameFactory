# 第三方软件、模型与素材

根目录MIT只覆盖作者有权授权的自有代码及本次新建的几何占位资源，不重新许可第三方软件或模型。

| 项目 | 处理与许可来源 |
|---|---|
| ComfyUI | 不随包复制核心源码；部署时从[上游仓库](https://github.com/Comfy-Org/ComfyUI)取得固定commit，保留所选commit的[GPLv3许可证](https://raw.githubusercontent.com/Comfy-Org/ComfyUI/7cee3ceb1a35503172e0dfb8dbdbdedee2aba8aa/LICENSE)。 |
| Qwen3-Coder-30B-A3B-Instruct-FP8 | 不含权重；[模型卡](https://huggingface.co/Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8)标示Apache-2.0。 |
| Z-Image-Turbo | 不含权重；[Comfy重打包来源](https://huggingface.co/Comfy-Org/Z-Image-Turbo)标示Apache-2.0，仍应阅读各组件原始条款。 |
| MiniMax H3、编码器、VAE、Turbo LoRA | 不含权重；[重打包来源](https://huggingface.co/Comfy-Org/MiniMax-H3)标示MiniMax H3 Community License，并链接原模型、Turbo和编码器来源；不能按MIT或Apache一概分发。 |
| NVIDIA vLLM容器 | 不含镜像层；从NVIDIA官方源获取，遵守镜像及其中软件条款。 |
| Phaser / esbuild | 由npm锁文件安装，不包含node_modules；保留上游MIT等许可声明。 |
| Playwright | 保留`tooling/browser-test/PLAYWRIGHT-LICENSE.txt`和NOTICE；浏览器镜像另有系统及Chromium许可。 |
| Python依赖 | 不含依赖源码/轮子，安装后各发行版自带的license仍有效。 |
| 现有Agent原画、原会议视频和BGM | 未获得完整再分发证明，本包排除，不将聊天中“使用该素材”当作公开授权。 |
| 本包几何占位资源 | 本次程序生成、自有MIT，登记在`assets/ASSET_SOURCES.json`，不是已审核游戏资产。 |

上述模型页面于2026-12-01用于来源与许可核对，未下载权重，也没有验证下载端点或依赖在新机器上的可用性。部署者仍须阅读实际下载版本的许可。
