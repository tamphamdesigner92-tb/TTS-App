# APP_STRUCTURE

Tài liệu cập nhật ngày 2026-06-08 cho workspace `E:\Dev\Web App\Web\TTS`.

## Tổng quan

Ứng dụng chính nằm trong `vi-tts-app/`. Các thư mục `F5-TTS/`, `venv/`, `Vi-F5-TTS-model/` và `pretrained/` ở cấp workspace là dependency/source/cache bên ngoài app, không phải frontend/backend chính của Vi-TTS Studio.

```text
TTS/
├── APP_STRUCTURE.md
├── F5-TTS/                 # Source F5-TTS đã clone/cài editable cho Vi-F5
├── pretrained/             # Cache pretrained ngoài app
├── venv/                   # Python virtualenv dùng để chạy backend
├── Vi-F5-TTS-model/        # Cache/model download ngoài app
└── vi-tts-app/             # Ứng dụng web chính
```

## Ứng dụng chính

```text
vi-tts-app/
├── backend/                # Flask + Socket.IO API server
├── cpp/                    # C++ SRT parser và build artifacts
├── frontend/               # HTML/CSS/vanilla JS frontend
├── models/                 # Model local, vocab, config model
├── reference/              # Reference audio mặc định
├── .numba_cache/           # Runtime cache, không phải source
├── run.bat                 # Launcher Windows
├── run.sh                  # Launcher Linux/macOS
├── stop.bat                # Stop server Windows, giải phóng port 5000
└── stop.sh                 # Stop server Linux/macOS
```

## Backend

```text
vi-tts-app/backend/
├── app.py                  # Flask app, REST API, Socket.IO, auto-load model, PID cleanup
├── audio_merger.py         # Ghép WAV nhỏ thành WAV full theo timestamp SRT, xóa WAV nhỏ sau merge
├── config.py               # Cấu hình host/port, GPU, model registry, voice mode, output
├── file_scanner.py         # Quét folder, tìm SRT, đếm WAV trong tts_output
├── requirements.txt        # Dependency backend
├── srt_parser.dll          # Native parser build từ cpp/
├── srt_processor.py        # Parse SRT bằng C++ parser hoặc fallback Python, tạo output path
├── tts_engine.py           # Wrapper Vi-F5, VieNeu-TTS v2, Valtec/VITS, GPU preflight
├── pretrained/             # Cache pretrained runtime
├── __pycache__/            # Python bytecode cache
├── tts_app.log             # Log runtime
├── dev_server.out.log      # Log stdout khi chạy test/dev background
├── dev_server.err.log      # Log stderr khi chạy test/dev background
└── server.pid              # PID runtime khi server đang chạy
```

Ghi chú runtime:
- `server.pid` chỉ nên tồn tại khi server đang chạy. `stop.bat`/`stop.sh` dùng file này để dừng đúng tiến trình.
- Nếu `srt_parser.dll` lỗi hoặc thiếu dependency, backend fallback sang Python parser.
- Log backend được cấu hình UTF-8 để giảm lỗi Unicode khi log tiếng Việt trên Windows/PowerShell.

## Frontend

```text
vi-tts-app/frontend/
├── index.html              # Markup ứng dụng
├── style.css               # Giao diện responsive
└── app.js                  # Vanilla JS state, API calls, Socket.IO/polling fallback
```

Frontend hiện quản lý:
- Folder đầu vào và danh sách file `.srt`.
- Preview nội dung SRT đã parse.
- Chọn model TTS: `vi_f5`, `vieneu_v2`, `valtec_vits`.
- Chọn voice mode: `fast` hoặc `quality`.
- Reference audio/text cho chế độ nâng cao.
- Tải model, trạng thái GPU/model/parser.
- Generate/stop, progress, log, toast, modal.
- Socket.IO events `status`, `progress`, `generation_done`; fallback polling `/api/generate/status`.

## Model và reference

```text
vi-tts-app/models/
├── model_last.pt           # Checkpoint mặc định cho Vi-F5
├── pruning_model.pt        # Checkpoint phụ
├── vi-fine-tuned-f5-tts.yaml
└── vocab.txt

vi-tts-app/reference/
└── reference.wav           # Reference audio mặc định
```

Cấu hình liên quan nằm trong `backend/config.py`:
- `MODEL_CHECKPOINT` mặc định trỏ tới `vi-tts-app/models/model_last.pt`.
- `ACTIVE_TTS_MODEL` mặc định là `vi_f5`.
- `VOICE_MODE` mặc định lấy từ `TTS_VOICE_MODE`, fallback `fast`.
- `QUALITY_NFE_STEP` mặc định `48`, dùng cho quality mode.
- `OUTPUT_SUBDIR = "tts_output"`.
- `MERGED_OUTPUT_SUFFIX = "_full"`.

## Output audio

Với mỗi file `.srt`, audio được lưu trong thư mục con cạnh file SRT:

```text
<thu_muc_chua_srt>/
├── example.srt
└── tts_output/
    └── example_full.wav
```

Trong quá trình generate, backend tạo các WAV nhỏ theo từng câu trong `tts_output/`. Sau khi ghép thành file full theo timestamp SRT, `audio_merger.py` xóa các WAV nhỏ và giữ lại file `<srt_stem>_full.wav`.

## C++ parser

```text
vi-tts-app/cpp/
├── CMakeLists.txt
├── make_dll.bat
├── srt_parser.cpp
├── srt_parser.h
├── build/                  # Build output
└── _cmake_build/           # CMake cache/build dir
```

Backend dùng `backend/srt_parser.dll` nếu load được. Nếu không, `srt_processor.py` dùng fallback Python parser để app vẫn chạy.

## API chính

Backend phục vụ frontend static tại:
- `GET /`
- `GET /<asset>`

REST API chính:
- `GET /api/health`
- `GET /api/folders`
- `POST /api/folders`
- `DELETE /api/folders/<idx>`
- `POST /api/scan`
- `GET /api/files`
- `POST /api/files/preview`
- `GET /api/model/status`
- `POST /api/model/load`
- `GET /api/tts-models`
- `POST /api/tts-models`
- `GET /api/voice-mode`
- `POST /api/voice-mode`
- `GET /api/srt/backend`
- `POST /api/srt/reload-lib`
- `GET /api/reference`
- `POST /api/reference`
- `POST /api/test-tts`
- `POST /api/generate`
- `POST /api/generate/stop`
- `GET /api/generate/status`

Socket.IO:
- `connect`
- `disconnect`
- Server emit `status`
- Server emit `progress`
- Server emit `generation_done`

## Launcher và dừng server

Windows:

```bat
vi-tts-app\run.bat
vi-tts-app\stop.bat
```

Linux/macOS:

```bash
./vi-tts-app/run.sh
./vi-tts-app/stop.sh
```

`run.bat`/`run.sh` kích hoạt virtualenv ở `../venv`, vào `vi-tts-app/backend`, rồi chạy `python app.py`.

`stop.bat`/`stop.sh` dừng server bằng `backend/server.pid`. Nếu port 5000 đang được app khác dùng, script chỉ cảnh báo và không kill nhầm tiến trình khác.

## Thư mục không nên sửa thủ công

- `venv/`
- `__pycache__/`
- `.numba_cache/`
- `backend/pretrained/`
- `pretrained/`
- `Vi-F5-TTS-model/.cache/`
- `cpp/build/`
- `cpp/_cmake_build/`
- `*.log`
- `server.pid`

Các thư mục/file trên là dependency, cache, build output hoặc runtime state.
