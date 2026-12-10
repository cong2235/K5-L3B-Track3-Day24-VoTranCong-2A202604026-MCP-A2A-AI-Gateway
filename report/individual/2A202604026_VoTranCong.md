# Báo cáo Day 24 · Track 3 · Võ Trần Công · 2A202604026

Fork: https://github.com/cong2235/K5-L3B-Track3-Day24-VoTranCong-2A202604026-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `3becf86`

Cơ sở: lần chạy `dev` (fault=0, server không lỗi) có `requests=597` cho 100 case (khoảng 6 lời gọi
mỗi case). Giả định mỗi lần gọi server (mỗi attempt) lỗi 503 độc lập với xác suất `p = fault`;
`ResilientGateway` thử tối đa 3 attempt (2 lần retry) cho mỗi request.

- `retries` kỳ vọng mỗi request = `p + p²` (retry sau lần lỗi thứ nhất và thứ hai).
- Một request chỉ thất bại hẳn khi cả 3 attempt lỗi: xác suất `p³`.
- `workflow.py` dùng `try_call` và vẫn chạy hết các agent, nên một request thất bại làm đúng một
  case rơi về `insufficient_evidence` (số case fallback xấp xỉ số request thất bại).

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm, nên không có gì để retry. |
| `fault=0.05` | ≈ 31 (khoảng 20–45) | 0 | 597 × (0,05 + 0,0025) ≈ 31. Xác suất thất bại hẳn: 597 × 0,05³ ≈ 0,07 request, nên gần như chắc chắn không có fallback. |
| `fault=0.2` | ≈ 143 (khoảng 110–180) | ≈ 5 (khoảng 2–9) | 597 × (0,2 + 0,04) ≈ 143. Thất bại hẳn: 597 × 0,2³ ≈ 4,8 request, mỗi request làm hỏng một case. |

`server_calls` dự đoán bằng `requests + retries` (+ 3 attempt cho mỗi request thất bại hẳn đã nằm
trong số retries), nên lớn hơn `requests` đúng bằng số retry.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

Đối chiếu (mỗi lần chạy 100 case, 597 requests ở `fault=0`):

| Điều kiện | `retries` dự đoán → đo | `fallback_cases` dự đoán → đo | Đúng/sai |
|---|---|---|---|
| `fault=0` | 0 → 0 | 0 → 0 | đúng |
| `fault=0.05` | ≈ 31 (20–45) → 43 | 0 → 0 | `retries` nằm trong khoảng nhưng cao hơn giá trị kỳ vọng 31 (một lần chạy, chưa lặp lại nên không tách được nhiễu ngẫu nhiên khỏi sai số mô hình) |
| `fault=0.2` | ≈ 143 (110–180) → 145 | ≈ 5 (2–9) → **0** | `retries` đúng; `fallback_cases` sai |

Dự đoán sai ở `fallback_cases` vì cơ chế, không phải vì số lần thất bại: số request thất bại hẳn
đo được là `failures = 4` (dự đoán 597 × 0,2³ ≈ 4,8), đúng như mô hình `p³`. Nhưng tôi giả định
mỗi request thất bại làm CLI ghi một fallback. Thực tế `workflow.py` dùng `try_call`, nên chính
agent hạ cấp case về `insufficient_evidence` (có `task_assigned`, `handoff` và
`verification_completed` với `decision_code=DOWNGRADED_...`) và CLI không bao giờ thấy
`GatewayError`. Cột `fallback_cases` trong `runs.csv` chỉ đếm fallback do CLI sinh ra, nên bằng 0
dù 4 case đã bị hạ cấp.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `e08638f6b857` | 597 | 597 | 0 | 0 | 0 |
| `fault=0.05` | `e08638f6b857` | 597 | 640 | 43 | 0 | 0 |
| `fault=0.2` | `e08638f6b857` | 594 | 739 | 145 | 4 | 0 |

Ghi chú: sau 3 lần chạy thí nghiệm tôi chỉ sửa định dạng `workflow.py` (xuống dòng, đổi tên biến `l` thành
`ln` cho `ruff`), nên lần chạy `final` có `workflow_sha` khác 3 dòng trên. Tôi đã so 100 output của hai
lần chạy `final` trước và sau khi sửa, bỏ phần `evidence_ref`: giống hệt nhau (0 case khác).

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? Với `fault=0.05`, 43 retry che hết lỗi: `failures=0`,
  không case nào bị hạ cấp (100/100 case có kết luận đầy đủ). Với `fault=0.2`, 145 retry vẫn để lọt
  `failures=4` request thất bại hẳn (4/594 = 0,67%; mô hình `p³ = 0,8%`), tức 4 case bị hạ cấp.
  Lỗi bắt đầu lọt qua giữa 0,05 và 0,2: ở 0,05 mô hình cho `597 × 0,05³ ≈ 0,07` request thất bại,
  ở 0,2 cho ≈ 4,8.
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? Mỗi retry là một
  lần gọi server nữa cho cùng một request, nên `server_calls = requests + retries` ở mọi điều
  kiện (597 + 43 = 640; 594 + 145 = 739). Chênh lệch là +7,2% ở `fault=0.05` và +24,4% ở
  `fault=0.2`. `cache_hits = 0` ở cả 3 điều kiện vì mỗi case chỉ gọi mỗi tool một lần, nên
  idempotency không giảm được lời gọi nào trong lần chạy này. Ở `fault=0.2`, `requests` giảm từ
  597 xuống 594 vì 3 trong 4 case bị hạ cấp thì bỏ qua bước policy.
- Case nào bị hạ cấp ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận? `L3A_MOCK_023`,
  `L3A_MOCK_039`, `L3A_MOCK_048` (`DOWNGRADED_SOURCE_UNREACHABLE`: một tool dữ liệu thất bại hẳn)
  và `L3A_MOCK_043` (`DOWNGRADED_POLICY_UNREACHABLE`: `get_policy` thất bại hẳn). Cả 4 trở thành
  `insufficient_evidence`, `needs_investigation`, confidence 0,2, hoàn 0 BRL. Lần chạy `final`
  không lỗi phân loại các case này là `refund_pending`, `late_delivery_seller`,
  `late_delivery_logistics` và `unavailable_order_paid`. Trong đó 043, 039 và 048 mất khoản
  hoàn (đúng ra phải hoàn tiền), nên hạ cấp ở `fault=0.2` an toàn (không bịa) nhưng làm khách
  không được hoàn tiền cho tới khi người xử lý lại.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả `day24 simulate` (giả lập offline, `calls` là số lần gọi server):

| Kịch bản | Naive | calls | Resilient | calls | retry | dedup |
|---|---|---|---|---|---|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 |
| `llm_primary_down` | CRASH | 1 | OK (provider phụ) | 1 | 0 | 0 |
| `llm_bad_json` | CRASH | 1 | OK (provider phụ) | 1 | 0 | 0 |
| `llm_all_down` | CRASH | 1 | FALLBACK (rule) | 1 | 0 | 0 |

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:
`server_503_twice`: naive crash ngay ở lần gọi `get_order` đầu tiên (1 lần gọi, `RuntimeError: 503
service unavailable`). Resilient cùng kịch bản hoàn thành sau 4 lần gọi (2 lần retry). Cơ chế sửa
là retry có giới hạn trong `ResilientGateway._call_with_retry`: lỗi 503 được phân loại là
transient (`TRANSIENT_MARKERS`), được thử lại tối đa 3 attempt với exponential backoff và jitter.
Ở `duplicate_calls`, naive gọi server 5 lần cho cùng request còn resilient chỉ gọi 2 lần (dedup 3)
nhờ khoá idempotency `(case_id, tool, args)`.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

`L3A_MOCK_007`. Lời khách: "I paid for order 17730abf... and never heard back. What happened?"
(không nói loại lỗi, không có số tiền).

- Agent và tool: order-agent gọi `get_order` và `get_order_items`; payment-agent gọi `get_payments`;
  shipment-agent gọi `get_shipment`; refund-agent gọi `get_refunds`. Cả 5 response đều
  `data.found=false` kèm `warnings: ["entity not found in source system"]`.
- `evidence_ref` trích dẫn (5 ref, theo thứ tự order, items, payments, shipment, refunds):
  `ev_MOCK_tDUT2L9K...`, `ev_MOCK_6v-yGBgj...`, `ev_MOCK_WBtE7UYW...`, `ev_MOCK__QdlZedT...`,
  `ev_MOCK_7OSPDIbT...`.
- Kết luận: `insufficient_evidence`, `needs_investigation`, confidence 0,4, hoàn 0 BRL, nguyên nhân
  `ORDER_NOT_FOUND`, hành động `ESCALATE_TO_MANUAL_REVIEW`.
- Vì sao không phải `unsupported_claim`: `unsupported_claim` cần evidence nói ngược lời khách (ví dụ
  giao đúng hạn trong khi khách nói trễ). Ở đây không có bản ghi nào để so sánh, nên không thể nói
  lời khách sai; chỉ có thể nói không kiểm chứng được. Có 9 case dạng này trong 100 case (007, 019,
  027, 028, 031, 036 và 3 case nữa).

### 3.2 Một case có `data_conflicts`

`L3A_MOCK_022`. Lời khách: "Order e6b23db7... arrived 11 days late. I want compensation."

- Agent và tool: order-agent (`get_order`, `get_order_items`), shipment-agent (`get_shipment`),
  policy-agent (`get_policy` topic `late_delivery` và `data_sources`).
- Dữ liệu: `order_delivered_customer_date` = 2017-05-17 nhưng `shipment.delivered_at` = 2017-05-18
  (lệch 1 ngày), hẹn giao 2017-05-12. Theo policy `data_sources`, hãng vận chuyển (shipment) được
  tin hơn bản ghi order, nên tôi chọn 2017-05-18: trễ 6 ngày lịch (nguồn order cho 5 ngày). Lời
  khách nói 11 ngày là phóng đại, nhưng đơn vẫn trễ theo cả hai nguồn.
- Responsibility: bàn giao 2017-05-04 11:36 sau `shipping_limit_date` muộn nhất 2017-04-26 21:01
  của cả 2 item, nên là lỗi seller (`late_delivery_seller`); 2 `seller_id` đều được liệt kê.
- Tiền: hoàn tổng `freight_value` = 19,21 + 13,44 = 32,65 BRL, một dòng, `entity_id` là order_id.
- `data_conflicts`: `field=delivered_at`, `sources=[order, shipment]`, `selected_source=shipment`,
  `resolution_code=SHIPMENT_TRACKING_AUTHORITATIVE`.
- Evidence (5 ref): order `ev_MOCK_a5aA7UzU...`, items `ev_MOCK_RGrWUkil...`, shipment
  `ev_MOCK_cYhX6zfZ...`, policy `late_delivery` `ev_MOCK__8I7LE7c...`, policy `data_sources`
  `ev_MOCK_67TqRaVE...`. Confidence 0,9.

### 3.3 Một case bạn làm sai hoặc không chắc

`L3A_MOCK_067`. Lời khách: "Where is the refund for canceled order 7a56ded9...?"

- Evidence: `get_order` cho `order_status=canceled`; `get_payments` cho 1 capture 167,49 BRL;
  `get_refunds` cho 1 refund `failed` (`failure_reason=issuer_declined`, 167,49 BRL);
  `get_shipment` cho một lô hàng `in_transit` đã bàn giao 2018-01-29, tức là đơn bị huỷ nhưng hàng
  vẫn đang đi. Tôi kết luận `refund_failed`, hoàn lại 167,49 BRL, confidence 0,95, và không
  trích ref của shipment.
- Chỗ không chắc: (1) shipment `in_transit` cho một đơn huỷ là tín hiệu bất thường mà
  workflow bỏ qua: hàng có thể vẫn tới tay khách, nhưng policy `refund` chỉ nói hoàn toàn bộ số đã
  capture nên tôi giữ nguyên số tiền; (2) mức 0,95 có thể quá cao vì có tín hiệu mâu thuẫn mà tôi
  không xử lý; (3) các lựa chọn không có đáp án trong repo: `party_type=payment_provider` (lý do lỗi là
  issuer từ chối), `party_id=null`, `entity_id` là `refund_id`. Nếu `entity_id` đúng phải là
  order_id hay payment_reference thì dòng tiền này mất điểm semantic.
- Sẽ sửa: thêm hành động `RECALL_SHIPMENT` hoặc đưa vào `needs_investigation` khi đơn huỷ nhưng
  shipment chưa `delivered`, và hạ confidence xuống khoảng 0,7. Cả 3 case canceled có shipment
  (040, 056, 067) có cùng tín hiệu này.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Refund, trừ trùng, thu thừa và xung đột nguồn là dữ liệu sinh, nên 11 loại vấn đề chia gần đều (9–10 case mỗi loại trong 100 case), không phản ánh tần suất thật. Luật của tôi khớp tốt với dữ liệu sạch này mà chưa được thử trên dữ liệu bẩn của sàn thật (ví dụ refund `completed`, refund quá SLA: 0/100 case có). |
| Lời khiếu nại sinh từ mẫu câu | Chỉ có 18 mẫu câu tiếng Anh, thường mơ hồ ("Something is wrong with the payment"). Vì vậy tôi chỉ dùng lời khách làm gợi ý thứ tự kiểm tra và luôn quyết định bằng evidence. Cách này chưa được thử với tin nhắn thật, đa ngôn ngữ, hay khách cố tình nói sai; không dùng LLM nên cũng chưa kiểm khả năng đọc câu tự do. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 là độc lập theo từng lần gọi, nên mô hình `p³` cho `failures` khá khớp (4 đo được so với 4,8 dự đoán ở `fault=0.2`). Lỗi thật thường tương quan (cả dịch vụ sập cùng lúc), khi đó retry 3 lần liên tiếp sẽ cùng thất bại và số case hạ cấp sẽ cao hơn nhiều. Mỗi mức `fault` chỉ chạy một lần nên chênh lệch 43 so với 31 retry ở `fault=0.05` chưa phân biệt được nhiễu và sai số mô hình. |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không có đáp án, nên "đúng" chỉ dựa trên việc kết quả khớp policy và các case xem tay (phân bố 9–10 case mỗi loại là tín hiệu gián tiếp). Mã `cause_code`, `reason_code`, `entity_id` và `party_type` do tôi tự đặt vì repo không có danh sách chuẩn, nên có thể mất điểm semantic mà tôi không thấy trước. Điểm scorer cũng không đo hậu quả thật với khách (ví dụ case 067). |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **AI:** Claude Code (mô hình Claude Sonnet 5.5) hỗ trợ đọc repo, thăm dò dữ liệu qua MCP, viết bản
  đầu `workflow.py`, soạn dự đoán thí nghiệm ở mục 0 và soạn `ARCHITECTURE.md` cùng báo cáo này. Tôi
  chịu trách nhiệm đọc lại và giải thích được code, số liệu và quyết định.
- **Tài liệu đã đọc:** README, CHECKPOINTS, RULES, RUBRIC, SUBMISSION, `docs/GUIDE.md`,
  `docs/mock-server.md`, `docs/resilience.md`, `contracts/`.
- **Người trao đổi:** không có.

## 6. Bonus (nếu làm)

Cả hai bài nằm trong [advanced/](../../advanced/README.md) (cách chạy ở README đó). Chạy test:
`pytest advanced/tests -q` cho kết quả 19 passed (10 test MCP Apps, 9 test AG-UI).

**Bài 1 · MCP Apps (`advanced/case_review/`).** Server `case-review` (đọc `outputs/` và `traces/`,
không gọi Evidence Gateway) có `review_case` (gắn `ui://case-review/review.html`), `flag_case`
(`visibility=["app"]`, ghi `review/flags.jsonl`, idempotent theo `(case_id, reason_code)`), `list_cases`
và `list_flagged`. `review_case` đánh dấu `UNLINKED` cho ref không có `tool_result_consumed` trong chính case đó.
Test in-process bằng `mcp.Client(server)`: metadata UI, MIME `text/html;profile=mcp-app`, phát hiện ref
không liên kết, từ chối `../secrets`, flag idempotent và không sửa `outputs/`.
Demo trong host chính thức `examples/basic-host` của repo ext-apps (clone `modelcontextprotocol/ext-apps`,
`npm install`, chạy `SERVERS='["http://localhost:8002/mcp"]'` với server `case-review` ở `--transport http`; host
chạy trong trình duyệt nên server có thêm CORS cho `http://localhost:8080`). Tôi duyệt 3 case rồi đánh dấu 1 case:
`L3A_MOCK_022` (có `data_conflicts`), `L3A_MOCK_007` (`insufficient_evidence`), `L3A_MOCK_067` (không chắc).
Cả 3 giao diện hiển thị trong host, bấm "Flag case" trên 067 lần 1 báo `flagged`, lần 2 báo `already flagged`, và
`review/flags.jsonl` chỉ có đúng 1 dòng (`L3A_MOCK_067`, `NEEDS_SECOND_LOOK`).
Ảnh: ![022](../../advanced/screenshots/basic-host-review-L3A_MOCK_022.png)
![007](../../advanced/screenshots/basic-host-review-L3A_MOCK_007.png)
![067 sau khi flag](../../advanced/screenshots/basic-host-flag-L3A_MOCK_067.png)
Tôi điều khiển trình duyệt (Edge headless) bằng giao thức DevTools để nhập input, bấm "Call Tool" và bấm
"Flag case" trong iframe lồng nhau; ngoài ra có host mini tự viết `advanced/case_review/host_demo.py` để chạy nhanh
không cần Node (ảnh `mcp-app-*.png`). Chưa thử trên host khác (ví dụ ứng dụng chat AI có hỗ trợ MCP Apps).

**Bài 2 · AG-UI (`advanced/agui/`).** `ObservingGateway` và `ObservingTrace` bọc gateway và trace writer, không sửa
`solve_case`. 9 test: thứ tự event (RUN_STARTED đầu, đúng một RUN_FINISHED hoặc RUN_ERROR ở cuối, mỗi
`toolCallId` đủ START/ARGS/END/RESULT, TEXT_MESSAGE cùng `messageId`, STEP khớp cặp); áp tuần tự `STATE_SNAPSHOT`
và mọi `STATE_DELTA` cho `status="done"`, `output.case_id` đúng và timeline đủ 5 loại event bắt buộc; câu hỏi
tiếp theo cùng `threadId` được trả lời từ output (không gọi MCP thêm); solver ném `NotImplementedError` thì
kết thúc bằng `RUN_ERROR`; đóng stream thì task điều tra bị cancel; retry hiện ra trong kết quả tool call.
Demo với mock-server `--fault-rate 0.2` (đề gợi ý 0,05; tôi dùng mức cao hơn để retry hiện rõ: UI hiện `retried ×1` ở 2 tool call, stats `retries 2`, vẫn `done`):
![retry](../../advanced/screenshots/agui-retry-fault0.2.png)
![timeline](../../advanced/screenshots/agui-timeline-chat.png)
Điều tôi chưa kiểm: chỉ thử trên Edge headless, chat là luật (không LLM) nên chỉ hiểu một số từ khoá.
