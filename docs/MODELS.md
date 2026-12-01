# 模型、组件和版本来源

权重都不随源码分发。官方/重打包来源：

- [Qwen3-Coder FP8](https://huggingface.co/Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8)
- [Z-Image-Turbo](https://huggingface.co/Comfy-Org/Z-Image-Turbo)
- [MiniMax H3重打包](https://huggingface.co/Comfy-Org/MiniMax-H3)，页面另列原模型、Turbo LoRA及Qwen3-VL编码器来源。
- [ComfyUI源代码](https://github.com/Comfy-Org/ComfyUI)，本包按原source-ready清单固定commit，不携带其代码副本。

来源链接不代表整理时已下载或已验证新机可用性。H3 Community License、各组件条款和NVIDIA镜像许可需部署者自行阅读。

## 组件

| 模型 | 文件 | 字节数 | 目标ComfyUI目录 |
|---|---|---:|---|
| Z-Image DiT | z_image_turbo_bf16.safetensors | 12,309,866,400 | diffusion_models |
| Z-Image编码器 | qwen_3_4b.safetensors | 8,044,982,048 | text_encoders |
| Z-Image VAE | ae.safetensors | 335,304,388 | vae |
| H3 DiT | minimax_h3_ref2va_pruned_int8_convrot.safetensors | 20,970,379,616 | diffusion_models |
| H3编码器 | qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors | 15,687,142,551 | text_encoders |
| H3视频VAE | minimax_h3_video_vae_fp16.safetensors | 5,207,808,496 | vae |
| H3音频VAE | minimax_h3_audio_vae_fp32.safetensors | 605,254,808 | vae |
| H3 LoRA | minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors | 1,956,193,000 | loras |

完整SHA256与观察到的文件revision在`configs/model-files.json`。这些大小是文件大小，不是运行峰值。文件在各服务的`modelscope-repo/`，通过部署脚本链接到`ComfyUI/models/<类别>/`。

Qwen保存在配置models目录下的`qwen-coder-16k/`；需要完整配置、分片索引、权重、Tokenizer及chat template。本次没有取得可独立确认的原仓库revision和全部Qwen权重SHA，不能编造；下载来源及本机完整哈希会分别保存在下载收据和deployment-lock。

## 固定工作流

- Z-Image原生UNETLoader/CLIPLoader/VAELoader，KSampler为9 steps、cfg1、euler/simple；实际尺寸由现有图片Worker按资产合同设置。
- H3原生MiniMaxH3ReferenceToVideo、INT8 ConvRot DiT、NVFP4/AWQ编码器、视频/音频VAE和Turbo LoRA；320×320、22帧、24FPS、4 steps。
- 原机没有登记第三方custom node；需要固定ComfyUI源码中的原生节点和其依赖。
- 工作流模板中的人物/视频文本已经清空，不分发历史提示词。真实Job才填入当前输入、参考图和实际提示词。
- 实际组件加载、缓存复用、MP4输出、后处理及质量检查证据仍由真实执行产生。本机部署登记只检查文件与配置，不等于验证了CUDA算子或推理。

## 版本可得性

`deploy/requirements/*.observed.txt`来自原机已安装distribution的Name/Version，不含原虚拟环境或轮子。Comfy requirements来自原固定源码。它们是复现依据，尚未证明所有包都能从公共源重新获得或在新系统解析兼容。

如模型仓库改名、ModelScope镜像不存在、revision不可取、SHA不符、ARM64/cu130算子不可用，应保留错误并停止。不要同时更换DiT和编码器，不下载HQ或其他量化版本来冒充当前合同。

下载脚本的allow_patterns参数依照[ModelScope1.34.0官方源码](https://raw.githubusercontent.com/modelscope/modelscope/v1.34.0/modelscope/hub/snapshot_download.py)。revision按服务支持的分支/标签选择；不要把文件revision直接当作仓库revision。
