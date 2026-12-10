# Architecture Record · Day 24 · Track 3

Thiết kế của `src/student_agent/workflow.py` (Dương Minh Tân · 2A202603464). Mô tả các quyết định
kiểm chứng được trong code và trace, không ghi prompt hay chain-of-thought.

## 1. System overview

```text
inputs/<case_id>.json
   │  (CLI ghi case_received)
   ▼
Coordinator ── classify_claim(message) bằng regex → route: delivery | payment | order | unknown
   │
   ├─ task_assigned LOOKUP_ORDER ──► Order agent ── get_order
   │        found=false ──► insufficient_evidence (trích ref get_order)
   │
   ├─ order_status ∈ {canceled, unavailable}
   │        └► Refund agent (get_refunds) ── có refund? → refund_failed / refund_pending
   │           không có → Order agent (get_order_items nếu unavailable) + Payment agent (get_payments)
   │                    → canceled_order_paid / unavailable_order_paid
   ├─ route = payment  ──► Payment agent (get_payments) + Order agent (get_order_items)
   │                    → duplicate_charge / payment_mismatch / valid_split_payment / unsupported_claim
   ├─ route = delivery ──► Order agent (get_order_items) + Shipment agent (get_shipment)
   │                    → late_delivery_seller / late_delivery_logistics / unsupported_claim
   │
   ├─ Policy agent: get_policy(topic) cho luật đã dùng (+ data_sources khi có xung đột)
   │
   └─ task_assigned VERIFY_DRAFT ──► Verifier (không gọi tool) ── PASS | DOWNGRADED_<lý do>
   ▼
outputs/<case_id>.json + traces/trace.jsonl   (CLI ghi case_finalized)

Mọi lời gọi tool: agent → Case.fetch → ResilientGateway (idempotency, retry, timeout) → MCP server
```

Luật quyết định (đặt trong các hàm `solve_*`):

- **Thanh toán**: chỉ tính payment `status=captured`. Hai capture cùng `authorization_id` và cùng
  số tiền thì là `duplicate_charge`, hoàn bản trùng (entity là `payment_reference` của bản sau).
  Tổng capture > Σ(price + freight) thì là `payment_mismatch`, hoàn phần chênh. Nhiều capture có
  tổng đúng bằng tiền hàng + ship thì là `valid_split_payment`. Còn lại là `unsupported_claim`.
- **Giao hàng**: ngày giao lấy từ shipment (`data_sources`). Trễ khi *ngày lịch* của
  `delivered_at` > ngày của `estimated_delivery_date`. Nếu trễ, so `handed_to_carrier_at` với
  `shipping_limit_date` muộn nhất của item (cả ngày lẫn giờ): bàn giao muộn hơn thì lỗi seller,
  ngược lại lỗi logistics. Hoàn tổng `freight_value`.
- **Huỷ / hết hàng**: hoàn toàn bộ tiền đã capture, entity là `order_id` (policy `refund`).
- **Refund**: `failed` thì hoàn lại `amount` (entity `refund_id`, bên chịu: payment_provider).
  `pending` và `received_at` ≤ `expected_by` thì `refund_pending`, `no_action`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (lời khách, `referenced_order_ids`) | Chọn route theo từ khoá, giao việc, ghép output nháp; **không gọi tool** | `task_assigned` cho từng agent và cho verifier |
| Order/item | `order_id` | `get_order`, `get_order_items`: đơn có tồn tại không, trạng thái, item, seller, `shipping_limit_date` | `handoff` `ORDER_<STATUS>` / `ORDER_NOT_FOUND`, `ITEMS_<n>` |
| Payment | `order_id` | `get_payments`: lọc capture, tính tổng | `handoff` `CAPTURES_<n>` |
| Shipment | `order_id` | `get_shipment`: ngày giao, bàn giao, có trễ không, lỗi ai | `handoff` `LATE_SELLER_HANDOVER` / `LATE_IN_TRANSIT` / `DELIVERED_ON_TIME` / `NO_DELIVERY_RECORD` |
| Refund | `order_id` | `get_refunds` (chỉ với đơn canceled/unavailable): trạng thái, hạn SLA | `handoff` `REFUND_FAILED` / `REFUND_PENDING_WITHIN_SLA` / `NO_REFUND_RECORD` |
| Policy | `topic` | `get_policy(topic)` với `refund`, `refund_sla`, `payments`, `late_delivery`, `data_sources` | `policy_decided` + `handoff` với mã luật áp dụng |
| Verifier | output nháp + tập ref đã nhận trong case | Kiểm invariant (mục 6); **không gọi tool** | `verification_completed` `PASS` hoặc `DOWNGRADED_<lý do>` |

Quyền gọi tool: mỗi agent chỉ gọi tool của miền mình như bảng trên. `get_seller`, `get_customer`,
`get_product` không cần cho luật nào nên không ai gọi.

## 3. Giao tiếp giữa các agent

- **Envelope**: các agent dùng chung một đối tượng `Case` cho mỗi case, chứa `cid`, `case`, `gateway`,
  `trace`, `refs` (ref sẽ trích) và `received` (mọi ref gateway trả trong case). Agent nhận tham số
  (`order_id`, `topic`) và trả dữ liệu đã lọc (danh sách capture, item, output nháp) cho coordinator.
- **Correlation**: mọi lời gọi và mọi trace event đều mang `case_id` của case đang xử lý. Coordinator
  chỉ dùng `referenced_order_ids[0]`, không lấy id từ lời khách.
- **Điều kiện handoff**: agent chỉ `handoff` sau khi đã emit `tool_result_consumed` cho evidence nó
  dùng. Coordinator đi tiếp nhánh tiếp theo dựa trên `decision_code` (ví dụ `ORDER_NOT_FOUND` thì
  dừng, không gọi payment).
- **Tránh vòng lặp**: luồng là DAG cố định, tối đa 5 tool call cho mỗi case (nhánh `unknown` tối đa 7, không case nào rơi vào nhánh này), không agent nào gọi lại
  agent trước. Timeout do `ResilientGateway` lo (`call_timeout` 60 s, tối đa 3 lần thử).

## 4. Evidence lifecycle

1. `Case.fetch(agent, tool, **args)` gọi `gateway.call`. `EvidenceGateway` đã validate response theo
   `mcp-evidence-response-v1` (sai contract thì `ContractError`, phân loại `invalid_response`).
2. `evidence_ref` được thêm vào `received` và `refs`, rồi emit `tool_result_consumed`
   (actor = agent, `tool_name`, `evidence_refs=[ref]`).
3. Output trích **đúng** `refs`. Ngoại lệ: `get_refunds` trả danh sách rỗng thì không trích (không
   hỗ trợ kết luận); với case `unknown` chuyển từ nhánh payment sang delivery thì chỉ giữ ref của
   `get_order`.
4. `found=false` (đơn không tồn tại) vẫn là evidence: trích ref đó cho `insufficient_evidence`.
5. CLI gọi `gateway.forget_case(case_id)` sau mỗi case; `Case` được tạo mới, nên ref không bao giờ
   dùng chéo case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Không dùng LLM: coordinator đọc lời khách bằng regex | Không cần | Không có |
| Source conflict (`order.delivered_at` ≠ `shipment.delivered_at`) | Không | Hỏi `get_policy("data_sources")`, dùng shipment (carrier tracking), ghi `data_conflicts` với `selected_source=shipment`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE` | `policy_decided` `CARRIER_TRACKING_AUTHORITATIVE` |
| Invalid specialist result (verifier không qua) | Không | Hạ cấp thành `insufficient_evidence` / `needs_investigation`, confidence 0.2, không hoàn tiền, chỉ giữ ref thật | `verification_completed` `DOWNGRADED_<lý do>` |

Agent dùng `gateway.call` (không phải `try_call`): thiếu một nguồn bắt buộc thì không được kết luận,
nên để CLI ghi fallback cho cả case và đếm vào `fallback_cases`.

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

## 6. Verification invariants

Hàm `verify()` kiểm trước khi chốt:

1. `Σ refund_lines.amount_brl` = `recommended_refund_brl` (sai số 0,005).
2. `case_status = no_action` thì không hoàn tiền; `action_required` thì có ít nhất một hành động.
3. `evidence_refs` khác rỗng và là tập con của `received`: ref thật, do gateway trả **trong case này**.
4. `primary_issue = insufficient_evidence` thì confidence ≤ 0,5 và không hoàn tiền.
5. Schema và `case_id` do CLI kiểm thêm (`contracts.validate_output`). Entity trong
   `affected_entities` chỉ lấy từ evidence (item, seller từ `get_order_items`; payment reference từ
   `get_payments` / `get_refunds`; shipment id từ `get_shipment`). Bên chịu trách nhiệm `seller`
   luôn có `party_id` nằm trong `seller_ids`.
6. Confidence: 0,9 khi luật dựa hoàn toàn trên số liệu; 0,75–0,8 cho `unsupported_claim` (phủ định
   lời khách); 0,3 cho đơn không tồn tại; 0,2 khi bị hạ cấp.

Kiểm không qua thì hạ cấp (mục 5), không sửa số cho khớp.

## 7. Reproducibility

- Python 3.12.10, `pip install -e ".[dev]"` theo `pyproject.toml`. Không dùng LLM (`LLM_PROVIDER` rỗng).
- Tuần tự: CLI xử lý từng case một, không có concurrency, không có random trong workflow (jitter
  backoff chỉ có trong `resilience.py`).
- Dữ liệu: `day26-cases-v2.zip` (SHA-256 `4cc6a307…43cd`) + Olist Kaggle, `day24 build-world` kiểm
  mã băm.
- Lệnh: `day24 mock-server [--fault-rate F]`, `day24 run --note "..."`, `day24 validate`,
  `day24 package`, `day24 verify --mssv 2A202603464`.
- Một lần chạy không lỗi: 370 request, khoảng 10 giây cho 100 case.
