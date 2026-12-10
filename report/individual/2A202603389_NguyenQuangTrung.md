# Báo cáo Day 24 · Track 3 · Nguyen Quang Trung · 2A202603389

Fork: https://github.com/quangtrung0812/K5-L3A-Track3-Day24-NguyenQuangTrung-2A202603389-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit sau khi commit Mục 0>

*(Cơ sở tính toán: ở trạng thái code hiện tại, 100 case thực hiện khoảng `N = 352` lời gọi MCP logic — trung bình ~3,52 request/case — với `RetryPolicy(max_attempts=3)`, tức 1 lần thử gốc và tối đa 2 lần retry cho lỗi `503 service unavailable`.)*

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Server không tiêm lỗi (`F = 0`), mọi request thành công ngay ở lần thử đầu tiên nên không có retry (`server_calls = requests = 352`) và không có case nào bị fallback. |
| `fault=0.05` | `15–22` (kỳ vọng `~19`) | `0` (tối đa `1`) | Số retry kỳ vọng mỗi request là `F + F² = 0,0525`, trên 352 request cho `352 × 0,0525 ≈ 18,5` retry. Xác suất một request lỗi cả 3 lần liên tiếp là `F³ = 0,05³ = 0,000125`, kỳ vọng `352 × 0,000125 ≈ 0,044` lỗi cuối nên retry gần như che hoàn toàn lỗi. |
| `fault=0.2` | `75–95` (kỳ vọng `~84`) | `2–4` (kỳ vọng `~3`) | Số retry kỳ vọng khi chưa cắt sớm là `352 × (0,2 + 0,2²) = 84,5`. Xác suất một request lỗi cả 3 lần tăng lên `0,2³ = 0,008` (gấp 64 lần so với `fault=0.05`), cho kỳ vọng `352 × 0,008 ≈ 2,82` request chạm `GatewayError(transient)` → khoảng 2–4 case rơi vào fallback `insufficient_evidence` (và nếu case lỗi sớm ở `get_order`, tổng `requests` có thể giảm nhẹ dưới 352). |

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
