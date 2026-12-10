# Báo cáo Day 24 · Track 3 · Nguyen Quang Trung · 2A202603389

Fork: https://github.com/quangtrung0812/K5-L3A-Track3-Day24-NguyenQuangTrung-2A202603389-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `cb316a7` (`2026-12-10T11:40:59+07:00` / `04:40:59Z`, commit trước lần chạy `fault=0` đầu tiên lúc `05:20:40Z` trong `results/runs.csv`).

*(Cơ sở tính toán: ở trạng thái code hiện tại, 100 case thực hiện khoảng `N = 352` lời gọi MCP logic — trung bình ~3,52 request/case — với `RetryPolicy(max_attempts=3)`, tức 1 lần thử gốc và tối đa 2 lần retry cho lỗi `503 service unavailable`.)*

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Server không tiêm lỗi (`F = 0`), mọi request thành công ngay ở lần thử đầu tiên nên không có retry (`server_calls = requests = 352`) và không có case nào bị fallback. |
| `fault=0.05` | `15–22` (kỳ vọng `~19`) | `0` (tối đa `1`) | Số retry kỳ vọng mỗi request là `F + F² = 0,0525`, trên 352 request cho `352 × 0,0525 ≈ 18,5` retry. Xác suất một request lỗi cả 3 lần liên tiếp là `F³ = 0,05³ = 0,000125`, kỳ vọng `352 × 0,000125 ≈ 0,044` lỗi cuối nên retry gần như che hoàn toàn lỗi. |
| `fault=0.2` | `75–95` (kỳ vọng `~84`) | `2–4` (kỳ vọng `~3`) | Số retry kỳ vọng khi chưa cắt sớm là `352 × (0,2 + 0,2²) = 84,5`. Xác suất một request lỗi cả 3 lần tăng lên `0,2³ = 0,008` (gấp 64 lần so với `fault=0.05`), cho kỳ vọng `352 × 0,008 ≈ 2,82` request chạm `GatewayError(transient)` → khoảng 2–4 case rơi vào fallback `insufficient_evidence` (và nếu case lỗi sớm ở `get_order`, tổng `requests` có thể giảm nhẹ dưới 352). |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

Cả 3 điều kiện đều nằm gọn trong khoảng dự đoán:
- Ở `fault=0`: đo `retries = 0`, `fallback_cases = 0` — khớp chính xác dự đoán (`0` và `0`).
- Ở `fault=0.05`: đo `retries = 16` (thấp hơn kỳ vọng điểm `18,5` là `2,5` retry, vẫn nằm trong khoảng `15–22`), `fallback_cases = 0` (khớp dự đoán `0`). Sai lệch nhỏ `16` so với `18,5` là biến động mẫu ngẫu nhiên của phân phối nhị thức trên `352` phép thử (độ lệch chuẩn xấp xỉ $\sqrt{352 \times 0{,}05 \times 0{,}95} \approx 4{,}1$).
- Ở `fault=0.2`: đo `retries = 80` (thấp hơn kỳ vọng điểm `84,5` là `4,5` retry, nằm trong khoảng `75–95`) và `fallback_cases = 2` (thấp hơn kỳ vọng điểm `2,82` là `0,82` case, nằm trong khoảng `2–4`). Ngoài biến động mẫu ngẫu nhiên, nguyên nhân cơ chế khiến `retries` thấp hơn `84,5` là vì 2 case bị fallback dừng sớm (`L3A_MOCK_050` lỗi ở `get_order` bỏ qua 2 request sau; `L3A_MOCK_078` lỗi ở `get_payments` bỏ qua 1 request sau), làm tổng `requests` giảm từ `352` (ở `fault=0`) xuống `349` (ở `fault=0.2`), kéo theo số cơ hội phát sinh retry giảm tương ứng.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `workflow_sha`, `requests`, `server_calls`, `retries`, `failures`, `fallback_cases`):

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `b9fee175925e` | 352 | 352 | 0 | 0 | 0 |
| `fault=0.05` | `b9fee175925e` | 352 | 368 | 16 | 0 | 0 |
| `fault=0.2` | `b9fee175925e` | 349 | 429 | 80 | 2 | 2 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Với `max_attempts=3`, retry che được toàn bộ lỗi ở điều kiện `fault=0.05` (`retries = 16`, `failures = 0`, `fallback_cases = 0` trên 100 case, so với `retries = 0`, `fallback_cases = 0` ở `fault=0`). Khi tăng lên `fault=0.2`, xác suất hỏng cả 3 lần thử liên tiếp đạt `0,2³ = 0,8%` mỗi request nên bắt đầu xuất hiện fallback (`failures = 2`, `fallback_cases = 2` trên 100 case, mặc dù `retries = 80` vẫn cứu thành công phần lớn lỗi 503).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Vì mỗi lần retry do lỗi 503 phát sinh thêm 1 lượt gọi HTTP tới `mock-server` nhưng vẫn thuộc cùng 1 request logic (`server_calls = requests + retries - cache_hits - inflight_joins`, và ở đây `cache_hits = 0`, `inflight_joins = 0`). Cụ thể:
  - Ở `fault=0`: `server_calls = 352` bằng `requests = 352` (chênh lệch `0`, tỉ lệ `1,00×`).
  - Ở `fault=0.05`: `server_calls = 368` lớn hơn `requests = 352` đúng `16` lượt (bằng `retries = 16`, tăng `+4,55%`).
  - Ở `fault=0.2`: `server_calls = 429` lớn hơn `requests = 349` đúng `80` lượt (bằng `retries = 80`, tăng `+22,92%`).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Có 2 case bị fallback ở điều kiện `fault=0.2`:
  1. `L3A_MOCK_050` (khiếu nại giao trễ > 1 tuần, thực chất ở `fault=0` kết luận là `unsupported_claim` / `no_action`, `confidence = 0.95`, 3 `evidence_ref`): lời gọi `get_order` dính 503 cả 3 lần → chuyển thành `insufficient_evidence` / `needs_investigation`, `confidence = 0.2`, `evidence_refs = []`, `cause_code = TOOL_TRANSIENT`.
  2. `L3A_MOCK_078` (khiếu nại hàng hết nhưng vẫn bị trừ tiền, ở `fault=0` kết luận là `unavailable_order_paid` / `action_required`, `confidence = 0.95`, hoàn đủ tiền đơn hàng): lời gọi `get_payments` dính 503 cả 3 lần → chuyển thành `insufficient_evidence` / `needs_investigation`, `confidence = 0.2`, `recommended_refund_brl = 0`, `evidence_refs = []`.
  - Ảnh hưởng: cả 2 case giữ cho 98 case còn lại chạy trọn vẹn mà không crash cả tiến trình, nhưng do mất bằng chứng bắt buộc và trả về `insufficient_evidence` (0 BRL, thiếu event `handoff`), nếu nộp trực tiếp `outputs/` của lần chạy `fault=0.2` thì 2 case này sẽ mất điểm hoàn toàn ở scorer; do đó bắt buộc chạy lại bản `final` với `fault=0` trước khi đóng gói.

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

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:
- **Kịch bản `server_503_twice` (naive CRASH):** Bản naive gọi thẳng MCP server không bắt lỗi nên `CRASH` ngay tại lần gọi thứ 1 khi gặp `503 service unavailable`. Trong `resilience.py`, hàm `classify()` nhận diện từ khóa `"503"` / `"unavailable"` trong `TRANSIENT_MARKERS` → gán `ErrorKind.TRANSIENT`, và `_call_with_retry()` thực hiện retry có giới hạn (`max_attempts=3`) với exponential backoff + jitter (`RetryPolicy.delay()`), giúp kịch bản vượt qua 2 lỗi liên tiếp và trả kết quả `OK` với `4` lần gọi (`2` retry).
- **Kịch bản `duplicate_calls` (naive gọi trùng):** Bản naive gọi lên server `5` lần cho các truy vấn lặp lại. Trong `resilience.py`, `idempotency_key(case_id, tool_name, arguments)` băm SHA-256 theo `(case_id, tool, args)` kết hợp cache kết quả `self._results` và gộp lời gọi đồng thời `self._inflight`, cắt giảm từ `5` lượt gọi server xuống còn `2` lượt (`dedup = 3`, giảm `60%` tải gọi server).

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence` — `L3A_MOCK_007`

- **Lời khách nói:** `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Luồng agent & tool:** `coordinator` giao `LOOKUP_ORDER` cho `order-agent` → `order-agent` gọi `get_order(case_id="L3A_MOCK_007", order_id="17730abfa8d9d28e57620c6e99043790")`. Server trả dữ liệu `{"order_id": "17730abfa8d9d28e57620c6e99043790", "found": false}` kèm `warnings: ["entity not found in source system"]`. `order-agent` ghi `tool_result_consumed` và handoff `ORDER_NOT_FOUND`; không gọi thừa các tool miền khác. `verifier` kiểm 7 bất biến và emit `verification_completed (PASS)`.
- **Evidence ref (lần chạy `final`):** `ev_MOCK_Adupcfy_sMol0PZTf6_Nek-sRgOW2rX7` (`domain = order`, bằng chứng của sự vắng mặt).
- **Kết luận & confidence:** `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.25`, `recommended_refund_brl = 0.0`, `responsible_parties = [unknown]`, `resolution_actions = ["REQUEST_CUSTOMER_ORDER_DETAILS", "ESCALATE_TO_MANUAL_REVIEW"]`.
- **Vì sao:** Đơn không tồn tại trong hệ thống nguồn, nên không có cơ sở xác nhận việc thanh toán hay hoàn tiền (khác với `unsupported_claim` vốn cần bằng chứng mâu thuẫn trực tiếp với lời khách).

### 3.2 Một case có `data_conflicts` — `L3A_MOCK_021`

- **Lời khách nói:** `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Luồng agent & tool:**
  1. `order-agent` gọi `get_order` → `order_status = delivered`, `order_estimated_delivery_date = 2017-12-18 00:00:00`, `order_delivered_carrier_date = 2017-11-29 18:59:01`, `order_delivered_customer_date = 2018-01-08 17:35:24`.
  2. `shipment-agent` gọi `get_shipment` → `shipment_id = shp_e7b02ba14ca27a5b`, `carrier_id = carrier_loggi`, `handed_to_carrier_at = 2017-11-29 18:59:01`, `delivered_at = 2018-01-09 19:35:24`.
  3. Coordinator phát hiện xung đột `delivered_at` giữa `order` (`2018-01-08 17:35:24`) và `shipment` (`2018-01-09 19:35:24`) → giao `policy-agent` gọi `get_policy(topic="data_sources")` → chính sách xác nhận `shipment` (carrier tracking) có thẩm quyền cao hơn bản ghi `order` → ghi `data_conflicts` với `selected_source = "shipment"`, `resolution_code = "AUTHORITATIVE_CARRIER_TRACKING"`.
  4. Dùng `delivered_at = 2018-01-09` (trễ 22 ngày lịch so với `2017-12-18`) → `order-agent` gọi `get_order_items` (`freight_value = 14.10 BRL`, `shipping_limit_date` sau `2017-11-29 18:59:01`, seller bàn giao đúng hạn) → `policy-agent` gọi `get_policy(topic="late_delivery")` → `verifier` xác nhận `PASS`.
- **Evidence refs (5 ref đã ghi `tool_result_consumed` trong lần chạy `final`):**
  `ev_MOCK_N2-Eh_V1qWNiMU142BHOfFPqxylkyMMr` (`get_order`), `ev_MOCK_HswvQTV9J0SWdOgZl98JpcGeYNnKG-6S` (`get_order_items`), `ev_MOCK_z3KP5McVjYdt0iTXxgsB-BKr6NSp822n` (`get_shipment`), `ev_MOCK_H_RVBk-gntDZSkOPsSQ8ty80tMDW-n13` (`get_policy: late_delivery`), `ev_MOCK_ZPSBWNJGZiwt-G5tN1F-zZyVaORRlVVt` (`get_policy: data_sources`).
- **Kết luận & confidence:** `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `confidence = 0.95`, `recommended_refund_brl = 14.1` (`entity_id = be8e82214fcaada34c6b645f54e20737`), `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`.

### 3.3 Một case dễ làm sai / không chắc — `L3A_MOCK_046`

- **Lời khách nói:** `"Order fe0f1672afc3d22359c77f44d5c1e5b1 arrived 18 days late. I want compensation."`
- **Vì sao dễ sai hoặc không chắc:** Case này hội tụ 3 bẫy cùng lúc:
  1. **Bẫy mốc giờ bàn giao cùng ngày:** `shipping_limit_date = 2018-03-19 04:27:59`, còn `handed_to_carrier_at = 2018-03-19 16:54:30` (cùng ngày `2018-03-19` nhưng trễ hơn `12 giờ 26 phút`). Ở thiết kế ban đầu trước khi làm rõ tài liệu, nếu áp nhầm quy tắc "so ngày lịch" (vốn chỉ dùng cho `delivered_at` vs `estimated_delivery_date`) vào mốc bàn giao, hệ thống sẽ gán nhầm thành `late_delivery_logistics` thay vì `late_delivery_seller`.
  2. **Bẫy xung đột nguồn:** `order.order_delivered_customer_date = 2018-04-17 00:18:26` lệch với `shipment.delivered_at = 2018-04-18 05:18:26`, bắt buộc phải tra `get_policy(topic="data_sources")` và ghi `data_conflicts`.
  3. **Bẫy lời khai phóng đại:** Khách nói trễ 18 ngày, nhưng theo carrier tracking (`2018-04-18` so với `2018-04-05`) chỉ trễ 13 ngày lịch.
- **Luồng agent, evidence & cách sửa:**
  - `order-agent` (`get_order`, `get_order_items`), `shipment-agent` (`get_shipment`), `policy-agent` (`get_policy: data_sources` và `get_policy: late_delivery`), `verifier` (`PASS`).
  - Evidence refs (lần chạy `final`): `ev_MOCK_c2qNQHOuZpWTI5PllX1q_65QC28os5pX` (`get_order`), `ev_MOCK_PSZnW2ygc60kLouxsgvOFcPGngw1AU3v` (`get_order_items`), `ev_MOCK_5jdGCIgH8N67IWWS23CQsHWCVPnqdZt5` (`get_shipment`), `ev_MOCK_Ec_2WyerEIHxafp4U1tlMn1i87Ik52at` (`get_policy: late_delivery`), `ev_MOCK_KGjCP7qg5yjOt6vGgYRJJggwdd__R268` (`get_policy: data_sources`).
  - Cách sửa đã áp dụng trong `workflow.py`: tách rõ 2 phép so sánh — dùng `.date()` cho kiểm tra giao trễ tới khách (`delivered_dt.date() > estimated_dt.date()`), và dùng đầy đủ `datetime` ngày + giờ cho kiểm tra bàn giao của seller (`handed_dt > limit_dt`).
- **Kết luận & confidence:** `primary_issue = "late_delivery_seller"`, `case_status = "action_required"`, `confidence = 0.95`, `recommended_refund_brl = 18.23` (`entity_id = fe0f1672afc3d22359c77f44d5c1e5b1`), `responsible_parties = [{"party_type": "seller", "party_id": "128639473a139ac0f3e5f5ade55873a5"}]`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của hệ thống:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Phân bố 11 nhóm vấn đề đều nhau (9–10 case/nhóm) và cấu trúc trường thanh toán/hoàn tiền sạch; các luật cứng và ngưỡng `MONEY_TOLERANCE = 0.02 BRL` đạt độ chính xác rất cao trên bộ mô phỏng nhưng không suy rộng trực tiếp sang dữ liệu sản xuất có nhiều ngoại lệ (hoàn tiền một phần, phí đổi trả, khuyến mãi phức tạp). |
| Lời khiếu nại sinh từ mẫu câu | 100 case chỉ gồm 18 mẫu câu tiếng Anh rõ ràng, mỗi case có sẵn đúng 1 `referenced_order_ids`, nên bộ phân loại gợi ý bằng regex (`classify_complaint`) hoạt động hoàn hảo; trên tin nhắn thật nhiều ngôn ngữ, sai chính tả hoặc thiếu mã đơn, hệ thống sẽ cần tầng hiểu ngôn ngữ tự nhiên (LLM có fallback) để định tuyến. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 tiêm độc lập theo phân phối Bernoulli với độ trễ mạng gần bằng 0 nên `RetryPolicy(max_attempts=3)` che tốt ở `fault=0.05` (`0` fallback); trong hệ phân tán thật có lỗi dây chuyền (correlated outage) hoặc độ trễ đuôi dài, số retry liên tiếp có thể gây quá tải thêm cho dịch vụ đích nếu không có circuit breaker phía MCP client. |
| Chấm bằng scorer so với đáp án có sẵn | Kết quả chấm đo độ khớp schema, số tiền, mã lỗi và provenance so với đáp án chuẩn; chưa đánh giá được chất lượng giao tiếp chăm sóc khách hàng, mức độ hài lòng hay các quyết định linh hoạt ngoài quy chuẩn của nhân viên CSKH thật. |

## 5. Ghi nhận hỗ trợ

- **Công cụ AI đã dùng:** Trợ lý AI (Antigravity) hỗ trợ đọc/tóm tắt tài liệu yêu cầu, thiết kế khung phân tách 7 actor trong `src/student_agent/workflow.py`, rà soát edge case trên 100 case (như so sánh ngày+giờ ở `L3A_MOCK_046` và xung đột `delivered_at`), chạy lệnh kiểm thử và trình bày báo cáo/tài liệu kiến trúc. Toàn bộ logic trong `workflow.py`, số đo thí nghiệm trong `results/runs.csv` và kết quả đầu ra đều đã được kiểm chứng trực tiếp trên máy cá nhân và hiểu rõ từng dòng code.
- **Tài liệu đã đọc:** `README.md`, `CHECKPOINTS.md`, `RULES.md`, `RUBRIC.md`, `SUBMISSION.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `contracts/schemas/l3a-output-v2.schema.json`, `contracts/schemas/trace-event-v1.schema.json`, `contracts/scoring/scoring-policy-v2.json`.
- **Người đã trao đổi:** Không trao đổi code hay số đo với học viên khác; làm độc lập theo quy định bài cá nhân.

## 6. Bonus (nếu làm)

Không thực hiện phần bài tập nâng cao (MCP Apps / AG-UI); tập trung hoàn thiện toàn bộ phần bắt buộc (100/100 điểm thang chính).
