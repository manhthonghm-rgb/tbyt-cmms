# TBYT CMMS Community

Copyright (c) 2026 manhthonghm-rgb

Chủ dự án xác nhận quyền cấp [MIT](LICENSE) cho phần tự phát triển, gồm mã ứng dụng, giao diện và bốn mẫu Word dưới đây. Giữ thông báo bản quyền và toàn văn giấy phép khi sao chép hoặc phân phối phần đáng kể. Tên hiển thị do đơn vị cài đặt tự chọn. Tên đơn vị không thay đổi giấy phép và không thể hiện bảo trợ.

The project author confirms the [MIT grant](LICENSE) for original code, UI and the four Word templates listed below. Retain the copyright and permission notices in copies or substantial portions. A configurable organization name does not change the license or imply endorsement.

- [Sổ lý lịch · Device logbook](sources/logbook-template-v1.3.docx)
- [Báo cáo · Report](sources/report-template-v2.docx)
- [Mẫu F01 · Form F01](templates/F01-proposal-f56d4ab99737.docx)
- [Mẫu F02 · Form F02](templates/F02-proposal-2c3b5d9add15.docx)

## Phần có điều kiện riêng · Separate terms

**Noto Sans Regular & Bold** — Copyright 2018 The Noto Project Authors. Keep the [SIL Open Font License 1.1 and copyright](assets/label-fonts/LICENSE) with both font files. Giữ nguyên giấy phép đi kèm khi phân phối phông, kiểm tra điều kiện về tên dành riêng trước khi sửa và không bán riêng phông chữ.

**ClamAV** — [libclamav/unzip.c](https://github.com/Cisco-Talos/clamav/blob/clamav-1.5.5/libclamav/unzip.c), author Alberto Wu.

- Copyright (C) 2013-2025 Cisco Systems, Inc. and/or its affiliates. All rights reserved.
- Copyright (C) 2007-2013 Sourcefire, Inc.
- [GNU GPL version 2](LICENSES/GPL-2.0.txt). The [source patch](deploy/patches/clamav-1.5.5-zip-limit.patch) carries over the ZIP size alert from [the upstream fix of 17 September 2026](https://github.com/Cisco-Talos/clamav/commit/9f84fb3404b9a66c782e33f3e2b0da5e3d32af76) to 1.5.5. The patch changes how truncated ZIP members are reported. Review date for this distribution is 12 December 2026.
- Bản vá xử lý cảnh báo giải nén quá giới hạn giữ GPLv2. Khi phân phối bản đã sửa, ghi rõ thay đổi và ngày sửa trong tệp liên quan. Khi phát hành nhị phân phải đáp ứng điều kiện về mã nguồn tương ứng theo mục 3 của GPLv2. Gói này chỉ phân phối bản vá dạng mã nguồn.
- When distributing modified sources, mark the changed files and the date of modification. Binary redistribution requires compliance with section 3 of GPLv2. This source package includes the patch and build instructions, with no scanner binaries or signature databases.

Xem [danh mục phụ thuộc](docs/THIRD_PARTY.md) và [cách dựng](Dockerfile.scanner). See the component inventory and build recipe for additional terms.
