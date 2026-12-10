# Architecture Record · Day 24 · Track 3

Mô tả thiết kế của `src/student_agent/workflow.py` (hàm `solve_case`). Không có LLM trong bài này: toàn bộ suy luận là luật xác định.

## 1. System overview

```text
inputs/<case_id>.json
        │
   Coordinator (solve_case)  ── đọc lời khách → gợi ý (payment | delivery | refund | other)
        │ task_assigned
        ├─▶ order-agent    get_order, get_order_items ─┐
        ├─▶ payment-agent  get_payments                │ handoff
        ├─▶ shipment-agent get_shipment                │ (decision_code)
        ├─▶ refund-agent   get_refunds                ─┘
        │
   decide()  ── luật nghiệp vụ trên evidence → Decision (issue, tiền, bên chịu trách nhiệm)
        │ task_assigned
        ├─▶ policy-agent   get_policy(topic)  ── topic theo loại vấn đề (+ data_sources khi lệch nguồn)
        │
   Verifier (không gọi tool) ── PASS hoặc hạ cấp → output + verification_completed
        ▼
outputs/<case_id>.json, traces/trace.jsonl (CLI ghi thêm case_received, case_finalized)
```

Mọi lời gọi đi qua `ResilientGateway` (idempotency, retry, timeout) tới MCP Evidence Gateway. Bốn agent dữ liệu luôn chạy cho mọi case (kể cả khi đơn không tồn tại) để có đủ evidence "vắng mặt" làm bằng chứng. Lời khách không bao giờ là nguồn sự thật: nó chỉ quyết định thứ tự kiểm tra (thanh toán trước hay giao hàng trước) khi dữ liệu cho phép cả hai.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (lời khách, `referenced_order_ids`, `received_at`) | Chọn `order_id`, giao việc theo thứ tự, gọi `decide()`, ghép output | `task_assigned` cho từng agent; output cuối. Không gọi tool |
| Order/item (`order-agent`) | `order_id` | `get_order`, `get_order_items`: đơn có tồn tại không, trạng thái, item, seller, tiền hàng, phí ship, `shipping_limit_date` | `ORDER_FOUND` hoặc `ORDER_NOT_FOUND` |
| Payment (`payment-agent`) | `order_id` | `get_payments`: các lần capture, tổng đã trả | `PAYMENTS_<n>` hoặc `PAYMENTS_UNAVAILABLE` |
| Shipment (`shipment-agent`) | `order_id` | `get_shipment`: ngày bàn giao, ngày giao, hãng vận chuyển | `SHIPMENT_FOUND` / `SHIPMENT_NOT_FOUND` / `SHIPMENT_UNAVAILABLE` |
| Refund (`refund-agent`) | `order_id` | `get_refunds`: trạng thái, hạn xử lý, lý do lỗi | `REFUNDS_<n>` hoặc `REFUNDS_UNAVAILABLE` |
| Policy (`policy-agent`) | loại vấn đề đã chọn | `get_policy(topic)`: `refund`, `late_delivery`, `refund_sla`, `payments`, thêm `data_sources` khi có xung đột | `policy_decided` (`APPLY_<TOPIC>`), `POLICY_READ` |
| Verifier | output nháp + tập evidence đã nhận | Kiểm bất biến (mục 6); không gọi tool | `verification_completed` (`PASS` hoặc `DOWNGRADED_<lý do>`) |

Quyền gọi tool được thi hành trong code: `ALLOWED_TOOLS` ánh xạ từng agent sang đúng các tool của nó, và `Case.fetch` ném `PermissionError` nếu agent gọi tool ngoài danh sách. Không agent nào gọi `get_seller`, `get_customer`, `get_product` vì output không cần dữ liệu đó (`seller_id` có sẵn trong item).

## 3. Giao tiếp giữa các agent

- **Envelope:** mọi sự kiện trace có `case_id` (khoá tương quan), `actor`, `target`, `decision_code`, `evidence_refs`. Coordinator giao việc bằng `task_assigned` (`target` là agent, `decision_code` là việc: `LOOKUP_ORDER`, `CHECK_PAYMENTS`, `CHECK_SHIPMENT`, `CHECK_REFUNDS`, `READ_POLICY`). Agent trả kết quả bằng `handoff` về `coordinator` kèm `decision_code` và các ref đã dùng. Dữ liệu agent trả về coordinator là dict Python trong bộ nhớ (cùng tiến trình), không phải message qua mạng.
- **Điều kiện handoff:** agent handoff sau khi các tool của nó trả về (kể cả `found=false`) hoặc đã hết retry (`*_UNAVAILABLE`). Coordinator chỉ chuyển sang suy luận khi cả 4 agent dữ liệu đã handoff.
- **Timeout và vòng lặp:** timeout theo từng lời gọi do `ResilientGateway` giữ (`call_timeout` 60 s, tối đa 3 attempt). Luồng là tuyến tính, mỗi agent chạy đúng một lần cho mỗi case, không có agent gọi lại agent khác nên không có vòng lặp.
- **Trace:** chỉ ghi sự kiện và decision code quan sát được; không ghi suy luận nội bộ hay dữ liệu cá nhân.

## 4. Evidence lifecycle

1. `Case.fetch` gọi `gateway.try_call(tool, case_id=..., **args)`. Gateway kiểm response theo `mcp-evidence-response-v1`; response sai contract thì thành lỗi, không bao giờ vào suy luận.
2. Evidence thành công được lưu trong `Case.evidence[key]` (key là tên tool, hoặc `policy:<topic>`), và agent ghi ngay `tool_result_consumed` với đúng `evidence_ref`.
3. Output chỉ trích các ref hỗ trợ kết luận: mỗi loại vấn đề có danh sách `ref_keys` (ví dụ giao trễ dùng order, items, shipment, policy; hoàn tiền dùng order, payments, refunds, policy). Ref của policy được thêm theo topic đã đọc.
4. Evidence không dùng chéo case: `case_id` nằm trong khoá idempotency và `Case` được tạo mới cho mỗi case. `found=false` vẫn là evidence: case `insufficient_evidence` trích cả 5 ref "vắng mặt".

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 (lỗi tiêm: `503 service unavailable, try again`) | Có: tối đa 3 attempt, exponential backoff + jitter, `call_timeout` 60 s (`resilience.py`) | Hết retry: `try_call` trả `ToolOutcome(ok=False)`; `Case.errors` ghi lại; `degrade()` trả `insufficient_evidence` (confidence 0,2, hoàn 0 BRL) giữ các ref đã nhận | `verification_completed`, `DOWNGRADED_SOURCE_UNREACHABLE` hoặc `DOWNGRADED_POLICY_UNREACHABLE` |
| Not found (`found=false`) | Không (là evidence hợp lệ) | `insufficient_evidence`, confidence 0,4, hoàn 0 BRL, trích ref vắng mặt | `handoff` `ORDER_NOT_FOUND`, `verification_completed` `PASS` |
| Lỗi `not_found` / `invalid_request` ở tầng gateway (ngoài phạm vi case) | Không: cache âm theo idempotency key | `degrade()` như trên | `DOWNGRADED_SOURCE_UNREACHABLE` |
| Response sai evidence contract | Không | `degrade()`; không dùng dữ liệu đó | `DOWNGRADED_SOURCE_UNREACHABLE` |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: bài không dùng LLM | Không có | Không có |
| Source conflict (`order.delivered_at` khác `shipment.delivered_at`) | Không | Theo policy `data_sources`: chọn shipment; ghi `data_conflicts` với `selected_source="shipment"`, `resolution_code="SHIPMENT_TRACKING_AUTHORITATIVE"`; đọc thêm topic `data_sources` để trích ref | `policy_decided` `APPLY_DATA_SOURCES` |
| Invalid specialist result (agent trả dữ liệu thiếu hoặc `None`) | Không | `degrade()` nếu nguồn không tới được; nếu kết quả có nhưng vô lý, verifier hạ cấp xuống `needs_investigation` | `DOWNGRADED_<lý do>` |
| Refund `pending` quá hạn SLA hoặc trạng thái refund lạ | Không | `needs_investigation` (confidence 0,6 hoặc `insufficient_evidence` 0,3), hành động `ESCALATE_TO_MANUAL_REVIEW` | `verification_completed` |

Hạn chế đã biết: `fallback_cases` trong `results/runs.csv` chỉ đếm fallback do CLI sinh ra. Vì `solve_case` dùng `try_call` nên mọi case hạ cấp trong workflow có `fallback_cases=0`; số case hạ cấp thể hiện ở `failures` (request thất bại hẳn) và ở trace (`DOWNGRADED_*`).

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`). Retry có giới hạn và idempotent; dữ liệu thiếu không bao giờ được thay bằng dữ liệu phỏng đoán.

## 6. Verification invariants

Verifier chạy trước khi chốt, không gọi tool. Mỗi bất biến sai thì hạ cấp kết luận (`case_status=needs_investigation`, confidence ≤ 0,3, hành động `ESCALATE_TO_MANUAL_REVIEW`); với lỗi tiền thì xoá luôn khoản hoàn. Không sửa số cho "đẹp".

| Bất biến | Mã khi sai |
| --- | --- |
| Tổng `refund_lines[].amount_brl` bằng `recommended_refund_brl` (làm tròn 2 chữ số) | `REFUND_TOTAL_MISMATCH` |
| `no_action` thì không có tiền hoàn | `NO_ACTION_WITH_REFUND` |
| `action_required` thì có ít nhất một hành động | `ACTION_REQUIRED_WITHOUT_ACTION` |
| Mọi `evidence_ref` trong output nằm trong tập evidence đã nhận trong chính case này (ownership, không chéo case) | `UNKNOWN_EVIDENCE_REF` |
| Confidence trong [0, 1] | `CONFIDENCE_OUT_OF_RANGE` |
| `insufficient_evidence` thì confidence ≤ 0,5 và không hoàn tiền | `INSUFFICIENT_BUT_CONFIDENT` |
| `affected_entities.order_ids` đúng đơn được tham chiếu trong case (entity scope) | `ENTITY_OUT_OF_SCOPE` |

Schema được kiểm riêng bằng `day24 validate`. Liên kết claim và evidence được bảo đảm bởi `ref_keys` theo loại vấn đề và bởi sự kiện `tool_result_consumed` cho mỗi ref.

Xung đột nguồn dữ liệu: ngày giao có hai nguồn (order, shipment). `_late_check` so sánh theo ngày lịch, dùng shipment (policy `data_sources`), và ghi vào `data_conflicts` mỗi khi hai ngày khác nhau, kể cả khi kết luận không đổi.

## 7. Reproducibility

- Python 3.14.4 (yêu cầu ≥ 3.11), cài bằng `pip install -e ".[dev]"`; phụ thuộc theo `pyproject.toml`. Không dùng LLM, nên không có model/prompt/seed. Nguồn ngẫu nhiên duy nhất là jitter của backoff trong `resilience.py`.
- Chạy tuần tự từng case, từng agent (không đặt giới hạn song song riêng). 100 case mất khoảng 5–20 giây ở `fault=0`, khoảng 1,5 phút ở `--fault-rate 0.2`.
- Lệnh: `day24 mock-server [--fault-rate F]` (terminal riêng), `day24 run --note "..."`, `day24 validate`, `day24 package`, `day24 verify --mssv 2A202604026`.
- `MCP_API_KEY` nằm trong `.env`, không commit.
