"""定义模型决策协议和具有明确停止原因的原生 Agent 循环。"""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Sequence
from threading import Event
from typing import Protocol

from kaiji.context import ContextBuilder, ContextOverflow
from kaiji.models import (
    Message,
    ModelCallMetadata,
    ModelCallResult,
    ModelUsage,
    ProviderErrorCode,
    ProviderFailure,
    RunResult,
    StopReason,
    ToolCall,
    ToolResult,
    TraceEvent,
    validate_tool_history,
)
from kaiji.timeline import observe
from kaiji.tools import ToolExecutor


class DecisionProvider(Protocol):
    """抽象模型决策边界，便于用真实模型或确定性脚本替换。"""

    def decide(self, messages: list[Message]) -> ModelCallResult: ...


class AgentRuntime:
    """执行原生单 Agent 循环，并保证循环、证据和停止原因有明确边界。"""

    def __init__(
        self,
        decision_provider: DecisionProvider,
        executor: ToolExecutor,
        *,
        max_steps: int = 4,
        duplicate_guard: bool = True,
        max_calls: int | None = None,
        max_tokens: int | None = None,
        workers: int = 4,
        replan_reads: bool = False,
        progress: Callable[[dict], None] | None = None,
        cancel: Event | None = None,
        context: ContextBuilder | None = None,
    ) -> None:
        if type(max_steps) is not int or max_steps < 1:
            raise ValueError("max_steps 必须是真正的正整数")
        if type(duplicate_guard) is not bool:
            raise TypeError("duplicate_guard 必须是真正的 bool")
        for limit in (max_calls, max_tokens):
            if limit is not None and (type(limit) is not int or limit < 1):
                raise ValueError("可选预算必须是正整数")
        if type(workers) is not int or not 1 <= workers <= 8:
            raise ValueError("并发数必须为 1 至 8 的整数")
        if type(replan_reads) is not bool:
            raise TypeError("只读重规划开关必须为布尔值")
        self._max_calls = max_calls if max_calls is not None else max_steps * 4
        self._max_tokens = max_tokens
        self._workers = workers
        self._replan_reads = replan_reads
        self._progress = progress
        self._cancel = cancel
        self.context = context
        self._decision_provider = decision_provider
        self._executor = executor
        self._max_steps = max_steps
        self._duplicate_guard = duplicate_guard

    def run(
        self,
        question: str,
        *,
        history: Sequence[Message] | None = None,
    ) -> RunResult:
        """在可选的完整历史上运行一轮，并仅返回本轮产生的消息。"""
        turn = self._iterate(question, history, external=False)
        try:
            batch = next(turn)
            while True:
                batch = turn.send(self._executor.execute_many(batch, workers=self._workers))
        except StopIteration as done:
            return done.value
        finally:
            turn.close()

    def start_external_turn(
        self, question: str, *, history: Sequence[Message] | None = None
    ) -> Generator[ToolCall, ToolResult, RunResult]:
        """保留单动作外部环境契约，拒绝将多工具决策静默拆开。"""
        turn = self._iterate(question, history, external=True)
        try:
            calls = next(turn)
            while True:
                reply = yield calls[0]
                calls = turn.send((reply,))
        except StopIteration as done:
            return done.value
        finally:
            turn.close()

    def _iterate(
        self, question: str, history: Sequence[Message] | None, *, external: bool,
    ) -> Generator[tuple[ToolCall, ...], tuple[ToolResult, ...], RunResult]:
        """每轮一次模型决策，先检查全批权限、身份与预算，完整回填后再决定下一步。"""
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question 必须是非空字符串")
        history_messages, seen_call_ids = self._copy_and_validate_history(history)
        messages = [Message(role="user", content=question)]
        successful_results = []
        trace = []
        model_calls = []
        seen_calls: set[str] = set()

        used_calls = 0
        used_tokens = 0

        def finish(reason: StopReason, answer: str | None = None) -> RunResult:
            """所有出口都写一次停止事件，保持返回结果与消息一致。"""
            trace.append(TraceEvent(step=step, event="stop", data={"reason": reason}))
            return RunResult(answer=answer, stop_reason=reason, steps=step, messages=messages,
                             successful_tool_results=successful_results, trace=trace, model_calls=model_calls)

        for step in range(1, self._max_steps + 1):
            if self._progress:
                self._progress({"step": step, "phase": "model"})
            if self._cancel and self._cancel.is_set():
                model_calls.append(ModelCallResult(
                    failure=ProviderFailure(code=ProviderErrorCode.CANCELLED, message="用户取消", retryable=False),
                    metadata=ModelCallMetadata(model="cancelled", latency_ms=0),
                ))
                trace.append(TraceEvent(step=step, event="model_failure", data=model_calls[-1].model_dump(mode="json")))
                return finish(StopReason.CANCELLED)
            try:
                with observe("state", "context", step=step):
                    projected = (self.context.build(history_messages, messages)
                                 if self.context else [*history_messages, *messages])
                with observe("decision", "assistant", step=step) as event:
                    model_call = self._decision_provider.decide([m.model_copy(deep=True) for m in projected])
                    if model_call.metadata.model == "local-rules":
                        event["name"] = "local"
                    if model_call.failure is not None:
                        event["state"] = model_call.failure.code.value
            except ContextOverflow:
                model_call = ModelCallResult(
                    failure=ProviderFailure(code=ProviderErrorCode.CONTEXT_LIMIT,
                                            message="当前必要消息超过上下文限制", retryable=False),
                    metadata=ModelCallMetadata(model="context_limit", latency_ms=0),
                )
            except Exception as exc:  # Provider 未预期异常也不能击穿 Runtime。
                model_call = ModelCallResult(
                    failure=ProviderFailure(
                        code=ProviderErrorCode.INTERNAL_ERROR,
                        message=f"Provider 未捕获异常：{type(exc).__name__}",
                        retryable=False,
                    ),
                    metadata=ModelCallMetadata(
                        model="unknown",
                        latency_ms=0,
                        usage=ModelUsage(),
                    ),
                )
            model_calls.append(model_call)
            if model_call.failure is not None:
                trace.append(
                    TraceEvent(
                        step=step,
                        event="model_failure",
                        data=model_call.model_dump(mode="json"),
                    )
                )
                return finish(StopReason.MODEL_FAILED)

            action = model_call.action
            assert action is not None
            trace.append(
                TraceEvent(
                    step=step,
                    event="model_action",
                    data=model_call.model_dump(mode="json"),
                )
            )

            if self._cancel and self._cancel.is_set():
                return finish(StopReason.CANCELLED)
            if self._max_tokens is not None:
                usage = model_call.metadata.usage
                cost = usage.total_tokens
                if usage.input_tokens is not None and usage.output_tokens is not None:
                    cost = max(cost or 0, usage.input_tokens + usage.output_tokens)
                if cost is None or used_tokens + cost > self._max_tokens:
                    return finish(StopReason.TOKEN_LIMIT)
                used_tokens += cost

            if action.kind == "final_answer":
                assert action.final_answer is not None
                answer = Message(role="assistant", content=action.final_answer)
                answer._reasoning = action._reasoning
                messages.append(answer)
                return finish(StopReason.COMPLETED, action.final_answer)

            assert action.tool_call is not None
            calls = (action.tool_call, *action.additional_tool_calls)
            ids = {call.call_id for call in calls}
            problem = None
            if len(ids) != len(calls) or ids & seen_call_ids:
                problem = "模型重复使用了 tool_call_id"
            elif len(calls) > 1 and (external or not all(self._executor.is_read_only(c) for c in calls)):
                problem = "批量执行仅允许本地登记的只读工具"
            if problem:
                trace.append(TraceEvent(step=step, event="model_failure", data={
                    "code": ProviderErrorCode.INVALID_RESPONSE,
                    "message": problem,
                    "call_id": next((c.call_id for c in calls if c.call_id in seen_call_ids), calls[0].call_id),
                }))
                return finish(StopReason.MODEL_FAILED)
            if used_calls + len(calls) > self._max_calls:
                return finish(StopReason.CALL_LIMIT)
            if self._max_tokens is not None and used_tokens >= self._max_tokens:
                return finish(StopReason.TOKEN_LIMIT)
            signatures = {
                json.dumps([c.name, c.arguments], sort_keys=True, ensure_ascii=False) for c in calls
            }
            if self._duplicate_guard and (len(signatures) != len(calls) or signatures & seen_calls):
                return finish(StopReason.DUPLICATE_CALL)
            seen_call_ids.update(ids)
            seen_calls.update(signatures)
            if self._progress:
                self._progress({"step": step, "phase": "tools", "tools": [c.name for c in calls]})
            if self._cancel and self._cancel.is_set():
                return finish(StopReason.CANCELLED)
            used_calls += len(calls)
            results = yield tuple(c.model_copy(deep=True) for c in calls)
            if len(results) != len(calls) or any(
                not isinstance(r, ToolResult) or (r.call_id, r.tool_name) != (c.call_id, c.name)
                for c, r in zip(calls, results)
            ):
                raise ValueError("外部工具回包必须与当前调用的名称和标识一致")

            request = Message(role="assistant", content=action.assistant_content,
                              tool_call=calls[0], additional_tool_calls=calls[1:])
            request._reasoning = action._reasoning
            messages.append(request)
            for result in results:
                trace.append(TraceEvent(step=step, event="tool_result", data=result.model_dump(mode="json")))
                messages.append(Message(role="tool", content=result.model_dump_json(), tool_result=result))
                if result.ok:
                    successful_results.append(result)
            if self._cancel and self._cancel.is_set():
                return finish(StopReason.CANCELLED)
            if any(not r.ok for r in results):
                if external or not self._replan_reads or not all(self._executor.is_read_only(c) for c in calls):
                    return finish(StopReason.TOOL_FAILED)
        return finish(StopReason.MAX_STEPS)

    @staticmethod
    def _copy_and_validate_history(history: Sequence[Message] | None) -> tuple[list[Message], set[str]]:
        """深拷贝完整历史，校验工具配对并收集已使用的调用标识。"""
        if history is None:
            return [], set()
        if isinstance(history, (str, bytes)) or not isinstance(history, Sequence):
            raise ValueError("history 必须是 Message 序列")
        if any(not isinstance(message, Message) for message in history):
            raise ValueError("history 只能包含 Message")
        copied = [message.model_copy(deep=True) for message in history]
        return copied, validate_tool_history(copied)
