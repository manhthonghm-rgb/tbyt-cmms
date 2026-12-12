# Bảo mật · Security

## Phạm vi hỗ trợ · Support

Bản cộng đồng đang được kiểm thử. Chưa có phiên bản được công bố để vận hành lâm sàng. Bản thử không được kết nối với cơ sở dữ liệu thật hoặc truy cập từ Internet.

The community build is under evaluation. No clinical production release is declared. Never attach real data to the demo or expose its ports beyond loopback.

## Thông báo riêng · Private reporting

Dùng **Security → Report a vulnerability** nếu kho đã bật tính năng này. Nếu chưa có, liên hệ riêng với người duy trì qua kênh đã xác thực của dự án. Không đăng bằng chứng nhạy cảm trong issue hoặc thảo luận công khai. Chỉ cung cấp phiên bản, phạm vi ảnh hưởng, hành vi mong đợi và cách tái hiện tối thiểu bằng dữ liệu giả. Không gửi khóa, mã kích hoạt, cookie, tệp dữ liệu hoặc thông tin người bệnh.

Use **Security → Report a vulnerability** when enabled. Otherwise contact the maintainer through a verified private project channel. Keep sensitive evidence off public issues. Provide the version, impact, expected behavior and a minimal synthetic reproduction. Exclude credentials, activation codes, cookies, dumps and personal information.

## Trước vận hành · Deployment controls

- Tách vùng thử và vận hành. Mỗi người dùng có danh tính riêng. Cấp quyền tối thiểu, có phạm vi, thời hạn và nguồn xác nhận. Kiểm tra độc lập, quyết định sử dụng và tiếp nhận tuân theo phân công có thẩm quyền.
- Giữ ràng buộc Host, Origin, CSRF và thời hạn phiên. Truy cập mạng phải qua HTTPS và proxy được xác minh. Đặt bí mật trong kho riêng, giới hạn quyền đọc và xoay vòng nếu nghi lộ.
- Không mở tệp chờ quét hoặc cách ly. Xác minh bộ quét, phiên bản chữ ký, kết quả quét, sao lưu ngoại tuyến và phục hồi trước khi tiếp nhận tệp thật. Dừng phát hành nếu có lỗi quan trọng.
- Isolate environments. Assign individual identities, least privilege, site and department scope, expiry and a recorded authority. Maintain separation of repair, inspection, authorization and receipt.
- Preserve Host, Origin, CSRF and session checks. Use a verified TLS ingress for network access. Store secrets outside source and backups. Revoke compromised credentials and restrict access during investigation.
- Keep pending and quarantined files inaccessible. Qualify the scanner, signatures, verdicts, offline backups and recovery before admitting real attachments. Block deployment on unresolved critical failures.
