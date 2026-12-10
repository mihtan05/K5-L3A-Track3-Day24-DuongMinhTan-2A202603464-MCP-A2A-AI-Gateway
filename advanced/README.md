# Bonus · MCP Apps: `case-review`

MCP server để người vận hành duyệt kết quả của agent trước khi nộp
([đề](../docs/advanced/01-mcp-apps.md)). Server chỉ **đọc** `outputs/` và `traces/`; thứ duy nhất
nó ghi là `review/flags.jsonl`. Nó không gọi Evidence Gateway và không tạo ref `ev_...` nào.

| File | Nội dung |
|---|---|
| `case_review/server.py` | `build_server(root)`: `MCPServer` + extension `Apps` (`mcp.server.apps`) |
| `case_review/review.html` | View HTML thuần, tự chứa, JSON-RPC qua `postMessage`, chỉ dùng `textContent` |
| `case_review/dev_host.py` | Host MCP Apps tối giản để demo (iframe + chuyển `tools/call`) |
| `tests/test_case_review.py` | 8 test, dùng `Client(server)` in-process |
| `case_review/screenshots/` | Ảnh demo: 3 case đã duyệt, 1 case đã đánh dấu |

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
của dev host có `allow-same-origin`; host thật thì không nên cấp quyền này. Server cũng dùng được với
`examples/basic-host` của repo ext-apps qua `--http`.

Ảnh demo (Chrome headless, `--window-size=1000,1500`):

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
