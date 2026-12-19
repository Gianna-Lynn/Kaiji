# 从 Kaiji 调用版本文档服务

在独立环境中安装 Kaiji 的 `mcp` 可选依赖，准备 Azusa solution 的 `rag/run_docs_mcp.py`，运行：

```powershell
python scripts/check_docs_mcp.py F:/Repositories/Azusa/rag/run_docs_mcp.py
```

本命令启动 Azusa 子进程，完成 MCP 握手和 schema 发现，再由 Kaiji 的 ToolExecutor 搜索指定版本并按 evidence_id 回查；空结果为成功的空列表，服务端工具错误为不可重试，断连为可重试的结构化错误。第一次搜索需要下载公开文档，之后复用哈希校验的缓存。

现有 HTTP AzusaAdapter 使用固定 URL、显式注册的 search_azusa 和 get_chunk_by_id，支持其已有知识库、检索模式和 HTTP 错误码。stdio MCP 客户端在启动时发现工具并检查输入字段，用一个子进程服务当前会话，当前证据库为固定版本 Python 文档。两者均通过 ToolRegistry 校验结果；两个入口的语料和检索模式不同，不能据此比较传输延迟或命中率。独立 SDK 客户端的验证位于 Azusa 的 `rag/tests/check_docs_mcp.py`。
