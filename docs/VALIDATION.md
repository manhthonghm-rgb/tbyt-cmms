# Phạm vi kiểm thử · Validation scope

Ngày 12/12/2026 · 12 December 2026

**Bản đánh giá nội bộ.** Kết quả dưới đây áp dụng cho dữ liệu giả lập và bản cài mới. Đơn vị triển khai cần kiểm tra lại theo vai trò, phạm vi và cấu hình của mình.

**Internal evaluation build.** Results apply to synthetic fixtures and new installations. Repeat checks with the target roles, scope and configuration before deployment.

## Chạy lại · Reproduce

```sh
docker compose --profile test build check
docker compose --profile test run --rm --no-deps check
python tools/check_docs.py
```

Lệnh cuối cần Python 3.10 trở lên trên máy chạy lệnh. Kiểm tra tài liệu không cần mạng. Dùng [quy trình cài đặt](OPERATIONS.md) và [bảng đối chiếu](coverage.csv) để kiểm tra giao diện. Chỉ thử thay đổi trong demo. Không trộn dữ liệu hoặc volume giữa demo và ứng dụng.

The last command requires Python 3.10 or newer and validates local documentation offline. Use the [operations guide](OPERATIONS.md) and [coverage matrix](coverage.csv) for UI checks. Exercise writes only in the disposable demo. Never share data or volumes with the application.

## Bằng chứng · Observations

| Hạng mục · Area | Kết quả · Result | Giới hạn · Scope |
|---|---|---|
| Docker | Linux x86-64, Engine 29.9.3, Compose 5.7, Python 3.13 | Dịch vụ app, demo và check trên máy cục bộ · Local app, demo and check services |
| Cài mới · Empty installation | 60 bảng, 0 dòng nghiệp vụ, integrity_check OK, 0 lỗi khóa ngoại · 60 tables, 0 business rows, no FK errors | Không có tài khoản vận hành mặc định · No default operational account |
| Hồi quy · Regression | 600/600 đạt trong 476,962 giây · 600 passed in 476.962 s | Dữ liệu tạm, gồm phân quyền, kiểm tra sau sửa, QR, xuất báo cáo, sao lưu và khôi phục · Temporary fixtures including authorization, independent review, QR, exports, backup and restore |
| Giao diện · UI | 18/18 mục điều hướng, 50 ảnh · 18/18 navigation entries, 50 screenshots | Quản trị, người báo và điều phối, gồm cả biểu mẫu rỗng · Admin, reporter and dispatcher, including blank forms |
| Tạo và tìm · Save and retrieve | 101 → 102 hồ sơ, lọc DEMO-0001, mở phiên bản 1 · Created a draft, filtered by serial and opened revision 1 | Dữ liệu sinh trong Docker · Docker-generated data |
| Biểu đồ · Chart | 48 + 12 + 12 + 12 + 0 + 18 = 102 | Có nhóm chưa đủ căn cứ · Includes unclassified records |
| Cài lại · Rebuild | 185 đầu vào đã kiểm SHA-256, tạo ZIP tại máy thử, giải nén và dựng lại không cache · 185 verified inputs, locally assembled ZIP, extracted and rebuilt without cache | Chưa chứng minh tải ZIP từ GitHub · No GitHub archive claim |
| Phân quyền · Access | 141/141, 75.851 s | Bộ con chạy lại, gồm sai khoa và cơ sở, thu hồi, phân tách người xử lý và hai nhánh sau sửa · Overlapping suite covering site, department, revocation, identity and both repair paths |
| Báo hỏng · Faults | Khoa gửi phiếu, điều phối giao việc · Ticket submitted and assigned | Kiểm tra hạn chế quyền theo tài khoản · Role-specific restrictions observed |
| Linh kiện · Parts | Tạo và tìm lại QA-PK-01 · Created and retrieved QA-PK-01 | Bị chặn thêm model vì thiếu máy tham chiếu · No eligible reference device for a model link |
| Quét · Scanning | ClamAV 1.5.5, 28209, 7/7 định dạng, mẫu kiểm soát bị chặn · Seven formats passed and the synthetic control was blocked | Mất kết nối trả 423, sau quét sạch trả 200 · Downloads held on outage then released after a clean verdict |
| Khôi phục · Restore | 101 thiết bị, 11 phiếu, 1 tệp, 0 phiên cũ, 0 lỗi khóa ngoại · 101 devices, 11 tickets, one attachment, no old sessions or FK issues | Hai container, kiểm tra quyền mới hơn bản sao · Two containers with an independent, more recent access checkpoint |
| 5 phiên · Sessions | 45/45, median 237.1 ms, p95 308.8 ms, max 321.4 ms | Đọc danh mục và tổng quan · Registry and dashboard reads |
| 10 phiên · Sessions | 90/90, median 651.8 ms, p95 910.4 ms, max 988.9 ms | Ba vòng, hai danh tính, cùng máy đang build · Three rounds, two identities, concurrent build on same host |
| Tải mở rộng · Longer load | 10 phiên, 1.500/1.500 yêu cầu trong 191,89 giây · 10 sessions, 1,500 requests in 191.89 s | Median 1059.2 ms, p95 1514.6 ms, max 1739.7 ms. Nền có tác vụ khác · Concurrent workloads |
| Máy quét có vá · Patched engine | 18/18 ZIP, 22/22 kiểm tra tiến trình · 18 ZIP and 22 runtime checks | PASS_SMOKE. 1 CPU, 2 GiB, có mô phỏng thời gian chính sách · Includes a policy clock fixture |
| Quét bổ sung · Archive control | ZIP thường sạch, ZIP AES bị chặn · Plain ZIP clean, encrypted ZIP flagged | Hai tệp cùng nội dung thử · Same synthetic payload |
| Tải theo lịch · Scheduled export | HTTP 200, SHA-256 và CRC khớp, sau thu hồi trả 401 · Hash and CRC match, access revoked | Web, bộ lập lịch và ClamD thật trên mạng cô lập · Real web process, scheduler and scanner, loopback only |

Các lần chạy bộ nhỏ được tính trong lần chạy mở rộng. Không cộng dồn. Các tệp kiểm thử trong [hướng dẫn](GUIDE.md) là ví dụ liên quan tới phân hệ. Ảnh chỉ chứng minh trạng thái hiển thị đã chụp. Một số mã trên ảnh được sinh ngẫu nhiên trong lần chạy thử.

Smaller runs overlap with the expanded run and are not added together. The [guide](GUIDE.md) points to representative test files. Screenshots document only the captured UI state. Some identifiers are generated randomly in each demo.

## Kiểm tra sức khỏe · Container status

Ảnh kiểm thử dòng lệnh từng kế thừa phép kiểm HTTP đòi cổng web. Đã tách kiểm tra này khỏi mục tiêu `check`. Bộ thử dùng mã thoát tiến trình. Ứng dụng và demo vẫn tự kiểm tra HTTP và đã báo healthy sau khi dựng lại.

The command-line target inherited a web port check it could not serve. Its result now comes from the test process exit code. Application and demo retain HTTP health checks. Both reported healthy after the rebuild.

## Giới hạn · Boundaries

- [Kịch bản và lệnh](DRILLS.md) cho phép kiểm tra lại trên môi trường cách ly. ClamD dùng cơ sở chữ ký cập nhật thật cùng một dấu băm của chuỗi vô hại để kiểm tra đường chặn. Các ca này không đo tỷ lệ phát hiện mã độc. [Reproduction steps](DRILLS.md) cover isolated drills. An extra benign signature tests enforcement, not detection rates.
- Số đo tải ngắn không phải cam kết hiệu năng. Cần đo lại khi ghi đồng thời và chạy kéo dài. Việc diễn tập khôi phục giả lập mất môi trường ứng dụng, vẫn có vùng lưu độc lập và quyền mới nhất. This is a short read workload. Sustained mixed loads and physical host replacement remain separate. The drill requires a surviving trusted checkpoint.
- Đơn vị triển khai phải thử lại kích hoạt kiểm định, linh kiện, phạm vi ngoại lệ và mọi bước từ xử lý tới bàn giao theo chính sách được phê duyệt. Đối chiếu máy đọc QR thực nếu sử dụng. Validate site-specific activation, exceptions, every handover transition and any physical readers in use.
- Trước khi phát hành, kiểm tra lịch sử và nguồn tải chính thức. Sau khi phát hành, xác minh truy cập ẩn danh, clone, ZIP, ảnh và cài mới từ tệp tải. Verify the release history and distribution channel, then retest anonymous access, downloads, rendering and installation after publication.
