### etl_GDT read API

Flask API đọc dữ liệu đã ETL trong Supabase Postgres. Dùng để hệ thống khác lấy dữ liệu qua HTTP/JSON.

#### Chạy

```powershell
.\.venv\Scripts\python.exe -m pip install -r api/requirements.txt
.\.venv\Scripts\python.exe api/app.py
```

Mặc định: `http://127.0.0.1:8000`

Đổi host/port trong `.env`:
```env
API_HOST=127.0.0.1
API_PORT=8000
# API_KEY=CHANGE_ME
```

API dùng `API_DATABASE_DSN` nếu được cấu hình, sau đó đến `ETL_BUSINESS_DSN`
và các biến `SUPABASE_*`. Áp dụng [SQL khởi tạo](../README.md#database-setup)
để có đủ bảng cho các endpoint nghiệp vụ và nhật ký ETL.

#### Endpoints

| Method | Path | Mô tả |
|---|---|---|
| GET | `/` | danh sách endpoint |
| GET | `/health` | kiểm tra API + DB |
| GET | `/api/v1/summary` | số lượng customers/products/orders, doanh thu, run gần nhất |
| GET | `/api/v1/customers` | danh sách khách hàng (`limit`, `offset`, `q`, `status`, `country`) |
| GET | `/api/v1/customers/<id>` | 1 khách hàng + 100 đơn gần nhất |
| GET | `/api/v1/products` | danh sách sản phẩm (`limit`, `offset`, `q`, `category`, `currency`) |
| GET | `/api/v1/products/<id>` | 1 sản phẩm + 100 đơn gần nhất |
| GET | `/api/v1/orders` | đơn hàng (`limit`, `offset`, `customer_id`, `product_id`, `status`, `from`, `to`) |
| GET | `/api/v1/orders/<id>` | 1 đơn + thông tin khách + sản phẩm |
| GET | `/api/v1/order-details` | join orders + customers + products (`q`, `status`, `customer_id`, `product_id`, `from`, `to`) |
| GET | `/api/v1/etl/runs` | lịch sử chạy ETL (`limit`, `offset`), gồm counters incremental |
| GET | `/api/v1/etl/deltas` | delta plan (`entity`, `action`, `status`, `batch_id`) |
| GET | `/api/v1/etl/schema-drift` | cột thêm/xóa/đổi tên/không map (`entity`, `status`, `severity`, `batch_id`) |
| GET | `/api/v1/etl/rejects` | dòng bị từ chối (`batch_id`, `transform`) |

Các endpoint list/detail mặc định ẩn bản ghi đã xóa mềm (`deleted_at`).
Thêm `include_deleted=1` để xem cả bản ghi đã xóa.

Phân trang mặc định `limit=50`, tối đa `200`. Response dạng:

```json
{
  "data": [ ... ],
  "meta": {"limit": 50, "offset": 0, "count": 50, "total": 70}
}
```

#### Ví dụ

```bash
curl http://127.0.0.1:8000/health
curl "http://127.0.0.1:8000/api/v1/summary"
curl "http://127.0.0.1:8000/api/v1/customers?limit=5&q=nguyen"
curl "http://127.0.0.1:8000/api/v1/orders?status=completed&from=2024-01-01"
curl "http://127.0.0.1:8000/api/v1/order-details?limit=10"
curl "http://127.0.0.1:8000/api/v1/etl/runs?limit=5"
curl "http://127.0.0.1:8000/api/v1/etl/deltas?limit=10&status=applied"
curl "http://127.0.0.1:8000/api/v1/etl/schema-drift?limit=10"
curl "http://127.0.0.1:8000/api/v1/etl/rejects?limit=10"
curl "http://127.0.0.1:8000/api/v1/customers?include_deleted=1"
```

Nếu đặt `API_KEY`:
```bash
curl -H "X-API-Key: secret" http://127.0.0.1:8000/api/v1/summary
```

#### API key

Bật/tắt trong `.env`:
```env
API_KEY=<openssl rand -hex 32>
```

- Tất cả endpoint `/api/v1/*` yêu cầu header `X-API-Key`.
- `/` và `/health` vẫn công khai (dùng cho health check).
- Sai/thiếu key → `401 {"error":"unauthorized","hint":"send X-API-Key"}`.
- Sửa `API_KEY` trong `.env` và khởi động lại API để đổi key.
- Tạo key mới: `openssl rand -hex 32`.
- Để trống `API_KEY=` nếu muốn tắt xác thực (chỉ nên làm khi chạy localhost).

#### Test bằng Postman

1. Mở Postman → **Import** → chọn file `api/etl_gdt.postman_collection.json`.
2. Chọn collection **etl_GDT API** → tab **Variables**:
   - `baseUrl` = `http://127.0.0.1:8000`
   - `apiKey` = giá trị `API_KEY` trong `.env`
3. Chọn từng request → **Send**.
4. Query params nằm ở tab **Params**, header `X-API-Key: {{apiKey}}` đã có sẵn ở tab **Headers**.
5. Request **14 - Auth check** gửi key sai và trả `401` khi API đã bật xác thực.

Thứ tự test gợi ý:

| # | Request | Kỳ vọng |
|---|---|---|
| 00 | Health | `200`, `database: up` |
| 02 | Summary | `200`, có `counts` + `last_run` |
| 03 | Customers | `200`, có `data` + `meta.total` |
| 04 | Customer detail | `200`, có `orders` |
| 07 | Orders | `200`, lọc theo `status` |
| 09 | Order details | `200`, có `customer_name` + `product_name` |
| 10 | ETL runs | `200`, có lịch sử chạy |
| 11 | ETL deltas | `200`, có `changed_columns` |
| 12 | ETL schema drift | `200`, có cột thay đổi |
| 13 | ETL rejects | `200`, có dòng bị từ chối |
| 14 | Wrong key | `401`, `error: unauthorized` |

Lỗi thường gặp:
- `401` → chưa điền `apiKey` hoặc key sai.
- `Connection refused` → chạy `api/app.py` và kiểm tra cổng `API_PORT`.
- `404` → sai `customer_id` / `product_id` / `order_id`.

