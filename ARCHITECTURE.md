# Architecture Record · Day 24 · Track 3

Tài liệu mô tả thiết kế hệ thống multi-agent cho bài nộp cá nhân Day 24 · Track 3 (`K5-L3A-Track3-Day24-NguyenQuangTrung-2A202603389-MCP-A2A-AI-Gateway`), cài đặt trong `src/student_agent/workflow.py`. Mọi quyết định đều xác định bằng luật nghiệp vụ và bằng chứng lấy qua MCP Evidence Gateway; không ghi prompt hay chain-of-thought vào trace.

## 1. System overview

```text
inputs/<case_id>.json
        │
        ▼
  day24 run (CLI) ── emits case_received
        │
        ▼
   Coordinator (classify_complaint, routing, synthesis)
     ├── task_assigned ──► Order/Item Agent  ──► ResilientGateway ──► MCP: get_order, get_order_items, get_seller
     ├── task_assigned ──► Payment Agent     ──► ResilientGateway ──► MCP: get_payments
     ├── task_assigned ──► Refund Agent      ──► ResilientGateway ──► MCP: get_refunds
     ├── task_assigned ──► Shipment Agent    ──► ResilientGateway ──► MCP: get_shipment
     └── task_assigned ──► Policy Agent      ──► ResilientGateway ──► MCP: get_policy
                                                      │
     ◄── handoff + structured dataclass reports ──────┘  (mỗi lời gọi đều ghi tool_result_consumed)
        │
        ▼
     Verifier (không gọi MCP; kiểm 7 invariant → PASS hoặc DOWNGRADED)
        │  emits verification_completed
        ▼
  outputs/<case_id>.json + traces/trace.jsonl + results/runs.csv
        │
        ▼
  day24 run (CLI) ── emits case_finalized & forget_case(case_id)
```

Hệ thống chạy thuần luật xác định (**rules-only**, `LLM_PROVIDER` để trống) để loại bỏ rủi ro sai lệch JSON hoặc độ trễ từ LLM, đồng thời chỉ gọi các tool MCP thực sự cần thiết cho miền vấn đề của từng case nhằm tối ưu độ chính xác evidence (evidence precision) và giảm số lời gọi thừa.

## 2. Agent ownership

| Actor | Input | Quyền gọi tool MCP | Trách nhiệm | Output / Handoff |
|---|---|---|---|---|
| `coordinator` | `case` (`inputs/<case_id>.json`) | Không gọi tool | Phân loại gợi ý ban đầu từ `customer_message` (`classify_complaint`), điều phối đúng thứ tự specialist, phát hiện xung đột nguồn (`_detect_delivery_conflicts`), tổng hợp output nháp theo schema `day24-l3a-output-v2` | Emit `task_assigned` cho từng specialist; chuyển output nháp sang `verifier` |
| `order-agent` | `case_id`, `order_id`, cờ `fetch_sellers` | `get_order`, `get_order_items`, `get_seller` | Kiểm tra đơn tồn tại (`found`), trạng thái đơn (`canceled`, `unavailable`, `delivered`, ...); khi cần thì tải danh sách item (`price`, `freight_value`, `shipping_limit_date` muộn nhất, `item_ids`, `seller_ids`) và thông tin seller (chỉ khi đơn `unavailable` có item) | `OrderReport` + emit `tool_result_consumed`, `handoff` (`ORDER_NOT_FOUND`, `ORDER_FOUND_<STATUS>`, `ITEMS_LOADED_<N>`) |
| `payment-agent` | `case_id`, `order_id` | `get_payments` | Lọc giao dịch `captured`, tính tổng `captured_total_brl`, phát hiện capture trùng cùng `(authorization_id, payment_value)` (`duplicate_captures`), thu thập `payment_references` | `PaymentReport` + emit `tool_result_consumed`, `handoff` (`PAYMENTS_NOT_FOUND`, `DUPLICATE_CAPTURE_FOUND`, `CAPTURED_<N>`) |
| `refund-agent` | `case_id`, `order_id` | `get_refunds` | Truy vấn các bản ghi hoàn tiền của đơn (phân biệt `failed`, `pending` trong/quá hạn `expected_by`, hoặc chưa có refund) | `RefundReport` + emit `tool_result_consumed`, `handoff` (`REFUNDS_NOT_FOUND`, `NO_REFUNDS`, `REFUNDS_<STATUS>`) |
| `shipment-agent` | `case_id`, `order_id` | `get_shipment` | Truy vấn dữ liệu vận chuyển từ hãng giao nhận (`shipment_id`, `carrier_id`, `delivered_at`, `handed_to_carrier_at`, `estimated_delivery_date`, `shipping_limit_date`) | `ShipmentReport` + emit `tool_result_consumed`, `handoff` (`SHIPMENT_NOT_FOUND`, `SHIPMENT_<STATUS>`) |
| `policy-agent` | `case_id`, `topic`, `decision_code` | `get_policy` | Tra cứu chính sách nghiệp vụ theo đúng chủ đề (`refund`, `payments`, `late_delivery`, `refund_sla`, `data_sources`) | `(policy_data, policy_ref)` + emit `tool_result_consumed`, `policy_decided`, `handoff` (`POLICY_<TOPIC>_APPLIED`) |
| `verifier` | Output nháp + `CaseTracer` | Không gọi tool | Kiểm tra 7 bất biến về tiền hoàn, trạng thái, danh sách hành động, liên kết `evidence_ref`, trách nhiệm seller và biên `confidence`; hạ cấp an toàn về `insufficient_evidence` nếu có bất kỳ vi phạm nào | Output cuối cùng + emit `verification_completed` (`PASS` hoặc `DOWNGRADED_<REASON>`) |

Nguyên tắc đặc quyền tối thiểu: không có agent nào được gọi tool ngoài miền của mình; `coordinator` và `verifier` không bao giờ chạm vào `gateway`.

## 3. Giao tiếp giữa các agent

- **Message envelope có cấu trúc:** Mỗi specialist nhận tham số rõ ràng (`case_id`, khóa thực thể trong phạm vi case) và trả về dataclass có kiểu tĩnh (`OrderReport`, `PaymentReport`, `RefundReport`, `ShipmentReport`) chứa dữ liệu đã chuẩn hóa cùng đúng `evidence_ref` mà nó tiêu thụ.
- **Correlation theo `case_id`:** Mọi lời gọi MCP bắt buộc truyền `case_id` hiện tại; `CaseTracer` gắn `case_id` vào mọi sự kiện trace và chỉ lưu tập `received_refs` / `consumed_refs` cục bộ trong vòng đời của một lời gọi `solve_case`.
- **Điều kiện handoff và phòng chống vòng lặp:** Đồ thị điều phối là một **DAG tuyến tính có điều kiện** (tối đa 1 lượt cho mỗi specialist, không có chu trình gọi ngược):
  1. `order-agent` (`get_order`): nếu `found=false` → dừng sớm về `insufficient_evidence` → `verifier`.
  2. Nếu `order_status == "unavailable"` → `order-agent` (`get_order_items`, `get_seller` nếu có item) → `payment-agent` → `policy-agent("refund")` → `verifier`.
  3. Nếu `order_status == "canceled"` → `refund-agent` (nếu có refund `failed`/`pending` → `policy-agent("refund_sla")` → `verifier`; nếu chưa có refund → `payment-agent` → `policy-agent("refund")` → `verifier`).
  4. Nếu gợi ý là `payment` hoặc `unknown` → `order-agent` (`get_order_items`) → `payment-agent` (nếu khớp `duplicate_charge`, `payment_mismatch`, hoặc `valid_split_payment` → `policy-agent("payments")` → `verifier`).
  5. Còn lại (khiếu nại giao hàng) → `shipment-agent` → nếu lệch `delivered_at`/`handed_to_carrier_at` thì `policy-agent("data_sources")` → nếu trễ theo ngày lịch thì `order-agent` (`get_order_items`) + `policy-agent("late_delivery")` (so sánh ngày + giờ cho `handed_to_carrier_at > latest_shipping_limit`), ngược lại `policy-agent("late_delivery")` (`unsupported_claim`) → `verifier`.
- **Timeout:** Mỗi lời gọi MCP qua `ResilientGateway` được bảo vệ bởi `call_timeout = 60.0s` và tối đa `max_attempts = 3`.
- **An toàn trace:** Chỉ ghi các mã quyết định ngắn gọn (`decision_code`), tên actor, tên tool và `evidence_refs` (giới hạn tối đa 20 ref/event theo `trace-event-v1.schema.json`); không ghi lời khiếu nại, PII hay suy luận nội bộ.

## 4. Evidence lifecycle

1. **Thu thập & kiểm tra contract:** Mọi dữ liệu đều lấy qua `ResilientGateway.call(...)`, vốn gọi `MCPGateway` để kiểm tra phản hồi theo `contracts/schemas/mcp-evidence-response-v1.schema.json` (`evidence_ref`, `result_hash`, `domain`, `data`).
2. **Ghi nhận tiêu thụ (`tool_result_consumed`):** Ngay khi specialist nhận dữ liệu hợp lệ, `CaseTracer.consumed(actor, tool_name, evidence)` lưu `evidence_ref` vào `received_refs` & `consumed_refs` của case và ghi sự kiện `tool_result_consumed` vào `traces/trace.jsonl`.
3. **Liên kết vào output:** Coordinator chỉ đưa các `evidence_ref` thật sự hỗ trợ kết luận vào `output["evidence_refs"]` (khử trùng lặp, tối đa 30 ref). Bằng chứng `found=false` vẫn được giữ và trích dẫn cho `insufficient_evidence`.
4. **Cách ly giữa các case:** `idempotency_key(case_id, tool, args)` băm kèm `case_id` nên cache không bao giờ giao thoa giữa các case. Cuối mỗi case, CLI gọi `gateway.forget_case(case_id)` để giải phóng cache và giữ phạm vi dữ liệu nghiêm ngặt.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event / code |
|---|---|---|---|
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần (`max_attempts=3`), exponential backoff (`base_delay=0.5s`, `max_delay=8.0s`) + jitter ±25%, `call_timeout=60s` (`resilience.py`) | Hết retry thì raise `GatewayError(transient)`; CLI ghi fallback `insufficient_evidence` / `needs_investigation`, confidence `0.2`, hoàn `0 BRL` (`fallback.py`) và tiếp tục các case còn lại | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (lỗi `NOT_FOUND`) | Không: cache âm theo idempotency key để không gọi lại server | Nếu server trả evidence `data.found=false`, `order-agent` coi là bằng chứng vắng mặt (`ORDER_NOT_FOUND`); nếu gateway báo lỗi `not_found`, CLI ghi fallback | `handoff` (`ORDER_NOT_FOUND`) hoặc `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không (`INVALID_RESPONSE`) | Không sử dụng dữ liệu hỏng; CLI ghi fallback `insufficient_evidence` | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider phụ, circuit breaker (`llm_gateway.py`) | Hệ thống mặc định chạy **rules-only** (không phụ thuộc LLM); nếu bật LLM thì luôn có rule fallback bắt buộc | Không trace prompt hay nội dung LLM |
| Source conflict (`order` vs `shipment`) | Không phải lỗi hạ tầng; gọi thêm `get_policy(topic="data_sources")` | Dùng `shipment.delivered_at` (carrier tracking) làm nguồn thẩm quyền theo chính sách `data_sources` và ghi đầy đủ object vào `output["data_conflicts"]` | `policy_decided` (`PREFER_CARRIER_TRACKING_SOURCE`), `handoff` (`POLICY_DATA_SOURCES_APPLIED`) |
| Invalid specialist result / Verifier phát hiện bất nhất | Không retry, không tự sửa số liệu cho đẹp | `verify_and_finalize` hạ cấp output về `insufficient_evidence` / `needs_investigation`, `confidence=0.25`, `recommended_refund_brl=0.0`, `refund_lines=[]`, giữ lại duy nhất các `evidence_ref` đã có `tool_result_consumed` | `verification_completed`, `DOWNGRADED_<ISSUE_CODE>` |

Kiểm thử offline: `day24 simulate` và `pytest -q` (xem `docs/resilience.md`). Retry luôn có giới hạn và idempotent; không bao giờ chuyển thiếu dữ liệu thành phỏng đoán.

## 6. Verification invariants

Trước khi trả output cho CLI, `verify_and_finalize()` trong `src/student_agent/workflow.py` bắt buộc kiểm 7 bất biến:

1. **Khớp tổng tiền hoàn:** `abs(round(sum(line.amount_brl for line in refund_lines), 2) - recommended_refund_brl) <= 0.005` (`REFUND_SUM_MISMATCH`).
2. **Nhất quán trạng thái & tiền hoàn:** `case_status == "no_action"` bắt buộc `recommended_refund_brl == 0.0` và `refund_lines == []` (`NO_ACTION_HAS_REFUND`).
3. **Nhất quán trạng thái & hành động:** `case_status == "action_required"` bắt buộc `len(resolution_actions) >= 1` (`ACTION_REQUIRED_NO_ACTIONS`), và không có hành động trùng lặp (`DUPLICATE_ACTIONS`).
4. **Tính duy nhất & quyền sở hữu evidence:** `evidence_refs` không trùng lặp (`DUPLICATE_EVIDENCE_REFS`), và 100% ref trong `output["evidence_refs"]` phải nằm trong cả `tracer.received_refs` lẫn `tracer.consumed_refs` của đúng case đang xử lý (`UNLINKED_EVIDENCE_REF`).
5. **Khớp thực thể chịu trách nhiệm:** Nếu `responsible_parties` chứa `party_type == "seller"` có `party_id`, mã `party_id` đó phải tồn tại trong `affected_entities.seller_ids` (`SELLER_PARTY_NOT_IN_ENTITIES`).
6. **Ràng buộc `insufficient_evidence`:** Khi `primary_issue == "insufficient_evidence"`, bắt buộc `case_status == "needs_investigation"`, `recommended_refund_brl == 0.0`, `refund_lines == []` (`INSUFFICIENT_EVIDENCE_INCONSISTENT`) và `confidence <= 0.4` (`INSUFFICIENT_EVIDENCE_HIGH_CONFIDENCE`).
7. **Biên độ tin cậy:** `0.0 <= confidence <= 1.0` (`CONFIDENCE_OUT_OF_RANGE`).

Sau đó CLI tiếp tục xác thực toàn bộ output bằng `contracts/schemas/l3a-output-v2.schema.json` và mỗi trace event bằng `contracts/schemas/trace-event-v1.schema.json`.

## 7. Reproducibility

- **Môi trường:** Windows, Python `3.12.10` trong `.venv` cục bộ; các phụ thuộc ghim khoảng phiên bản trong `pyproject.toml` (`httpx2>=2,<3`, `mcp>=2,<3`, `jsonschema[format]>=4.25,<5`, `python-dotenv>=1.1,<2`, `pytest>=8.4,<9`, `ruff>=0.12,<1`, `kaggle>=1.7`).
- **Cấu hình mô hình / đồng thời:** Chạy **rules-only** (`LLM_PROVIDER=` trống trong `.env`), xử lý tuần tự 100 case trong vòng lặp của CLI (`concurrency = 1`), hoàn toàn tất định khi `fault-rate = 0`. Khi `fault-rate > 0`, lỗi 503 ở `mock-server` và jitter backoff trong `ResilientGateway` mang tính ngẫu nhiên nên số retry/fallback dao động quanh giá trị kỳ vọng theo phân phối xác suất.
- **Lệnh tái lập đầy đủ:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -q
  .\.venv\Scripts\day24.exe validate-inputs
  .\.venv\Scripts\day24.exe simulate
  # Terminal 1: .\.venv\Scripts\day24.exe mock-server [--fault-rate 0 | 0.05 | 0.2]
  # Terminal 2:
  .\.venv\Scripts\day24.exe run --note "final"
  .\.venv\Scripts\day24.exe validate
  .\.venv\Scripts\day24.exe package
  .\.venv\Scripts\day24.exe verify --mssv 2A202603389
  ```
- **Tài nguyên & bảo mật:** Chạy hoàn toàn trên CPU (~5–10 giây ở `fault=0`, ~14 giây ở `fault=0.05`, ~55 giây ở `fault=0.2`). Không lưu hay commit API key (`.env` và token Kaggle bị `.gitignore` chặn).
