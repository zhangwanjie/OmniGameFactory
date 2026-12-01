# 发布视觉素材

当前包不附带旧Agent原画、真实说话视频、原会议视频、办公原画或个人BGM，因为未找到完整再分发授权依据。聊天里的素材使用/审核同意，不自动等于公开授权。

本次新建的几何占位素材采用MIT：四种颜色的简化桌面角色、4×4轻微变化图集、50帧会议示意图。它们明确是发布占位，不伪造用户素材审批。来源和SHA见`assets/ASSET_SOURCES.json`。

## 替换为自己的资源

1. 四位角色参考图和等待图使用320×320透明PNG，固定画布和定位。
2. 说话图集为4列4行、每格320×320，总1280×1280、16FPS；不要改成游戏用3×3。
3. 更新`tooling/agent-workspace/assets/agent_idle_manifest.json`中的图片SHA和reference SHA；更新index.html中相应`data-reference-sha256`。
4. 发布目录`assets/public-agents/<角色>/sheet.png`在工作台资源目录下；同步更新`agent_animation_catalog.json`的sheet/asset SHA和animation.source.original.sha256。
5. 发布catalog使用`DISTRIBUTION_PLACEHOLDER`，不是APPROVED。自行替换时用明确的发布来源说明，不伪造历史用户批准收据。
6. 会议播放器当前保持原协议：50帧、10FPS、8×8图集、512×512单格，完整4096×4096，其中内容区域288×512。占位内容可换成自有授权视频按该协议产出的图集。
7. 办公背景当前使用CSS颜色，不引用缺失原画。需要背景图片时，应使用自有授权文件并调整网关静态白名单。

本轮没有重新调用imagegen、H3或其他模型；占位图是程序生成的几何图形，不是新AI素材生产。

## BGM

未授权音乐不随包分发。当前代码在没有`templates/shared/bgm/manifest.json`时显式记录“未启用BGM”，不阻塞游戏构建。

如需音乐，请准备有权分发的MP3与播放脚本，按现有`tooling/prototype/game_bgm.py`合同添加曲目文件、字节数和SHA；该目录存在但文件损坏仍报错，不静默跳过。不要将个人音乐库直接复制到公开仓库。
