# Harness H1/H2

**H4.1 最新状态（优先于下文历史）：** TypeScript 6.0.3 / Phaser 3.90.0 静态检查、AST 方法范围与语义核验、候选快照检查后原子启用、严格 function-patch-1 和一次性夹具已实现。176 pytest / 32 subtests、Node 契约、前端构建/Lint 通过。新任务 `8f3201a87ec542fbb00a3bea932f3e7d` 的真实 Programmer 返回不完整协议，被拒绝并停止，源码未变；浏览器为 0/1/3，没有实际玩法输入成功。[详细验收](../../../docs/H4.1_ACCEPTANCE.md)。

`scripts/api-repair-smoke.ps1` 是全新夹具入口，其 function-receiver-v1 claim 已消费，**不要重跑**。它不派生旧任务，不批准策划，不改变产品能力标记。原始请求/响应、token、静态与浏览器结果均在 DGX `outputs/h4-api-repair/<task-id>/`；数据不提交或复制到 Windows。

函数补丁必填字段为 schema_version=`function-patch-1`、task_id、base_source_sha256、file、symbol、original_symbol_sha256、diagnosis、api_evidence、patch(old_text/new_text)、expected_behavior。当前仅允许 `src/scenes/GameScene.js` 的唯一 `GameScene#create` 方法体，API 依据必须逐项等于当前静态报告中的 Factory.existing 与 Body.setCollideWorldBounds 声明。Python 验证入口为 `function_patch.validate_patch/apply_function_patch`。检查器不接受模型配置、命令或路径扩大，失败候选保留证据但不切换当前指针。

最新实测：浏览器镜像与独立沙箱已验收，H3/H4 执行链已部署。当前开发夹具仍为 **5 passed / 2 failed / 22 blocked**；常规两轮修复后，另一次有登记、不可重复的 API 恢复也已用完两轮，均未通过。最终报告在 DGX `outputs/game-build-smoke/7e5d04914387464e82a78f1cc27f565d/repair-result.json`，`repair_loop_passed=false`、`deliverable=false`。以下 H1/H2/H3 准备状态段保留历史，当前结果以本段及最新状态文档为准。

当前验证：142 pytest / 32 subtests，3 个 Node 边界契约测试，前端构建/Lint 通过；未将它们计为真实玩法测试。最终启动错误为 `this.playerBody.setCollideWorldBounds is not a function`。Qwen 虽收到固定版本 API 依据并真实修改源码，但仍把 Factory.existing 的返回 GameObject 当成 Body；不再自动重置预算。下一步需要类型检查或函数级改动策略。

这是受控文件与工具执行基础层。生产运行位置为 DGX Linux，模型提案是数据。

## 数据与执行

- `protocol.py`：严格的 schema v1，只允许 create/replace 文本源码；默认最多 16 个变更、单文件 256KiB、单轮 1MiB、项目源码 2MiB/128 个文件。
- `workspace.py`：调用方选择可信任务根目录。模型仅能编辑允许的 `src/` 和文本 `assets/` 文件，不能修改依赖、构建配置、测试或元数据。拒绝越界、非规范路径、大小写冲突、符号链接、重解析点、硬链接和过期 SHA。
- 每批产生独立 `.harness/versions/<id>/`；全部写入成功后才原子切换 `current.json`。构建目录为单独副本，工具不能改写待验证源码。默认最多 32 个版本、32 个构建副本，达到配额后停止，不能自动清空。
- `exclusive()` 使用跨进程独占文件租约，覆盖整个变更和工具执行周期。陈旧或被篡改的锁要求检查，不自动强行移除。
- `restore()` 仅接受当前任务内部、经过清单和内容校验的历史源码版本，不操作数据库或全局目录。
- `tools.py`：只接受由受信任应用代码登记的 `ToolSpec`。不使用 Shell，不继承 API Key、代理、NODE_OPTIONS 等父进程环境，stdin 关闭；输出流持续排空但每流最多保留 8KiB，同时记录完整流的字节数与 SHA256。
- 超时和取消会终止本任务的 Linux 进程组并回收直接子进程，保存取消回执。该执行器不是容器或 OS 安全沙箱，不接受模型生成的任意主机命令；H2/H3 接入时仍须约束编译器、导入、浏览器与网络。
- `evidence.py`：追加写入真实执行回执，记录实际退出码、源码哈希、模型标识、预算和时间。凭据字段不会从模型元数据复制进回执。
- `controller.py`：主机必需检查与模型请求的检查取并集；未登记的检查在写文件前拒绝。失败立即停止后续工具。通过已登记检查仍返回 `deliverable=false`，避免把语法通过称为游戏完成。

## 工具可用性

H1 使用 `syntax`：`node --check src/main.js`。H2 独立入口使用 `compile`：固定的 `tooling/game-build/compile.mjs`，锁定 esbuild 0.25.12 / Phaser 3.90.0，构建时只解析和打包源码，不在主机执行它。`unit`、`browser` 未登记前请求它们会明确失败，不自动降级。

## H2 编程与实际构建

- `planning.py` 从已完成任务及最新 `review.human` 事件读取完整规划/美术/审核结果，验证结构、审批范围与人工覆盖理由，冻结为不可变字节及 SHA256。最新退回会阻止旧批准继续被使用。开发夹具必须显式选择，不能绑定真实任务或审批。
- `programmer.py` 在完整任务租约内提供规划、资产说明、完整当前源码、基础哈希和验收 ID。vLLM 只允许 DGX 回环地址；读取实际模型上下文，用服务端聊天 tokenizer 计数，预留 3840 输出 token 和 256 余量。超预算停止，不能截断源码。
- Qwen 只替换 `src/scenes/GameScene.js`，必须提交精确基础哈希、完整验收 ID 和 compile 检查。原始 JSON 提案先按大小限制留档，再校验范围；拒绝原因也写入证据。
- 模板入口、HTML/CSP、样式、依赖和编译器由主机维护。编译器仅从已核对哈希的源码清单加载相对导入和受信任 Phaser 桥接；不读取任务 npm 配置、不安装模型要求的依赖，不执行生成模块。浏览器运行与网络隔离仍属于 H3。
- 每次创建独立构建副本及封存的 `harness-source.json`。工具退出后重新检查源码/契约，核对 dist 文件清单、字节数、源码哈希、依赖锁和受信任模板/运行库内容。返回真实构建目录和六个产物哈希。
- 验收 ID 只是提案与策划的映射，不表示玩法断言已通过。H2 成功可以返回 `game_built=true`，仍保持 `browser_played=false`、`deliverable=false`。

Playwright、网页上的批准策划到开发入口及 Reviewer 执行证据/修复闭环仍属于 H3—H5。

## H3 代码与执行状态

`browser_runner.py` 和 `tooling/browser-test/` 已实现固定浏览器执行入口及 29 项机械宠物检查，代码已通过 **116 pytest / 32 subtests**、前端构建及 Lint。真实浏览器镜像尚在准备，H3 运行验收未完成。普通 pytest 不运行真实生成游戏；独立 browser-smoke/后台 worker 才记录真实试玩。

浏览器在非 root、network=none、read-only root、只读工具/产物挂载、cap-drop ALL、no-new-privileges、固定 seccomp 和限资源容器中启动。Chromium 内层沙箱必须可用；没有关闭沙箱的降级分支。Playwright 拦截并在内存返回已校验资产，没有 HTTP 监听服务，阻止其他请求及 WebSocket。实际容器设置与渲染进程状态会独立检查。

输入必须匹配当前源码版本、实际构建回执和固定开发夹具。H2 原始构建不被覆盖；H3 保存追加的 summary/result、PNG、trace 和哈希，结束/取消只清理本次 UUID/标签容器。用例区分通过、失败、前置阻塞，缺失用例或伪造成功会被拒绝。代码审查发现原场景 `this.player.add()` 疑似启动错误，尚需真实浏览器确认，不手工修改原始模型结果来掩盖它。

用 `scripts/browser-h3.ps1` 查看后台状态。worker 固定提交，准备成功后自动预检、测试原始构建及受保护部署；失败留存原因，产品 programming/browser 能力与 deliverable 继续保持 false，H4/H5 尚未完成。

## H4 预备实现（等待真实 H3 证据）

`execution_review.py` 核对当前源码、构建回执、最新浏览器尝试、原始结果、输入契约、固定用例及产物哈希，再调用本地 Qwen Reviewer。输出必须保留源码/浏览器/证据 SHA 绑定；仅作文本证据审核，不宣称看过截图。即使模型 approved，必需检查失败时主机仍阻止通过。

`repair_loop.py` 把真实测试过的开发夹具源码复制到新任务，独立构建基线，最多两轮 Qwen 变更。全过程持有任务租约，每轮重新编译、试玩、审核；原任务和历史报告保留。报告指针仅在子任务更新，各构建/审核/轮次仍不可覆盖。整段源码不截断，按实际 tokenizer 仅调整输出预算，修复至少预留 2048 token，否则停止拆分。

`scripts/repair-smoke.ps1 -SourceTask <H2任务UUID>` 必须先有真实 H3 执行证据，不能用源码推测伪造失败。新后台 worker 部署工具后自动调用该入口，超时先通过 SIGINT 取消协程，清理本次浏览器，再回收进程。最多两轮后如未通过，保留失败结果，不继续无限重试。

最新隔离验证为 **135 tests / 32 subtests**，前端构建/Lint 通过。H3 首轮下载已定位为两个 4MiB 短响应，修正为有限重试并复用其余缓存。这只是框架/传输验证；真实模型 Reviewer、自动 Bug 修复和最终试玩结果仍待后台执行报告。

## 验证

```powershell
python -m unittest discover -s tests -p "test_harness_*.py" -v
pwsh -File scripts/verify-release.ps1
pwsh -File scripts/harness-smoke.ps1
pwsh -File scripts/harness-smoke.ps1 -Qwen
pwsh -File scripts/game-build-smoke.ps1 -Fixture
# 或指定已有完整人工批准的策划任务（不会代替用户批准）：
pwsh -File scripts/game-build-smoke.ps1 -JobId <UUID>
```

Windows 的第一条命令跳过 Linux 链接/进程组用例，DGX 运行全部用例。默认 smoke 不调用模型；`-Qwen` 显式调用 DGX 回环 vLLM，检查实际模型和上下文预算后，请求一个很小的 JSON 文件变更并执行真实 Node 语法检查。

探针报告位于被 Git 忽略的 `outputs/harness-smoke/<id>/report.json`，源码和证据留在同一任务根目录；探针不修改已有项目或审批记录。

H2 报告位于 DGX `outputs/game-build-smoke/<id>/report.json`。本次真实 Qwen 构建为 `dd9fc30595bd49849c0b0503dd951362`：1340 输入 / 2457 输出 token，compile 退出 0，六个产物校验通过。89 项 pytest / 32 个子断言、前端构建和 Lint 通过；`tests/test_programmer.py` 包含审批、上下文、协议、真实编译和篡改检查。这些是构建与安全边界测试，不计为 20 项真实游戏试玩。
