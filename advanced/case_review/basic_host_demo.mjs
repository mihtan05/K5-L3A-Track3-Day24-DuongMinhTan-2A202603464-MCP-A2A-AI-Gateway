// Drive ext-apps examples/basic-host (http://localhost:8080) through Chrome DevTools:
// call review_case for each case, screenshot, and press the view's own "Flag case" button.
// Chrome must run with --remote-debugging-port=9333.
// Usage: node basic_host_demo.mjs <out_dir> L3A_MOCK_007 L3A_MOCK_022 L3A_MOCK_045:REASON_CODE
import { writeFileSync } from "node:fs";

const [outDir, ...specs] = process.argv.slice(2);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function session() {
  const target = await (await fetch("http://127.0.0.1:9333/json/new?about:blank", { method: "PUT" })).json();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener("open", r, { once: true }));
  let id = 0;
  const pending = new Map();
  ws.addEventListener("message", (m) => {
    const msg = JSON.parse(m.data);
    if (pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
  });
  const cdp = (method, params = {}) => new Promise((r) => {
    const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params }));
  }).then((msg) => { if (msg.error) throw new Error(method + ": " + msg.error.message); return msg.result; });
  return { cdp, close: async () => { ws.close(); await fetch(`http://127.0.0.1:9333/json/close/${target.id}`); } };
}

// Evaluate in every frame (isolated world shares the DOM); return the first non-null result.
async function inFrames(cdp, expression) {
  const { frameTree } = await cdp("Page.getFrameTree");
  const frames = [];
  (function walk(node) { frames.push(node.frame.id); (node.childFrames || []).forEach(walk); })(frameTree);
  for (const frameId of frames) {
    try {
      const { executionContextId } = await cdp("Page.createIsolatedWorld", { frameId, worldName: "demo" });
      const r = await cdp("Runtime.evaluate", { expression, contextId: executionContextId, returnByValue: true });
      if (r.result.value !== null && r.result.value !== undefined) return r.result.value;
    } catch { /* frame not ready */ }
  }
  return null;
}

async function waitFor(cdp, expression, ms = 20000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const v = await inFrames(cdp, expression);
    if (v) return v;
    await sleep(300);
  }
  throw new Error("timeout waiting for: " + expression);
}

const { cdp, close } = await session();
await cdp("Page.enable");
await cdp("Emulation.setDeviceMetricsOverride", { width: 1400, height: 1700, deviceScaleFactor: 1, mobile: false });
for (const spec of specs) {
  const [caseId, reason] = spec.split(":");
  await cdp("Page.navigate", { url: "http://localhost:8080/index.html?theme=hide" });
  await waitFor(cdp, `(() => { const s = document.querySelector('select[class*=toolSelect]');
                       return s && s.value === 'review_case' ? s.value : null; })()`);
  const tools = await inFrames(cdp, `[...document.querySelectorAll('select[class*=toolSelect] option')].map(o => o.value).join(',')`);
  // React-controlled textarea: use the native setter, then fire input.
  await inFrames(cdp, `(() => { const t = document.querySelector('textarea'); if (!t) return null;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(t, ${JSON.stringify(JSON.stringify({ case_id: caseId }))});
    t.dispatchEvent(new Event('input', { bubbles: true })); return true; })()`);
  await sleep(200);
  await inFrames(cdp, `(() => { const b = document.querySelector('button[type=submit]'); if (!b) return null; b.click(); return true; })()`);
  await waitFor(cdp, `(() => { const h = document.querySelector('main#app h1'); return h && h.textContent === ${JSON.stringify(caseId)} ? true : null; })()`);
  let note = "reviewed";
  if (reason) {
    await inFrames(cdp, `(() => { const i = document.querySelector('main#app form input'); if (!i) return null;
      i.value = ${JSON.stringify(reason)}; document.querySelector('main#app form button').click(); return true; })()`);
    note = await waitFor(cdp, `(() => { const s = document.getElementById('status');
      return s && /flagged/.test(s.textContent) ? s.textContent : null; })()`);
  }
  await sleep(500);
  const shot = await cdp("Page.captureScreenshot", { format: "png" });
  writeFileSync(`${outDir}/basic-host_${caseId}.png`, Buffer.from(shot.data, "base64"));
  console.log(caseId, "| visible tools:", tools, "|", note);
}
await close();
