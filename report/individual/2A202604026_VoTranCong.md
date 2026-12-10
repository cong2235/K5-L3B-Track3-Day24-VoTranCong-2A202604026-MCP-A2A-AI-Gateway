# Báo cáo Day 24 · Track 3 · Võ Trần Công · 2A202604026

Fork: https://github.com/cong2235/K5-L3B-Track3-Day24-VoTranCong-2A202604026-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
