# 用 MCP 查版本文档

在安装 `.[service,mcp]` 的独立环境中，从工程根目录执行。下面的连接检查不调用模型。

```powershell
python scripts/check_docs_mcp.py
python -m kaiji.docs_server --http --port 8765
```

第二条命令占用当前终端。在同一虚拟环境的另一个终端验证 HTTP，再用离线规则连接主服务和一个额外服务。

```powershell
python scripts/check_docs_mcp.py http://127.0.0.1:8765/mcp
python -m kaiji.support --offline --extra-server mirror=http://127.0.0.1:8765/mcp
```

默认主服务通过 stdio 启动。加 `--server http://127.0.0.1:8765/mcp` 可把主服务改为 HTTP。CLI 可以再连接最多三个显式配置的同契约文档源，额外工具使用 `mirror__search_docs` 等名称。网页实时模式通过 `python -m kaiji.desk --support-server http://127.0.0.1:8765/mcp` 配置主服务。网页离线模式固定使用内置样本，额外服务只在 CLI 注册。规则只调用主服务，跨服务回查见[协议测试](../tests/test_mcp_services.py)。仅指定自己信任的本机脚本，启动它会执行其中的代码。

[内置样本](../src/kaiji/resources/signatures.json) 选取 Python 3.11.0、3.12.0 中 sqlite3.connect 和若干 asyncio API 的 17 个签名，每条提供固定 CPython 提交和行号，编号由源文件 SHA-256 与行号组成。来源为 [CPython 3.11](https://github.com/python/cpython/tree/deaf509e8fc6e0363bd6f26d52ad42f976ec42f2/Doc/library)、[CPython 3.12](https://github.com/python/cpython/tree/0fb18b02c8ad56299d6a2910be0bab8ad601ef24/Doc/library)，参见 [Python 许可](https://docs.python.org/3/license.html)。搜索按名称与参数匹配。空结果只说明样本缺失，不能据此断言某 API 不存在。

## 连接外部 Azusa

在独立环境中安装 Kaiji 的 `mcp` 可选依赖，准备 Azusa solution 的 `rag/run_docs_mcp.py` 和该脚本依赖。下例要求同一解释器能加载服务依赖。

```powershell
python scripts/check_docs_mcp.py F:/Repositories/Azusa/rag/run_docs_mcp.py
```

本命令启动 Azusa 子进程，完成 MCP 握手和 schema 发现，再由 Kaiji 的 ToolExecutor 搜索指定版本并按 evidence_id 回查。空结果为成功的空列表，服务端工具错误为不可重试，断连为可重试的结构化错误。第一次搜索需要下载公开文档，之后复用哈希校验的缓存。

现有 HTTP AzusaAdapter 使用固定 URL、显式注册的 search_azusa 和 get_chunk_by_id，支持其已有知识库、检索模式和 HTTP 错误码。stdio MCP 客户端在启动时发现工具并检查输入字段，用一个子进程服务当前会话，当前证据库为固定版本 Python 文档。两者均通过 ToolRegistry 校验结果。两个入口的语料和检索模式不同，不能据此比较传输延迟或命中率。独立 SDK 客户端的验证位于 Azusa 的 `rag/tests/check_docs_mcp.py`。
