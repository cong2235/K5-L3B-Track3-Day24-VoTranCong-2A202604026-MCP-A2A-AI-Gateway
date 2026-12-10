# Bài nâng cao (bonus)

Hai bài làm trên `solve_case` và kết quả có sẵn của bài chính. Cài thêm: `python -m pip install -e ".[dev,advanced]"`.
Mọi lệnh chạy từ thư mục gốc fork, trong `.venv`.

Không có plugin async cho pytest trong repo, nên test dùng `asyncio.run`. CI (`pytest -q`) chỉ chạy
`tests/`; chạy test bonus bằng lệnh dưới.

```sh
pytest advanced/tests -q          # 19 test: 10 cho MCP Apps, 9 cho AG-UI
ruff check .                      # advanced/ có ruff.toml riêng (line-length 110)
```

## Bài 1 · MCP Apps: `advanced/case_review/`

MCP server `case-review`, chỉ đọc `outputs/` và `traces/` (không gọi Evidence Gateway, không tạo
`ev_...`). Tool: `review_case` (gắn `ui://case-review/review.html`), `flag_case`
(`visibility=["app"]`, ghi `review/flags.jsonl`, idempotent theo `(case_id, reason_code)`),
`list_cases`, `list_flagged`.

```sh
day24 run --note "dev"                                  # cần có outputs/ và traces/
python -m advanced.case_review --transport stdio        # hoặc: --transport http --port 8002
python -m advanced.case_review.host_demo                # host mini ở http://127.0.0.1:8004/
```

**Host chính thức** (`examples/basic-host` của repo ext-apps, cần Node):

```sh
python -m advanced.case_review --transport http --port 8002   # CORS cho http://localhost:8080
git clone https://github.com/modelcontextprotocol/ext-apps && cd ext-apps/examples/basic-host
npm install && npx cross-env NODE_ENV=development npm run build
SERVERS='["http://localhost:8002/mcp"]' npx tsx serve.ts       # mở http://localhost:8080
# chọn server case-review, tool review_case, Input {"case_id": "L3A_MOCK_022"}, Call Tool
```

`host_demo` là host mini tự viết (không cần Node): nhúng UI vào iframe sandbox, chuyển `ui/initialize`,
`tool-result`, `tools/call` qua `postMessage` (đúng bảng giao thức trong đề).

- Ràng buộc: `case_id` kiểm bằng `CASE_ID_PATTERN` (`../secrets` bị từ chối), `reason_code` theo
  `^[A-Z][A-Z0-9_]{2,79}$`, HTML tự chứa và render bằng `textContent`, tool trả cả `content` dạng text.
- Ảnh: `screenshots/basic-host-*.png` (host chính thức: 3 case + flag), `screenshots/mcp-app-*.png` (host mini).

## Bài 2 · AG-UI: `advanced/agui/`

Web app hai khung (timeline điều tra, chat). `POST /agent` nhận `RunAgentInput`, trả SSE.
`ObservingGateway` và `ObservingTrace` bọc `ResilientGateway` và `TraceWriter` mà **không sửa**
`solve_case`: mỗi lời gọi MCP thành `TOOL_CALL_START/ARGS/END/RESULT` (kết quả chỉ có
`evidence_ref`, `domain`, `found`, số lần retry), `task_assigned`/`handoff` thành
`STEP_STARTED/STEP_FINISHED`, mỗi trace event thành `STATE_DELTA add /timeline/-`. Trace của demo ghi
vào `traces/agui-trace.jsonl`, không trộn vào `traces/trace.jsonl`.

```sh
day24 mock-server --fault-rate 0.05            # terminal 1
python -m advanced.agui                         # terminal 2, http://127.0.0.1:8003/
# mở http://127.0.0.1:8003/?case=L3A_MOCK_022&ask=who%20is%20responsible  để chạy sẵn một case
```

Chat trả lời chỉ từ output của lần điều tra trong cùng `threadId` (luật, không LLM). Đóng tab giữa
chừng thì generator bị huỷ và task điều tra bị cancel (lần điều tra chỉ đọc, không ghi `outputs/`).

- Ảnh: `screenshots/agui-timeline-chat.png`, `screenshots/agui-retry-fault0.2.png` (mock-server
  `--fault-rate 0.2`: UI hiện `retried ×1` và vẫn `done`).
