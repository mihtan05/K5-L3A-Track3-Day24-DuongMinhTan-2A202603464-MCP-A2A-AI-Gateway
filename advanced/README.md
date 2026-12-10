# Bonus

Hai bài: [MCP Apps `case-review`](#mcp-apps-case-review) và [AG-UI](#ag-ui-timeline-điều-tra--chat).
Test của cả hai: từ `advanced/`, chạy `python -m pytest -q tests` (15 passed).

## MCP Apps: `case-review`

MCP server để người vận hành duyệt kết quả của agent trước khi nộp
([đề](../docs/advanced/01-mcp-apps.md)). Server chỉ **đọc** `outputs/` và `traces/`; thứ duy nhất
nó ghi là `review/flags.jsonl`. Nó không gọi Evidence Gateway và không tạo ref `ev_...` nào.

| File | Nội dung |
|---|---|
| `case_review/server.py` | `build_server(root)`: `MCPServer` + extension `Apps` (`mcp.server.apps`) |
| `case_review/review.html` | View HTML thuần, tự chứa, JSON-RPC qua `postMessage`, chỉ dùng `textContent` |
| `case_review/dev_host.py` | Host MCP Apps tối giản để demo (iframe + chuyển `tools/call`) |
| `tests/test_case_review.py` | 8 test, dùng `Client(server)` in-process |
| `case_review/basic_host_demo.mjs` | Script Node điều khiển `examples/basic-host` của ext-apps qua Chrome DevTools |
| `case_review/screenshots/` | Ảnh demo: 3 case đã duyệt, 1 case đã đánh dấu (trên `basic-host` và trên `dev_host`) |

## Tool

| Tool | Ai gọi | Kết quả |
|---|---|---|
| `review_case(case_id)` | model; `_meta.ui.resourceUri = ui://case-review/review.html` | `structuredContent`: assessment, refund + `refund_lines`, `responsible_parties`, `data_conflicts`, timeline trace, `evidence` (mỗi ref ghi `agent:tool` đã `tool_result_consumed` nó, hoặc `unlinked`), `unlinked_refs`, `flags`. Kèm `content` dạng text cho host không hỗ trợ Apps |
| `flag_case(case_id, reason_code)` | chỉ UI (`_meta.ui.visibility = ["app"]`) | idempotent theo `(case_id, reason_code)`, thêm một dòng vào `review/flags.jsonl` |
| `list_cases()` | model | mỗi case: issue, status, confidence, refund, số conflict |
| `list_flagged()` | model | các dòng trong `flags.jsonl` |

Resource `ui://case-review/review.html` được phục vụ với MIME `text/html;profile=mcp-app`.

Kiểm tra đầu vào: `case_id` phải khớp `CASE_ID_PATTERN` **và** có `outputs/<case_id>.json` trước
khi đọc file, nên `../secrets` bị từ chối. `reason_code` phải khớp `^[A-Z][A-Z0-9_]{2,79}$`.

## Chạy

Từ thư mục `advanced/`, trong `.venv` của repo, sau khi `day24 run` đã tạo `outputs/` và `traces/`:

```sh
python -m pytest -q tests                              # 8 passed
python -m case_review.server --root ..                 # stdio, cho host MCP (Claude Desktop, ...)
python -m case_review.server --root .. --http 8765     # streamable HTTP, http://127.0.0.1:8765/mcp
python -m case_review.dev_host --root ..               # demo: http://127.0.0.1:8770/?case=L3A_MOCK_022
```

`dev_host` đóng vai host theo ext-apps (stable 2026-01-26):

1. trả lời `ui/initialize`;
2. sau `ui/notifications/initialized`, gửi `ui/notifications/tool-input` rồi
   `ui/notifications/tool-result` (kết quả thật của `review_case`);
3. chuyển các request `tools/call` từ view tới server qua `Client` in-process;
4. đổi chiều cao iframe khi nhận `ui/notifications/size-changed`.

Tham số `&autoflag=REASON` bấm chính nút "Flag case" của view, để chụp ảnh tự động. Vì vậy iframe
của dev host có `allow-same-origin`; host thật thì không nên cấp quyền này.

### Demo trên `examples/basic-host` (host tham chiếu của ext-apps)

Đã chạy với ext-apps commit `87bcdc8`, gói `@modelcontextprotocol/ext-apps` 2.1.0:

```sh
python -m case_review.server --root .. --http 3001     # basic-host mặc định nối http://localhost:3001/mcp
# trong bản clone ext-apps/examples/basic-host:
npm install && npm run build && npx tsx serve.ts       # host :8080, sandbox :8081 (không cần bun)
```

Ở chế độ `--http`, server bọc app bằng `CORSMiddleware` (chỉ cho origin `localhost`/`127.0.0.1`),
vì `basic-host` gọi `/mcp` từ trình duyệt trên một origin khác.

Kết quả (chạy tự động bằng `node basic_host_demo.mjs <out_dir> L3A_MOCK_007 L3A_MOCK_022
L3A_MOCK_045:CONFIRM_DELIVERY_PROOF`, Chrome headless):

- danh sách tool `basic-host` hiện ra: `review_case, list_cases, list_flagged`. `flag_case` bị ẩn
  đúng như `visibility=["app"]`;
- UI chạy trong sandbox hai lớp của `basic-host` (iframe origin `:8081`, rồi iframe `srcdoc`), nhận
  `tool-result` qua AppBridge;
- nút "Flag case" trong UI gọi `tools/call flag_case` qua bridge của host, ghi một dòng
  `CONFIRM_DELIVERY_PROOF` vào `review/flags.jsonl`.

Ảnh trên `basic-host`: `screenshots/basic-host_L3A_MOCK_007.png`, `basic-host_L3A_MOCK_022.png`,
`basic-host_L3A_MOCK_045.png` (đã đánh dấu). Ảnh trên `dev_host` (Chrome headless,
`--window-size=1000,1500`):

- `screenshots/L3A_MOCK_007.png`: `insufficient_evidence`, 1 ref `get_order` (`found=false`);
- `screenshots/L3A_MOCK_022.png`: `late_delivery_seller`, có `data_conflicts`, 5 ref đều đã liên kết;
- `screenshots/L3A_MOCK_045.png`: `unsupported_claim`, **đã đánh dấu** `NEEDS_SECOND_LOOK` qua UI.

## Câu hỏi thảo luận

1. **Vì sao tách khỏi Evidence Gateway?** Hai server có quyền khác nhau. Gateway cấp evidence và ghi
   audit. Server duyệt chỉ đọc kết quả và ghi cờ của con người. Gộp lại thì một UI duyệt có thể sinh
   ref mới, hoặc làm bẩn audit mà người chấm dùng để kiểm provenance.
2. **Khi nào con người nên duyệt trước khi hoàn tiền?** Khi `confidence` < 0,85, khi số tiền hoàn lớn
   (ví dụ > 500 BRL như `L3A_MOCK_047`, `L3A_MOCK_083`), khi có `data_conflicts`, khi có ref
   `unlinked`, hoặc khi kết luận phủ định lời khách mà evidence chưa loại trừ hết khả năng khác
   (ví dụ "never received" ở `L3A_MOCK_045`).
3. **Dữ liệu không được đi qua `postMessage`:** `MCP_API_KEY`, `.env`, token LLM, prompt hay
   chain-of-thought, dữ liệu cá nhân của khách vượt quá mức cần để duyệt (`customer_id`, lời khiếu
   nại thô), và mọi đường dẫn file của server. View chỉ nhận `structuredContent` đã lọc từ
   `outputs/` và `traces/`.

---

## AG-UI: timeline điều tra + chat

Web app hai khung ([đề](../docs/advanced/02-ag-ui.md)) chạy **chính `solve_case`** mà không sửa nó.

| File | Nội dung |
|---|---|
| `agui/agent.py` | `ObservingGateway`, `ObservingTrace`, `run_agent(RunAgentInput, Deps)` sinh event AG-UI, `answer()` cho chat |
| `agui/server.py` | Starlette: `POST /agent` (SSE qua `ag_ui.encoder.EventEncoder`), `GET /cases`, `GET /` |
| `agui/index.html` | Frontend HTML thuần: tự parse SSE từ `fetch` (`ReadableStream`), tự áp JSON Patch (add / replace / remove) |
| `agui/screenshot.mjs` | Script Node điều khiển Chrome qua DevTools để chụp ảnh demo |
| `tests/test_agui.py` | 7 test chạy `solve_case` thật trên một evidence source giả trong bộ nhớ |

Ánh xạ sự kiện:

| Nguồn | Event AG-UI |
|---|---|
| mỗi `gateway.call` | `TOOL_CALL_START` → `TOOL_CALL_ARGS` (`{case_id, …args}`) → `TOOL_CALL_END` → `TOOL_CALL_RESULT` |
| `TOOL_CALL_RESULT.content` | **chỉ tóm tắt** `{tool, ok, evidence_ref, domain, found, retries}` hoặc `{tool, ok:false, error, retries}`, không gửi data |
| `task_assigned` (target A) / `handoff` hoặc `verification_completed` (actor A) | `STEP_STARTED` / `STEP_FINISHED` cùng `stepName` `A#n:CODE` |
| mỗi trace event | `STATE_DELTA` `add /timeline/-`; mỗi tool call thêm `add /tool_calls/-` |
| output cuối | `STATE_DELTA` `replace /output` + `replace /status = "done"`, rồi một tin nhắn tóm tắt |
| `GatewayError` | giống CLI: output fallback `insufficient_evidence`, run vẫn `RUN_FINISHED` |
| lỗi khác của solver (kể cả `NotImplementedError`) | đóng các step đang mở, rồi `RUN_ERROR` (`SOLVER_ERROR`), sau đó không gửi gì thêm |

Số retry đọc từ `ResilientGateway.stats.retries` (trước và sau mỗi lời gọi) nên UI thấy được retry.
Đây là shortcut: chỉ đúng vì `solve_case` gọi tool tuần tự. `run_agent` cũng tự ghi `case_received`
và `case_finalized` như CLI. Trace demo ghi vào `traces/agui-trace.jsonl`, **không** trộn vào
`traces/trace.jsonl` của bài nộp. App không ghi `outputs/` hay `results/runs.csv`.

Chat: một câu hỏi không chứa `case_id`, gửi trong cùng `threadId`, được trả lời bằng luật (refund /
bên chịu trách nhiệm / bằng chứng / xung đột / hành động), **chỉ từ output đã lưu của thread đó**.
Thread chưa điều tra thì trả lời "No investigation in this thread yet". Không dùng LLM.

### Chạy

```sh
day24 mock-server --fault-rate 0.05            # terminal 1, ở thư mục gốc
cd advanced && python -m agui.server --root .. # terminal 2 → http://127.0.0.1:8780/
# tự chạy một case rồi hỏi tiếp:
# http://127.0.0.1:8780/?case=L3A_MOCK_043&ask=hoàn bao nhiêu?|ai chịu trách nhiệm?|bằng chứng nào?
```

Demo `screenshots`: `agui/screenshots/retry_L3A_MOCK_043.png`, chụp với mock server
`--fault-rate 0.05`. `get_order_items` bị 503 hai lần, UI hiện badge **retried ×2** (timeline giãn
khoảng 1,75 s do backoff), nhưng case vẫn `status: done` (`unavailable_order_paid`, 61.19 BRL), và
chat trả lời 3 câu hỏi tiếp theo từ output.

### Câu hỏi thảo luận

1. **Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?** Frontend là vùng kém tin cậy nhất: data đầy đủ
   chứa thông tin khách (`customer_id`, địa chỉ, payment reference) mà màn hình không cần. Ref +
   domain đủ để người xem lần theo provenance qua audit. Gửi ít cũng giữ stream nhẹ khi có nhiều
   case.
2. **Snapshot hay delta?** Delta cho mọi thay đổi nhỏ trong một run. Gửi lại `STATE_SNAPSHOT` khi
   bắt đầu run mới (state đổi hẳn sang case khác), khi client kết nối lại hoặc mất event (không áp
   tiếp delta được), hoặc khi thay đổi lớn hơn chính state (ví dụ reset timeline).
3. **Người dùng đóng tab giữa chừng?** Starlette huỷ generator, `run_agent` bắt `CancelledError` và
   huỷ task `solve_case`. Đã gửi lời gọi MCP nào thì nó vẫn nằm trong audit; không có output nào được
   lưu hay hoàn tiền nào được ghi. Nếu cần chạy tiếp, nên tách run khỏi kết nối (job id + lưu state),
   để client nối lại và nhận `STATE_SNAPSHOT` mới.
