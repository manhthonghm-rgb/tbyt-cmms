# Đóng góp · Contributing

## Tiếng Việt

1. Mỗi thay đổi nên giải quyết một tình huống cụ thể. Nêu vai trò, phạm vi khoa/cơ sở, bước tái hiện, kết quả mong đợi và tác động tới hồ sơ cũ. Dùng dữ liệu tự tạo.
2. Tạo nhánh riêng. Thêm kiểm thử tái hiện lỗi, sửa và chạy lại. Với thay đổi quyền, thử cả trường hợp được phép, bị từ chối, thu hồi quyền và truy cập ngoài phạm vi.
3. Nếu thay đổi cấu trúc dữ liệu, thử trên bản sao mới tạo, kiểm tra sao lưu, khôi phục, tính toàn vẹn và nhật ký. Không tự gán quyền hoặc xác nhận chuyên môn trong migration.
4. Cập nhật hai README, hướng dẫn và bảng bao phủ nếu thay đổi màn hình. Chụp ảnh từ bản demo, kiểm tra cả metadata và các tệp nhúng. Mô tả phần chưa thử trong pull request.
5. Chỉ gửi nội dung bạn có quyền phân phối theo MIT. Liệt kê nguồn, phiên bản và giấy phép của thành phần bên ngoài. Xem [quy trình báo cáo riêng](SECURITY.md) cho lỗi bảo mật.

## English

1. Describe the affected role, department, site, expected outcome, reproducible steps and impact on existing records. Use synthetic data.
2. Work on a branch. Add a regression test before the fix. Exercise permitted, denied, revoked and out-of-scope access.
3. Verify schema changes on a disposable copy. Exercise backup and recovery, integrity and audit checks. Migrations must not issue professional attestations or grant privileges.
4. Update both READMEs and the coverage guide. Take screenshots on the demo only. Inspect embedded files and metadata. List untested behavior in the pull request.
5. Submit only material you may distribute under MIT. Identify third-party sources, versions and terms. Follow [private reporting guidance](SECURITY.md) for security concerns.

## Kiểm thử · Checks

```sh
docker compose --profile test build check
docker compose --profile test run --rm --no-deps check
git diff --check
git diff --cached --stat
```

Use a GitHub no-reply commit email. Inspect author and committer metadata locally before pushing. Keep real identifiers out of branch names, titles, screenshots, logs and fixtures.

## Kiểm tra tài liệu · Check documentation

Chạy `python tools/check_docs.py` từ thư mục dự án để kiểm tra các đường dẫn nội bộ, bảng đối chiếu, tệp kiểm thử và ảnh minh họa. Kiểm tra nội dung ảnh bằng mắt trước khi gửi.

Run `python tools/check_docs.py` from the repository root to check local links, coverage, test paths and image references. Review screenshot contents separately.
