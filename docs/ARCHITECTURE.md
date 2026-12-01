# 运行架构与职责

```mermaid
flowchart TB
  Browser[浏览器18074] --> Gateway[UI网关与完整流程归档]
  Gateway --> Lab[18073 API / WorkspaceFlows]
  Lab --> Queue[磁盘持久化任务与唯一Worker]
  Queue --> MM[ModelManager + LeaseManager]
  MM --> Q[Docker / Qwen16K]
  MM --> Z[用户服务 / Z-Image ComfyUI]
  MM --> H[用户服务 / H3 ComfyUI]
  Queue --> CPU[FFmpeg / Python媒体处理]
  Queue --> Build[Phaser + esbuild]
  Build --> PW[隔离Playwright容器]
  Lab --> Files[素材 / 审核 / 检查点 / 候选试玩]
```

## Agent参与

- 游戏策划Agent：通过真实Qwen调用解释需求、整理设计和生成提示词。
- 美术Agent：对应Z-Image/H3的真实生产阶段；素材审核由用户完成。
- 技术架构师Agent：对应既有模板绑定、组装与编译，不任意生成新游戏架构。
- 测试工程师Agent：对应媒体程序检查和真实Playwright验收；不能把检查计划当成已通过。

前端状态动画由后台实际执行阶段驱动；角色气泡和发言保存在流程记录。排队、模型加载/卸载、审核、失败、完成、未知结果及断连不冒充模型正在生成。发布版几何占位动画仅替代视觉资源，不改变职责或实际执行证据。

## 持久化

流程、Job、批次和审核沿用现有原型文件记录及原子JSON写入，不为分享版本新建数据库或另一套任务系统。旧业务ORM源码仅在传递依赖需要时保留，不运行正式数据库迁移。

`var/queue/workspace-flows/`保存当前流程；图片、讨论、动作和批次目录各有持久任务记录。`var/flow-archives/`保存完整复现归档；`var/lifecycle/`保存主机独占租约与epoch；`var/deployment-lock.json`绑定本机服务和权重身份。

调用预算在真实发送前持久化；幂等请求ID、流程修订号、资产SHA和版本防止重复提交或旧页面批准新资产。未知调用结果不能自动重发。重启先核对现有证据，不重置额度。

## 模型状态与统一内存

生命周期状态保留UNLOADED、LOADING、READY、BUSY、DRAINING、UNLOADING、FAILED。Qwen/ComfyUI服务健康与模型组件实际执行证据是两件事；输出来源验证不能被“端口打开”代替。

采用单大型推理任务独占策略。四类图片是Qwen提示词→释放→Z-Image→释放→恢复Qwen。四动作批次先完成所有提示词，再释放其他模型、加载H3串行执行，正常清理后恢复Qwen。不同模型不能在释放未确认时提前加载。

观测包括MemAvailable、Swap、进程身份/RSS、OOM计数、内存压力及服务在途请求；不是只看nvidia-smi“显存”。MemAvailable低于4GiB停止阈值只是最后保护之一，不是可承诺的运行裕量。

## 分享副本特有的移植层

`backend/app/deployment.py`读取本机配置和身份锁。历史实验launch文件、原容器ID和外部8000作业查询不再是运行前提；作业排空检查读取本工作台真实任务记录，排除当前执行操作及尚未领取资源的队列项。

模板基线不含旧主角批准记录。独立图片合同不再要求原机已有获批主角作为伪前置；真实用户参考图确认、动作来源绑定、正式素材审核函数仍保留。

这些改动仅在分享包中完成，未同步至原DGX，也未通过运行测试。
