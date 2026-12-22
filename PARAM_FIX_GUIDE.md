# 参数控件与纸张修订版（1.0.0-hf1）

本轮已验证的是本机源码启动器与 wheel；单文件 EXE 构建超时，旧服务进程没有被替换。工具目录和输入协议仍为 1.0.0。请用以下本机入口启动一个 stdio 进程（不要把同一服务注册两次）：

```bat
D:\FineReportMCP\run_local_hf1.cmd
```

启动器只供当前工程使用，调用本机 Python 3.12 与工程中已有的依赖，不修改注册或全局环境。修订版文件在 `dist\v1-0-0-hf1-local`，以该目录的 SHA256SUMS 为准，不要使用中间打包目录中的旧说明。既有 CPT 不会自动换型，须对选定模板执行下述操作。

## 已有学号控件换型

先以 `fr_inspect_param_panel` 读取 `p_ids` 的 `type`、`widget_class`、`return_format`、字典、坐标和源 SHA-256。在 `fr_upsert_param` 中仅请求控件层：

```json
{"viewlet":"FRDemo_Stscore.cpt","param_name":"p_ids","widget_type":"combo_checkbox","layers":["widget"],"dry_run":true}
```

成功预检不写文件。核对 `param_sync.previous_widget_type=checkbox_group`、`widget_action=converted`、`widget_type=combo_checkbox` 后，用 `dry_run=false`、`expected_source_sha256` 和不存在的 `output_viewlet` 另存新文件。再次读取，原生类应为 `com.fr.form.ui.ComboCheckBox`；返回必须仍是 `is_array=false`、分隔符为逗号。换型保留字典、事件和原控件尺寸，不自动重排面板；若旧按钮区很高，可另传 `fr_edit_param_widget.changes.bounds` 设置合适高度。

- 仅允许能够确认兼容的复选按钮组与下拉复选框互换。按钮组专属列数在改为下拉复选框时移除；未知专属扩展、其他不兼容的换型均拒绝，不能把“已更新”当成换型成功。
- 编辑已有控件时，省略类型和默认值分别表示沿用类型、保留默认值；不要把显式空字符串当成省略。显式空值清空所选层的默认值。跨层修改用 `fr_upsert_param`，只改单个控件用 `fr_edit_param_widget`。
- 对复选控件优先传列表，例如 `["1001","1002"]`。成绩模板所需的字符串是 `1001,1002`，而不是数组；MCP 在检查结果中展示解码列表，实际返回约定见 `return_format`。不需要改原 SQL。
- 新增控件可用 `options.return_format={"is_array":false,"delimiter":"||","start":"(","end":")"}`。例如两项 `["A,B","C"]` 编码为 `(A,B||C)`。原有数组、显式或隐含分隔符均按原约定处理；不可无损回读时拒绝保存。

## 联动

`fr_set_param_linkage` 支持已有或新建的 `combo`、`combo_checkbox`、`checkbox_group`，不隐式换型。已有控件省略 `widget_type`；新建多选层时显式传该字段以及所需的 `return_format`。班级与学号的 `levels` 示例：

```json
[{"name":"p_class","dataset":"Classes","key":"CLASSNO","value":"CLASSNO"},
 {"name":"p_ids","dataset":"Students","key":"SID","value":"SID"}]
```

下级查询必须引用上一级参数，不可循环引用。用户自定义的同名事件不会被替换。新版保留 SQL/JS 检查；帆软三级示例若含 `SELECT *` 和未过滤的地区字典查询，仍分别触发 S01 和 S02。仅对隔离测试副本列出九个所需字段，并给地区字典补非空过滤后再做正向验证。该副本不是原样本通过。

## 重复标题

`fr_edit_cpt_grid` 的 `{"op":"set_page_layout","repeat_rows":"1:2"}` 不会再按列宽调整 A5。冻结、插列也不会隐式扩纸。确需扩纸时单独声明布尔值 `"auto_fit_paper":true`；改纸张规格、方向、边距请用 `fr_set_print_settings`。保存前按请求独立核验，同时检查序列化后的纸张指纹。

## 本地复测

以下命令在完整源工程根目录运行，使用隔离目录和临时副本。带 --installed-panels 的命令和最后两条 stdio 命令需要安装中的成绩与三级示例模板。仅检查模板，不在业务数据库执行查询，不发布或填报。

```bat
py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps --steps full
py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps --steps release_stdio structure_stdio delivery_stdio cells column_stdio datasets stdio config_stdio
py -3.12 -B -X utf8 scripts/verify_param_returns.py
py -3.12 -B -X utf8 scripts/verify_param_returns.py --installed-panels
py -3.12 -B -X utf8 scripts/smoke_param_compat.py
py -3.12 -B -X utf8 scripts/smoke_param_compat.py --exe run_local_hf1.cmd
```

本次 560 项 pytest 均通过，8 组 stdio 覆盖 155 个工具。旧版 EXE 在副本上复现四项问题；补丁源码、启动器和独立安装的 wheel 均通过专项。帆软 Java 原生读取器通过合成工作簿和真实副本的独立参数面板。原始成绩模板整本离线读取在页眉页脚组件提示 No TrialLicense or AuthorizedLicense，故真实模板整本原生预览、浏览器交互与在线查询均为 not_verified。

帆软官方帮助：[三级下拉复选联动](https://help.fanruan.com/finereport/doc-view-1285.html) · [下拉复选框](https://help.fanruan.com/finereport/doc-view-256.html) · [页面设置](https://help.fanruan.com/finereport/doc-view-205.html)
