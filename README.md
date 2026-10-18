# agy-delegate

Bảng việc lead/worker dùng được cho **bất kỳ project** nào. **Bất kỳ agent nào** cũng làm lead/architect được (Claude Code, Antigravity, Codex, Gemini CLI…). Worker là CLI agent chạy headless (`agy`, `claude -p`, `codex exec`, `gemini`, hoặc lệnh tùy ý); **mỗi task chạy trong một process mới**, context sạch.

```
lead (agent bất kỳ) ── viết spec ─▶ board add ─▶ board dispatch (script, không phải LLM)
        ▲                                             │ mỗi task: 1 process worker mới
        └── board show / accept / reject ◀── báo cáo + diff ┘
```

## Yêu cầu

| Cần | Cài (Windows PowerShell) | Kiểm tra |
|---|---|---|
| `git` | https://git-scm.com/download/win | `git --version` |
| [`uv`](https://docs.astral.sh/uv/) (tự lo Python ≥ 3.11 và `psutil`) | `irm https://astral.sh/uv/install.ps1 \| iex` | `uv --version` |
| **Antigravity CLI (`agy`)**, worker mặc định | `irm https://antigravity.google/cli/install.ps1 \| iex` | `agy models` |

- `agy` chạy Gemini bằng quota tài khoản Google của bạn (ví dụ gói Google AI Pro). Hãy chạy `agy` một lần để đăng nhập trước khi giao việc, vì worker chạy headless và không hỏi được gì.
- Slug model dùng cho alias trong `config.toml` lấy từ `agy models`.
- Chỉ dùng các worker khác (`claude`, `codex`, `gemini`) thì cài CLI tương ứng, `agy` không bắt buộc.
- Lead là agent bạn đang dùng (Claude Code, Antigravity IDE…), không cần cài thêm gì.

Sau khi cài, kiểm tra bằng `uv run -q --script board.py doctor` (liệt kê worker nào tìm thấy, worker nào thiếu kèm lệnh cài).

## Cài vào một project

```powershell
# vendor (mặc định): chép kit vào <project>/.delegate/kit, commit cùng project
uv run -q --script E:/Workspace/agy-delegate/board.py init E:/path/to/project --lead claude --worker agy

# link: không chép, project trỏ thẳng tới bản checkout này (cập nhật một chỗ cho mọi project)
uv run -q --script E:/Workspace/agy-delegate/board.py init E:/path/to/project --lead antigravity --mode link
```

`--lead` lặp lại được (`--lead claude --lead antigravity`). Lệnh `init` sinh ra:

| File | Thuộc về | Ghi chú |
|---|---|---|
| `.delegate/config.toml` | project | worker, model alias, timeout. Chỉ tạo khi chưa có |
| `.delegate/worker-rules.md` | project | luật riêng, chèn vào brief của mọi worker |
| `.delegate/lead-policy.md` | project | doc cần đọc, việc lead giữ lại, lệnh kiểm chứng cuối |
| `.delegate/kit/` | sinh ra | bản copy của repo này (chế độ vendor) |
| entry point của lead | sinh ra | xem bảng dưới. Không ghi đè file do người viết tay (trừ khi dùng `--force`) |
| `.gitignore` | | thêm `/.plan/` nếu chưa ignore |

Cập nhật kit: chạy lại `init` từ repo này. File của project được giữ nguyên, còn kit và các entry point thì sinh lại.

## Ai làm lead

| `--lead` | Entry point sinh ra | Cách gọi |
|---|---|---|
| `claude` | `.claude/skills/delegate/SKILL.md` | `/delegate <yêu cầu>` |
| `antigravity` | `.agents/workflows/delegate.md`, `worker.md` | `/delegate <yêu cầu>`, `/worker` |
| `codex` | một block trong `AGENTS.md` (giữa các marker) | "delegate …" |
| `gemini` | `.gemini/commands/delegate.toml` | `/delegate <yêu cầu>` |
| agent khác | không cần file | bảo agent: "đọc `.delegate/kit/kit/LEAD.md` và `.delegate/lead-policy.md`, làm lead" |

Mọi entry point đều chỉ là một lớp mỏng, trỏ tới cùng một playbook trung lập là [`kit/LEAD.md`](kit/LEAD.md). Mỗi entry point chỉ bổ sung phần riêng của agent đó: plan mode, cách chạy dispatcher nền và cách chờ (`board wait` trả exit 0 khi xong, 2 khi hết thời gian chờ, 3 khi không có dispatcher nào đang chạy).

## Worker

| driver | Lệnh chạy | Nhận biết tool đang chạy (để giết lệnh treo) |
|---|---|---|
| `agy` | `agy --output-format stream-json --dangerously-skip-permissions` | có |
| `claude` | `claude -p --output-format stream-json --verbose --dangerously-skip-permissions` | có |
| `codex` | `codex exec --json --dangerously-bypass-approvals-and-sandbox -` | có |
| `gemini` | `gemini --output-format stream-json --yolo` | có |
| `generic` | `command` trong config, brief qua stdin hoặc `{brief_file}` | không (treo thì giết cả worker) |

Mỗi task chọn được worker và model riêng: `board add spec.md --worker claude --model small`. Alias như `small`/`heavy` khai báo trong `[workers.<tên>].models`. Một worker có thể khai báo nhiều lần với tên khác nhau, ví dụ `claude-fast` và `claude-deep` cùng dùng `driver = "claude"`. Worker nào hết quota thì task của nó nằm chờ, task của các worker khác vẫn chạy tiếp.

Thêm một CLI mới: viết một lớp `Driver` trong [`agent_board/drivers.py`](agent_board/drivers.py) (`base_args` + `event`), hoặc dùng `generic` mà không cần sửa code.

## Lệnh

`board --help`. Quan trọng nhất: `doctor`, `add`, `dispatch [--watch]`, `wait`, `status`, `inspect`, `kill-cmd`, `list`, `show`, `accept`, `reject`, `revert`, `requeue [--worker]`, `archive`.

## Cơ chế

- Worker sửa trực tiếp working tree, lần lượt từng task. Board chụp snapshot cây (git tree, dùng index tạm) lúc nhận task và lúc xong, nên `show` và `revert` chỉ đụng đúng phần worker đã sửa.
- Chống treo: tool đang chạy mà không có output trong `idle_timeout` thì board giết các process mà tool đó sinh ra, worker vẫn sống và thấy lệnh lỗi. Worker im thêm một `idle_timeout` nữa thì bị giết, rồi chạy lại với brief ghi rõ lệnh đã treo. Process riêng của worker (shim `.cmd`, node, MCP server) được nhận diện là những process đã tồn tại khi không có tool nào chạy, nên không bị giết nhầm.
- Nghiệm thu tự động: khi worker nộp report, board tự chạy từng dòng lệnh trong khối code của `## Verify` (từ gốc repo, timeout `idle_timeout`) và lưu exit code + đuôi output vào task. `show` in kết quả, `list` hiện `verify ok` / `verify FAIL`; log đầy đủ ở `<id>-r<vòng>.verify.log`. Tắt bằng `verify = false`.
- Không chạy song song: mọi worker sửa cùng một working tree và diff được tính từ snapshot cả cây, nên hai worker chạy cùng lúc sẽ lẫn diff của nhau.
- Windows: đọc/ghi file board có retry khi file đang bị process khác mở (WinError 5/32); file tạm riêng theo PID nên lead và dispatcher không giẫm lên nhau.
- Chống đệ quy: worker chạy với `BOARD_WORKER=1`, mọi lệnh ghi lên board đều từ chối khi gặp biến này.
- Log mỗi lần chạy: `.plan/board/<id>-r<vòng>-a<lần>.{brief.md,out.log,err.log}`.

## Phát triển

```powershell
uv run -q --with pytest --with psutil pytest tests -q
```

Driver `agy` đã chạy thật. Driver `claude` đã được test với luồng event giả lập. Driver `codex` và `gemini` viết theo định dạng JSONL đã công bố của hai CLI này nhưng chưa chạy thật trên máy này, nên lần đầu dùng hãy xem `out.log` để đối chiếu.
