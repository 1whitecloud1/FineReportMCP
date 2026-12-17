# FineReport MCP 1.0.0 兼容矩阵

稳定承诺只覆盖有证据的本地功能，不代表平台已部署。静态检查、Java 读回、在线执行和页面渲染是不同结论。构建与安装方法见[安装说明](RELEASE_1.0.0.md)。

## 协议和兼容范围

服务 `finereport-mcp`，传输 stdio，客户端别名示例 `finereport`。155 个工具、5 个只读资源。保留 0.18.0 的 136 个输入签名及原 0.8.0 的 49 个工具和 2 个本地资源。116 项稳定，39 项实验。`tools/list` 可查详细参数、返回 schema、稳定等级。见 [清单](src/finereport_mcp/api_contract.json) 的 `legacy/since_018/stability/input_sha256/output_fields`。返回字段列表取自实际离线调用，预检、成功、失败分支各有差异，不排斥可选扩展。

**升级示例**：`fr_clone_template` 的 `{"source_viewlet":"测试/源.cpt","target_viewlet":"测试/另存.cpt"}` 请求不变。旧 `source/source_viewlet/target/target_viewlet/bytes_written/hygiene` 保留，结构化响应增加 `schema_version="1.0.0"`，实际发布模板时另有 `change_set` 的工具名、来源/基线/请求/依赖/输出哈希、行项目计数和 `published=true`。新建时无源，以空字节 SHA-256 作为基线。旧字段至少保留一个小版本。请传真实 JSON 布尔和整数，不能用 `"false"`、`"1"` 或 `0.0` 代替。

先看 MCP `isError`，再读结构化 `ok/status/code`。拒绝可以走既有 MCP 异常通道（不保证提供结构化内容），也可正常返回 `ok=false`。`P001` 目标冲突或文件不可用；`P002` 来源或依赖改变；`P003` 协作取消/超时；`V001` 参数或结构无效；`D002` 候选差异超出请求范围。既有 `C02/C002/F002` 门禁保留。遇到冲突应重新读取源文件并预检，不能自动覆盖、删除原件或降低校验标准。

| 维度 | 本版验证范围 | 尚不能证明的部分 |
|---|---|---|
| Windows、Python | 3.10/3.11/3.12 分别建立独立环境，安装 wheel、启动、另存和覆盖保护；3.12 另做 0.18.0 升级、回退、再安装。各项结论见验收记录 | 其他 Python 版本和 macOS/Linux 原生实机 |
| 客户端 | 隔离 stdio、临时 CODEX_HOME 的 CLI 注册读取、Windows EXE 两个命令入口 | 用户实际注册或已有进程未切换，GUI 和第三方客户端未实测 |
| FineReport | 本机 11.5.16 库的 1,550 份 CPT（含显式标记 11.0.0 的 292 份、聚合 4 份、多表 35 份）及 FVS 220 份（多页 25 份）在副本上核对 | 不是 11.0 运行时测试；实际库中未发现显式 11.5.x 标记，11.5.0 标记用合成文件单测 |
| 数据集 | SQL、11 种内置字段类型、树、关联、联合、Excel、程序、过程等配置的原生读取；服务器快照、只读查询用隔离样本验证 | 不执行存储过程、真实业务查询或填报 |
| 数据列 | 实际过滤 206 份，重绑、只改样式各 204 份通过，2 份原 C02 拦截；非求和 11 份保留；原生合成数据 sum/count/average/min/max 均通过 | 原生排序和完整公式插件上下文缺少授权 |
| CPT | 分页分栏、主子依赖、分块定位、移动端顺序、页码元素、十类图表、四种填报配置；CSV/TXT/扁平 XML 和 Excel 快照 | 含完整复合页脚的原生工作簿需许可；真实打印、移动端、桌面对照及 CSV 插件未验证；非首表只导入快照 |
| FVS、历史 FRM | 组件引用、私有表格、事件图，原生 JSON/.chart/.ec 读取；FRM 审计和迁移对照只用合成样本 | `fr_json_only` 不代表 Duchamp 加载；缺真实 FRM 迁移对，不执行转换 |
| 预览和交付 | 离线和模拟 HTTP：未登录、登录与续期、错误页、HTML、CSV、JSON、二进制格式、空文件和受限读取 | 真实登录、在线渲染、下载、截图、交互均 `not_verified` |
| 文件系统 | 中文、空格、深层路径、拒绝覆盖，源漂移、失败清理、异常模板、超时、取消前阻断提交 | 不提供跨主机分布式事务。既有通用 FRM 入口只做其原有 XML 检查，不保证 CPT 语义差异 |
| 平台 | 受控模拟 GET、清单和本地预检，无远程写入。验收依据是行为而非工具是否存在 | 真平台 API、测试账号和多角色权限未核准，apply 类写入、线上恢复及外发均未注册 |

限制：XML 64 MiB、JSON 32 MiB、归档文件 256 MiB，解压条目、图片、Excel、导出另有限制。大表按工作表、分块及网格窗口分批取回。MCP 120 秒上限；内部 115 秒预算在扫描与提交前协作检查，不能保证即时中断底层解析。预览须显式请求，授权不足为 `not_verified`。

## 实验性工具

- `fr_audit_frm`
- `fr_batch_export`
- `fr_batch_validate`
- `fr_check_online_connection`
- `fr_db_dry_run`
- `fr_db_probe`
- `fr_diff_frm_to_fvs`
- `fr_diff_template_versions`
- `fr_export_excel`
- `fr_export_image`
- `fr_export_pdf`
- `fr_export_report`
- `fr_export_word`
- `fr_get_online_dataset_columns`
- `fr_get_online_dataset_data`
- `fr_get_online_template_params`
- `fr_get_schedule_run`
- `fr_get_template_mount`
- `fr_get_template_versions`
- `fr_inspect_subreports`
- `fr_list_online_datasets`
- `fr_list_online_templates`
- `fr_list_permissions`
- `fr_list_platform_folders`
- `fr_list_schedules`
- `fr_list_server_datasets`
- `fr_manage_mobile_layout`
- `fr_prepare_mount`
- `fr_prepare_publish`
- `fr_prepare_schedule`
- `fr_preview_check`
- `fr_preview_dataset`
- `fr_preview_screenshot`
- `fr_run_online_template`
- `fr_set_page_numbers`
- `fr_set_subreport`
- `fr_validate_formula`
- `fr_validate_fvs_interactions`
- `fr_validate_native`

后续补测需要已核准的隔离工程、接口与插件文档、测试角色和固定样本。详见[平台指南](PLATFORM_GUIDE.md)。
