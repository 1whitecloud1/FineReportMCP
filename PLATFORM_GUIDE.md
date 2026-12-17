# 平台目录、版本、调度与发布预检（1.0.0）

7 个受控读取接口和 3 个本地预检接口全部标为实验性。预检的 `local_preflight=passed`、`write_enabled=false` 与 `platform=not_verified` 不矛盾。资源清单只按本地受支持的资源类型核验，隐藏路径、不可解析文件和不明文件类型不应上传。连接、插件可用性请另查。重放保护只记当前进程内最近 2,048 个意图的摘要，不是平台持久化回执。

**默认离线。** 本机另存、读取授权平台、修改平台是三件事。本版本只具备前两种入口和本地变更预检；并不支持实际发布、挂载、授权、创建任务、分发或恢复线上版本。即使在请求中加上确认字段也不能开启写入。

## 先确认环境，再读平台

沿用 [v0.18 只读接入](DELIVERY_GUIDE.md) 的本机固定清单、SHA-256 校验和 Bearer 身份。未配置返回 `unsupported / not_verified`，不会探测地址或回退到本机同名文件。不要向聊天窗口提供凭据。下表是**适配器合约**，不是帆软固定 URL，不直接假定设计器或决策平台存在这些端点。只能由管理员在确认版本、权限、插件和只读性质后配置实际 GET 路径。

每个新查询都要求清单同时提供 `platform_info` 和对应操作。先 GET 获取 `platform_version`、与清单相符的 `plugin_version`、非空 `subject_id`、包含目标操作的 `operations`；接着才 GET 业务响应。业务响应必须带相同 `subject_id`、顶层和逐行显式布尔 `permissions`、`items` 和 `has_more`。请求 ID 只提供资源标识，不传 URL。每页 1 至 200 条、偏移 0 至 100000，每个请求 1 至 20 秒、响应不超过 2 MiB。

| MCP 工具 | 只读操作 | 范围及返回摘要 |
|---|---|---|
| fr_list_platform_folders | platform_folders | directory；folder:ID、名称 |
| fr_get_template_mount | template_mount | directory、template、file；online:ID 所挂目录 |
| fr_list_permissions | permissions | 前三项 + permission；主体、动作、是否获准 |
| fr_list_schedules | schedules | 前三项 + schedule；schedule:ID、名称、启用状态 |
| fr_get_schedule_run | schedule_run | 前三项 + schedule；run:ID、任务、状态、原因码、附件名称与字节数 |
| fr_get_template_versions | template_versions | 前三项 + version；版本 ID、SHA-256 和可选分区哈希 |
| fr_diff_template_versions | template_versions | 一次请求 versions=[before,after]，仅比较双方都有的分区，缺版本或分页未取全不推断 |

原始日志、下载地址、权限外行和敏感字段不返回。失败原因应由适配器提供短代码，不是邮件内容或异常堆栈。哈希差异不是逐单元格差异，下载到授权副本后可用 fr_diff_template 进一步检查。

## 可离线尝试（不会发请求）

~~~json
{"tool":"fr_prepare_publish","arguments":{"viewlet":"示例/汇总.cpt","template_id":"online:sales","request_id":"review-1","idempotency_key":"sales-plan-1"}}
{"tool":"fr_prepare_mount","arguments":{"template_id":"online:sales","folder_id":"folder:finance","request_id":"review-2","idempotency_key":"sales-plan-2"}}
{"tool":"fr_prepare_schedule","arguments":{"template_id":"online:sales","name":"每日核对","frequency":"weekdays","time_utc":"08:30","request_id":"review-3","idempotency_key":"sales-plan-3"}}
~~~

- 发布清单逐个列出 CPT/FVS、可解析的外链子报表、归档资源、数据集、参数名、插件/连接依赖和哈希，不包含参数默认值、SQL 或脚本。未知插件、服务器连接和外部运行时依赖不等于已验证。链接缺失、递归、参数失效或静态门禁失败会阻止预检。
- 挂载、发布和定时调度彼此独立。只描述 daily 或 weekdays 与 UTC 时间，不代发邮件、短信、FTP，不做目录授权。
- `local_preflight=passed` 仅表示本地预检通过。顶层仍是 `status=not_verified`、`platform_changed=false`、`write_enabled=false`。相同意图与幂等键重复返回相同计划哈希和 `replayed=true`；同键异意图报 `idempotency_conflict`。进程内最多保留 2048 组摘要，不跨重启，不是线上幂等账本。
- 不注册 fr_apply_publish、fr_apply_mount、fr_apply_schedule、fr_restore_template_version。要开放它们必须另有已核准接口、隔离工程、两类权限账号、明确授权、持久化幂等回执与失败恢复验收。若人工发布失败，先核对目标版本与任务 ID，再用保留的源副本和最新状态生成新预检；不要删除平台已有文件或重复提交任务。
