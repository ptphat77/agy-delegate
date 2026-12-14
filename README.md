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

`init` hỗ trợ **hai kiểu cấu trúc thư mục** cho phần "lead" (skill / workflow mà agent gọi bằng `/delegate`). Chọn bằng `--layout`; mặc định `auto` tự nhận ra.

| Layout | Khi nào dùng | Nhận ra bằng | Kết quả |
|---|---|---|---|
| `native` | Project **chưa** có thư mục rule/skill dùng chung. Mỗi agent có một bản riêng | không có `.agents/rules/router.md` | Mỗi lead một file đầy đủ (xem bảng "Ai làm lead") |
| `shared` | Project dùng **một nguồn chung** `.agents/` cho mọi agent (ví dụ cài bằng agent-kit): rule ở `.agents/rules/`, skill ở `.agents/skills/` | có `.agents/rules/router.md` | **Một** skill đầy đủ ở `.agents/skills/delegate/SKILL.md`; các agent chỉ có file mỏng trỏ tới nó; thêm một dòng vào bảng Skill của `router.md` |

Ép một kiểu: `--layout native` hoặc `--layout shared`. Layout `shared` chỉ áp dụng cho lead `claude` và `antigravity`; `codex` và `gemini` vẫn theo kiểu `native` (block `AGENTS.md`, `.gemini/commands/delegate.toml`).

### Kiểu A: `native` (mỗi agent một bản riêng)

```powershell
# vendor (mặc định): chép kit vào <project>/.delegate/kit, commit cùng project
uv run -q --script E:/Workspace/agy-delegate/board.py init E:/path/to/project --lead claude --worker agy

# link: không chép, project trỏ thẳng tới bản checkout này (cập nhật một chỗ cho mọi project)
uv run -q --script E:/Workspace/agy-delegate/board.py init E:/path/to/project --lead antigravity --mode link
```

Tạo `.claude/skills/delegate/SKILL.md` (Claude), `.agents/workflows/delegate.md` + `worker.md` (Antigravity)... mỗi file chứa trọn quy trình. Sửa quy trình ⇒ chạy lại `init`.

### Kiểu B: `shared` (một nguồn chung trong `.agents/`)

Điều kiện: project đã có `.agents/rules/router.md` với bảng Skill (các dòng chứa `.agents/skills/<tên>/SKILL.md`).

```powershell
uv run -q --script E:/Workspace/agy-delegate/board.py init E:/path/to/project --lead claude --lead antigravity --worker agy
# thêm --layout shared nếu muốn chắc chắn, không dựa vào tự nhận
```

| File | Nội dung |
|---|---|
| `.agents/skills/delegate/SKILL.md` | **Bản thật duy nhất**: quy trình + hai mục riêng "If you are Claude Code" / "If you are Antigravity" |
| `.claude/skills/delegate/SKILL.md` | File mỏng cho Claude Code (có `$ARGUMENTS`), chỉ trỏ tới bản thật. Cần để `/delegate` hiện trong menu slash |
| `.agents/workflows/delegate.md` | File mỏng cho Antigravity, chỉ trỏ tới bản thật |
| `.agents/workflows/worker.md` | Lệnh `/worker` khởi động dispatcher (chỉ Antigravity) |
| `.agents/rules/router.md` | Thêm một dòng "giao việc cho worker, chia việc, delegate" vào bảng Skill (không thêm lần hai) |

Chỉ cần sửa quy trình ở **một** chỗ (`.agents/skills/delegate/SKILL.md`) nhưng lưu ý: chạy lại `init` sẽ sinh lại cả file này từ template của kit, nên chỉnh sửa tay sẽ mất; đưa luật riêng của project vào `.delegate/lead-policy.md`. Nếu project dùng agent-kit, xem thêm `INSTALL.md` Bước 8 của agent-kit (điền policy, guard, rồi `verify`).

### Chung cho cả hai kiểu

`--lead` lặp lại được. Lệnh `init` sinh ra:

| File | Thuộc về | Ghi chú |
|---|---|---|
| `.delegate/config.toml` | project | worker, model alias, timeout, guard. Chỉ tạo khi chưa có |
| `.delegate/worker-rules.md` | project | luật riêng, chèn vào brief của mọi worker |
| `.delegate/lead-policy.md` | project | doc cần đọc, việc lead giữ lại, lệnh kiểm chứng cuối |
| `.delegate/kit/` | sinh ra | bản copy của repo này (chế độ vendor) |
| entry point của lead | sinh ra | theo layout ở trên. Không ghi đè file do người viết tay (trừ khi dùng `--force`) |
| `.gitignore` | | thêm `/.plan/` nếu chưa ignore |
| `.claude/settings.json` | project | chỉ với `--lead claude`: thêm hook `check-edit`, giữ nguyên phần còn lại |

Sau `init`: điền `.delegate/worker-rules.md`, `.delegate/lead-policy.md`, đặt `board.guard` trong `config.toml`, rồi `board doctor`. Cập nhật kit: chạy lại `init` từ repo này; file của project được giữ nguyên, kit và entry point sinh lại. Với Claude Code trong cửa sổ VS Code nhiều thư mục, nạp lại cửa sổ (`Developer: Reload Window`) để skill mới hiện trong menu `/`.

## Ai làm lead (layout `native`)

| `--lead` | Entry point sinh ra | Cách gọi |
|---|---|---|
| `claude` | `.claude/skills/delegate/SKILL.md` | `/delegate <yêu cầu>` |
| `antigravity` | `.agents/workflows/delegate.md`, `worker.md` | `/delegate <yêu cầu>`, `/worker` |
| `codex` | một block trong `AGENTS.md` (giữa các marker) | "delegate …" |
| `gemini` | `.gemini/commands/delegate.toml` | `/delegate <yêu cầu>` |
| agent khác | không cần file | bảo agent: "đọc `.delegate/kit/kit/LEAD.md` và `.delegate/lead-policy.md`, làm lead" |

Ở layout `shared`, `claude` và `antigravity` dùng file mỏng trỏ tới `.agents/skills/delegate/SKILL.md` (bảng trên chỉ khác ở chỗ quy trình nằm một nơi). Mọi entry point đều chỉ là lớp mỏng quanh cùng một playbook trung lập là [`kit/LEAD.md`](kit/LEAD.md); phần riêng của từng agent: plan mode, cách chạy dispatcher nền và cách chờ (`board wait` trả exit 0 khi xong, 2 khi hết thời gian chờ, 3 khi không có dispatcher nào đang chạy).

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

`board --help`. Quan trọng nhất: `doctor`, `add [--after T001] [--after-accepted T001]`, `dispatch [--watch] [--detach] [--parallel N]`, `wait`, `handoff`, `status`, `inspect`, `kill-cmd [<id>]`, `list`, `show`, `accept [--force]`, `reject`, `answer`, `restore [--overwrite]`, `final-guard`, `smoke <id>`, `accept --checked`, `locked [<path>]`, `revert [--all]`, `requeue [--worker] [--model]`, `archive`.

- `add` cảnh báo lệnh Verify/Guard chắc chắn hỏng (`cd` vào thư mục không tồn tại, script npm/pnpm/yarn không có trong `package.json`) và cảnh báo khi board còn task đã xong của feature khác (nên `archive` trước).
- File của `answer` hoặc `reject` có mục `## Scope` / `## Verify` thì mục đó thay mục tương ứng trong spec (sửa scope hoặc lệnh kiểm chứng mà không phải tạo task mới).
- Quota tính theo **worker + model**: một model hết quota thì task dùng model khác của cùng worker vẫn chạy. `show` in thông báo quota của CLI (thường có thời điểm reset). `quota_fallback = ["heavy", "small"]` trong `[workers.<tên>]` để dispatcher tự chuyển model.

## Cơ chế

- Worker sửa trực tiếp working tree. Board chụp snapshot cây (git tree, dùng index tạm) lúc nhận task và lúc xong. Scope của task là các path trong backtick ở danh sách gạch đầu dòng đầu tiên của `## Scope`: `show` chỉ diff các path đó và liệt kê riêng thay đổi bên ngoài (do lead, task song song, hoặc worker sửa lấn scope); `revert` chỉ hoàn tác trong scope (`--all` để hoàn tác hết). Spec không có path nào thì diff cả cây như cũ.
- Task phá task khác: các worker dùng chung một working tree, nên một worker có thể `git checkout` hoặc xóa file mà task khác đã nộp (Guard vẫn xanh nếu test cũng bị xóa theo). Mỗi khi một task kết thúc, và trước mỗi `accept`, board so file trong scope của mọi task `submitted` / `accepted` / `needs_answer` với trạng thái lúc task đó kết thúc (hoặc lúc được accept). File khác đi mà không nằm trong scope của một task được claim sau đó (việc nối tiếp hợp lệ, ví dụ `--after`) thì bị gắn cờ `damaged` trên task bị ảnh hưởng: `list` hiện `DANGER:damaged` (file bị xóa) hoặc `[damaged]` (file bị sửa), `show` ghi "files changed after submit, during T003" kèm tên file, và các task đã chạy trong lúc đó là nghi phạm (ưu tiên task có diff chạm vào file đó). `accept` từ chối task có cờ này (`--force` để nhận trạng thái hiện tại). `accept` cũng từ chối task có Guard FAIL mới (lệnh không hỏng sẵn ở baseline); `--force` bỏ qua, chỉ khi lỗi đến từ việc song song của task khác. Project có Guard chập chờn tắt bằng `board.accept_requires_green_guard = false`. `board restore <id>` áp lại diff đã lưu của task cho đúng các file bị gắn cờ (không có cờ thì cả scope); nếu không áp sạch thì báo xung đột và không đổi gì, còn `--overwrite` thì ghi lại các file đó đúng như lúc task để lại. Cờ được tính lại mỗi lần kiểm nên tự gỡ khi file trở về như cũ. Giới hạn: task không có scope không được kiểm; task đang `in_progress` thì chưa so được (chưa tách được sửa của nó với của task khác), nên trường hợp này dựa vào việc quét lệnh phá hủy và vào report: file bị xóa trong scope mà `Files:` không khai sẽ được ghi thành report issue.
- Lệnh phá hủy: worker-rules lõi cấm `git checkout/restore/reset/stash/clean/rm/switch` (có hay không có path) và cấm xóa, đổi tên, ghi đè file ngoài Scope. Driver ghi lại mọi lệnh shell worker đã chạy vào `<id>-r<vòng>-a<lần>.commands.log`. Sau mỗi lần chạy, board quét các lệnh đó (heuristic theo nội dung lệnh, theo cả `cd` bên trong lệnh, bỏ qua path nằm ngoài repo); lệnh phá hủy thành cờ `destructive` mức nặng, ghi rõ task nào có scope bị lệnh đó chạm tới. Với driver `claude`, board còn chặn thật trước khi lệnh chạy: mỗi lần chạy nhận `--settings <id>.settings.json` có hook PreToolUse `board check-command` (exit 2 kèm lý do; tắt bằng `board.block_destructive = false`). Các driver `agy`, `codex`, `gemini` không có cơ chế hook mà board dùng được, nên chỉ được quét sau khi chạy.
- File bị xóa: file mà một lần chạy **xóa** ngoài scope của nó là mức nặng nhất (cờ `deleted`, `DANGER`), tách khỏi danh sách "changes outside scope" thường. File trong scope của task chạy song song không tính. File test bị xóa (khớp `board.test_globs`, mặc định `*_test.*`, `test_*`, `*.test.*`, `*.spec.*`, `tests/**`, `__tests__/**`; mẫu không có `/` khớp tên file ở mọi thư mục) được gắn cờ `tests`: `DANGER` nếu nằm ngoài scope, cảnh báo nếu trong scope. Đặt thêm `board.test_count_regex` (ví dụ `"(\\d+) passed"`) để board đếm số test trong output Guard (cộng nhóm 1 của mọi lần khớp). Khi bật `guard_baseline`, Guard sau task đếm được ít test hơn baseline thì task bị gắn cờ `test_count`.
- Chống treo: tool đang chạy mà không có output trong `idle_timeout` thì board giết các process mà tool đó sinh ra, worker vẫn sống và thấy lệnh lỗi. Worker im thêm một `idle_timeout` nữa thì bị giết, rồi chạy lại với brief ghi rõ lệnh đã treo. Process riêng của worker (shim `.cmd`, node, MCP server) được nhận diện là những process đã tồn tại khi không có tool nào chạy, nên không bị giết nhầm.
- Nghiệm thu tự động: khi worker nộp report, board tự chạy từng dòng lệnh trong khối code của `## Verify` (từ gốc repo, timeout `idle_timeout`) và lưu exit code + đuôi output vào task. `show` in kết quả, `list` hiện `verify ok` / `verify FAIL`; log đầy đủ ở `<id>-r<vòng>.verify.log`. Tắt bằng `verify = false`.
- Guard: sau Verify, board chạy thêm các lệnh kiểm tra rộng hơn trong `board.guard` (config, áp cho mọi task) và khối `## Guard` của spec (ví dụ cả test suite của subproject), để bắt lỗi ngoài scope của worker trước khi lead review. `list` hiện `guard ok` / `guard FAIL`, log ở `<id>-r<vòng>.guard.log`. Guard, Baseline và Final guard của các task chạy song song không bao giờ chạy chồng lên nhau (cùng một khóa trong dispatcher). Verify thì vẫn chạy song song, vì nó chỉ nhắm vào test và file của task; nếu Verify của project dùng chung tài nguyên (thư mục build, cổng, DB test) thì đặt `board.verify_serial = true` để Verify cũng đi qua khóa đó. Đặt `board.guard_baseline = true` để board chạy Guard một lần trước khi worker bắt đầu (log `<id>-r<vòng>.baseline.log`): nếu mọi lệnh Guard đang đỏ đã đỏ từ trước thì `list` hiện `guard FAIL (pre-existing)` và `show` ghi chú các lệnh đó. Baseline chạy trên cây làm việc lúc task bắt đầu nên có thể lẫn thay đổi dở dang của lead hoặc task song song; nó chỉ cho biết lệnh nào đã đỏ, không chứng minh test cụ thể nào đã đỏ.
- Final guard: Guard của từng task chạy trên cây lúc task đó xong, nên không thấy được lỗi do các task kết hợp với nhau hoặc do một task làm hỏng task khác sau đó. Khi board không còn task open (và trong phiên dispatch đó đã có task kết thúc), dispatcher chạy `board.final_guard` một lần trên cây cuối cùng (không đặt thì dùng `board.guard`, rỗng thì bỏ qua), lưu vào `<board>/_final_guard.json` với log `final-guard.log`, và kiểm lại cờ `damaged` của mọi task. `list` in kết quả ở dòng tổng (`final guard: ok` / `FAIL (lệnh hỏng)`). `board final-guard` chạy tay (exit 1 khi FAIL).
- Dispatcher không phụ thuộc phiên lead: mỗi task `in_progress` có một lease (pid dispatcher, pid + thời điểm khởi động của worker, hạn), được gia hạn mỗi 30 giây khi worker chạy. Khi lease hết hạn mà không còn dispatcher sống nào giữ task, `status` / `list` / `wait` / `handoff` / `dispatch` đánh dấu task `orphaned`: giữ nguyên log và snapshot gốc, kill worker cũ nếu nó còn chạy (khớp cả pid lẫn thời điểm khởi động nên không giết nhầm process khác dùng lại pid), và vẫn khóa scope. `wait` trả exit 3. `dispatch` tiếp theo đưa task về hàng chờ và chạy lại với brief "a previous worker stopped mid-task", diff vẫn tính từ snapshot cũ. `dispatch --detach` chạy dispatcher thành process riêng, tách khỏi shell và phiên lead (Windows: console ẩn riêng, process group riêng, ra khỏi job object khi được phép; POSIX: session mới), log ở `<board>/dispatch.log`. Board cũ (task chưa có lease) vẫn chạy như trước.
- Phụ thuộc: `--after T001` chờ T001 không còn open. `--after-accepted T001` chờ T001 được accept; nếu T001 bị revert hoặc `worker_failed` thì `list` hiện `[blocked]`. Khi một task bị `reject` hoặc `revert` sau khi task phụ thuộc vào nó (`--after` / `--after-accepted`) đã chạy, task phụ thuộc bị gắn cờ `upstream` ("upstream T001 was rejected …, review again"). `reject`/`revert` in cảnh báo, `accept` chỉ cảnh báo chứ không chặn; cờ tự gỡ khi task phụ thuộc chạy lại.
- `board handoff`: tóm tắt cho lead của phiên sau: các feature (thư mục spec) và số dòng chưa `done` trong `plan.md`, bảng task kèm mọi cờ, dispatcher có chạy không, final guard, và danh sách lệnh nên chạy tiếp theo trạng thái (orphaned → `dispatch --detach`, damaged → `restore`, needs_answer → `answer`, submitted → review, xong hết → `final-guard`, Step 5, `archive`).
- Lead tự sửa file sau khi worker nộp: task bị cờ `damaged` và `accept` từ chối. `board adopt <id> [path...]` nhận chính các file lead đã sửa vào trạng thái của task (chỉ các file đó, ghi lại trong `show`) rồi `accept` chạy bình thường; `accept --force` bỏ cả kiểm tra, chỉ dùng khi thật sự muốn.
- Mục `## Review`: `show` đánh số từng mục `- [ ]`. `accept --checked` (cả checklist) hoặc `--checked-items 1,3` (chỉ các mục đó) cho mục lead tự kiểm; mục lead không kiểm được (nhìn giao diện, thiết bị, dịch vụ thật) thì `--deferred N`: vẫn accept nhưng task mang cờ `[deferred]`, `handoff` và báo cáo cuối liệt kê để người dùng kiểm tay.
- Dispatcher chạy `--detach` sống sau phiên lead nhưng không báo ai khi xong: nếu harness chạy được lệnh nền có thông báo, chạy thêm `board wait` theo cách đó (lệnh tự in nhắc điều này).
- Worktree: worktree mới của `git worktree add` thường thiếu `.delegate/` (git-ignore). Khi thiếu, board dùng `.delegate/` của worktree chính (config, rules, policy), còn board và `plan_dir` nằm ở worktree hiện tại (`board doctor` ghi "shared from the main worktree").
- Tùy chọn trong `[board]`: `auto_restore_victims = true` tự `restore` file của task xong khi diff của một task worker khác thật sự đã đụng file đó (cờ `damaged` có `culprit_files`), chỉ khi patch áp sạch; file mà lead sửa, hay task chỉ chạy cùng lúc mà không đụng file, không bao giờ bị hoàn lại tự động. Cờ `auto_restored` không tự gỡ: lead xem rồi `accept`. `warn_tokens` gắn cờ `tokens` khi một task tốn quá ngưỡng. `max_tokens` giết một lần chạy worker vượt ngưỡng và không retry, nhưng chỉ có tác dụng khi CLI của worker báo usage **trong lúc chạy**; phần lớn chỉ báo lúc kết thúc (khi đó dùng `warn_tokens`), và số token do mỗi CLI tự tính nên không so sánh được giữa các driver (ví dụ claude cộng cả cache). `board doctor` nhắc điều này khi đặt `max_tokens`.
- Tách lệnh shell có tính đến dấu nháy: `Select-String -Pattern "a|move"` là một lệnh, không bị tách thành lệnh `move` rồi báo nhầm là phá hủy.
- Context files: spec có mục `## Context files` (danh sách `` `path` `` hoặc `` `path:L10-L40` ``) thì board dán nội dung hiện tại của các file đó (đánh số dòng) vào cuối brief, để worker khỏi tự dò file (phần tốn token nhất khi chạy thật). Giới hạn tổng `board.context_max_kb` (mặc định 64): vượt thì phần sau bị cắt kèm ghi chú. `add` cảnh báo khi file không tồn tại, range vượt quá file hoặc vượt giới hạn. `list` hiện số dòng đổi trong scope (`+12/-3`, mọi vòng); `show` hiện token từng lần chạy, tổng dòng đổi và token/dòng đổi.
- Review và Smoke: mục `## Review` (checklist cho lead) được `show` in ra, và `accept` đòi `--checked` khi spec có mục này. `## Smoke (after: T001,T002)` cho board tự chạy khối lệnh Smoke khi các task đó và chính task này đều đã accepted (chạy ngay trong lệnh `accept` cuối cùng, log `<id>.smoke.log`); `list` hiện `smoke ok` / `smoke FAIL`, `board smoke <id>` chạy lại. `## Smoke` không có `(after: …)` giữ hành vi cũ: lead tự chạy.
- Worker hỏi lead: khi spec mơ hồ mà đoán sai sẽ ra kết quả khác, worker dừng trước khi sửa file và kết thúc bằng `WORKER QUESTION <id>`. Task chuyển sang `needs_answer` (không còn tính là open nên `board wait` trả về), Verify không chạy. Lead trả lời bằng `board answer <id> <answer.md>`: task vào hàng chờ lại, brief lần sau có câu hỏi kèm câu trả lời, không tính là một vòng sửa.
- Kiểm report: board tách report thành các field `Files`, `Verify`, `Behaviour changes`, `Notes` (lưu ở `report_fields`) và ghi vào `report_issues` những gì thiếu hoặc lệch: thiếu field, `Verify` không có output, file đổi trong scope mà `Files:` không khai, file khai mà không đổi. `list` hiện `report ok` / `report ?`, `show` in từng `warning:`. Report lỗi không làm task chạy lại; lead quyết định.
- Khóa scope: scope của task `in_progress` / `needs_answer` thuộc về worker. `board locked` liệt kê các scope đó, `board locked <path>` trả exit 1 nếu path nằm trong một scope. Với lead Claude Code, `init` thêm hook PreToolUse `board check-edit` vào `.claude/settings.json` (merge, không ghi đè phần khác) để chặn lead sửa file trong scope đang khóa; hook bỏ qua khi chạy trong worker (`BOARD_WORKER=1`). Lệnh hook trỏ kit qua `$CLAUDE_PROJECT_DIR` nên vẫn chạy khi shell của session đang ở thư mục con.
- Soát thay đổi hành vi: report của worker có dòng bắt buộc `Behaviour changes:`. `show` liệt kê các dòng khai báo hàm/class bị đổi (ngoài file test) để so với dòng đó, và cảnh báo khi report thiếu dòng này.
- Chạy song song: `dispatch --parallel N` (hoặc `board.parallel`) chạy tối đa N task cùng lúc trên cùng working tree, chỉ khi scope của chúng không giao nhau (một path chứa path kia là giao). Task không có scope chạy một mình. Thứ tự giữa các task scope rời nhau không được đảm bảo: task cần kết quả của task khác thì `add --after <id>`. Không dùng git worktree vì các thư mục bị ignore (`.venv`, `node_modules`) sẽ phải cài lại cho mỗi worktree.
- Env: board bỏ `VIRTUAL_ENV` của chính nó (env của `uv run --script`) khỏi env của worker và Verify/Guard, nên `uv run` trong project không còn cảnh báo lệch `.venv`.
- Windows: đọc/ghi file board có retry khi file đang bị process khác mở (WinError 5/32); file tạm riêng theo PID nên lead và dispatcher không giẫm lên nhau.
- Chống đệ quy: worker chạy với `BOARD_WORKER=1`, mọi lệnh ghi lên board đều từ chối khi gặp biến này.
- Log mỗi lần chạy: `.plan/board/<id>-r<vòng>-a<lần>.{brief.md,out.log,err.log}`.

## Phát triển

```powershell
uv run -q --with pytest --with psutil pytest tests -q
```

Driver `agy` đã chạy thật. Driver `claude` đã được test với luồng event giả lập. Driver `codex` và `gemini` viết theo định dạng JSONL đã công bố của hai CLI này nhưng chưa chạy thật trên máy này, nên lần đầu dùng hãy xem `out.log` để đối chiếu.
