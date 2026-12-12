# TBYT CMMS Community

[English](README.en.md) · [18 phân hệ và 50 ảnh](docs/GUIDE.md) · [Cài đặt và phục hồi](docs/OPERATIONS.md) · [Bảng bao phủ](docs/coverage.csv) · [Kiểm thử](docs/VALIDATION.md) · [Diễn tập](docs/DRILLS.md) · [Bản quyền](NOTICE.md)

Quản lý thiết bị y tế từ hồ sơ tài sản đến sử dụng tại khoa, báo hỏng, sửa chữa, bảo trì, kiểm định và thanh lý. Mỗi hồ sơ liên kết với lịch sử công việc, tài liệu và phạm vi người được phép thao tác. Phù hợp để phòng thiết bị, khoa sử dụng, kỹ thuật viên và nhóm phát triển phần mềm bệnh viện cùng đánh giá quy trình.

**Bản thử nghiệm.** Giao diện tiếng Việt. Hai chế độ cài đặt độc lập gồm demo sinh dữ liệu giả và ứng dụng có cơ sở dữ liệu trống. Phần mềm không tự xác nhận thiết bị an toàn hoặc thay người có thẩm quyền quyết định sử dụng.

![Tổng quan thiết bị và công việc, dữ liệu giả lập](docs/images/overview.jpg)

## Chạy thử bằng Docker

Cần Docker hỗ trợ Linux containers và Compose v2 trở lên. Tại máy đã tải mã nguồn, mở terminal trong thư mục chứa `compose.yaml`. Có thể sao chép [.env.example](.env.example) thành `.env` để đặt `CMMS_ORGANIZATION` hoặc đổi cổng.

```sh
docker compose --profile demo up -d --build demo
docker compose --profile demo ps
docker compose --profile demo exec -T demo cat /tmp/demo-pass
```

Mở [trang minh họa](http://127.0.0.1:18791/welcome), bấm **Mở bản minh họa**, đăng nhập bằng `qa-admin` và mật khẩu tạm vừa đọc. Dữ liệu khởi tạo gồm 101 thiết bị giả lập. Thử lọc theo khoa, mở sổ máy và xem lịch bảo trì. Không tải dữ liệu thật vào demo.

**Cài riêng** theo [hướng dẫn vận hành](docs/OPERATIONS.md). Quản trị viên đầu tiên phải được tạo qua terminal tin cậy. Tệp chưa quét vẫn chịu kiểm soát cách ly. Trước khi thay đổi cấu hình, đọc [hướng dẫn bảo mật](SECURITY.md).

## Tìm chức năng theo công việc

| Nhu cầu | Mục trên giao diện | Kết quả cần kiểm tra |
|---|---|---|
| Điều hành | Tổng quan, Báo cáo | Chỉ số, biểu đồ, bảy nhóm báo cáo, kỳ và phạm vi dữ liệu, Excel, Word, in PDF |
| Tra cứu và quản lý tài sản | Danh mục tài sản, Hồ sơ liên thông, Sổ lý lịch | Hai mã, model, serial, cấu thành hệ thống, thông tin tài chính, phiên bản, tệp và tem QR |
| Vận hành tại khoa | Thiết bị tại khoa, Báo hỏng và sửa chữa, Việc nhóm | Ghi nhận, phiếu, giao việc, kiểm tra độc lập và bàn giao |
| Kế hoạch và chứng nhận | Bảo trì, bảo dưỡng, Kiểm định | Lịch nhắc, công việc đến hạn, nhóm thiết bị, chứng thư, thiết bị bức xạ và khu vực |
| Vật tư, cam kết và kết thúc sử dụng | Linh kiện, Phụ kiện, Hợp đồng và Bảo hành, Kho thanh lý | Khả năng áp dụng, vị trí lắp, thay thế, dự trù, thời hạn và ngoại lệ từng máy, thanh lý |
| Quản trị | Đơn vị và nhân sự, Tài khoản và quyền, Chính sách và nguồn, Dữ liệu và đối soát, Nhật ký | Nhập liệu, phạm vi được giao, căn cứ, sao lưu, khôi phục và truy vết |

Các mục hiển thị theo quyền, cấu hình và chế độ. Xem [hướng dẫn từng màn hình kèm ảnh thật từ Docker](docs/GUIDE.md) và [bảng đối chiếu CSV](docs/coverage.csv).

| Tìm kiếm hồ sơ | Theo dõi sửa chữa |
|---|---|
| [![Bộ lọc theo serial](docs/images/filter.jpg)](docs/images/filter.jpg) | [![Phiếu và tình trạng công việc](docs/images/orders.jpg)](docs/images/orders.jpg) |

## Từ báo hỏng đến giao việc

Trong demo, dùng `qa-reporter` để mở thiết bị thuộc khoa, mô tả hiện tượng và gửi phiếu. Đăng xuất, vào bằng `qa-dispatcher` để kiểm tra phạm vi, chọn người xử lý và đối chiếu trạng thái mới. Tài khoản báo hỏng không tự có quyền giao việc. Xem [các bước và tình huống bị từ chối](docs/GUIDE.md).

| Khoa lập phiếu | Điều phối giao việc |
|---|---|
| [![Mô tả hiện tượng](docs/images/faultform.jpg)](docs/images/faultform.jpg) | [![Giao việc thành công](docs/images/dispatchdone.jpg)](docs/images/dispatchdone.jpg) |

Đối với công việc yêu cầu kiểm tra độc lập, giữ đúng nhánh chuyên môn và thẩm quyền xác nhận tại khoa. Cần đối chiếu quy trình của đơn vị trước khi kích hoạt luồng hai bên.

## Kiến trúc

- `web.py` quản lý khởi tạo và tiến trình. `app.py` phục vụ HTTP, API và giao diện.
- `cmms/` chứa nghiệp vụ, phân quyền, kiểm tra tệp và SQLite. `static/` chứa HTML, CSS, JavaScript không cần bước biên dịch giao diện.
- `config/`, `templates/`, `sources/` chứa cấu hình minh họa và mẫu trắng. `demo/` và `tests/` chỉ đi vào các ảnh Docker riêng.
- Dữ liệu vận hành nằm trên volume riêng. [Quy trình sao lưu và phục hồi](docs/OPERATIONS.md) luôn ghi bản khôi phục vào đường dẫn mới.

## Phát triển và giấy phép

Chạy `docker compose --profile test build check` rồi `docker compose --profile test run --rm --no-deps check`. Xem [quy ước đóng góp](CONTRIBUTING.md). Phần tự phát triển dùng [MIT](LICENSE), cho phép sử dụng, sửa đổi và phân phối, kể cả thương mại, với điều kiện giữ thông báo. Các [thành phần bên ngoài](docs/THIRD_PARTY.md) giữ giấy phép riêng.
