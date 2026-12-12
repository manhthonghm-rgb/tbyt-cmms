# Cài đặt và vận hành · Installation and operations

## 1. Chọn môi trường · Choose an environment

Cần Docker Engine với Linux containers và Docker Compose v2 trở lên. Bản đã thử dùng Linux x86-64. Cần truy cập kho ảnh và gói khi build. Chuẩn bị tối thiểu 2 GiB RAM trống để thử và dung lượng lưu trữ phù hợp với hồ sơ, tệp, bản sao, nhật ký. Đây là khuyến nghị cho thử nghiệm. Đo tải và dự trù riêng trước khi vận hành.

Use Linux containers and Compose v2 or later. The tested platform is Linux x86-64. Allow image and package downloads during build. For evaluation, plan at least 2 GiB of available RAM plus disk for records, uploads, backups and audit history. Measure capacity under the intended workload before deployment.

| Dịch vụ · Service | Dữ liệu · Data | Phạm vi · Access |
|---|---|---|
| demo | Tạm trong bộ nhớ, sinh lại khi dựng lại container · Ephemeral synthetic data | 127.0.0.1:18791 |
| app | SQLite và tệp trên volume records · Persistent SQLite and attachments | 127.0.0.1:18790 |
| check | Dữ liệu kiểm thử độc lập · Isolated test fixtures | Không mở cổng · No published port |

Tạo bản sao `.env.example` tên `.env` nếu cần đổi tên hiển thị hoặc cổng. Không ghi mật khẩu vào tệp này. `CMMS_ORGANIZATION` là tên hiển thị, tối đa 100 ký tự. Tên trên biểu mẫu chính thức cần được duyệt theo quy trình của đơn vị. Thay biểu trưng bằng tài nguyên SVG tĩnh đã được kiểm tra và có quyền sử dụng tại `static/mark.svg`. Không nhúng liên kết bên ngoài, mã thực thi hoặc dữ liệu riêng.

Copy `.env.example` to `.env` for a display name or custom ports. Keep passwords out of it. `CMMS_ORGANIZATION` accepts up to 100 printable characters. Approve formal document names separately. Replace the mark only with a reviewed, rights-cleared static SVG without code, external references or private data.

## 2. Dùng thử · Try it

```sh
docker compose --profile demo up -d --build demo
docker compose --profile demo ps
docker compose --profile demo exec -T demo cat /tmp/demo-pass
```

Mở [trang bắt đầu](http://127.0.0.1:18791/welcome) rồi chọn **Mở bản minh họa**. Đăng nhập bằng `qa-admin` và mật khẩu ngẫu nhiên vừa đọc trong terminal riêng. Không chụp màn hình terminal. Các vai trò giả lập dùng chung mật khẩu tạm trong bản thử. Thử `qa-reporter`, `qa-dispatcher`, `qa-technician`, `qa-inspector`, `qa-releaser` và `qa-policy_approver` để xem khác biệt quyền. Một số vai trò chỉ có quyền ở một khoa. Không dùng tệp thật. Dừng bằng `docker compose --profile demo stop demo`. Khi muốn làm mới bản thử, dùng `docker compose --profile demo up -d --force-recreate demo` rồi đọc mật khẩu mới.

Open the [welcome page](http://127.0.0.1:18791/welcome) and choose **Mở bản minh họa**. Read the random password in a private terminal. It is shared only by the disposable demo roles listed above. Use the reporter and technician to compare scoped views. Stop or recreate only the demo service with the commands above. Recreating the demo discards changes and generates a new password.

## 3. Cài mới không có dữ liệu · Empty installation

```sh
docker compose build app
docker compose run --rm --no-deps app python web.py --initialize
docker compose run --rm --no-deps app python web.py --bootstrap-admin
docker compose up -d app
docker compose ps
```

Chỉ chạy `--initialize` cho volume mới. Tác vụ từ chối ghi đè. Tạo quản trị viên trong terminal tương tác tin cậy, nhập mật khẩu riêng từ 15 đến 256 ký tự. Lưu mã actor được trả về trong hồ sơ triển khai riêng. Nhập trực tiếp `http://127.0.0.1:18790/` vào thanh địa chỉ. Nếu mở từ liên kết ngoài bị chặn, giữ nguyên chính sách nguồn. Giai đoạn chuẩn bị hiển thị `OPERATIONAL_PREPARATION`. Tài khoản quản trị không tự có thẩm quyền quyết định chuyên môn.

Run initialization on a new volume only. Bootstrap refuses piped credentials. Use an interactive trusted terminal, a unique password of 15–256 characters and record the returned actor ID privately. Type the address directly into the browser. Cross-site requests can be refused. Preparation mode is expected. Administrative access does not grant clinical authority.

## 4. Kích hoạt có kiểm soát · Controlled activation

Dừng dịch vụ ghi và xác nhận đang làm việc đúng volume. Ghi nhận căn cứ cho từng thay đổi. Thực hiện các lệnh dưới đây trong shell POSIX sau khi đặt các biến bằng giá trị được cấp của đơn vị. Không dùng giá trị minh họa làm bằng chứng.

Stop writers, identify the correct volume and document approvals. In a POSIX shell set the variables to your own authorized identifiers before running these commands. Use an independently verified backup and check the result of each step.

```sh
docker compose stop app
docker compose run --rm --no-deps app python -m tools.admin lifecycle --actor "$ACTOR" --authorization "$APPROVAL" --release "$REVISION"
docker compose run --rm --no-deps app python -m tools.admin contracts --actor "$ACTOR" --authorization "$APPROVAL" --release "$REVISION"
docker compose run --rm --no-deps app python -m tools.admin assignment --actor "$ACTOR" --authorization "$APPROVAL" --release "$REVISION"
docker compose up -d app
```

- **Phân công · Assignments** — Mẫu trong [assignment-roster.json](../config/assignment-roster.json) chỉ có vị trí giả lập. Thay bằng cấu hình nội bộ qua bind mount chỉ đọc, kiểm tra khóa duy nhất, nhóm và đầu mối. Liên kết trong **Việc nhóm** với tài khoản đã xác minh và đúng khoa. Keep local mappings outside Git. Validate unique keys, group membership and authority before enabling.
- **Linh kiện · Parts** — Dùng `python -m tools.admin parts` với cùng tham số và `--policy` trỏ tới tệp riêng trong thư mục dữ liệu. Cần mã commit 40 ký tự, chính sách sao lưu đã phê duyệt và quyền sao lưu toàn hệ thống. Review [release checks](../cmms/parts_release.py). The tool requires an approved private backup policy, global backup rights and a full revision ID.
- **Kiểm định · Inspections** — [Quy trình](../cmms/inspection_migration.py) gồm `migrate`, `migrate_profiles`, `migrate_lifecycle`, đối chiếu từng mã bằng `prepare_plan` và `apply_plan`, rồi `set_activation` sau phê duyệt. Chỉ dùng `--enable-inspection` khi đủ hồ sơ. No inferred classifications. Verify each mapping and its hash before activation.
- **Tệp · Files** — Bản cài nhanh không kèm dịch vụ quét đang hoạt động. Tệp cần quét phải giữ cách ly. [Dockerfile.scanner](../Dockerfile.scanner) là tuyến triển khai riêng với ClamAV, cấu hình lưu trữ, nhận diện dịch vụ và giám sát. Không tự bật. The quick start does not qualify the scanner. Advanced deployment requires a verified scanner, signature updates, private settings and a successful recovery drill.
- **Mạng · Network** — Giữ cổng local ở loopback. Khi triển khai qua proxy riêng, cấu hình `CMMS_PUBLIC_ORIGIN` chính xác bằng HTTPS và `CMMS_TRUSTED_PROXY_CIDRS` đúng dải proxy tin cậy. Bỏ mọi tiêu đề chuyển tiếp do máy khách gửi trước khi proxy tạo lại. Do not expose the local Compose service directly. Verify TLS, headers, access controls and backups in staging.

## 5. Sao lưu và phục hồi · Backup and recovery

```sh
docker compose stop app
docker compose run --rm --no-deps app python -m tools.admin backup --actor "$ACTOR"
docker compose run --rm --no-deps app python -m tools.admin restore-copy --backup "$SNAPSHOT" --target "$NEW_DATABASE"
```

Dùng đường dẫn tuyệt đối trong container. Giữ tệp SQLite, manifest, thư mục tệp đi kèm và gói sao lưu của cùng lần tạo. Chép bản sao mã hóa sang vùng lưu độc lập có phân quyền. Lệnh phục hồi yêu cầu CSDL hiện tại để kiểm tra quyền, chỉ ghi vào đường dẫn mới. Không dùng kết quả thử này để khẳng định khả năng khôi phục khi mất toàn bộ máy chủ. Kiểm tra mã băm, khóa ngoại, chuỗi nhật ký, trạng thái cách ly, quyền còn hiệu lực và các hồ sơ đại diện. Xác minh lại các ràng buộc gắn với đường dẫn trước khi chuyển dịch vụ. Không chạy `down -v` trên dữ liệu cần giữ.

Use absolute paths inside the container. Preserve the matching snapshot, manifest, attachment directory and bundle together. Keep encrypted copies on separate restricted storage. Recovery into a new path uses the current database to reconcile permissions. It does not demonstrate total host loss recovery. Verify hashes, foreign keys, audit chain, permissions, quarantine, representative records and path-bound activation before switching. Never remove volumes holding data you need.

### Khi mất máy chủ · Total host loss

1. Trước sự cố, tách gói dữ liệu và bản SQLite nhất quán phản ánh **quyền mới nhất** khỏi máy nguồn. Cập nhật sau mỗi lần thay đổi quyền, bảo vệ như dữ liệu gốc và giữ mã băm tại nơi tin cậy độc lập. Khi phát sinh thu hồi sau kỳ sao lưu, quyền trong gói cũ đã lỗi thời.
2. Cách ly máy mới, xác minh hai nguồn, đối chiếu mọi thay đổi sau mốc quyền cuối. Nếu thiếu căn cứ quyền hiện hành, dừng chuyển dịch vụ. Không dùng bản sao cũ để tự chứng minh quyền của chính nó.
3. Phục hồi vào đường dẫn mới, kiểm tra tài khoản đã khóa, phiên đăng nhập cũ, quyền, tệp, nhật ký và kích hoạt. Quét lại tệp. Chỉ chuyển dịch vụ sau kiểm duyệt của đơn vị. Xem [diễn tập hai container](DRILLS.md).

Keep an encrypted off-host bundle and an independently protected, consistent, current database reflecting every access change. Store trusted hashes separately. Isolate the replacement, reconcile later revocations and stop if current authority is unavailable. Restore to a fresh path, verify disabled identities, grants, sessions, attachments, audit integrity and activation, rescan files and obtain authorization before switching. The [two-container drill](DRILLS.md) uses synthetic snapshots. It does not switch live services.
