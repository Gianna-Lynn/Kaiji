const $ = selector => document.querySelector(selector);
const log = $("#log"), input = $("input"), state = $("#state");
let socket, ready, next;
function show(parent, tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  parent.append(el);
  return el;
}
function connect() {
  if (socket) socket.close();
  const replay = $("#mode").value === "replay";
  $("#resume").hidden = $("#strategy-label").hidden = replay;
  $("#edit").hidden = true;
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/api/support/" + $("#mode").value + "?strategy=" + $("#strategy").value);
  socket = ws;
  log.replaceChildren();
  $("#cancel").hidden = true;
  next = ""; ready = false;
  input.hidden = replay; input.value = "";
  $("#send").disabled = true;
  $("#send").textContent = replay ? "发送录制问题" : "发送";
  $("#confirm").hidden = $("#reject").hidden = true;
  state.textContent = "正在连接…";
  ws.onclose = () => { if (ws === socket) { ready = false; $("#cancel").hidden = true; $("#send").disabled = true;
    $("#confirm").hidden = $("#reject").hidden = true; state.textContent += " 会话已结束，可重新开始。"; } };
  ws.onmessage = event => {
    if (ws !== socket) return;
    const data = JSON.parse(event.data);
    if (data.progress) {
      const {step, phase, tools} = data.progress;
      state.textContent = "第 " + step + " 步 · " + (phase === "model" ? "模型决策中" : tools.join("、"));
      $("#cancel").hidden = false;
      return;
    }
    $("#cancel").hidden = true;
    ready = true;
    if (data.error) {state.textContent = data.error; return;}
    if (data.prompt || data.ready) {
      next = data.prompt || ""; state.textContent = next || "请输入问题。/memory 查看记忆，/remember version 3.11 保存版本，/forget version 删除。"; $("#send").disabled = false; return;
    }
    const card = show(log, "article", "");
    show(card, "strong", data.ticket_id ? "工单 " + data.ticket_id : ({
      memory:"我的记忆", remembered:"已保存", forgotten:"已删除", missing_memory:"未找到记忆",
      memory_invalid:"请检查记忆格式", memory_disabled:"记忆未开启",
      cancelled:"已取消后续步骤", call_limit:"工具次数已达上限", token_limit:"模型用量达到上限", needs_version:"等待补充版本", completed:"支持答复", invalid_draft:"证据不足，草稿已拦截",
      pending_exists:"已有草稿", expired:"草稿已过期", stale_draft:"请重新核对草稿", invalid_approval:"请检查修改内容",
      rejected:"草稿已取消", awaiting_confirmation:"工单草稿 · 等待确认", no_draft:"没有待确认草稿"
    }[data.status] || data.status));
    if (data.answer) show(card, "pre", data.answer);
    if (data.agents?.length) {
      const roles = {supervisor:"主管", researcher:"检索员", verifier:"核验员", ticket:"工单员", self:"自检", assistant:"助手"};
      const chain = data.agents.map(item => roles[item.role] || item.role);
      show(card, "p", chain.filter((role,i) => role !== chain[i - 1]).join(" → "));
    }
    if (data.timeline && data.metrics) {
      const detail = show(card, "details", "");
      const m = data.metrics;
      show(detail, "summary", "执行时间线 · " + m.p50_ms.toFixed(1) + " ms · " + m.calls + " 次模型请求");
      show(detail, "p", "已知用量 " + m.input + " 输入 / " + m.output + " 输出 · 费用上界 ¥" +
           ((m.micro_cny + m.reserved) / 1000000).toFixed(6));
      const depth = new Map();
      for (const item of data.timeline.events) {
        const level = item.parent ? depth.get(item.parent) + 1 : 0;
        depth.set(item.id,level);
        show(detail, "pre", "  ".repeat(level) + item.name + " · " + item.state + " · " +
             (item.duration_us / 1000).toFixed(1) + " ms");
      }
    }
    if (data.items) {
      if (!data.items.length) show(card, "p", "当前没有已保存的记忆。");
      for (const item of data.items) {
        show(card,"p",item.key + " · " + item.value + " · 到期 " + new Date(item.expires * 1000).toLocaleDateString());
      }
    }
    if (data.memory_keys?.length) show(card, "p", "本轮参考了 " + data.memory_keys.join("、"));
    if (data.draft) show(card, "p", data.draft.question + "\n" + data.draft.environment);
    for (const source of data.sources || []) {
      const detail = show(card, "details", "");
      show(detail,"summary", "Python " + source.version + " · " + source.title);
      show(detail,"pre",source.text);
      if (/^https:\/\/github\.com\/python\/cpython\/blob\/[a-f0-9]{40}\/Doc\/library\/(?:sqlite3|asyncio-task)\.rst#L[1-9]\d*-L[1-9]\d*$/.test(source.url)) {
        const link = show(detail,"a","查看官方原文 ↗"); link.href = source.url;
        link.target = "_blank"; link.rel = "noopener noreferrer";
      }
    }
    $("#confirm").hidden = $("#reject").hidden = data.status !== "awaiting_confirmation";
    $("#edit").hidden = replay || data.status !== "awaiting_confirmation";
    if (data.expires) show(card, "p", "有效期至 " + new Date(data.expires * 1000).toLocaleTimeString());
    $("#send").disabled = replay;
    state.textContent = data.status === "awaiting_confirmation" ? "确认后写入本地数据库。" : "";
  };
}
function send(command, label) {
  if (!ready || socket.readyState !== WebSocket.OPEN) return;
  show(log,"p",label); ready = false;
  $("#edit").hidden = true;
  $("#send").disabled = true; $("#confirm").hidden = $("#reject").hidden = true;
  state.textContent = "处理中…"; socket.send(command);
}
$("form").onsubmit = event => {
  event.preventDefault();
  if ($("#mode").value === "replay") send("next",next);
  else if (input.value.trim()) {send(input.value.trim(),input.value); input.value = "";}
};
$("#cancel").onclick = () => {
  if (socket.readyState === WebSocket.OPEN) socket.send("/cancel");
  $("#cancel").hidden = true;
  state.textContent = "正在等待当前调用结束…";
};
$("#resume").onclick = () => send("/resume","恢复工单");
$("#edit").onclick = () => {input.value = "/edit "; input.focus();};
$("#confirm").onclick = () => send("/confirm","确认建单");
$("#reject").onclick = () => send("/reject","取消草稿");
$("#restart").onclick = $("#mode").onchange = $("#strategy").onchange = connect;
connect();
