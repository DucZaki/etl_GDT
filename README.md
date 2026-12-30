# LUNEVA Hybrid ETL (Google Drive -> Apache Hop -> Staging DB -> Business DB)

Hệ thống ETL tự động đồng bộ dữ liệu đơn hàng **LUNEVA 16** và **LUNEVA 18** từ Google Drive (sheet `LadiPageMP`, `LadiPageGD`) qua **Apache Hop 2.20.0** vào 2 database PostgreSQL tách biệt (**Staging DB** và **Business DB**).

---

## Kiến trúc & Luồng hoạt động

```text
Google Drive (LUNEVA 16 & LUNEVA 18, sheet LadiPageMP / LadiPageGD)
  └─► Apache Hop Workflow (workflows/main_etl.hwf)
        ├─► 1. Fetch Drive -> CSV (etl.cli fetch-drive: tải Excel, mapping cột động, đối chiếu data_code + row_hash gắn cờ NEW / UPDATED / UNCHANGED)
        │     └─► lưu CSV lại tại data/incoming/<batch_id>/luneva_orders.csv và schema_drift.csv (không xoá sau khi chạy)
        ├─► 2. Stage & Validate (pipelines/01_stage_and_validate.hpl: chỉ giữ NEW/UPDATED -> nạp dữ liệu thô vào stg_luneva_orders; thiếu Data Code ghi logs/rejects_luneva_16.log)
        ├─► 3. Staging -> Business (pipelines/02_staging_to_business.hpl: đọc NEW/UPDATED từ stg_luneva_orders -> chuẩn hóa -> kiểm tra -> khử trùng -> Insert/Update vào luneva_orders)
        └─► Mark Staging Synced (cập nhật sync_flag = 'UNCHANGED' trên Staging DB; lỗi ở bất kỳ bước nào ghi logs/etl_errors.log)
```

### Điểm nổi bật
- **Mapping cột động (`config/mapping.yml`)**: tự nhận diện khi file Drive đảo cột, đổi tên cột (`aliases` + fuzzy matching), hoặc thêm cột thừa; giữ chặt quy tắc chỉ đọc đúng cột `"Capture Form"`.
- **Delta theo `data_code` + `row_hash`**: dòng mới (`NEW`) được thêm, dòng đổi nội dung (`UPDATED`) được cập nhật lên Business DB, dòng không đổi (`UNCHANGED`) bị bỏ qua ngay đầu pipeline Hop.
- **Bảo mật & sạch sẽ**: Business DB chỉ chứa 1 bảng đích gộp (`luneva_orders`); Staging DB chứa bảng gộp thô (`stg_luneva_orders`), `stg_schema_drift`, `stg_file_state`; toàn bộ bảng trên Staging DB & Business DB đều bật Row Level Security (RLS); log lỗi chỉ ghi ra file `logs/etl_errors.log` và `logs/rejects_*.log` khi phát sinh lỗi.

---

## Cài đặt & Chạy bằng Docker trên máy khác

> Yêu cầu máy mới đã cài **Docker Desktop** (Windows/Mac) hoặc **Docker + Docker Compose** (Linux).

### 1. Clone repo & tạo file `.env`
```bash
git clone https://github.com/DucZaki/etl_GDT.git
cd etl_GDT
cp .env.example .env
```
*(Windows PowerShell dùng: `Copy-Item .env.example .env`)*

Mở file `.env` điền thông tin 2 Supabase DB (`STAGING_DB_*`, `BUSINESS_DB_*`), `API_KEY`, và lịch chạy (`ETL_SCHEDULE_MODE`, `ETL_SCHEDULE_MINUTES`, `ETL_SCHEDULE_DAILY_AT`).

### 2. Build & chạy toàn bộ dịch vụ nền
```bash
docker compose -f docker/compose.yaml up -d --build
```
Lệnh này khởi chạy 3 container:
- `etl-scheduler`: tự động chạy ETL theo lịch trong `.env`.
- `etl-api`: REST API trigger & tra cứu dữ liệu ở cổng `8000` (hoặc `API_PORT`).
- `drive-watcher`: lắng nghe thay đổi file trên Google Drive để tự trigger ETL.

### 3. Các lệnh Docker thường dùng
```bash
# Chỉ chạy 1 lượt ETL thủ công rồi tự thoát
docker compose -f docker/compose.yaml --profile manual run --rm hop-once

# Kiểm tra trạng thái container
docker compose -f docker/compose.yaml ps

# Xem log chạy trực tiếp
docker compose -f docker/compose.yaml logs -f etl-scheduler

# Dừng toàn bộ container
docker compose -f docker/compose.yaml down

# Cập nhật code mới từ GitHub và build lại
git pull origin main
docker compose -f docker/compose.yaml up -d --build
```

---

## Chạy trực tiếp trên Windows (không qua Docker)

```powershell
# Chạy unit test
.\.venv\Scripts\python.exe -m pytest -q

# Đồng bộ cấu hình .env sang Hop metadata & lịch chạy
.\.venv\Scripts\python.exe -m etl.cli sync-config

# Chạy 1 lượt ETL bằng Apache Hop CLI
.\scripts\run_once.cmd

# Chạy theo lịch cấu hình trong .env
.\scripts\run_scheduler.cmd

# Khởi chạy REST API trigger & tra cứu (http://127.0.0.1:8000)
.\.venv\Scripts\python.exe api\app.py

# Lắng nghe thay đổi file trên Google Drive
.\.venv\Scripts\python.exe scripts\drive_watcher.py

# Mở Apache Hop GUI
.\scripts\start_hop_gui.cmd
```

---

## REST API Trigger & Tra cứu

Gửi header `X-API-Key: <API_KEY>` cho các endpoint `/api/*`:

- `GET /health` — Kiểm tra trạng thái Staging DB & Business DB
- `POST /api/v1/etl/trigger` — Trigger chạy `workflows/main_etl.hwf` (body tùy chọn `{"wait": true}`)
- `GET /api/v1/etl/trigger/status` — Xem trạng thái lượt trigger gần nhất
- `GET /api/v1/summary` — Thống kê số dòng hiện có trên Business DB & Staging DB
- `GET /api/v1/orders` / `GET /api/v1/orders/<data_code>` — Tra cứu đơn hàng gộp (hỗ trợ lọc `?dataset=luneva_16|luneva_18`)
- `GET /api/v1/luneva-16` / `GET /api/v1/luneva-16/<data_code>` — Tra cứu đơn LUNEVA 16
- `GET /api/v1/luneva-18` / `GET /api/v1/luneva-18/<data_code>` — Tra cứu đơn LUNEVA 18
- `GET /api/v1/etl/errors` — Đọc log lỗi từ `logs/etl_errors.log`
