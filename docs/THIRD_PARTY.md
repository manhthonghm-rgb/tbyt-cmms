# Thành phần bên ngoài · Third-party notices

MIT áp dụng cho phần mã và tài liệu do chủ dự án cấp phép. Giữ thông báo của từng thành phần khi phân phối. Không coi toàn bộ ảnh Docker là phần mềm MIT.

MIT covers the project authors’ licensed work. Preserve component notices when redistributing. A container image contains additional software governed by its own terms.

| Thành phần · Component | Phiên bản · Version | Giấy phép · License | Phạm vi · Scope |
|---|---|---|---|
| [Noto Sans](../assets/label-fonts/README.txt) | Regular, Bold | [SIL OFL 1.1](../assets/label-fonts/LICENSE) | Phông gốc trong kho, nhúng tem PDF · Bundled fonts |
| [openpyxl](https://pypi.org/project/openpyxl/) / et-xmlfile | 3.1.5 / 2.0.0 | MIT / MIT | XLSX |
| [Pillow](https://pypi.org/project/pillow/) | 12.3.0 | MIT-CMU | Hình ảnh · Images |
| [pypdf](https://pypi.org/project/pypdf/) | 6.21.2 | BSD-3-Clause | PDF |
| [ReportLab](https://pypi.org/project/reportlab/) | 4.4.9 | BSD, see package license | PDF, QR |
| [lxml](https://pypi.org/project/lxml/) | 6.1.1 | BSD-3-Clause | XML, Word |
| [charset-normalizer](https://pypi.org/project/charset-normalizer/) | 3.5.2 | MIT | Phụ thuộc · Indirect dependency |
| [ZXing-C++](https://pypi.org/project/zxing-cpp/) | 2.3.0 | Apache-2.0 | Đọc mã khi thử · Test only |
| [ClamAV](https://docs.clamav.net/) | 1.5.5 | GPLv2 | Tùy chọn, có bản vá · Optional patched scanner |

Kết quả nhận diện gói Python dựa vào metadata của ảnh kiểm thử. Đối chiếu [khóa phiên bản](../ci/requirements-runtime.lock) và các thông báo trong từng bản phân phối trước khi chuyển giao dạng nhị phân. [CSS chuyển động](../static/inspection-animate.css) ghi nhận ý tưởng tương tác từ Animate UI. Không tải thư viện này lúc chạy.

Python terms were identified from the installed test image metadata. Consult each distribution's license and bundled notices before binary redistribution. The inspection CSS credits Animate UI as design inspiration and uses local CSS.

[Dockerfile.scanner](../Dockerfile.scanner) tải nguồn riêng và áp dụng [bản vá](../deploy/patches/clamav-1.5.5-zip-limit.patch). Phần mã ClamAV trong bản vá giữ điều kiện GPL của dự án gốc. Trước khi phân phối ảnh đã sửa, kiểm tra nghĩa vụ cung cấp mã nguồn tương ứng, bản vá, chỉ dẫn build và giấy phép đầy đủ. Bản phát hành này không cung cấp ảnh scanner dựng sẵn.

The optional scanner build downloads separate source and applies the linked patch. ClamAV code in the patch retains its upstream GPL terms. Check corresponding source, patch, build instructions and license obligations before distributing a modified image. No prebuilt scanner image is supplied.

## Đối chiếu khi đóng gói · Distribution checklist

- [Thông báo](../NOTICE.md) xác định phạm vi MIT, nguồn phông và phần GPLv2. [Nguồn ClamAV 1.5.5](https://github.com/Cisco-Talos/clamav/releases/tag/clamav-1.5.5) và bản vá được kiểm theo SHA-256 trong Dockerfile. Phần mềm gọi tiến trình quét qua giao thức ClamD. Preserve the [GPLv2 text](../LICENSES/GPL-2.0.txt), the upstream notices and any required matching source when distributing a scanner.
- [Công cụ dựng](../ci/requirements-build.lock) gồm pip, setuptools, setuptools-scm, wheel, CMake, pybind11, pybind11-global, packaging và vcs-versioning. Ảnh cơ sở, gói Debian, Rust và thư viện đi kèm wheel có thông báo riêng. Gói nguồn không kèm các bản nhị phân này. Build tools, base images, Debian packages, Rust components and libraries embedded in wheels are obtained separately. Check their own notices before repackaging an image.
- Kiểm kê lại sau mỗi lần đổi phiên bản. Giữ nội dung LICENSE, COPYING và NOTICE trong các gói thực tế, kể cả thư viện bắc cầu. Recheck installed versions and transitive dependencies. Archive package notices with each redistributed build.

### Công cụ được kiểm trên ảnh native · Observed build tooling

| Phân phối Python · Python package | Metadata |
|---|---|
| pip, setuptools, setuptools-scm, wheel, vcs-versioning | MIT |
| pybind11, pybind11-global | BSD-3-Clause |
| packaging | Apache-2.0 OR BSD-2-Clause |
| cmake | Apache 2.0 cho gói Python · Python distribution. Separate bundled notices apply |

Kiểm tra bản cài cụ thể bằng `python -m pip list` và đọc LICENSE, COPYING, NOTICE của từng gói. Với gói không kèm tệp thông báo, đối chiếu mã nguồn đúng phiên bản trước khi phân phối bản nhị phân. Review the exact installed versions and preserve all relevant upstream terms, including those for tools inside wheels.
