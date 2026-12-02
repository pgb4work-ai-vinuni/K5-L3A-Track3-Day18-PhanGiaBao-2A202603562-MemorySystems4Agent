# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Phan Gia Bảo
- MSSV: 2A202603562
- Link repo và commit code đã chạy: https://github.com/pgb4work-ai-vinuni/K5-L3A-Track3-Day18-PhanGiaBao-2A202603562-MemorySystems4Agent — commit: [điền hash sau khi commit bài nộp]
- Môi trường chạy log trong `lab/results/`: Linux, Python 3.10.12, dependency từ `lab/config/requirements.txt` (pytest 8.4.2, python-dotenv 1.0.1, tabulate 0.9.0). Đã chạy đối chứng trên Windows / PowerShell / Python 3.12.5 trong `.venv` của repo: kết quả test và hai bảng benchmark giống hệt từng số.
- Lệnh (PowerShell, từ root repo):

```powershell
.venv\Scripts\Activate.ps1
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); $env:PYTHONUTF8 = "1"   # để log tiếng Việt không lỗi font
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py                      # FROZEN OK: 39/39
python lab/tools/test_lab.py lab/tests/autograder -q 2>&1 | Tee-Object lab/results/pytest-core.txt     # 27 passed, exit 0
python lab/tools/test_lab.py lab/tests/student -q 2>&1 | Tee-Object lab/results/pytest-student.txt     # 8 passed, exit 0
python lab/src/benchmark.py 2>&1 | Tee-Object lab/results/benchmark.txt                                # 2 bảng, exit 0
python lab/tools/test_lab.py -q                                                                       # 55 passed (smoke + core + student)
```

Không cần API key, không gọi mạng; toàn bộ chạy offline và xác định.

## Thiết kế CP1–CP3

**Ba lớp memory, mỗi lớp một nhiệm vụ.**

| Lớp | Nơi lưu | Phạm vi | Hàm chính |
|---|---|---|---|
| Short-term (recent) | RAM, theo thread | Message gần nhất nguyên văn | `CompactMemoryManager.append/context` |
| Persistent `User.md` | `state_dir/profiles/<user>/User.md` | Fact ổn định của một user, qua mọi thread/instance | `UserProfileStore`, `AdvancedAgent._update_profile` |
| Compact summary | RAM, theo thread | Phần lịch sử cũ đã nén | `summarize_messages`, `CompactMemoryManager._compact` |

**Estimator** (`estimate_tokens`): chuẩn hoá NFC + gộp khoảng trắng, rồi `ceil(ký tự / 4)`; chuỗi rỗng = 0. Một hàm duy nhất được dùng cho Baseline, Advanced, compact và benchmark nên các cột so sánh được với nhau. Đây là ước lượng, không phải tokenizer thật (tiếng Việt có dấu thường tốn token hơn con số này).

**Định dạng hồ sơ.** `User.md` là markdown, mỗi fact một dòng `- **Nhãn** (\`key\`): giá trị`, thứ tự field cố định (`render_profile`). Key theo `PROFILE_FIELDS` cộng thêm `hobbies` để sở thích ngoài kỹ thuật (chạy bộ, lo-fi) không ghi đè "Mối quan tâm kỹ thuật". `upsert_facts` ghi đè theo key nên correction thay hẳn giá trị cũ — file không giữ "Đà Nẵng" khi người dùng đã chuyển sang Huế. Riêng `response_style` được gộp trait (`merge_style`): người dùng nói style rải rác qua nhiều câu ("ngắn gọn", "có bullet", "3 bullet"), trait cùng loại (số bullet, loại ví dụ) thì bản mới thay bản cũ.

**Trích fact** (`extract_profile_updates`) là heuristic theo luật, xét từng câu rồi từng mệnh đề (tách theo `, ; :` và "nhưng/chứ/mà"):
- Bỏ câu hỏi và yêu cầu nhắc lại (`is_question`): dấu `?`, từ để hỏi ("ở đâu", "là gì", "con gì"...), và yêu cầu "nhắc lại giúp mình / tóm tắt về mình". Ngoại lệ có chủ đích: "Nhắc lại lần cuối cho chắc: tên X" là người dùng tự khẳng định nên vẫn được lưu.
- Nơi ở: dùng `find_known_locations` (helper) để tìm địa danh, nhưng chỉ coi là nơi ở khi đứng ngay sau tín hiệu "ở / sống ở / sang / nơi ở là", và mệnh đề không có dấu hiệu phủ định hoặc nhiễu ("không còn", "lúc đầu", "chỉ là", "đi họp", "công tác", "nếu", "bạn mình"...). "từ Huế sang Đà Nẵng" → Huế bị loại vì đứng sau "từ". Có fallback cho địa danh ngoài danh sách (từ viết hoa sau "sống ở").
- Nghề: role tiếng Anh (`... engineer/analyst/manager...`) hoặc một số nghề tiếng Việt, bắt buộc đứng sau "là / làm / nghề / sang / thành"; mệnh đề chứa "đùa", "không còn", "đừng", "thông tin cũ", "hay là", "đồng nghiệp" bị bỏ.
- Tên, đồ uống, món ăn, thú cưng, sở thích, style: regex theo cụm cố định ("mình tên là", "đồ uống yêu thích là", "nuôi một bé ...", "mình thích ..."). Sở thích bị lọc nếu là cảm nghĩ tạm thời ("thích tin này", "quan tâm nhất tới...").

**Compact** (`CompactMemoryManager`): sau mỗi `append`, nếu token(summary + recent) > `threshold_tokens` và còn message cũ hơn `keep_messages` thì toàn bộ phần cũ được gộp vào summary và counter của thread đó tăng 1. Ngưỡng là điều kiện kích hoạt, không phải trần. Summary mới được tạo từ `[summary cũ] + message cũ`, nên fact và số message đã nén được kế thừa qua nhiều lần nén. Summary gồm: số message đã nén, một dòng `Fact:` (fact trích từ message user, bản sau ghi đè bản trước) và tối đa 6 gist ~12 từ của message gần nhất.

**Baseline** (`agent_baseline.py`): `SessionState` theo `thread_id`, lưu nguyên văn mọi message và fact trích từ chính thread đó trên RAM. Không tạo `User.md`, không compact. Prompt mỗi lượt = system + toàn bộ lịch sử thread (message hiện tại tính một lần).

**Advanced** (`agent_advanced.py`), thứ tự mỗi lượt trong `_reply_offline`: trích fact → ghi `User.md` → append user vào compact memory → đo prompt (`_estimate_prompt_context_tokens` = system + `User.md` + summary + recent; message hiện tại đã ở trong recent nên không cộng lần nữa) → sinh response từ `User.md` → append assistant → cộng token user + assistant.

**Trả lời offline** (`answer_from_facts`, dùng chung cho cả hai agent): nhận diện field được hỏi từ từ khoá, trả mỗi field một bullet "Nhãn: giá trị" hoặc "chưa được biết". Chỉ in giá trị hiện hành, nên câu trả lời không liệt kê cả nơi cũ lẫn nơi mới. Dùng chung bộ trả lời giúp phép so sánh chỉ khác nhau ở nguồn memory (RAM của thread và `User.md`).

**Tách user/thread và an toàn đường dẫn.** User id được chuẩn hoá thành slug (chỉ giữ chữ/số/`_`/`-`, viết thường). Nếu id bị biến đổi thì thêm hậu tố hash SHA-256 của id gốc, nên `a/b`, `a_b`, `A_B` là ba file khác nhau, `../../x` hoặc `C:\Windows` không thoát khỏi `profiles/`, và tên thiết bị Windows (`CON`) không gây lỗi. `path_for` còn kiểm tra `resolve().is_relative_to(root)` để phòng thủ thêm. Trong Advanced, thread nội bộ khoá theo cặp `(user_id, thread_id)`, nên hai user trùng tên thread không dùng chung lịch sử.

## Hai bảng benchmark CP4

Kết quả từ `lab/results/benchmark.txt` (compact threshold 600 token, keep 4 message):

**Standard** — 10 conversation / 101 lượt / 14 câu recall

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2560 | 14663 | 0.000 | 1.00 | 0 | 0 |
| Advanced | 2527 | 28935 | 1.000 | 5.00 | 622 | 0 |

**Long-Context Stress** — 1 conversation / 16 lượt / 3 câu recall

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2569 | 21970 | 0.000 | 1.00 | 0 | 0 |
| Advanced | 2581 | 9721 | 1.000 | 5.00 | 409 | 9 |

**Công thức và phạm vi đo**

- **Recall**: chuẩn hoá NFC + `casefold()` cả câu trả lời và chuỗi kỳ vọng. Đủ tất cả chuỗi = 1, có một phần = 0.5, không có hoặc expected rỗng = 0. Bảng là trung bình theo câu.
- **Response quality (0–5)** = `3 × (tỉ lệ chuỗi kỳ vọng xuất hiện)` + `1` nếu câu trả lời không chứa cụm né ("chưa được biết", "không biết"...) + `1` nếu khác rỗng và ≤ 80 token ước lượng (ngắn gọn đúng style người dùng). Câu trả lời rỗng = 0. Đây là heuristic, không phải đánh giá ngữ nghĩa của một LLM. Baseline được 1.0 vì trả lời ngắn nhưng toàn "chưa được biết".
- **Agent tokens only**: tổng token user + assistant của mọi lượt, cả training và recall; không cộng lịch sử lặp lại.
- **Prompt tokens processed**: tổng context thực dùng ở mọi lượt (system + profile + summary + recent/lịch sử), cả lượt recall.
- **Memory growth**: tổng kích thước `User.md` của mọi user trong suite, sau trừ trước. Baseline = 0.
- **Compactions**: tổng trên mọi thread của suite, gồm cả thread recall.
- **Giao thức** (`run_agent_benchmark`): mỗi conversation dùng một training thread riêng; ngay sau đó mỗi câu recall dùng một thread mới. Agent chỉ nhận chuỗi câu hỏi; `expected_contains` chỉ đi vào hàm chấm. Hồ sơ được giữ qua các conversation trong cùng suite (conv-03 sửa nơi ở, conv-06 sửa nghề, recall sau đó phải dùng bản mới).
- **Tính lặp lại**: benchmark đã chạy nhiều lần (hai lần trên Windows, một lần trên Linux); hai bảng giống hệt nhau từng số. Bản `lab/results/benchmark.txt` cuối cùng trùng khớp từng dòng với lần chạy đối chứng trên Linux (chỉ khác ký tự xuống dòng CRLF/LF).
- **State sạch**: mỗi suite chạy trong một `tempfile.TemporaryDirectory` mới (`dataclasses.replace(config, state_dir=...)`), với hai agent mới và cùng input, cùng thứ tự. Benchmark không đọc và không xoá `state/` của repo. Đã kiểm tra: chạy hai lần cho output giống hệt từng byte; cố ý để sẵn một hồ sơ sai trong `LAB_STATE_DIR` rồi chạy lại thì kết quả vẫn không đổi.

## Phân tích và test CP5

**Recall qua instance mới.** Baseline đạt 0/14 và 0/3 dù vẫn nhớ đúng trong thread đang dùng (kiểm tra thủ công: hỏi lại trong training thread trả đúng "DũngCT, cà phê sữa đá"). Advanced đạt 1.0 vì mỗi câu recall chạy ở thread mới nhưng đọc `User.md` từ đĩa; test `test_advanced_recalls_after_instance_restart` và test cá nhân `test_cross_session_recall` tạo instance mới để chắc rằng memory không chỉ nằm trong RAM.

**Tại sao Advanced tốn hơn ở hội thoại ngắn.** Ở Standard, prompt của Advanced là 28 935, gần gấp đôi Baseline (14 663). Mỗi lượt Advanced phải mang theo `User.md` (tới ~150 token khi hồ sơ đầy), trong khi mỗi thread chỉ ~11 lượt câu ngắn nên tổng context chưa bao giờ vượt ngưỡng 600 → 0 lần compact. Lợi ích của Advanced ở đây là recall, không phải tiết kiệm token. Với hội thoại ngắn có thể cân nhắc chỉ chèn những field liên quan tới câu hỏi thay vì cả file.

**Compact ở thread dài.** Ở Stress, mỗi lượt user dài ~150 token. Baseline xử lý lại toàn bộ lịch sử nên prompt tăng gần như bậc hai theo số lượt (21 970). Advanced compact 9 lần, prompt mỗi lượt bị chặn quanh ngưỡng + profile, tổng còn 9 721 (≈ 44% Baseline) mà recall vẫn 1.0. Agent tokens của hai bên gần bằng nhau (2 569 và 2 581) vì cùng input và câu trả lời đều ngắn. Cột này không phản ánh chi phí context; chi phí thật nằm ở cột prompt.

**Correction.** Standard có hai correction: Đà Nẵng → Huế (conv-03) và backend → MLOps engineer (conv-06), kèm câu "đừng nói backend engineer nữa". Stress có Huế → Đà Nẵng và hai nhiễu: product manager là câu đùa, Hà Nội là nơi đi họp. Mọi câu recall sau correction đều trả đúng bản mới và không nhắc giá trị cũ (xem phần chi tiết trong `benchmark.txt`). Test `test_correction_questions_and_noise` kiểm tra cả việc giá trị cũ *không* xuất hiện. Đây là điểm quan trọng: một câu trả lời liệt kê cả Huế lẫn Đà Nẵng vẫn có thể đạt recall chuỗi nhưng sai ý nghĩa.

**Memory growth.** `User.md` của DũngCT tăng lên 622 byte sau 10 phiên (9 field), stress 409 byte (5 field). Nhờ ghi đè theo key, file tăng theo *số field* chứ không theo *số lượt*. Nếu lưu nguyên văn mọi câu khẳng định thì file sẽ phình tuyến tính và prompt Advanced tăng theo.

**Rủi ro và giới hạn.**
- Trích fact bằng luật nên phụ thuộc cách nói. Ví dụ: "Mình đang làm việc ở Đà Nẵng vài tháng" được hiểu là nơi ở (đúng ở stress), nhưng "làm việc ở Hà Nội tuần này" cũng sẽ bị hiểu là nơi ở nếu không có từ "họp/công tác". Câu đùa hoặc phủ định không nằm trong danh sách từ khoá có thể lọt qua.
- Một fact sai đã vào `User.md` sẽ được lặp lại ở mọi thread sau cho tới khi có correction: lỗi persistent nguy hiểm hơn lỗi trong một thread.
- Summary là heuristic: chỉ giữ fact thuộc schema và gist ~12 từ, nên chi tiết số liệu (Mach 1.1, 80% El Nino trong stress) bị mất sau khi nén. Recall không đo phần này nên điểm 1.0 không chứng minh summary giữ đủ nội dung.
- Recall và quality dựa trên so khớp chuỗi, token là ước lượng `ký tự/4` chứ không phải hoá đơn API; offline là mô phỏng xác định, không đo chất lượng của một LLM thật.
- `interests` có thể dính giá trị không thuộc kỹ thuật ("Python, AI ứng dụng và cà phê sữa đá") vì câu gốc gộp nhiều thứ.

**Test cá nhân** (`lab/tests/student/test_agents.py`, marker `cp5`, mỗi test dùng `tmp_path` và `make_config` với threshold 120 / keep 2):

1. `test_user_markdown_read_write_edit`: tạo, đọc lại bằng store mới, `edit_text` chỉ thay lần đầu, chuỗi không có trả False, hai user không lẫn, `file_size` đúng số byte UTF-8; qua agent thì correction Hải Phòng → Cần Thơ không để lại giá trị cũ trong file.
2. `test_compact_trigger`: ≥ 2 lần compact, recent đúng 2 message cuối theo thứ tự, tên "Hoàng Yến" còn trong summary sau nhiều lần nén, summary ngắn hơn phần lịch sử đã thay, thread khác có counter 0.
3. `test_cross_session_recall`: dữ liệu ngoài dataset (Bảo Trân, Quy Nhơn, data engineer, bún chả cá). Baseline nhớ trong thread cũ, quên ở thread mới, không tạo `User.md`; Advanced instance mới nhớ đủ 4 fact.
4. `test_compact_reduces_prompt_load_on_long_thread`: 30 lượt dài; Advanced có compact, prompt < ½ Baseline, tổng prompt bằng tổng `prompt_tokens` từng lượt (không bỏ lượt, không đếm đôi), prompt mỗi lượt không tăng tuyến tính.

Bốn ca bổ sung ngoài dataset: correction + câu hỏi + công tác + câu đùa với tên/địa danh/nghề khác; path traversal và id gần giống nhau; các case trích fact riêng lẻ ("viết cho sinh viên" không phải nghề, "bạn mình sống ở" không phải nơi ở); benchmark lặp lại được với state sạch.

**Kiểm chứng test bắt được lỗi.** Tôi cài lỗi vào bản sao của code và chạy lại test cá nhân. Cả 5 lỗi đều bị bắt:

| Lỗi cài vào | Test fail |
|---|---|
| `edit_text` thay mọi lần xuất hiện | `test_user_markdown_read_write_edit` |
| Baseline chia sẻ fact giữa các thread | `test_cross_session_recall`, `test_benchmark_is_repeatable_with_clean_state` |
| Advanced đo prompt như không có compact | `test_compact_reduces_prompt_load_on_long_thread` |
| Không bỏ câu hỏi khi trích fact | `test_extraction_unit_cases` |
| Summary mới không kế thừa summary cũ | `test_compact_trigger` |

Log (mã thoát 0): `lab/results/pytest-core.txt` (27 passed), `lab/results/pytest-student.txt` (8 passed), `lab/results/benchmark.txt` (hai bảng và chi tiết 34 câu trả lời recall của hai agent).

**Lỗi đã tìm được và cách sửa.**
1. Khi chạy extraction trên toàn bộ dataset, câu "giờ chuyển sang MLOps engineer" bị lưu thành *nơi ở = "MLOps"* (fallback địa danh viết hoa sau "chuyển sang"), và nghề thành "sang MLOps engineer". Sửa: fallback chỉ dùng "chuyển sang sống ở", và bỏ từ đệm không dấu ở đầu role. Kiểm lại: hồ sơ cuối của Standard đúng `MLOps engineer` / `Huế`.
2. "Chiều nay mình sẽ viết phần reflection cho sinh viên" ghi đè nghề thành "sinh viên" (sau conv-08 hồ sơ sai). Sửa: role phải đứng sau "là/làm/nghề/sang/thành". Có unit test riêng.
3. Câu recall stress "Sang thread mới rồi, nhắc lại giúp mình tên..." không được nhận là câu hỏi (cụm yêu cầu nằm giữa câu), nên Advanced chỉ đáp "Mình đã ghi nhận." và recall stress là 0.67. Sửa: nhận "nhắc lại giúp / cho mình biết" ở mọi vị trí. Kiểm lại: recall stress 1.0, và "Nhắc lại lần cuối cho chắc: tên X" vẫn được lưu là fact.

## Bonus và tự đánh giá

Không thực hiện bonus (B1 confidence threshold, B2 memory decay, B3 live mode). `confidence_threshold` trong config chưa được dùng; `_maybe_build_langchain_agent` của hai agent vẫn để `NotImplementedError` như scaffold (hàm tuỳ chọn, không được gọi ở đường offline).

| Mã | Tiêu chí | Tối đa | Tự chấm | Ghi chú |
|---|---|---:|---:|---|
| C1 | Estimator | 5 | 5 | Test cp1 pass, dùng chung mọi nơi |
| C2 | CRUD + đường dẫn | 10 | 10 | Path traversal, id va chạm, Windows reserved |
| C3 | Compact | 15 | 14 | Kế thừa fact; summary mất chi tiết số liệu ngoài schema |
| C4 | Baseline + counter | 10 | 10 | |
| C5 | Persistent recall | 15 | 15 | Recall 1.0 cả hai suite, instance mới |
| C6 | Correction, nhiễu, tách user | 10 | 9 | Luật từ khoá có thể sót cách nói lạ |
| C7 | Định nghĩa chỉ số | 10 | 9 | Quality là heuristic đơn giản |
| C8 | Giao thức benchmark | 10 | 10 | State tạm, lặp lại giống hệt |
| C9 | Test cá nhân | 5 | 5 | 4 + 4 test, kiểm chứng bằng cài lỗi |
| C10 | Báo cáo + bằng chứng | 10 | 9 | Log chạy trên máy cá nhân; commit hash điền khi nộp |
| | **Tổng** | **100** | **96** | Bonus: **0/10** |

## AI, tài liệu tham khảo và khó khăn

**Công cụ AI.** Tôi dùng Claude (Anthropic, ứng dụng Claude) trong cả bài: đọc đề và tóm tắt checkpoint; viết phần lớn code của bốn module `memory_store.py`, `agent_baseline.py`, `agent_advanced.py`, `benchmark.py`; viết test cá nhân; chạy test/benchmark, sinh log; soạn bản nháp báo cáo này. Cách tôi kiểm chứng: chạy autograder và test cá nhân, chạy extraction trên toàn bộ hai dataset để đọc hồ sơ sinh ra (từ đó phát hiện ba lỗi ở trên), chạy benchmark hai lần và với state bẩn, và cài lỗi có chủ đích để chắc test cá nhân bắt được. Tôi đã đọc lại code và tự giải thích được các quyết định thiết kế: ghi đè theo key cho correction, xét theo mệnh đề, summary chồng lên summary, đếm prompt sau khi append message hiện tại.

**Tài liệu tham khảo.** Tài liệu trong repo: `docs/contracts.md`, `docs/CHECKPOINTS.md`, `docs/student_guide.md`, `docs/RUBRIC.md`, helper `lab/src/vi_text.py`. Không dùng nguồn ngoài.

**Sự cố khi lưu log.** Lần đầu chạy `benchmark.py | Tee-Object` trên PowerShell, tiếng Việt trong `benchmark.txt` bị lỗi font ("Chi tiết" thành "Chi tiß║┐t"), vì PowerShell giải mã output của Python bằng code page của console thay vì UTF-8. Số liệu không bị ảnh hưởng. Tôi không sửa tay log mà chạy lại benchmark sau khi đặt `[Console]::OutputEncoding` sang UTF-8 và `PYTHONUTF8=1`; bản log hiện tại là từ lần chạy lại đó.

**Khó khăn.** Phần khó nhất là phân biệt fact thật với nhiễu trong tiếng Việt tự nhiên: cùng mẫu "ở X" có thể là nơi ở, nơi đi họp hoặc ví dụ cũ. Tôi chọn xét theo mệnh đề với danh sách dấu hiệu phủ định/nhiễu thay vì regex cho cả câu. Cách này dễ giải thích và kiểm thử, đổi lại phải chấp nhận bỏ sót các cách nói nằm ngoài danh sách. Hướng cải thiện là dùng LLM để trích fact kèm confidence (bonus B1/B3).
