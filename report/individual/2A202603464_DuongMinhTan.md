# Báo cáo Day 24 · Track 3 · Dương Minh Tân · 2A202603464

Fork: https://github.com/mihtan05/K5-L3A-Track3-Day24-DuongMinhTan-2A202603464-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `ff1cf36` ("Du doan thi nghiem", 2026-12-10 11:54:23 +07, trước lần chạy `fault=0` đầu tiên lúc 11:54:33 +07 = 04:54:33Z)

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm. Lần chạy `dev` (workflow sha `9f4c53922bed`) cho 370 request, 370 server_calls, 0 retry. Không có lỗi tạm thời nên không retry, không fallback. |
| `fault=0.05` | ≈ 19 (khoảng 10–30) | 0 | Mỗi lần gọi server lỗi 503 với xác suất 0,05. Số retry kỳ vọng ≈ 370 × (0,05 + 0,05²) ≈ 19. Một request chỉ hỏng khi cả 3 lần thử đều lỗi: 0,05³ ≈ 1,25·10⁻⁴, nhân 370 request ≈ 0,05 request, nên gần như chắc chắn 0 fallback. |
| `fault=0.2` | ≈ 89 (khoảng 70–110) | ≈ 3 (khoảng 0–6) | Retry kỳ vọng ≈ 370 × (0,2 + 0,04) ≈ 89. Xác suất một request hết 3 lần thử là 0,2³ = 0,008, nhân 370 ≈ 3 request hỏng. Mỗi case có 3–5 request và `gateway.call` raise `GatewayError` ở request hỏng đầu tiên, nên khoảng 3 case fallback `insufficient_evidence`. `requests` giảm nhẹ vì case hỏng dừng sớm. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- `fault=0`: đúng (0 retry, 0 fallback, `server_calls` = `requests` = 370).
- `fault=0.05`: đúng. Đo được 18 retry (dự đoán ≈ 19) và 0 fallback.
- `fault=0.2`: retry đúng (đo 87, dự đoán ≈ 89), nhưng **fallback sai**: đo 0, dự đoán ≈ 3.
  Cơ chế trong dự đoán vẫn đúng: request chỉ hỏng khi cả 3 lần thử đều lỗi (0,2³ = 0,008). Chỗ sai
  là coi kỳ vọng ≈ 3 như một con số chắc chắn. Số request hỏng gần với phân phối Poisson(λ = 370 ×
  0,008 ≈ 2,96), nên P(0 request hỏng) = e^−2,96 ≈ 5 %. Lần chạy này rơi vào trường hợp may đó.
  Cột `failures` = 0 xác nhận không request nào hết retry. Mình không chạy lại để "đẹp số": `runs.csv`
  giữ nguyên kết quả đầu tiên. Lặp lại thí nghiệm nhiều lần thì trung bình sẽ có khoảng 3 case
  fallback.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `f2a77824e73d` | 370 | 370 | 0 | 0 | 0 |
| `fault=0.05` | `f2a77824e73d` | 370 | 388 | 18 | 0 | 0 |
| `fault=0.2` | `f2a77824e73d` | 370 | 457 | 87 | 0 | 0 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? Ở cả `fault=0.05` (18 lỗi 503) lẫn `fault=0.2` (87 lỗi
  503), retry che hết: `failures` = 0 và `fallback_cases` = 0 ở cả hai điều kiện. Với `fault=0.2`
  thì 87/457 ≈ 19 % lời gọi server bị lỗi, đúng bằng tỷ lệ tiêm. Giới hạn lý thuyết của 3 lần thử
  là xác suất một request hỏng = f³: 1,25·10⁻⁴ ở `fault=0.05` (≈ 0,05 request hỏng / 370) và
  0,008 ở `fault=0.2` (≈ 3 request / 370). Vì vậy `fault=0.2` là mức bắt đầu *kỳ vọng* có fallback
  (khoảng 3 case/lần chạy), dù lần đo này được 0. Ở `fault=0.5`, 0,5³ = 12,5 % request sẽ hỏng,
  tức hơn một nửa số case (mỗi case 3–5 request) sẽ fallback.
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? `requests` đếm lời
  gọi logic của agent (370 ở cả 3 điều kiện, vì luồng của mỗi case cố định). `server_calls` đếm
  mọi lần thử thật sự tới server, nên mỗi lần retry cộng thêm 1. Chênh lệch đúng bằng `retries`:
  388 − 370 = 18 ở `fault=0.05` (+4,9 %), và 457 − 370 = 87 ở `fault=0.2` (+23,5 %). Ở `fault=0`
  thì `server_calls` = `requests` = 370 và `cache_hits` = 0, vì workflow không bao giờ gọi lại cùng
  `(case_id, tool, args)` trong một case.
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? Lần đo này
  không có case nào fallback (`fallback_cases` = 0, `Fallback cases: 0 []`). Nếu có, chẳng hạn
  `get_shipment` hết 3 lần thử ở một case giao trễ, `gateway.call` sẽ raise `GatewayError(transient)`
  và CLI ghi `insufficient_evidence` / `needs_investigation`, confidence 0,2, refund 0. Case đó mất
  điểm nghiệp vụ (đáng lẽ là `late_delivery_*` với hoàn phí ship) và có thể dính gate
  `missing_required_evidence`, nhưng không có số liệu bịa. Bài chấm theo lần chạy `final` ở
  `fault=0` (370 request, 0 fallback), nên kết quả nộp không bị ảnh hưởng.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Tổng: naive crash 8/11 kịch bản; resilient không crash kịch bản nào (7 OK, 4 FALLBACK có kiểm soát).

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- `server_503_twice`: naive crash ngay lần gọi đầu (1 call, `RuntimeError ... 503`). Resilient đi qua
  `classify()`: chuỗi lỗi chứa `"503"` / `"unavailable"` khớp `TRANSIENT_MARKERS` nên được xếp là
  `ErrorKind.TRANSIENT`. `_call_with_retry` thử lại tối đa `RetryPolicy.max_attempts = 3` lần với
  backoff `0,5 s × 2^(n−1)` ± 25 % jitter: 2 retry, lần thứ 3 thành công, 4 call, kết quả OK.
- `duplicate_calls`: naive gửi 5 call cho cùng một yêu cầu logic, tức 5 evidence_ref khác nhau trong
  audit. Resilient chỉ gửi 2 call, 3 lần còn lại bị `dedup`: `idempotency_key(case_id, tool, args)`
  trả kết quả từ cache `_results`, còn lời gọi đồng thời thì nhập vào future trong `_inflight`.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

**`L3A_MOCK_007`**. Khách nói: "I paid for order 17730abf… and never heard back. What happened?"

- Coordinator: route `order` (khớp "never heard"), `task_assigned` `LOOKUP_ORDER` cho order-agent.
- Order-agent gọi `get_order(order_id=17730abf…)`. Server trả `data.found=false`, ref
  `ev_MOCK_HDizsv1Pizy7Hjq9-ZwnmTLKgKj27bGg`, emit `tool_result_consumed`, rồi `handoff`
  `ORDER_NOT_FOUND`. Coordinator dừng: không gọi payment hay shipment, vì không có đơn để đối chiếu.
- Kết luận: `insufficient_evidence`, `needs_investigation`, confidence 0,3, refund 0, hành động
  `REQUEST_CORRECT_ORDER_ID`, trích đúng một ref (bằng chứng vắng mặt). Verifier `PASS`.
- Vì sao không phải `unsupported_claim`: `unsupported_claim` cần evidence *có* và *nói ngược* lời
  khách. Ở đây không có bản ghi nào để khẳng định hay phủ định việc khách đã trả tiền, nên chỉ có
  thể nói "không đủ evidence". Cả 9 case `insufficient_evidence` trong bài đều thuộc dạng này
  (`found=false`).

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_022`**. Khách nói: "Order e6b23db7… arrived 11 days late. I want compensation."

- Route `delivery`. Order-agent: `get_order` (ref `ev_MOCK_8LVk…`): `order_delivered_customer_date =
  2017-05-17 09:30:02`, `estimated = 2017-05-12`. `get_order_items` (ref `ev_MOCK_z1rA…`): 2 item
  của 2 seller, cùng `shipping_limit_date = 2017-04-26 21:01:54`, freight 19,21 + 13,44.
- Shipment-agent: `get_shipment` (ref `ev_MOCK_Y2Ax…`): `delivered_at = 2017-05-18 18:30:02`,
  `handed_to_carrier_at = 2017-05-04 11:36:47`.
- **Xung đột**: order nói giao ngày 17/05, shipment nói 18/05. Policy-agent gọi
  `get_policy("data_sources")` (ref `ev_MOCK_5of9…`): "Carrier tracking (shipment) is authoritative".
  Ghi `data_conflicts = [{field: delivered_at, sources: [order, shipment], selected_source:
  shipment, resolution_code: CARRIER_TRACKING_AUTHORITATIVE}]`.
- Trễ theo ngày lịch: 18/05 > 12/05, trễ 6 ngày chứ không phải 11 ngày như khách nói. Số ngày khách
  khai không được dùng. Bàn giao 04/05 11:36 muộn hơn hạn 26/04 21:01, nên lỗi seller.
- `get_policy("late_delivery")` (ref `ev_MOCK_Cv4l…`): hoàn tổng freight = 32,65 BRL. Kết luận:
  `late_delivery_seller`, `action_required`, confidence 0,9, bên chịu trách nhiệm là cả 2 seller.
  Verifier `PASS`, 5 ref.
- Ở case này, chọn nguồn nào cũng không đổi kết luận (cả hai ngày đều trễ). Xung đột vẫn phải ghi lại
  vì trong một case khác, nếu ước tính rơi vào ngày 17 thì order sẽ nói "đúng hạn" còn shipment nói
  "trễ".

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_045`**. Khách nói: "I never received order 710f37ee…. Refund me now."

- Route `delivery`. `get_order` (`order_status=delivered`), `get_order_items`, rồi `get_shipment`:
  `status=delivered`, `delivered_at = 2018-03-16 18:56:35`, trước hạn `2018-04-11`. Kết luận
  `unsupported_claim`, `no_action`, confidence 0,8, bên chịu trách nhiệm `customer`.
- **Vì sao không chắc**:
  1. Evidence chỉ nói hãng vận chuyển *ghi nhận* đã giao. "Không nhận được hàng" (giao nhầm địa chỉ,
     mất sau khi giao) không thể bác bỏ chỉ bằng `delivered_at`. Trong đời thực, kết luận đúng hơn
     có lẽ là `needs_investigation`. Mình theo định nghĩa của bài ("dữ liệu mâu thuẫn với lời
     khách") nên chọn `unsupported_claim`, nhưng hạ confidence xuống 0,8 thay vì 0,9.
  2. `party_type = customer` cho `unsupported_claim` / `valid_split_payment` là lựa chọn của mình,
     bài không nêu rõ. Tương tự, bên chịu trách nhiệm ở `canceled_order_paid` (`platform`) và
     `entity_id` của `payment_mismatch` (`payment_reference` khi chỉ có một capture) cũng là phỏng
     đoán hợp lý, không có trong policy.
  3. Case này trích cả `get_order_items` (item, seller). Nếu scorer coi miền item là không liên quan
     tới `unsupported_claim` thì độ chính xác evidence giảm.
- **Sẽ sửa thế nào**: thêm một `claim_assessments` với `verdict=unsupported` cho claim "not
  received"; với claim "never received" chỉ gọi `get_order` + `get_shipment` (bỏ item); và hỏi coach
  quy ước `party_type` cho case không có lỗi.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | 11 loại vấn đề phân bố gần đều (9–10 case mỗi loại) và mỗi case chỉ có đúng một vấn đề, nên luật if/else theo thứ tự ưu tiên đạt kết quả cao. Dữ liệu thật có nhiều vấn đề chồng nhau (vừa trễ vừa thu thừa), refund/duplicate là dữ liệu sinh, nên tỷ lệ đúng của luật này **không** suy ra được cho dữ liệu vận hành thật. |
| Lời khiếu nại sinh từ mẫu câu | Chỉ có 18 mẫu câu tiếng Anh, nên regex của coordinator route đúng 100/100 case (không case nào rơi vào `unknown`). Với tin nhắn thật (tiếng Việt/Bồ Đào Nha, nhiều đơn, mơ hồ) regex sẽ route sai, cần LLM qua `llm_gateway.py` có rule fallback, và tỷ lệ route đúng phải đo lại. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 độc lập, đều theo xác suất, latency ≈ 0, nên retry 3 lần che được 87/87 lỗi ở `fault=0.2`. Sự cố thật thường theo cụm (outage vài phút, rate limit theo thời gian), khi đó 3 lần thử trong khoảng 1,5 s sẽ hỏng cùng lúc và `fallback_cases` sẽ cao hơn nhiều so với f³ × số request. |
| Chấm bằng scorer so với đáp án có sẵn | Scorer chỉ so với đáp án của bộ case (ví dụ quy ước `party_type`, `entity_id`). Phân bố 9–10 case/loại chỉ cho thấy luật nhất quán, không chứng minh từng field khớp đáp án. Điểm cao không có nghĩa là quyết định đúng với khách hàng thật (ví dụ case 045 "never received"). |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **Claude Code (Claude Opus 5.5)**: lập kế hoạch theo checkpoint; viết script khám phá dữ liệu
  qua MCP (gọi tool cho 100 case để xem cấu trúc evidence, không đọc `world.json`); viết
  `solve_case` trong `workflow.py`; tính dự đoán xác suất ở mục 0; soạn `ARCHITECTURE.md` và
  báo cáo này; viết toàn bộ hai bài bonus trong `advanced/` (server `case-review`, UI MCP Apps,
  app AG-UI, test, script chụp ảnh demo). Mình đã đọc lại và kiểm tra từng luật nghiệp vụ, số đo lấy trực tiếp từ
  `results/runs.csv` và output `day24 simulate`.
- Tài liệu: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RUBRIC.md`,
  `contracts/schemas/l3a-output-v2.schema.json`, `contracts/scoring/scoring-policy-v2.json`, nội
  dung `get_policy` của server; với bonus: `docs/advanced/01-mcp-apps.md`,
  `docs/advanced/02-ag-ui.md`, mã nguồn `mcp.server.apps` và `ag_ui.core` trong gói đã cài.
- Người: không trao đổi với học viên khác.

## 6. Bonus (nếu làm)

**MCP Apps, `case-review`**. Code trong `advanced/case_review/`, hướng dẫn chạy ở `advanced/README.md`.

- `review_case(case_id)` gắn UI `ui://case-review/review.html` (MIME `text/html;profile=mcp-app`).
  UI hiển thị kết luận, refund lines, bên chịu trách nhiệm, `data_conflicts`, timeline trace, và
  agent nào đã `tool_result_consumed` từng `evidence_ref` (ref không có thì đánh dấu `unlinked`).
- `flag_case` chỉ cho UI gọi (`visibility=["app"]`), idempotent, ghi `review/flags.jsonl`, không sửa
  `outputs/`. Có thêm `list_cases` và `list_flagged` cho model.
- Server chỉ đọc `outputs/` và `traces/`. `case_id` kiểm bằng `CASE_ID_PATTERN` cộng điều kiện file
  tồn tại, nên `../secrets` bị từ chối.
- Test: `advanced/tests/test_case_review.py`, 8 test dùng `Client(server)` in-process. Các test kiểm:
  `_meta.ui` của tool, MIME của resource, phát hiện ref `unlinked` (kể cả ref chỉ được tiêu thụ ở
  case khác), từ chối `../secrets`, `flag_case` idempotent (2 lần gọi chỉ tạo 1 dòng), `outputs/`
  không bị sửa. Kết quả: `8 passed`.
- Demo bằng host tối giản `advanced/case_review/dev_host.py` (ui/initialize → tool-input →
  tool-result → chuyển tools/call), chụp bằng Chrome headless. Đã duyệt 3 case và đánh dấu 1 case
  qua nút "Flag case" của UI:
  - ![L3A_MOCK_007](../../advanced/case_review/screenshots/L3A_MOCK_007.png): `insufficient_evidence`, 1 ref;
  - ![L3A_MOCK_022](../../advanced/case_review/screenshots/L3A_MOCK_022.png): `late_delivery_seller`, 1 conflict, 5/5 ref đã liên kết, 21 trace event;
  - ![L3A_MOCK_045](../../advanced/case_review/screenshots/L3A_MOCK_045.png): `unsupported_claim`, đã đánh dấu `NEEDS_SECOND_LOOK`.
**AG-UI, timeline điều tra + chat**. Code trong `advanced/agui/`, hướng dẫn chạy trong
`advanced/README.md`.

- `solve_case` không bị sửa: `ObservingGateway` và `ObservingTrace` bọc gateway và trace, đẩy
  `TOOL_CALL_*`, `STEP_*`, `STATE_DELTA` vào queue. Generator SSE (`EventEncoder`) đọc queue đó.
  `TOOL_CALL_RESULT` chỉ mang `{tool, ok, evidence_ref, domain, found, retries}`.
- Test: `advanced/tests/test_agui.py`, 7 test chạy `solve_case` thật trên evidence source giả. Các
  test kiểm:
  - thứ tự event: `RUN_STARTED` đầu; một event kết thúc duy nhất ở cuối; `TEXT_MESSAGE` và
    `TOOL_CALL` đủ bộ; `STEP` khớp tên; với source cho lỗi 503 một lần mỗi tool thì mỗi kết quả
    có `retries = 1`;
  - áp snapshot + mọi delta thì được `status=done`, `output.case_id` đúng, timeline đủ 5 event bắt
    buộc;
  - câu hỏi tiếp theo trong cùng `threadId` trả lời 56.47 BRL từ output, thread khác thì không có
    output;
  - solver ném `NotImplementedError` hoặc `ValueError` thì kết thúc bằng `RUN_ERROR`;
  - nguồn sập hẳn thì ra fallback `insufficient_evidence` chứ không phải `RUN_ERROR`;
  - `../secrets` thì `RUN_ERROR`.

  Kết quả: `7 passed`.
- Demo với mock server `--fault-rate 0.05`:
  ![AG-UI retry](../../advanced/agui/screenshots/retry_L3A_MOCK_043.png)
  `L3A_MOCK_043`: `get_order_items` bị retry ×2 (badge trong UI) mà case vẫn hoàn tất
  (`unavailable_order_paid`, 61.19 BRL). Chat trả lời "hoàn bao nhiêu?", "ai chịu trách nhiệm?",
  "bằng chứng nào?" chỉ từ output.

- Demo trên host tham chiếu **`examples/basic-host` của ext-apps** (commit `87bcdc8`, gói
  `@modelcontextprotocol/ext-apps` 2.1.0), server chạy `--http 3001`. Đã duyệt 3 case và đánh dấu
  `L3A_MOCK_045` bằng nút "Flag case" trong UI (đi qua AppBridge của host, ghi
  `CONFIRM_DELIVERY_PROOF` vào `review/flags.jsonl`). `basic-host` ẩn `flag_case` khỏi danh sách
  tool, đúng như `visibility=["app"]`:
  ![basic-host 045](../../advanced/case_review/screenshots/basic-host_L3A_MOCK_045.png)
  (thêm `basic-host_L3A_MOCK_007.png`, `basic-host_L3A_MOCK_022.png` cùng thư mục).
