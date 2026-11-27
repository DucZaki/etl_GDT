# LUNEVA ETL Pipeline (Google Drive -> Apache Hop -> Staging DB -> Business DB)

## Kiến trúc tổng thể

```text
Google Drive (LUNEVA 16 & LUNEVA 18, sheet LadiPageMP / LadiPageGD)
  └─► Apache Hop Workflow (workflows/main_etl.hwf)
        ├─► [Chạy lần đầu] Init Staging DB (sql/staging/01_init_staging.sql) -> tạo staging_initialized.flag
        ├─► [Các lần sau]  Bỏ qua Init Staging DB
        ├─► 1. Extract Drive -> Staging DB (mapping theo tên cột, lưu raw + mapped)
        ├─► 2. Validate & Flag Delta (chuẩn hóa, phát hiện trùng, gắn cờ NEW / UPDATED / UNCHANGED / INVALID)
        ├─► 3. Write ETL Logs (ghi etl_run_log, etl_delta_log, etl_rejects, etl_schema_drift + file logs/batches/)
        └─► 4. Load Business DB (INSERT/UPDATE vào public.luneva_16_orders & public.luneva_18_orders)
```

## Giải pháp xử lý thay đổi cột & cập nhật dữ liệu

- **Khóa định danh**: dùng cột **`Data Code`** làm Natural Unique Key trên cả Staging DB và Business DB; mỗi bảng Business DB (`luneva_16_orders`, `luneva_18_orders`) có thêm `id BIGSERIAL PRIMARY KEY` nội bộ.
- **Gắn cờ đồng bộ (`sync_flag`)**:
  - `NEW`: `Data Code` chưa có trong `stg_row_snapshot` -> `INSERT` sang Business DB.
  - `UPDATED`: `Data Code` đã có nhưng `row_hash` (SHA-256) thay đổi -> `UPDATE` đúng dòng đó và tăng `row_version`.
  - `UNCHANGED`: `row_hash` giống hệt -> bỏ qua không ghi lại Business DB.
  - `INVALID`: thiếu `Data Code`, trùng `Data Code` trong cùng batch, hoặc sai định dạng ngày/SĐT/link -> đẩy vào `etl_rejects`.
- **Hoán đổi vị trí / đổi tên / thêm / bớt cột**:
  - Ánh xạ theo tiêu đề Row 1 đã chuẩn hóa + `aliases` + fuzzy matching (`config/mapping.yml`), không phụ thuộc thứ tự cột.
  - Cột ngoài danh sách được ghi nhận vào `etl_schema_drift` và lưu ở `raw_payload` của Staging DB nhưng không đẩy sang Business DB.
  - Cột tùy chọn bị xóa khỏi file nguồn không ghi đè `NULL` lên giá trị đang có trong Business DB.

## Lệnh vận hành nhanh (Windows)

```powershell
# Chạy unit test
.\.venv\Scripts\python.exe -m pytest -q

# Đồng bộ cấu hình .env sang Hop metadata & lịch chạy
.\.venv\Scripts\python.exe -m etl.cli sync-config

# Chạy 1 lượt ETL bằng Apache Hop CLI
.\scripts\run_once.cmd

# Chạy theo lịch cấu hình trong .env (ETL_SCHEDULE_MODE / ETL_SCHEDULE_MINUTES / ETL_SCHEDULE_DAILY_AT)
.\scripts\run_scheduler.cmd

# Khởi chạy REST API trigger & tra cứu (http://127.0.0.1:8000)
.\.venv\Scripts\python.exe api\app.py

# Lắng nghe thay đổi file trên Google Drive
.\.venv\Scripts\python.exe scripts\drive_watcher.py

# Mở Apache Hop GUI
.\scripts\start_hop_gui.cmd
```

## API Trigger & Tra cứu

Gửi header `X-API-Key: <API_KEY>` cho các endpoint `/api/*`:

- `GET /health`
- `POST /api/v1/etl/trigger` (body tùy chọn `{"wait": true}`)
- `GET /api/v1/summary`
- `GET /api/v1/luneva-16` / `GET /api/v1/luneva-16/<data_code>`
- `GET /api/v1/luneva-18` / `GET /api/v1/luneva-18/<data_code>`
- `GET /api/v1/etl/runs`, `/api/v1/etl/deltas`, `/api/v1/etl/rejects`, `/api/v1/etl/schema-drift`
