# Hướng dẫn luồng đồng bộ Apache Hop

Project có workflow tăng dần [etl_drive_to_db.hwf](../workflows/etl_drive_to_db.hwf).
Các bước dưới đây hướng dẫn luồng nạp đầy đủ
[etl_drive_to_db_full.hwf](../workflows/etl_drive_to_db_full.hwf) và luồng nạp
bảng theo mapping. Chọn một workflow theo lịch cho cùng nguồn và database.

Luồng vận hành lấy ba sheet `customers`, `products` và `orders` từ workbook mẫu trên Google Drive. Apache Hop nạp dữ liệu thô vào staging trên Supabase. Python đọc staging, làm sạch dữ liệu và cập nhật các bảng nghiệp vụ theo khóa chính.

## Luồng hiện tại

~~~mermaid
flowchart LR
    Drive["Workbook Google Drive"] --> Preview["01_check_drive.hpl<br/>Xem trước dữ liệu"]
    Drive --> Load["02_drive_to_supabase.hpl<br/>Nạp ba sheet"]
    Workflow["etl_drive_to_db_full.hwf<br/>Lịch 02:00"] --> Load
    Load --> Stage["public.stg_customers<br/>public.stg_products<br/>public.stg_orders"]
    Stage --> Clean["clean.py<br/>Làm sạch và upsert"]
    Clean --> Business["customers, products, orders"]
    Clean --> Log["Áp dụng SQL phân quyền<br/>và ghi etl_run_log"]
~~~

- [01_check_drive.hpl](../pipelines/drive/01_check_drive.hpl) đọc và xem trước ba sheet. Chọn workbook bằng tham số `GDRIVE_SOURCE_PATH`.
- [02_drive_to_supabase.hpl](../pipelines/drive/02_drive_to_supabase.hpl) nạp ba sheet vào các bảng `public.stg_*` qua kết nối `supabase`. Các bước Table Output dùng `Truncate table` để làm mới staging mỗi lượt. Workflow full truyền tham số `GDRIVE_SOURCE_PATH` vào pipeline.
- Hai pipeline dùng chế độ đọc Excel `POI`. Với workbook `.xlsx` hiện tại trên Drive, chế độ `SAX_POI` từng trả về 0 dòng dù file có dữ liệu.
- [etl_drive_to_db_full.hwf](../workflows/etl_drive_to_db_full.hwf) khởi tạo staging và mở log bằng thời gian của PostgreSQL trước khi chạy pipeline 02. Python chỉ dùng các dòng staging được nạp từ thời điểm đó. Nếu một trong ba sheet thiếu dòng mới, workflow dừng trước khi ghi bảng nghiệp vụ. Khi có dữ liệu, Python chọn một bản ghi đủ điều kiện theo mỗi khóa và chỉ cập nhật khi giá trị sau làm sạch thay đổi. Mỗi lượt có `batch_id` riêng. Hop áp dụng SQL phân quyền rồi chốt trạng thái trong `public.etl_run_log`.

## Thiết lập và chạy bằng Hop GUI

1. Mở terminal trong thư mục repo và cài thư viện Python.

   ~~~powershell
   python -m pip install -r .\cleaning\requirements.txt
   ~~~

2. Mở project trỏ tới thư mục repo. Trong **Tools → Options → Google Drive**, đặt đường dẫn tới file JSON OAuth và thư mục lưu token. Dùng tài khoản có quyền đọc workbook trên Drive. Mở pipeline 01 và xem trước dữ liệu để kiểm tra truy cập. [Hướng dẫn Google Drive VFS của Apache Hop](https://hop.apache.org/manual/latest/vfs/google-drive-vfs.html)
3. Tạo kết nối `supabase` theo phần [Quick start](../README.md#quick-start). Cấu hình biến trong Hop và `.env` để Hop và Python dùng cùng database. Nếu đặt `ETL_BUSINESS_DSN`, dùng cùng database với kết nối `supabase`. Tài khoản chạy workflow cần quyền tạo, đọc và ghi các bảng tương ứng, xóa dữ liệu staging bằng `TRUNCATE` và áp dụng SQL phân quyền.
4. Mở `workflows/etl_drive_to_db_full.hwf` và chọn run configuration `local` để dùng engine trên máy chạy Hop. Trên Windows, workflow dùng `cleaning/clean.cmd` mặc định. Trên Linux hoặc macOS, đặt `ETL_CLEAN_RUNNER` thành đường dẫn tuyệt đối của `cleaning/clean.sh`, cấp quyền thực thi và kiểm tra môi trường `python3` có các gói cần thiết.
5. Chạy workflow trên máy vận hành và giữ tiến trình Hop chạy cho lịch 02:00 theo múi giờ của máy. Theo dõi action **Load staging from Drive** và **Validate and upsert to DB (Python)** trong execution log. [Tài liệu action Start của Apache Hop](https://hop.apache.org/manual/latest/workflow/actions/start.html)

Nếu log hiện `No fresh staging rows for sheet(s)`, đối chiếu tên sheet được liệt kê với file `.xlsx` trong Drive. Chạy preview trước để kiểm tra số dòng của từng sheet, rồi chạy lại workflow từ **Init staging schema**.

## Kiểm tra số liệu lượt nạp

- `rows_read` là tổng số dòng thô đọc từ ba bảng staging.
- `rows_inserted` đếm các khóa mới đã chèn. `rows_updated` đếm các khóa đã có được cập nhật vì giá trị thay đổi. `rows_written` là tổng của hai số này.
- `rows_unchanged` đếm các bản ghi đủ điều kiện ghi sau kiểm tra và loại trùng có dữ liệu đã khớp bảng đích. Execution log của Hop có số liệu theo từng bảng. `public.etl_run_log` có số liệu gộp theo lượt.

Để kiểm tra trên môi trường thử, dùng bản sao workbook và database kiểm thử.

1. Nạp workbook một lần để đưa dữ liệu nền vào database. Chọn một `customerid` đã nạp và một mã mới chưa có, ví dụ `QA-C02`.
2. Trong sheet `customers`, sửa `fullname` của mã đã nạp và thêm một dòng mang mã mới. Giữ nguyên các dòng còn lại rồi chạy lại workflow. Khi `status = 'success'`, kết quả cần là `rows_inserted = 1`, `rows_updated = 1` và `rows_written = 2`.
3. Chạy lại với cùng workbook. Ba số trên cần bằng `0`, còn `rows_unchanged` đếm toàn bộ bản ghi đủ điều kiện trong lượt đó.

Đối chiếu số dòng staging, hai khóa khách hàng thử và log trong Supabase. Thay `QA-C01` và `QA-C02` bằng hai mã đã dùng.

~~~sql
select 'customers' as dataset, count(*) from public.stg_customers
union all select 'products', count(*) from public.stg_products
union all select 'orders', count(*) from public.stg_orders;

select customer_id, full_name from public.customers where customer_id in ('QA-C01', 'QA-C02');
select batch_id, status, rows_read, rows_inserted, rows_updated, rows_unchanged, rows_written
from public.etl_run_log where workflow_id is not null order by run_id desc limit 5;
~~~

## Nạp bảng khai báo theo mapping

[etl_load_batch.hwf](../workflows/etl_load_batch.hwf) nạp một lượt theo cấu hình sheet và header. Workflow theo lịch `etl_drive_to_db_full.hwf` tiếp tục đọc ba sheet `customers`, `products` và `orders` qua pipeline 02. Để nạp bảng khai báo, đặt `ETL_SOURCES` trong **Run → Parameters**, ví dụ `googledrive:///etl/customers|googledrive:///etl/orders`. [collect_etl_files.hpl](../pipelines/collect_etl_files.hpl) quét file trực tiếp trong từng thư mục, lọc theo `ETL_FILE_PATTERN` và chép file vào thư mục tạm riêng cho mỗi lượt. Trên Windows giữ `ETL_RUNNER` mặc định. Trên Linux hoặc macOS, chạy `chmod +x cleaning/sync.sh` và đặt `ETL_RUNNER` thành đường dẫn tuyệt đối tới script đó.

[sync.py](../cleaning/sync.py) đọc [mapping.json](../cleaning/mapping.json) để nhận diện sheet, header và khóa. Dữ liệu trung gian nằm trong `public.etl_input_rows` của database staging. Đặt `ETL_STAGING_DSN` và `ETL_BUSINESS_DSN` để chỉ định database cho thử nghiệm này. Log Python nằm trong `logs/YYYY/MM/DD/MÃ_LƯỢT.log`. `rows_written` đếm số dòng được chèn hoặc thay đổi trong lượt.

### Cập nhật bản ghi

1. Tạo workbook có sheet Khách hàng. Thêm cột Mã khách hàng, Họ và tên, Email và một khách hàng mẫu. Tải workbook lên thư mục thử trên Drive rồi chạy workflow một lượt.
2. Sửa họ tên, đảo vị trí cột, đổi header Họ và tên thành Tên đầy đủ và bỏ cột Email. Giữ nguyên mã khách hàng. Chạy lại. Tên mới vào full_name, email đang có được giữ và số bản ghi theo mã vẫn là một.
3. Chạy lần nữa với cùng dữ liệu. Lượt chạy thành công với rows_written = 0 nếu dữ liệu đích đã khớp. Nếu đổi mã, hệ thống coi đó là một bản ghi mới. Nếu bỏ cả một dòng khỏi file thì dòng đã có trong DB được giữ.

Trên DB nghiệp vụ, thay QA-C01 bằng mã dùng trong demo rồi kiểm tra kết quả và số dòng đã ghi.

~~~sql
select customer_id, full_name, email from public.customers where customer_id = 'QA-C01';
select batch_id, status, rows_read, rows_written from public.etl_run_log order by run_id desc limit 5;
~~~

Giá trị trống và cột vắng mặt có ý nghĩa riêng. Cột vắng mặt giữ nguyên giá trị hiện có khi cập nhật. Ô trống ở cột được ánh xạ đi qua quy tắc làm sạch hoặc chuyển kiểu và có thể thành NULL. Cột bắt buộc phải xuất hiện trong header. Trùng hai header cùng ánh xạ tới một trường hoặc thiếu header bắt buộc sẽ dừng lượt và ghi rõ file, sheet trong log. Với workbook có công thức, luồng dùng giá trị đã lưu trong file. Excel hoặc công cụ tạo file cần tính và lưu kết quả trước khi upload.

### Thêm một bảng nghiệp vụ mới

1. Chốt tên bảng, khóa chính, sheet nguồn, header và kiểu cột. Mẫu suppliers đã khai báo sẵn trong mapping.json, dùng supplier_id làm khóa. Sheet suppliers hoặc Nhà cung cấp sẽ được nhận diện.
2. Để demo, dùng workbook chỉ có sheet `Nhà cung cấp` hoặc thêm sheet đó vào workbook hiện có. Điền các header `Mã nhà cung cấp`, `Tên nhà cung cấp` và `Thành phố`. Thêm một mã mới và chạy `etl_load_batch.hwf`. Kiểm tra `public.suppliers` được tạo trong DB nghiệp vụ. Ghi một tên mới cho cùng mã và chạy lại để kiểm tra cập nhật.
3. Đối với bảng khác, thêm một mục cùng cấu trúc suppliers vào mapping.json hoặc trỏ ETL_MAPPING tới file riêng. Các kiểu được hỗ trợ là text, integer, numeric và date. Khóa là một cột. Bảng cấu hình chỉ được tạo sau khi có dòng từ một sheet khớp.
4. Với bảng đã tồn tại cần đổi schema, dùng migration SQL do nhóm duyệt trước rồi cập nhật mapping tương ứng. Ví dụ thêm một cột nghiệp vụ vào suppliers cần thay đổi schema và khai báo cột đó trong mapping. Khi thêm bảng có FK hoặc rule riêng, bổ sung rule Python và DDL theo hợp đồng dữ liệu với anh Đức.

Trên DB staging, đối chiếu file và dòng nguồn theo mã lượt. Trên DB nghiệp vụ, kiểm tra hàng mới trong public.suppliers.

~~~sql
-- DB staging
select run_id, dataset, source_file, sheet, source_row
from public.etl_input_rows
where run_id = 'THAY_BANG_BATCH_ID_CUA_LUOT_CHAY'::uuid
order by sequence;

-- DB nghiệp vụ
select supplier_id, supplier_name, city from public.suppliers order by supplier_id;
~~~

### Bằng chứng khi báo cáo anh Vũ

- Mở pipeline thu file và chỉ ra tham số thư mục, bước lọc và số file thu được. Thử hai file ở hai thư mục, có thể dùng cùng tên.
- Mở DB staging và đối chiếu dataset, sheet, dòng nguồn, mã lượt. Mở DB nghiệp vụ để chứng minh dòng mới và dòng đã cập nhật.
- Trình bày lần lượt một ca đổi header, một lần chạy lại với rows_written = 0, một ca thêm bảng suppliers và một file lỗi thiếu header bắt buộc. Dùng cùng mã lượt để tìm log.
- Xác nhận các yêu cầu theo môi trường thực tế với anh Vũ và anh Đức gồm dữ liệu thư mục Drive riêng tư, dung lượng file mục tiêu, chính sách cập nhật khi nguồn trùng khóa và múi giờ của máy chạy lịch. Hiện luồng đọc lại file mỗi lượt, xử lý file theo thời điểm sửa đã lấy từ nguồn và giữ các ưu tiên làm sạch của ba bảng gốc.
