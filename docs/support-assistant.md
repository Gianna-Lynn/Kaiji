# Python 报错排查台使用说明

在[工程分支根目录](../README.md)安装服务和 MCP 依赖，以下 `python` 均指这个独立环境的解释器。

## 选择入口

| 入口 | 谁选择下一步 | 有没有真实操作 |
|---|---|---|
| 网页离线排查 | 本地规则，限一个 API 和至多两个版本 | 会启动内置 MCP、回查原文、保留显式记忆，确认后写本机工单。没有模型请求 |
| 网页历史录制 | 顺序播放固定输入与旧回答 | 读[录制样本](../src/kaiji/web_static/support-record.json)，只在最后明确确认时向回放库写单 |
| 网页实时模型 | 用户选择单 Agent、规则规划、回答自检或多 Agent 核验 | 使用服务端密钥请求 DeepSeek Flash Max。模型可提议草稿，不能自行确认 |
| 终端 `kaiji.support` | 加 `--offline` 走本地规则，省略时使用模型 | 每行一轮，适合观察 JSON 字段和导出时间线 |

```powershell
python -m kaiji.desk --offline-only
```

访问 [本机页面](http://127.0.0.1:8000/support)。首次连接要等文档子进程启动。新建会话、切换模式或策略会断开当前会话，重置即时对话，不清理已保存的记忆和审批。若输入区不可用，先检查服务终端是否已安装 `.[service,mcp]`，再点“新会话”。停止后续步骤只能阻止尚未开始的动作，已发出的请求可能仍会收费。

内置 [17 条签名](../src/kaiji/resources/signatures.json)来自 CPython 3.11.0 和 3.12.0。支持 `sqlite3.connect` 及 asyncio 的 `create_task`、`TaskGroup`、`sleep`、`timeout`、`wait_for`、`wait`、`to_thread`，还收录 3.12 的 `eager_task_factory`。查询 3.11 中未收录的签名会明确缺少依据。离线参数识别使用有限[词表](../src/kaiji/local_support.py)，可自行核对回查的完整签名。不存在执行用户代码的工具。

可以在查完 `sqlite3.connect` 后问“那 Python 3.12 呢？”或“请为上一个问题准备工单”。改问 `requests.get`、同时指定 `asyncio.wait` 和 `asyncio.wait_for` 或换成无法辨认的登录问题时，离线规则会要求给出明确目标。提交前请看清楚问题、环境和原文，尤其是问题中有多个版本时。

## 一次可恢复的离线会话

```powershell
python -m kaiji.support --offline --profile demo --thread sqlite --database .cache/demo-tickets.sqlite
```

在终端逐行输入以下三句。

```text
sqlite3.connect(':memory:', autocommit=True) 报 TypeError
3.11
请为上一个问题准备工单
```

看到 `awaiting_confirmation` 后退出，重新执行同一命令。先输入 `/confirm` 会得到 `stale_draft`。接下来输入以下四行。

```text
/resume
/edit 已核实 3.11 签名没有 autocommit，需确认是否升级
/confirm
/confirm
```

两个编号应一致。另开线程可以改试 `/reject`。确认前会持久保存待审草稿与原文，工单表仍然零新增。审批默认 30 分钟，编辑后不延长，拒绝或过期后需重新申请。未使用 `--thread` 时，待确认内容只保存在当前进程，退出后无法恢复。该功能恢复审批状态，未恢复聊天历史或中断的模型请求。

用 `/remember version 3.11` 保存默认版本，用 `/memory` 查看，用 `/forget version` 删除。支持的其他字段和失效策略见 [M3](updates/M03.md)。修改版本会清空当前对话里的旧证据，先前持久草稿须重新 `/resume` 才能确认。删除记忆不删除既有工单。

## 数据与身份

- 页面按本机随机 Cookie 区分浏览器身份，有效期 30 天。相同浏览器资料内的多个标签页共享身份，清除 Cookie 后无法从该身份恢复审批。仅在可信的个人电脑使用。
- 网页离线、实时、回放分别使用 `.cache/offline-web-tickets.sqlite`、`.cache/web-tickets.sqlite`、`.cache/replay-web-tickets.sqlite`。前两者的记忆分别在 `.cache/offline-memory.sqlite` 和 `.cache/web-memory.sqlite`。回放不保存记忆。
- CLI 用 `--profile` 与 `--thread` 指定本地命名空间，用 `--database`、`--memory-db` 指定文件。CLI 不会自动隔离离线与付费模式。如需分开，请使用不同的数据库与身份。日志、草稿、记忆及工单没有额外的文件加密，示例只应使用公开内容。
- `--trace .cache/run-01.jsonl` 新建一份事件文件，已有同名文件会拒绝覆盖。可用 `python -m kaiji.inspect_runs .cache/run-01.jsonl` 查看。时间线只保存已许可的事件、状态和指标。终端普通输出仍包含问题相关数据。

## 实时模型与费用

从相同工程根目录启动 `python -m kaiji.desk`。仅当服务端已有 `DEEPSEEK_API_KEY` 时，页面才可手动选择实时模式。请勿向网页、提示词或仓库粘贴密钥。切换实时模式后，发送的内容可能包括用户问题、相关历史、已召回环境、工具结果和候选答复。输入前请移除隐私信息。实际工单仍只在本机保存。

实时入口使用 `deepseek-flash`、思考开启、`reasoning_effort=max`，实时角色和裁判共享 `.cache/engineering-flash.sqlite`。本次实验把上限设为 10 元。按固定的[价格假设与预留方法](updates/M00.md)计算，结算按输入输出用量给出上界，结果不明保留整笔预留。余额不足以覆盖下一次预留时会提前停止。实际账单以服务商为准。改变工作目录、另指定账本或删除旧文件都会割裂预算统计。复现实验时应始终复用原账本并重新核对定价。

```powershell
python -c "from kaiji.deepseek_budget import Budget, DEFAULT_LEDGER; print(Budget(DEFAULT_LEDGER).summary())"
```

`requests` 是预留记录数，含未发出正文的建连失败。`pending` 是仍未结算的笔数。`settled` 与 `reserved` 的单位均为百万分之一元。相加后除以一百万可得当前占用上界。

## 容器与离线复核

`docker compose up --build` 默认绑定本机 8000 端口。容器使用非 root 用户、只读根文件系统、临时目录与挂载到 `/app/.cache` 的命名卷。服务工厂强制禁用实时模式。停止时执行 `docker compose down` 可保留演示数据。

在**专用测试实例**运行以下任一条，使用新浏览器身份实际写入一张本机演示工单。脚本仅允许回环地址，且要求模型开关关闭。

```sh
python scripts/smoke_desk.py http://127.0.0.1:8000
docker compose exec -T kaiji python smoke_desk.py http://127.0.0.1:8080
```

[检索接入](support-mcp.md) · [审批事务](updates/M06.md) · [工具调用与重试](updates/M01.md) · [失败与实测](updates/M09.md)
