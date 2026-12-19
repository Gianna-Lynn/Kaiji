# Kaiji · Python 报错排查 Agent

<img align="right" width="31%" alt="甲斐路号驶过山间的铁路桥" src="src/kaiji/web_static/rail.svg">

**同一行代码，在我的电脑上能跑，换到另一台机器却报错。差在哪？**

Kaiji 帮 Python 开发者排查 API 的版本差异。它会追问运行环境，按版本检索 CPython 文档，把可核对的原文放在结论旁。需要找同事跟进时，可以把问题、环境和依据整理为本机工单，由你修改和确认。

[三分钟演示](docs/interview-demo.md) · [运行与数据边界](docs/support-assistant.md) · [实验记录](docs/updates/README.md) · [开发路线](docs/roadmap.md) · [持续集成](https://github.com/Gianna-Lynn/Kaiji/actions/workflows/ci.yml?query=branch%3Acodex%2Fagent-engineering)

<br clear="right">

## 拿这行代码试试

```python
import sqlite3

sqlite3.connect(':memory:', autocommit=True).close()
```

| 环境 | 这行代码的结果 | 可核对的依据 |
|---|---|---|
| CPython 3.11 | 抛出 TypeError，连接参数无效 | [原文 258–261 行](https://github.com/python/cpython/blob/deaf509e8fc6e0363bd6f26d52ad42f976ec42f2/Doc/library/sqlite3.rst#L258-L261) 的签名止于 `uri=False` |
| CPython 3.12 | 可以打开并关闭内存数据库 | [原文 259–263 行](https://github.com/python/cpython/blob/0fb18b02c8ad56299d6a2910be0bab8ad601ef24/Doc/library/sqlite3.rst#L259-L263) 列出关键字参数 `autocommit` |

[复现测试](tests/test_desk.py) 在对应解释器运行固定样例。排查台只读你的问题，不执行粘贴的代码。移除参数可以帮助定位问题，事务行为是否符合应用预期还得另行验证。

## 打开排查台

已在[工程分支](https://github.com/Gianna-Lynn/Kaiji/tree/codex/agent-engineering)根目录时，可以跳过克隆步骤。第一次体验请在新目录中获取这一版。

```sh
git clone --branch codex/agent-engineering --single-branch https://github.com/Gianna-Lynn/Kaiji.git Kaiji-demo
```

进入 `Kaiji-demo` 目录后，安装了 Docker Compose 的机器可以直接运行一条命令。

```sh
docker compose up --build
```

打开 [http://127.0.0.1:8000/support](http://127.0.0.1:8000/support)。点第一条报错，补充 **Python 3.11**，展开原文。点 **对比两个版本**，再点 **准备工单**。新建会话后用 **恢复上次工单** 找回草稿。可先取消，再重试并确认。容器仅启用离线排查和历史录制，数据保存在本机命名卷。

<details>
<summary>用 Python 3.11 或 3.12 直接运行，支持 Windows 和 Linux</summary>

首次安装需要联网。Windows PowerShell 在克隆得到的工程根目录执行以下命令，已有独立虚拟环境可跳过创建。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install '.[dev,service,mcp]'
.\.venv\Scripts\python.exe -m kaiji.desk --offline-only
```

Linux 或 macOS 使用以下命令。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install '.[dev,service,mcp]'
.venv/bin/python -m kaiji.desk --offline-only
```

服务只监听回环地址。可加 `--port 8010` 换端口。关闭服务用 Ctrl+C。代码修改后在独立环境重新安装本项目，保持其他工作区的共享环境不变。

</details>

**默认离线排查**用规则决定下一步，实际启动本地 MCP 服务，执行检索、回查、审批、记忆和计时。内置 [17 条固定签名](src/kaiji/resources/signatures.json)，覆盖 CPython 3.11.0 / 3.12.0 的 sqlite3.connect 与部分 asyncio API。无命中只表示样本不足。历史录制逐步展示旧会话，两个入口均不调用模型。

**实时模型**在服务端已配置 `DEEPSEEK_API_KEY` 时用 `python -m kaiji.desk` 启动，再在页面主动选择。会向 DeepSeek 发送问题和必要上下文，按 Flash Max 计费。请先读[持久账本与隐私说明](docs/support-assistant.md)。项目定位为可信本机实验，未接外部工单平台，未做公网多租户部署。

## 哪些工程决策能被实验验证

| 问题 | 观察 | 复核 |
|---|---|---|
| 压缩对话会丢信息吗 | 4 段各 20 轮的合成对话，末轮输入合计从 4,796 降至 1,208 tokens，混合策略与完整历史均答对 16/16 个字段，短窗口只答对 4/16 | [上下文对照](docs/updates/M02.md) |
| 多一个核验员值得吗 | 同 4 道签名题，单 Agent 与多 Agent 首轮均通过 4/4，请求数从 12 增至 16。默认使用单 Agent | [逐题与失败复跑](docs/updates/M05.md) |
| 模型裁判是否可靠 | 以固定签名构造 12 对候选。留出组 12/12 条与预标答案一致，6/6 对换序均判对，校准组 1 次缺测 | [LLM-as-a-Judge](docs/updates/M07.md) |
| 断线会重复建单吗 | Flash Max 实测三轮依次通过 4/8、7/8、8/8 步。第三轮两次确认，独立查询只读到一张工单 | [失败记录](docs/updates/M09.md) · [事务故障测试](tests/test_approvals.py) |

网页的“评测记录”从归档逐题数据生成。样本较小，裁判标签尚无人类独立复标，八步流程也有前后依赖。这些实验用于复核特定行为，不能推断开放问答准确率或线上收益。

## 读代码和复验

从[会话入口](src/kaiji/support.py)沿着一次问题走。单 Agent 的[工具循环](src/kaiji/runtime.py)负责调用和回填，[上下文](src/kaiji/context.py)与[本机记忆](src/kaiji/memory.py)分别处理本轮预算与跨会话环境。选择[多 Agent](src/kaiji/team.py)时，主管把检索和核验分给独立上下文。两条路径都经过[原文检查](src/kaiji/trust.py)和[用户审批](src/kaiji/approvals.py)。[时间线](src/kaiji/timeline.py)记录各环节开销。[MCP 接入](docs/support-mcp.md)可替换为独立的 Azusa 文档服务。

以下命令使用已装好项目的独立环境。无需密钥。

```sh
python scripts/verify_engineering.py
python eval/support_bench.py
python scripts/build_report.py
python eval/judge_signatures.py
python -m kaiji.inspect_runs eval/offline_timeline.jsonl --failed
```

第一条运行本地测试并回放历史工单，未配置 Azusa HTTP 网关时跳过一项外部集成。第二条运行 115 项规则与组件回归，未测量真实模型答题率。其余命令核对评测页、复算裁判结果和读取失败时间线。

<details>
<summary>原生 Runtime、LangGraph 对照与学习分支</summary>

本工程分支保留原生 Runtime 课程、合成故障实验和早期 Chat/Web 示例。用 `python -m kaiji.demo`、`python -m kaiji.course_demo`、`python -m kaiji.eval_demo` 了解组件。预设动作、模拟观测与各版本的历史数据分别记录，不混入上面的实测。

- [课程入口](LEARNING.md) · [原生设计](docs/architecture.md) · [框架对照](docs/framework-comparison.md) · [证据索引](docs/evidence-index.md)
- [历史服务与部署](docs/portfolio) · [分支说明](docs/branch-migration.md) · [原有 Demo](docs/demo-guide.md)

`main` 记录既有个人实现，`develop` 用于学习，`solution` 保留参考实现。本分支基于参考代码，由编码 Agent 协助扩展并保留逐阶段验收记录。工程通过测试与作者已能独立解释、修改是两件事。[更新索引](docs/updates/README.md)为后者留了单独的自查栏。

Kaiji（甲斐路号）与 [Azusa](https://github.com/Gianna-Lynn/Azusa)（梓号）的命名呼应。

</details>
