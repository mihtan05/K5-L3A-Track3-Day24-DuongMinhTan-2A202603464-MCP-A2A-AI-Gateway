// Usage: node shot.mjs <url> <out.png> ; Chrome must listen on --remote-debugging-port=9333
// Waits until the AG-UI page reports status "done" and 3 chat answers, then screenshots.
import { writeFileSync } from "node:fs";

const [url, out] = process.argv.slice(2);
const target = await (await fetch("http://127.0.0.1:9333/json/new?about:blank", { method: "PUT" })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener("open", r, { once: true }));
let id = 0;
const pending = new Map();
ws.addEventListener("message", (m) => {
  const msg = JSON.parse(m.data);
  if (pending.has(msg.id)) { pending.get(msg.id)(msg.result); pending.delete(msg.id); }
});
const cdp = (method, params = {}) =>
  new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });

await cdp("Emulation.setDeviceMetricsOverride", { width: 1400, height: 1150, deviceScaleFactor: 1, mobile: false });
await cdp("Page.navigate", { url });
const deadline = Date.now() + 60000;
let info = "";
while (Date.now() < deadline) {
  await new Promise((r) => setTimeout(r, 300));
  const r = await cdp("Runtime.evaluate", { expression:
    "JSON.stringify({s: document.getElementById('status')?.textContent, n: document.querySelectorAll('.assistant').length, r: document.querySelectorAll('.retry').length})",
    returnByValue: true });
  info = r.result.value;
  const v = JSON.parse(info);
  if ((v.s === "done" && v.n >= 4) || v.s === "error") break;
}
const shot = await cdp("Page.captureScreenshot", { format: "png" });
writeFileSync(out, Buffer.from(shot.data, "base64"));
console.log(info);
await fetch(`http://127.0.0.1:9333/json/close/${target.id}`);
ws.close();
