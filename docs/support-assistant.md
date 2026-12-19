# Python 技术支持会话

在安装 Kaiji 的 mcp 可选依赖的独立环境启动。模型可查询文档、按编号回查、生成工单草稿。写入权限只在终端：查看草稿后单独输入 `/confirm` 或 `/reject`。同一会话重复确认返回同一编号。

```powershell
python -m kaiji.support --server F:/Repositories/Azusa/rag/run_docs_mcp.py --database tickets.sqlite --trace support-session.jsonl
```

需要 DEEPSEEK_API_KEY。首次使用下载 Azusa 固定的官方文档。账本须跨会话复用；该运行入口限制在 DeepSeek 官方 Flash 文本模型。终端以每行一轮输入，EOF 退出。返回的查询原文包含固定 CPython 提交链接。SQLite 持久保存已确认工单，会话中的未确认草稿随进程结束失效。

默认账本为 `.cache/engineering-flash.sqlite`，从工程根目录运行。模型使用 Flash Max。原始会话记录只保存在本机，回放样例为历史数据。

## 历史会话验收

* 直接询问 3.12 的 sqlite3.connect 是否接受 autocommit。模型实际执行搜索、按 ID 回查，再给出包含关键字参数的签名并引用 L259–263。
* 输入缺少版本的 invalid keyword 报错，界面首先询问版本并保留原问题。补充 Python 3.11 后，模型回查 3.11 的 L258–261，解释了参数缺失。
* 使用公开文档改进建议申请建单。一次草稿带未核实的证据编号，界面拒绝确认；之后模型重新准备草稿，终端确认，SQLite 返回 1。再次确认仍返回 1。另一次已生成的草稿被用户拒绝，后续确认返回 no_draft。

全部对话都在本地测试数据库上进行。无效证据与越界扩写仍可能出现在模型文字中。例如 3.12 的直接答复正确引用了签名，又把 None 列为待询问的参数值；该段签名没有证明此项。此类额外断言进入证据核验对照。
