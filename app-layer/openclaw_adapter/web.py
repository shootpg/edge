from __future__ import annotations

import argparse
import json
import os
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .__main__ import DEFAULT_CONFIG, _deep_update, load_config
from .mqtt_client import publish_command
from .parser import build_edge_command, parse_text


APP_TITLE = "智能网关 OpenClaw Console"


def deep_copy(value: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(value))


def read_config(path: Path) -> dict[str, Any]:
    config = deep_copy(DEFAULT_CONFIG)
    if path.exists():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        _deep_update(config, loaded)
    return config


def write_config(path: Path, incoming: dict[str, Any]) -> dict[str, Any]:
    current = read_config(path)
    parser = current.setdefault("parser", {})
    mqtt = current.setdefault("mqtt", {})
    llm = parser.setdefault("llm", {})

    incoming_parser = incoming.get("parser", {})
    incoming_llm = incoming_parser.get("llm", {}) if isinstance(incoming_parser, dict) else {}
    incoming_mqtt = incoming.get("mqtt", {})

    if isinstance(incoming_parser, dict):
        mode = str(incoming_parser.get("mode", parser.get("mode", "rules"))).strip().lower()
        if mode not in {"rules", "llm"}:
            raise ValueError("parser.mode must be rules or llm")
        parser["mode"] = mode
        parser["fallback_to_rules"] = bool(incoming_parser.get("fallback_to_rules", True))

    if isinstance(incoming_llm, dict):
        llm["endpoint"] = str(incoming_llm.get("endpoint", "")).strip()
        llm["api_key_env"] = str(incoming_llm.get("api_key_env", "OPENCLAW_LLM_API_KEY")).strip()
        llm["model"] = str(incoming_llm.get("model", "")).strip()
        llm["timeout_sec"] = float(incoming_llm.get("timeout_sec", 8.0) or 8.0)

    if isinstance(incoming_mqtt, dict):
        mqtt["host"] = str(incoming_mqtt.get("host", mqtt.get("host", "127.0.0.1"))).strip()
        mqtt["port"] = int(incoming_mqtt.get("port", mqtt.get("port", 1883)) or 1883)
        mqtt["client_id"] = str(incoming_mqtt.get("client_id", mqtt.get("client_id", "openclaw-adapter-vm"))).strip()
        mqtt["keepalive"] = int(incoming_mqtt.get("keepalive", mqtt.get("keepalive", 60)) or 60)
        mqtt["command_topic"] = str(incoming_mqtt.get("command_topic", mqtt.get("command_topic", "2k0300/edge/commands"))).strip()
        mqtt["response_topic"] = str(incoming_mqtt.get("response_topic", mqtt.get("response_topic", "2k0300/edge/responses"))).strip()

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return current


def config_status(config: dict[str, Any]) -> dict[str, Any]:
    llm = config.get("parser", {}).get("llm", {})
    env_name = str(llm.get("api_key_env", "")).strip()
    return {
        "api_key_env": env_name,
        "api_key_present": bool(env_name and os.environ.get(env_name)),
        "config": config,
    }


class OpenClawConsoleHandler(BaseHTTPRequestHandler):
    server: "OpenClawConsoleServer"

    def log_message(self, fmt: str, *args: Any) -> None:
        if self.server.quiet:
            return
        super().log_message(fmt, *args)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            self._html(CHAT_HTML)
            return
        if path == "/settings":
            self._html(SETTINGS_HTML)
            return
        if path == "/api/config":
            self._json(config_status(read_config(self.server.config_path)))
            return
        if path == "/api/health":
            self._json({"ok": True, "title": APP_TITLE, "config_path": str(self.server.config_path)})
            return
        self.send_error(HTTPStatus.NOT_FOUND, "not found")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            payload = self._read_json()
            if path == "/api/config":
                saved = write_config(self.server.config_path, payload)
                self._json({"ok": True, **config_status(saved)})
                return
            if path == "/api/chat":
                self._handle_chat(payload)
                return
        except Exception as exc:
            self._json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        self.send_error(HTTPStatus.NOT_FOUND, "not found")

    def _handle_chat(self, payload: dict[str, Any]) -> None:
        text = str(payload.get("text", "")).strip()
        if not text:
            raise ValueError("message text is empty")

        config = read_config(self.server.config_path)
        started = time.time()
        result = parse_text(text, config.get("parser", {}))
        event = {
            "platform": str(payload.get("platform", "web-console")),
            "conversation_id": str(payload.get("conversation_id", "vm-console")),
            "sender": str(payload.get("sender", "operator")),
            "message_id": str(payload.get("message_id", "")) or "web-%d" % int(started * 1000),
        }
        command_payload = build_edge_command(text=text, result=result, event=event)

        response = None
        if payload.get("send", True):
            response = publish_command(
                command_payload,
                config.get("mqtt", {}),
                wait_response=bool(payload.get("wait_response", True)),
                timeout=float(payload.get("timeout", 10.0) or 10.0),
            )

        self._json(
            {
                "ok": True,
                "elapsed_ms": int((time.time() - started) * 1000),
                "request": command_payload,
                "response": response,
            }
        )

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        data = json.loads(raw or "{}")
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _html(self, content: str) -> None:
        encoded = content.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class OpenClawConsoleServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], config_path: Path, quiet: bool = False) -> None:
        super().__init__(server_address, OpenClawConsoleHandler)
        self.config_path = config_path
        self.quiet = quiet


BASE_CSS = r"""
<style>
:root {
  --bg: #f5f7fb;
  --panel: #ffffff;
  --ink: #172033;
  --muted: #667085;
  --line: #d8deea;
  --blue: #2454d6;
  --green: #14735b;
  --red: #b42318;
  --gold: #9a6700;
  --shadow: 0 12px 28px rgba(23, 32, 51, .08);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  background: var(--bg);
  color: var(--ink);
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
}
header {
  height: 58px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
  background: #ffffff;
  border-bottom: 1px solid var(--line);
}
.brand { font-size: 18px; font-weight: 750; letter-spacing: 0; }
nav { display: flex; gap: 8px; }
nav a, button, .button {
  min-height: 34px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #fff;
  color: var(--ink);
  padding: 7px 12px;
  text-decoration: none;
  font: inherit;
  cursor: pointer;
}
nav a.active, button.primary, .button.primary { background: var(--blue); border-color: var(--blue); color: #fff; }
button:disabled { opacity: .58; cursor: not-allowed; }
main { padding: 20px; }
.workspace { display: grid; grid-template-columns: minmax(360px, 1fr) 420px; gap: 16px; max-width: 1360px; margin: 0 auto; }
.settings { display: grid; grid-template-columns: minmax(360px, 1fr) minmax(320px, 440px); gap: 16px; max-width: 1180px; margin: 0 auto; }
.panel {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 8px;
  box-shadow: var(--shadow);
}
.panel h2 { margin: 0; padding: 16px 18px 10px; font-size: 17px; }
.panel-body { padding: 0 18px 18px; }
.chat-log {
  height: min(62vh, 680px);
  overflow: auto;
  padding: 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.bubble {
  max-width: 82%;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
  line-height: 1.55;
  white-space: pre-wrap;
}
.bubble.user { align-self: flex-end; background: #eaf0ff; border-color: #c9d6ff; }
.bubble.assistant { align-self: flex-start; background: #ffffff; }
.bubble.error { border-color: #f2b8b5; background: #fff4f2; color: var(--red); }
.composer { border-top: 1px solid var(--line); padding: 14px; display: grid; gap: 10px; }
textarea {
  width: 100%;
  min-height: 88px;
  resize: vertical;
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 10px;
  font: inherit;
}
.row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.quick { display: flex; gap: 8px; flex-wrap: wrap; }
.quick button { background: #f7f9fc; }
.switch { display: inline-flex; gap: 6px; align-items: center; color: var(--muted); }
pre {
  margin: 0;
  min-height: 180px;
  max-height: 72vh;
  overflow: auto;
  background: #101828;
  color: #e5edf8;
  border-radius: 6px;
  padding: 12px;
  font-size: 12px;
  line-height: 1.5;
}
.statusbar { display: flex; gap: 8px; flex-wrap: wrap; padding: 0 18px 14px; }
.badge { display: inline-flex; align-items: center; min-height: 26px; border: 1px solid var(--line); border-radius: 6px; padding: 4px 8px; color: var(--muted); background: #fff; }
.badge.ok { color: var(--green); border-color: #a8dbc7; background: #f0fbf7; }
.badge.warn { color: var(--gold); border-color: #ead6a5; background: #fff9e8; }
.badge.bad { color: var(--red); border-color: #f2b8b5; background: #fff4f2; }
form { display: grid; gap: 14px; }
fieldset { border: 1px solid var(--line); border-radius: 8px; padding: 14px; margin: 0; }
legend { padding: 0 6px; font-weight: 700; }
label { display: grid; gap: 6px; color: var(--muted); font-size: 13px; }
input, select {
  width: 100%;
  min-height: 36px;
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 8px 10px;
  font: inherit;
  color: var(--ink);
  background: #fff;
}
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.hint { color: var(--muted); line-height: 1.55; font-size: 13px; }
@media (max-width: 920px) {
  header { padding: 0 14px; }
  main { padding: 12px; }
  .workspace, .settings { grid-template-columns: 1fr; }
  .chat-log { height: 56vh; }
  .bubble { max-width: 94%; }
}
</style>
"""


CHAT_HTML = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{APP_TITLE}</title>
{BASE_CSS}
</head>
<body>
<header>
  <div class="brand">智能网关 OpenClaw 控制台</div>
  <nav>
    <a class="active" href="/">对话</a>
    <a href="/settings">配置</a>
  </nav>
</header>
<main>
  <div class="workspace">
    <section class="panel">
      <h2>对话指令</h2>
      <div class="statusbar">
        <span id="modeBadge" class="badge">解析模式</span>
        <span id="mqttBadge" class="badge">MQTT</span>
        <span id="keyBadge" class="badge">模型密钥</span>
      </div>
      <div id="chatLog" class="chat-log"></div>
      <div class="composer">
        <div class="quick">
          <button data-text="查看网关状态">状态</button>
          <button data-text="列出当前在线设备">在线设备</button>
          <button data-text="执行一次网络审计">网络审计</button>
          <button data-text="拉黑 192.0.2.123">拉黑示例</button>
          <button data-text="解除 192.0.2.123">解除示例</button>
        </div>
        <textarea id="message" placeholder="输入 OpenClaw/IM 指令，例如：查看网关状态"></textarea>
        <div class="row">
          <button id="sendBtn" class="primary">发送到开发板</button>
          <button id="parseBtn">只解析</button>
          <label class="switch"><input id="waitResponse" type="checkbox" checked> 等待响应</label>
        </div>
      </div>
    </section>
    <aside class="panel">
      <h2>结构化结果</h2>
      <div class="panel-body">
        <pre id="resultBox">{{}}</pre>
      </div>
    </aside>
  </div>
</main>
<script>
const chatLog = document.querySelector('#chatLog');
const message = document.querySelector('#message');
const resultBox = document.querySelector('#resultBox');
const sendBtn = document.querySelector('#sendBtn');
const parseBtn = document.querySelector('#parseBtn');
const waitResponse = document.querySelector('#waitResponse');

function addBubble(text, kind) {{
  const node = document.createElement('div');
  node.className = 'bubble ' + kind;
  node.textContent = text;
  chatLog.appendChild(node);
  chatLog.scrollTop = chatLog.scrollHeight;
}}

function setResult(data) {{
  resultBox.textContent = JSON.stringify(data, null, 2);
}}

async function refreshConfig() {{
  const res = await fetch('/api/config');
  const data = await res.json();
  const cfg = data.config || {{}};
  const parser = cfg.parser || {{}};
  const mqtt = cfg.mqtt || {{}};
  document.querySelector('#modeBadge').textContent = '解析模式：' + (parser.mode || 'rules');
  document.querySelector('#modeBadge').className = 'badge ' + ((parser.mode || 'rules') === 'llm' ? 'warn' : 'ok');
  document.querySelector('#mqttBadge').textContent = 'MQTT：' + (mqtt.host || '-') + ':' + (mqtt.port || '-');
  document.querySelector('#mqttBadge').className = 'badge ok';
  document.querySelector('#keyBadge').textContent = data.api_key_env ? (data.api_key_env + (data.api_key_present ? ' 已设置' : ' 未设置')) : '未配置密钥变量';
  document.querySelector('#keyBadge').className = 'badge ' + (data.api_key_present || (parser.mode || 'rules') === 'rules' ? 'ok' : 'warn');
}}

async function sendMessage(shouldSend) {{
  const text = message.value.trim();
  if (!text) return;
  addBubble(text, 'user');
  sendBtn.disabled = true;
  parseBtn.disabled = true;
  try {{
    const res = await fetch('/api/chat', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{
        text,
        send: shouldSend,
        wait_response: waitResponse.checked,
        platform: 'web-console',
        conversation_id: 'vm-console',
        sender: 'operator'
      }})
    }});
    const data = await res.json();
    setResult(data);
    if (!data.ok) {{
      addBubble(data.error || '执行失败', 'error');
      return;
    }}
    const req = data.request || {{}};
    const resp = data.response || {{}};
    const summary = shouldSend
      ? ('已解析为 ' + req.command + '，开发板响应：' + (resp.ok === false ? '失败' : '成功'))
      : ('已解析为 ' + req.command + '，未发送到开发板');
    addBubble(summary, resp.ok === false ? 'error' : 'assistant');
  }} catch (err) {{
    setResult({{ok: false, error: String(err)}});
    addBubble(String(err), 'error');
  }} finally {{
    sendBtn.disabled = false;
    parseBtn.disabled = false;
  }}
}}

document.querySelectorAll('.quick button').forEach(btn => {{
  btn.addEventListener('click', () => {{
    message.value = btn.dataset.text;
    message.focus();
  }});
}});
sendBtn.addEventListener('click', () => sendMessage(true));
parseBtn.addEventListener('click', () => sendMessage(false));
message.addEventListener('keydown', event => {{
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) sendMessage(true);
}});

addBubble('VM 侧 OpenClaw 控制台已就绪。', 'assistant');
refreshConfig().catch(err => setResult({{ok: false, error: String(err)}}));
</script>
</body>
</html>
"""


SETTINGS_HTML = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{APP_TITLE} 设置</title>
{BASE_CSS}
</head>
<body>
<header>
  <div class="brand">智能网关 OpenClaw 控制台</div>
  <nav>
    <a href="/">对话</a>
    <a class="active" href="/settings">配置</a>
  </nav>
</header>
<main>
  <div class="settings">
    <section class="panel">
      <h2>OpenClaw 与模型配置</h2>
      <div class="panel-body">
        <form id="configForm">
          <fieldset>
            <legend>解析器</legend>
            <div class="grid2">
              <label>模式
                <select name="parser.mode">
                  <option value="rules">规则解析</option>
                  <option value="llm">LLM 解析</option>
                </select>
              </label>
              <label>LLM 失败回退规则
                <select name="parser.fallback_to_rules">
                  <option value="true">开启</option>
                  <option value="false">关闭</option>
                </select>
              </label>
            </div>
          </fieldset>
          <fieldset>
            <legend>模型接口</legend>
            <label>Endpoint
              <input name="parser.llm.endpoint" placeholder="http://127.0.0.1:8000/v1/chat/completions">
            </label>
            <div class="grid2">
              <label>Model
                <input name="parser.llm.model" placeholder="qwen / deepseek / local-model">
              </label>
              <label>API Key 环境变量
                <input name="parser.llm.api_key_env" placeholder="OPENCLAW_LLM_API_KEY">
              </label>
            </div>
            <label>超时秒数
              <input name="parser.llm.timeout_sec" type="number" min="1" step="0.5">
            </label>
          </fieldset>
          <fieldset>
            <legend>MQTT</legend>
            <div class="grid2">
              <label>Broker Host
                <input name="mqtt.host">
              </label>
              <label>Broker Port
                <input name="mqtt.port" type="number" min="1">
              </label>
            </div>
            <label>Client ID
              <input name="mqtt.client_id">
            </label>
            <div class="grid2">
              <label>Command Topic
                <input name="mqtt.command_topic">
              </label>
              <label>Response Topic
                <input name="mqtt.response_topic">
              </label>
            </div>
            <label>Keepalive
              <input name="mqtt.keepalive" type="number" min="5">
            </label>
          </fieldset>
          <div class="row">
            <button class="primary" type="submit">保存配置</button>
            <a class="button" href="/">返回对话</a>
          </div>
        </form>
      </div>
    </section>
    <aside class="panel">
      <h2>当前配置</h2>
      <div class="statusbar">
        <span id="keyState" class="badge">密钥状态</span>
      </div>
      <div class="panel-body">
        <p class="hint">真实密钥不写入配置文件。请在启动 Web 控制台前设置对应环境变量，例如 <code>export OPENCLAW_LLM_API_KEY=...</code>。</p>
        <pre id="configBox">{{}}</pre>
      </div>
    </aside>
  </div>
</main>
<script>
const form = document.querySelector('#configForm');
const configBox = document.querySelector('#configBox');
const keyState = document.querySelector('#keyState');

function setByName(name, value) {{
  const field = form.elements[name];
  if (!field) return;
  field.value = value == null ? '' : String(value);
}}

function formConfig() {{
  return {{
    parser: {{
      mode: form.elements['parser.mode'].value,
      fallback_to_rules: form.elements['parser.fallback_to_rules'].value === 'true',
      llm: {{
        endpoint: form.elements['parser.llm.endpoint'].value.trim(),
        model: form.elements['parser.llm.model'].value.trim(),
        api_key_env: form.elements['parser.llm.api_key_env'].value.trim(),
        timeout_sec: Number(form.elements['parser.llm.timeout_sec'].value || 8)
      }}
    }},
    mqtt: {{
      host: form.elements['mqtt.host'].value.trim(),
      port: Number(form.elements['mqtt.port'].value || 1883),
      client_id: form.elements['mqtt.client_id'].value.trim(),
      command_topic: form.elements['mqtt.command_topic'].value.trim(),
      response_topic: form.elements['mqtt.response_topic'].value.trim(),
      keepalive: Number(form.elements['mqtt.keepalive'].value || 60)
    }}
  }};
}}

function renderConfig(data) {{
  const cfg = data.config || {{}};
  const parser = cfg.parser || {{}};
  const llm = parser.llm || {{}};
  const mqtt = cfg.mqtt || {{}};
  setByName('parser.mode', parser.mode || 'rules');
  setByName('parser.fallback_to_rules', parser.fallback_to_rules === false ? 'false' : 'true');
  setByName('parser.llm.endpoint', llm.endpoint || '');
  setByName('parser.llm.model', llm.model || '');
  setByName('parser.llm.api_key_env', llm.api_key_env || 'OPENCLAW_LLM_API_KEY');
  setByName('parser.llm.timeout_sec', llm.timeout_sec || 8);
  setByName('mqtt.host', mqtt.host || '127.0.0.1');
  setByName('mqtt.port', mqtt.port || 1883);
  setByName('mqtt.client_id', mqtt.client_id || 'openclaw-adapter-vm');
  setByName('mqtt.command_topic', mqtt.command_topic || '2k0300/edge/commands');
  setByName('mqtt.response_topic', mqtt.response_topic || '2k0300/edge/responses');
  setByName('mqtt.keepalive', mqtt.keepalive || 60);
  configBox.textContent = JSON.stringify(data, null, 2);
  keyState.textContent = data.api_key_env ? (data.api_key_env + (data.api_key_present ? ' 已设置' : ' 未设置')) : '未配置密钥变量';
  keyState.className = 'badge ' + (data.api_key_present || (parser.mode || 'rules') === 'rules' ? 'ok' : 'warn');
}}

async function loadConfig() {{
  const res = await fetch('/api/config');
  renderConfig(await res.json());
}}

form.addEventListener('submit', async event => {{
  event.preventDefault();
  const res = await fetch('/api/config', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify(formConfig())
  }});
  renderConfig(await res.json());
}});

loadConfig().catch(err => {{
  configBox.textContent = JSON.stringify({{ok: false, error: String(err)}}, null, 2);
}});
</script>
</body>
</html>
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run 智能网关 OpenClaw VM web console")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--config", default="config/openclaw-adapter.local.json")
    parser.add_argument("--quiet", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config_path = Path(args.config)
    if not config_path.exists():
        base = load_config("config/openclaw-adapter.example.json")
        write_config(config_path, base)

    server = OpenClawConsoleServer((args.host, args.port), config_path=config_path, quiet=args.quiet)
    print(f"{APP_TITLE} listening on http://{args.host}:{args.port}")
    print(f"Config: {config_path.resolve()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopping")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

