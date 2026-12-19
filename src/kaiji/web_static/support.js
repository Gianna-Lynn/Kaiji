"use strict";

// 所有远程文字都作为纯文本显示，来源链接另做格式检查。
const $ = id => document.getElementById(id);
const log = $("log"), box = $("question"), mode = $("mode"), strategy = $("strategy");
const steps = [...$("route").children];
const all = selector => Array.from(document.querySelectorAll(selector));
const labels = {
  completed:"查证结果", needs_version:"先确认运行环境", no_evidence:"尚未查到原文",
  no_draft:"当前没有工单", awaiting_confirmation:"草稿待确认", created:"工单已保存",
  rejected:"已取消草稿", expired:"草稿已过期", stale_draft:"请重新核对", pending_exists:"有待处理的草稿",
  invalid_approval:"请检查修改内容", invalid_draft:"草稿引用未通过核验", needs_review:"答复待复核",
  memory:"本机记忆", remembered:"已保存记忆", forgotten:"已忘记", missing_memory:"未找到该项",
  memory_invalid:"请检查记忆格式", memory_disabled:"未开启记忆", blocked:"已拦截",
  cancelled:"已取消后续步骤", call_limit:"工具调用达到上限", token_limit:"用量达到上限",
  max_steps:"达到步数上限", model_failed:"模型请求未完成", research_failed:"查证失败",
  duplicate_call:"已停止重复调用", tool_failed:"工具调用未完成", context_limit:"上下文超出限制"
};
const names = {context:"上下文", assistant:"助手", local:"规则", single:"单 Agent", team:"多 Agent",
  research:"检索员", verifier:"核验员", ticket:"工单员", self:"自检", memory:"记忆", approval:"审批",
  planner:"规划", offline:"离线", deepseek:"Flash Max", propose_ticket:"准备草稿",
  get_evidence:"回查原文", search_docs:"搜索文档", read_context_page:"读取归档"};
const keys = {version:"Python 版本",os:"操作系统",upgrade:"升级偏好"};
let socket, ready = false, active = false, next = "", asked = "";
let replay = false, offline = true, reportLoaded = false;

function show(parent, tag, text, cls) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  if (text !== undefined) item.textContent = text;
  parent.append(item);
  return item;
}
function notice(text = "") {
  $("state").textContent = text;
  $("state").hidden = !text;
}
function update(available) {
  ready = available;
  box.disabled = !available || replay;
  $("send").disabled = !available || (!replay && !box.value.trim());
  for (const button of all(".example,.notes button,#resume,#choices button")) button.disabled = !ready;
  $("cancel").hidden = !active || replay;
}
function connection(text, online) {
  $("connection").textContent = text;
  $("connection").classList.toggle("online",online);
}
function route(position, info = {}) {
  const defaults = ["等待问题与 Python 版本","按对应版本查询签名","核对段落与源码行号","附原文，可继续提单"];
  steps.forEach((step,i) => {
    step.className = i < position ? "done" : i === position ? "active" : "";
    step.querySelector("span").textContent = info[i] || defaults[i];
  });
}
function memory(version) {
  $("memory-text").textContent = version ? "默认环境为 Python " + version + "，本轮指定的版本优先。" : "还没保存 Python 版本。";
  $("forget").hidden = !version;
  for (const button of all("[data-save]")) button.hidden = version === button.dataset.save;
}
function visibleLog() {
  $("welcome").hidden = true;
  log.hidden = false;
}
function bottom() {
  log.scrollTop = log.scrollHeight;
}
function option(label, callback, primary = false) {
  const button = show($("choices"),"button",label,primary ? "primary" : "");
  button.onclick = callback;
  return button;
}
function chatChoice(label, question, primary) {
  option(label,() => send(question),primary);
}
function area(title, seconds) {
  visibleLog();
  const card = show(log,"article");
  const head = show(card,"div",undefined,"message-title");
  const logo = show(head, "img");
  logo.src = "/static/mark.svg"; logo.alt = "";
  show(head,"b",title);
  if (seconds !== undefined) show(head,"small",seconds >= 1 ? seconds.toFixed(2)+" 秒" : Math.round(seconds*1000)+" ms");
  return show(card,"div",undefined,"message-content");
}
function infoNotice(label, text) {
  show(area(label),"p",text);
  bottom();
}
function refreshProgress(data) {
  const sources = data.sources || [];
  const versions = [...new Set(sources.map(x=>x.version))];
  const events = data.timeline?.events || [];
  const calls = name => events.filter(e=>e.kind === "tool" && e.name === name).length;
  const search = calls("search_docs"), check = calls("get_evidence");
  const result = data.status;
  if (result === "needs_version") route(0,{0:"请补充 Python 版本"});
  else if (result === "completed" || data.draft) {
    route(4,{
      0: versions.length ? "Python " + versions.join(" / ") : "环境已记录",
      1: search ? search + " 次文档查询" : replay ? "录制步骤" : data.draft ? "恢复已保存的草稿" : "本轮没有文档查询",
      2: sources.length ? "已获得 " + sources.length + " 段可核查原文" : "本轮没有可引用原文",
      3: labels[result]
    });
  } else if (["created","rejected","expired"].includes(result)) {
    if (result === "created" && !steps[2].classList.contains("done")) {
      route(4,{0:"已恢复审批结果",1:"本轮未调用检索",2:"沿用已确认工单的证据",3:labels[result]});
    } else $("finish").textContent = labels[result];
  } else if (!result.startsWith("memory") && !["remembered","forgotten","missing_memory"].includes(result)) {
    const pos = check ? 2 : search ? 1 : 0;
    route(pos,{[pos]:labels[result] || "已停止"});
  }
  const m = data.metrics;
  if (m) {
    $("measures").hidden = false;
    $("measures").replaceChildren();
    show($("measures"),"p","本轮 · " + m.tools + " 次工具调用 · " + m.calls + " 次模型请求");
    show($("measures"),"p",m.calls ? "费用上界 ¥" + ((m.micro_cny+m.reserved)/1e6).toFixed(6) : "本轮无模型费用");
  }
}
function showTrace(parent, data) {
  const m = data.metrics;
  if (!m || !data.timeline) return;
  const detail = show(parent,"details",undefined,"trace");
  show(detail,"summary","执行时间线 · " + m.tools + " 次工具调用");
  if (m.calls) {
    show(detail,"p","已知输入 " + m.input + " / 输出 " + m.output + " tokens · " +
      (m.cache_ratio === null ? "缓存量未知" : "缓存命中 " + (m.cache_ratio * 100).toFixed(1) + "%"));
    if (m.reserved) show(detail,"p","含未结算预留 ¥" + (m.reserved / 1e6).toFixed(6));
    if (m.connection_retries) show(detail,"p","建连重试 " + m.connection_retries + " 次");
  }
  const depths = new Map();
  const lines = data.timeline.events.map(item => {
    const level = item.parent ? depths.get(item.parent)+1 : 0;
    depths.set(item.id,level);
    const label = item.kind === "tool" && item.name === "research" ? "委派检索员" : names[item.name] || item.name;
    return "  ".repeat(level) + label + " · " + item.state + " · " +
      (item.duration_us / 1000).toFixed(1) + " ms";
  });
  show(detail,"pre",lines.join("\n"));
  show(detail,"p","运行编号 " + data.timeline.trace_id);
}
function sourceBlock(parent, source, index) {
  const detail = show(parent,"details");
  const line = (source.url || "").split("#").pop();
  show(detail,"summary","原文 " + (index+1) + " · Python " + source.version + " · " + source.title + " · " + line);
  show(detail,"pre",source.text);
  if (/^https:\/\/github\.com\/python\/cpython\/blob\/[a-f0-9]{40}\/Doc\/library\/(?:sqlite3|asyncio-task)\.rst#L[1-9]\d*-L[1-9]\d*$/.test(source.url)) {
    const link = show(detail,"a","在 GitHub 查看 CPython 原文 ↗");
    link.href = source.url; link.target = "_blank"; link.rel = "noopener noreferrer";
  }
}
function renderParts(parent,parts,container) {
  for (const part of parts) {
    if (part.kind === "strong") renderParts(show(parent,"strong"),part.children,container);
    else if (part.kind === "code") show(parent,"code",part.value);
    else if (part.kind === "block") show(parent,"pre",part.value);
    else if (part.kind === "reference") {
      const ref = show(parent,"button","原文 " + (part.index+1),"ref");
      ref.onclick = () => {
        const detail = container.querySelectorAll("details:not(.trace)")[part.index];
        if (!detail) return;
        detail.open = true;
        detail.querySelector("summary").focus({preventScroll:true});
        detail.scrollIntoView({block:"nearest"});
      };
    } else parent.append(document.createTextNode(part.value));
  }
}
function answer(parent, data) {
  if (!data.answer) return;
  if (offline && data.status === "completed") {
    for (const section of data.answer.split("\n\n")) {
      const [title, claim, signature] = section.split("\n");
      const block = show(parent,"div",undefined,"signature");
      show(block,"b",title);
      show(block,"p",claim);
      show(block,"pre",signature);
    }
  } else {
    renderParts(show(parent,"div",undefined,"answer"),answerParts(data.answer.trim(),data.sources || []),parent);
  }
}
function actions(data) {
  $("choices").replaceChildren();
  if (data.status === "awaiting_confirmation") {
    option("确认写入本机",()=>send("/confirm","确认建单"),true);
    if (!replay) option("编辑问题",()=>{
      box.value = "/edit " + data.draft.question; update(ready);
      box.focus(); box.setSelectionRange(6,box.value.length);
    });
    option("取消草稿",()=>send("/reject","取消草稿"));
    return;
  }
  if (replay) return;
  if (data.status === "needs_version") {
    for (const v of ["3.11","3.12"]) chatChoice("Python "+v,v);
  } else if (data.status === "completed") {
    const sources = data.sources || [];
    const sample = sources.find(s=>s.title === "sqlite3.connect");
    if (sample && sources.length === 1) chatChoice("对比两个版本","对比 Python 3.11 和 3.12 的 sqlite3.connect，哪一版有 autocommit？");
    if (sources.length) {
      const versions = [...new Set(sources.map(s=>s.version.split(".").slice(0,2).join(".")))].join(" 和 ");
      const api = sources[0].title;
      const ticket = offline ? "请为上一个问题准备工单" :
        "请为 Python " + versions + " 的 " + api + " 问题准备工单。请重新查证并附本轮证据。";
      chatChoice("准备工单",ticket);
    }
  } else if (["stale_draft","pending_exists","invalid_approval"].includes(data.status)) {
    option("重新核对",()=>send("/resume","恢复上次工单"));
  } else if (["needs_review","model_failed","tool_failed"].includes(data.status) && asked) {
    option("重新编辑问题",()=>{box.value=asked; update(ready); box.focus();});
  }
}
function present(data) {
  const title = data.ticket_id ? "已保存本机工单 #" + data.ticket_id : labels[data.status] || data.status;
  const parent = area(title, data.metrics ? data.metrics.p50_ms/1000 : undefined);
  answer(parent,data);
  if (data.ticket_id) show(parent,"p","工单保存在当前模式的本机数据库，未向外部提交工单。");
  if (data.draft) {
    const item = show(parent,"div",undefined,"draft");
    show(item,"span",data.draft.environment);
    show(item,"p",data.draft.question);
    if (data.expires) show(item,"span","有效期至 " + new Date(data.expires*1000).toLocaleString());
  }
  if (data.items) {
    if (!data.items.length) show(parent,"p","还没有已保存的记忆。");
    for (const item of data.items) {
      show(parent,"p",(keys[item.key] || item.key) + " · " + item.value + " · 有效期至 " + new Date(item.expires * 1000).toLocaleDateString());
      if (item.key === "version") memory(item.value);
    }
    if (data.status === "memory") memory(data.items.find(item=>item.key === "version")?.value);
  }
  if (data.status === "forgotten" && data.key === "version") memory(null);
  if (data.cause) {
    const why = {no_source:"没有成功回查原文", no_link:"没有原文链接", link_mismatch:"链接和本轮证据不一致",
      version_mismatch:"引用版本与请求范围不一致", unsafe_output:"包含无法确认的操作声明或不安全内容",
      draft_permission:"没有单一且明确授权的草稿", review:"核验未通过"};
    show(parent,"p",why[data.cause] || "请核对来源");
  }
  if (data.status === "model_failed") show(parent,"p","请检查网络、服务端配置与可用预算。本轮没有建单。");
  if (data.status === "expired") show(parent,"p","待审草稿有效期为 30 分钟，请重新申请。");
  (data.sources || []).forEach((source,index)=>sourceBlock(parent,source,index));
  showTrace(parent,data);
  refreshProgress(data); actions(data); bottom();
  // 长回答优先展示结论，用户仍可在当前对话内滚动查看原文与时间线。
  const top = parent.parentElement.getBoundingClientRect().top - log.getBoundingClientRect().top;
  if (top < 0) log.scrollTop += top - 12;
}

function receive(data) {
  if (data.progress) {
    const p = data.progress;
    const list = (p.tools || []).map(x=>names[x] || "工具").join("、");
    notice("第 " + p.step + " 步 · " + (list || (offline ? "决策中" : "模型处理中")) + "…");
    if (list) route(p.tools.includes("get_evidence") ? 2 : p.tools.includes("propose_ticket") ? 3 : 1);
    return;
  }
  active = false;
  if (data.ready) {
    memory(data.profile?.version);
    connection("文档服务已连接",true); notice(); update(true); return;
  }
  if (data.prompt) {
    next = data.prompt;
    notice("下一条录制输入 · " + next);
    connection("录制会话",true); update(true); return;
  }
  if (!data.status) {
    notice(data.error || "连接暂不可用，请点新会话重试。"); update(false); return;
  }
  notice();
  present(data);
  update(true);
  if (replay) $("send").disabled = true;
}
function connect() {
  const old = socket;
  replay = mode.value === "replay";
  offline = mode.value === "offline";
  next = ""; asked = ""; active = false;
  box.value = ""; memory(null); route(0);
  $("strategy-label").hidden = offline || replay;
  $("mode-note").textContent = offline ? "本地规则决策 · 不调用模型" :
    replay ? "旧回答仅供回放 · 可在本机确认建单" : "DeepSeek Flash Max · 将发送输入并产生费用";
  $("scope").textContent = replay ? "录制内容来自历史会话，其中可能有超出签名依据的建议。" :
    (offline ? "离线空间" : "实时空间") + "的记忆和工单只保存在本机，与其他模式隔离。";
  $("hint").textContent = replay ? "按顺序回放历史会话" : "Enter 发送，Shift + Enter 换行";
  $("send").firstElementChild.textContent = replay ? "播放下一步" : "发送";
  $("resume").hidden = document.querySelector(".notes").hidden = replay;
  box.hidden = replay;
  $("measures").hidden = true;
  $("choices").replaceChildren();
  $("welcome").hidden = replay;
  log.replaceChildren(); log.hidden = !replay;
  if (replay) infoNotice("录制回放","这是一段已封存的历史会话。逐步播放，观察一次引用被拒和一次工单提议。");
  update(false); notice(); connection("连接中",false);
  const base = location.protocol === "https:" ? "wss://" : "ws://";
  const path = "/api/support/" + mode.value + "?strategy=" + (offline || replay ? "single" : strategy.value);
  window.scrollTo(0,0);
  const ws = new WebSocket(base + location.host + path);
  socket = ws;
  if (old) old.close();
  ws.onclose = () => {
    if (socket !== ws) return;
    active = false; update(false); connection("会话已断开",false);
    notice("请点新会话重新连接。未收到确认结果时，可用“恢复上次工单”核对。");
  };
  ws.onmessage = event => {if (socket === ws) receive(JSON.parse(event.data));};
}
function send(command, label) {
  if (!ready || socket?.readyState !== WebSocket.OPEN || active) return;
  if (command !== "next" && !command.startsWith("/")) asked = command;
  visibleLog();
  // 避免把用户误粘贴的凭证额外复制到聊天记录中。
  const sensitive = /(?:Bearer\s+|(?:api[_ -]?key|password|密钥|密码)\s*[:=：]|sk-[\w-]{10,})/i.test(command);
  show(log,"p",sensitive ? "输入中可能有敏感信息" : label || command,"user");
  box.value = ""; active = !replay && !command.startsWith("/");
  $("choices").replaceChildren();
  update(false); notice("正在处理…"); bottom();
  socket.send(command);
}
function page(isEval) {
  $("work").hidden = isEval; $("evaluation").hidden = !isEval;
  $("desk").setAttribute("aria-pressed",String(!isEval));
  $("bench").setAttribute("aria-pressed",String(isEval));
  if (isEval && !reportLoaded) loadReport();
}
async function loadReport() {
  const pane = $("report"); pane.replaceChildren();
  try {
    const response = await fetch("/static/evaluations.json");
    if (!response.ok) throw Error();
    const sections = await response.json();
    for (const section of sections) {
      const card = show(pane,"section",undefined,"result-card");
      show(card,"h2",section.title);
      const table = show(card,"table");
      const head = show(show(table,"thead"),"tr");
      for (const col of section.cols) show(head,"th",col).scope="col";
      const body = show(table,"tbody");
      for (const row of section.rows) {
        const tr = show(body,"tr");
        for (const value of row) show(tr,"td",String(value));
      }
      show(card,"p",section.note);
      const link = show(card,"a","查看逐题记录 ↗");
      link.href = "https://github.com/Gianna-Lynn/Kaiji/blob/codex/agent-engineering/eval/" + encodeURIComponent(section.source);
      link.target="_blank"; link.rel="noopener noreferrer";
      show(card,"code",section.cmd);
    }
    reportLoaded = true;
  } catch {
    show(pane,"p","暂时无法读取封存记录，请稍后重试。");
  }
}

$("form").onsubmit = event => {
  event.preventDefault();
  if (replay) {if (next) {send("next",next); next="";} return;}
  if (box.value.trim()) send(box.value.trim());
};
box.oninput = () => update(ready);
box.onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    if (ready && box.value.trim()) $("form").requestSubmit();
  }
};
for (const btn of all("[data-ask]")) btn.onclick=()=>send(btn.dataset.ask);
for (const btn of all("[data-save]")) btn.onclick=()=>send("/remember version "+btn.dataset.save,"记住 Python "+btn.dataset.save);
$("memory").onclick=()=>send("/memory","查看本机记忆");
$("forget").onclick=()=>send("/forget version","忘记 Python 版本");
$("resume").onclick=()=>send("/resume","恢复上次工单");
$("cancel").onclick=()=>{
  if (active && socket.readyState === WebSocket.OPEN) socket.send("/cancel");
  $("cancel").hidden=true; notice("正在等待当前步骤结束…");
};
$("desk").onclick=()=>page(false);
$("bench").onclick=()=>page(true);
$("manual").onclick=()=>$("guide").showModal();
$("close-guide").onclick=()=>$("guide").close();
$("got-it").onclick=()=>{$("guide").close(); page(false);};
$("restart").onclick=()=>{page(false);connect();};
mode.onchange=strategy.onchange=connect;
fetch("/api/support/config",{cache:"no-store"}).then(r=>r.json()).then(settings=>{
  if (settings.live) {
    const opt = mode.querySelector('[value="live"]');
    opt.disabled=false; opt.textContent="实时模型 · 付费";
  }
}).catch(()=>{});
mode.value="offline"; strategy.value="single"; connect();
