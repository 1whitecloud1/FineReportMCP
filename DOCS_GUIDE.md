# FineReport 11 官方教程知识库

在 Codex 或 DeepSeek Harness 中可直接说“查本地官方教程，比较下拉复选框用 SQL 和公式做参数联动的步骤，附上原文链接”。查函数时可说“查 SUMIFS 的语法、版本要求和示例”。

## 接入与使用

本机两个客户端均从 `run_mcp.py` 启动。首次加载新增工具需要重新连接 `finereport`。运行 `fr_list_doc_categories` 即可查看分类、已收录篇数、最近检查时间和失败数。同一目录中的索引更新后，下一次查询就能读取已提交的内容。

| 工具 | 参数示例 | 返回内容 |
|---|---|---|
| `fr_list_doc_categories` | `{}` | 帮助中心的原始主题及篇数 |
| `fr_search_docs` | `{"query":"下拉复选框 参数联动","category":"参数应用","limit":5}` | 文章 ID、标题、来源、日期、摘要、正文偏移 |
| `fr_read_doc` | `{"doc_id":1285,"offset":0,"length":3000}` | Markdown 正文片段和下一段的字符偏移 |
| `fr_search_functions` | `{"query":"SUMIFS"}` | 按名称或用途搜索公式与函数类教程，优先展示定义和语法 |
| `fr_update_docs` | `{"doc_ids":[1285,4582],"refresh":true}` | 联网复查指定文章，报告变化、跳过、失败和剩余数量 |

- 查询采用 SQLite FTS5，支持中文短词、英文函数名和数字。空格分开的词必须全部命中。`category` 可省略，填写时需与分类名称完全一致。搜索结果每页 1–30 篇。
- 搜索响应顶层的 `next_offset` 用于翻页。单条结果内的 `offset` 可传给 `fr_read_doc`，直接从命中位置附近读起。每次读取 1–30000 个字符，返回的 `next_offset` 为空时已到末尾。
- 只有更新工具联网。默认检查尚未收录的文章，每次 10 页，最多 20 页。未指定 ID 时会读取帮助中心首页和本地文章链接。`refresh=true` 还会复查已有文章。失败时保留上次成功的内容。未部署后台定时任务。

## 批量同步

在源码根目录下使用装好项目依赖的 Python。首次同步可直接运行第一条。后续按需选择命令。

```powershell
# 发现新页面、补齐遗漏并重试失败页
.\.venv\Scripts\python.exe .\scripts\sync_docs.py

# 复查已有页面，按内容摘要增量写入
.\.venv\Scripts\python.exe .\scripts\sync_docs.py --refresh

# 只复查 2 篇指定教程
.\.venv\Scripts\python.exe .\scripts\sync_docs.py --ids 1285 4582 --refresh

# 使用本地 Markdown 和清单离线校验、重建全文索引
.\.venv\Scripts\python.exe .\scripts\sync_docs.py --rebuild
```

可用 `--limit 100` 限制本次处理页数。长任务每 150 页保存一次，重新执行时默认跳过已收录项。若已有原始网页，可用 `--import-html <目录>` 离线导入 `doc-view-数字.html`。安装新版 Python 包后，也可使用 `finereport-mcp-docs` 命令执行相同操作。

同步结果中的 `attempted` 表示已处理数量，`changed` 表示新增或改变的文章数，`indexed` 表示当前总篇数。`errors` 列出本次失败的 ID 和原因。`article_missing` 表示源站提示文档不存在，`article_unavailable` 表示暂不支持查看。存在失败或中止时命令返回非零状态，已完成的批次仍保留。遇到 403、429、503 时会停止本轮请求。

## 存储与范围

源码模式默认使用项目下的 `knowledge`，也可在环境变量或 `.env` 中配置绝对路径 `FR_DOCS_DIR`。多个客户端和同步脚本必须指向同一知识库。该目录不随源码、wheel 或 EXE 分发。

| 路径 | 内容 |
|---|---|
| `knowledge/目录.md` | 可点击的分类目录 |
| `knowledge/official/<主题>/<ID>.md` | 一篇一份，含官方链接、原文更新日期（如有）、标题、正文、表格和代码 |
| `knowledge/manifest.json` | 文章元数据、关联 ID、SHA-256、检查时间和失败记录 |
| `knowledge/index.sqlite3` | 本地正文快照和 FTS5 索引，与模板搜索缓存独立 |

来源为[帆软 FineReport 11 帮助中心](https://help.fanruan.com/finereport/)。采集沿公开学习路径、项目引用、正文及上下篇链接发现文章，未关联、已删除或限制访问的页面可能缺失。图片、视频和模板附件保留原站链接，查看这些资源需要联网。复杂表格会展开为 Markdown 表格，精确排版请参阅原文。教程内的脚本和命令仅为示例，执行前请核对环境、适用版本及权限。

遇到 `docs_not_initialized` 时先检查目录设置，再补齐数据或离线重建。重建要求 Python 使用的 SQLite 已启用 FTS5，并逐篇校验清单摘要。请避免手工修改生成的 Markdown。如有单篇损坏，用 `--ids 数字 --refresh` 重新同步相应文章。
