# LUNEVA Hybrid ETL (Google Drive -> Apache Hop -> Staging DB -> Business DB)

## Kiến trúc tổng thể (Hybrid Apache Hop + Delta Flagging)

```text
Google Drive (LUNEVA 16 & LUNEVA 18, sheet LadiPageMP / LadiPageGD)
  └─► Apache Hop Workflow (workflows/main_etl.hwf)
        ├─► Check Staging Initialized (TABLE_EXISTS trên Staging DB: public.stg_luneva_16)
        │     ├─► [Chưa có] Init Staging Schema (sql/staging/01_init_staging.sql)
        │     └─► [Đã có]   Bỏ qua Init Staging Schema
        ├─► 1. Fetch Drive -> CSV (etl.cli fetch-drive: tải Excel, mapping động, so hash với Staging DB gắn cờ NEW / UPDATED / UNCHANGED)
        ├─► 2. Stage & Validate (pipelines/01_stage_and_validate.hpl: lọc chỉ giữ NEW/UPDATED -> chuẩn hóa -> khử trùng -> Upsert Staging DB; thiếu Data Code ghi logs/rejects_*.log)
        ├─► 3. Staging -> Business (pipelines/02_staging_to_business.hpl: chỉ đọc dòng NEW/UPDATED -> Insert/Update vào public.luneva_16_orders & public.luneva_18_orders)
        ├─► Mark Staging Synced (cập nhật sync_flag = 'UNCHANGED' trên Staging DB)
        └─► 4. Cleanup Temp CSV (khi có lỗi ghi vào logs/etl_errors.log; không lưu bảng log trên Business DB)
```

## Lệnh vận hành nhanh (Windows)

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
