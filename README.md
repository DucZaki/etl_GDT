# LUNEVA Hybrid ETL (Google Drive -> Apache Hop -> Staging DB -> Business DB)

## Kiến trúc tổng thể (Hybrid Apache Hop)

```text
Google Drive (LUNEVA 16 & LUNEVA 18, sheet LadiPageMP / LadiPageGD)
  └─► Apache Hop Workflow (workflows/main_etl.hwf)
        ├─► [Chạy lần đầu] Init Staging DB (sql/staging/01_init_staging.sql) -> tạo staging_initialized.flag
        ├─► [Các lần sau]  Bỏ qua Init Staging DB
        ├─► 1. Fetch Drive -> CSV (etl.cli fetch-drive: tải Excel & mapping động theo header Row 1)
        ├─► 2. Stage & Validate (pipelines/01_stage_and_validate.hpl: Hop làm sạch, lọc trùng/thiếu Data Code -> stg_luneva_16, stg_luneva_18; dòng thiếu Data Code ghi ra logs/rejects_*.log)
        ├─► 3. Staging -> Business (pipelines/02_staging_to_business.hpl: Hop Insert/Update vào public.luneva_16_orders & public.luneva_18_orders)
        └─► 4. Cleanup Temp CSV (khi có lỗi ghi vào logs/etl_errors.log; không lưu bảng log trên Business DB)
```

## Xử lý thay đổi cột & cập nhật dữ liệu

- **Business DB chỉ chứa 2 bảng dữ liệu đích**: `public.luneva_16_orders` và `public.luneva_18_orders`, không lưu bảng log trên Business DB. Toàn bộ các bảng trên cả Staging DB và Business DB đều bật Row Level Security (RLS).
- **Khóa định danh**: dùng cột **`Data Code`** làm Natural Unique Key; mỗi bảng Business DB có thêm `id BIGSERIAL PRIMARY KEY`.
- **Upsert tự động bằng Apache Hop**: `InsertUpdate` so khớp theo `data_code`; dòng mới được `INSERT`, dòng trùng `data_code` có thay đổi được `UPDATE`.
- **Hoán đổi vị trí / đổi tên / thêm / bớt cột**:
  - Ánh xạ theo tiêu đề Row 1 đã chuẩn hóa + `aliases` + fuzzy matching (`config/mapping.yml`), không phụ thuộc thứ tự cột.
  - Cột ngoài danh sách được ghi nhận vào `stg_schema_drift` (Staging DB) nhưng không đẩy sang Business DB.
  - Cột `Capture Form` chỉ đọc đúng cột có header `"Capture Form"` (không fallback cột liền kề).
  - Log chỉ ghi ra file `logs/etl_errors.log` (và `logs/rejects_*.log` nếu có dòng thiếu `Data Code`) khi phát sinh lỗi; lượt chạy sạch không ghi file log thừa.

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
- `GET /api/v1/etl/trigger/status`
- `GET /api/v1/summary`
- `GET /api/v1/luneva-16` / `GET /api/v1/luneva-16/<data_code>`
- `GET /api/v1/luneva-18` / `GET /api/v1/luneva-18/<data_code>`
- `GET /api/v1/etl/errors`
