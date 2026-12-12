# Diễn tập trên Docker · Docker drills

Chỉ dùng máy thử, thư mục đã kiểm SHA-256 và dữ liệu giả. Không gắn cơ sở dữ liệu, biến môi trường hay thư mục vận hành. Dùng Bash, Docker Linux, Compose v2 và khoảng trống cho ảnh build cùng cơ sở chữ ký. Các lệnh sau dùng cùng cửa sổ terminal, bắt đầu tại thư mục nguồn. Mỗi lần thử dùng tên mới.

Use Bash in a verified checkout on a dedicated Docker test host. Never mount operational data or secrets. Start at the repository root, use the same shell for each section and allocate new volumes. Leave room for builds and signature downloads.

## 1. Chuẩn bị · Setup

```bash
set -euo pipefail
project="cmms-qa-$(date +%s)-$$"
image="$project-check"
docker compose -p "$project" --profile demo --profile test build --no-cache app demo check
docker compose -p "$project" run --rm --no-deps app python web.py --initialize
docker compose -p "$project" --profile test run --rm --no-deps check
qa=(--rm --read-only --tmpfs /tmp:rw,size=1g,mode=1777 --cap-drop ALL
    --security-opt no-new-privileges -v "$PWD/qa:/opt/cmms/qa:ro")
docker run "${qa[@]}" --network none "$image" python -m unittest \
  tests.test_auth tests.test_assignment tests.test_repair_two_party \
  tests.test_dashboard tests.test_account_activation
docker run "${qa[@]}" --network none "$image" python -m qa.load
```

Đối chiếu 60 bảng, cơ sở trống và không lỗi khóa ngoại. Kiểm tra việc từ chối sai cơ sở, sai khoa, quyền đã thu hồi, một người xác nhận cả hai bên và chuyển nhánh chuyên môn sai quy định. [Phép đo](../qa/load.py) tạo 5 rồi 10 phiên đăng nhập riêng với hai vai trò, ba vòng, ba đường đọc mỗi vòng. Xem số lỗi, trung vị, p95 và cực đại. Nếu lệnh dừng do lỗi, không ghi nhận đạt.

Check the empty database, integrity and authorization results. The focused suite covers cross-site and cross-department errors, revocation, same-person confirmation and policy restrictions. The HTTP drill synchronizes 5 then 10 sessions using two demo identities, three rounds and three reads per round. Login time is excluded. Record failures, median, p95 and maximum latency. This short sample does not establish capacity.

## 2. Mất môi trường nguồn · Discard the source

```bash
store=$(docker volume create)
docker run --rm --network none --user 0:0 -v "$store:/transfer" "$image" chown 10001:10001 /transfer
docker run "${qa[@]}" --network none -v "$store:/transfer" "$image" \
  python -m qa.recover prepare /transfer/offsite
```

Lưu riêng hai SHA-256 do bước chuẩn bị in ra. Chỉ tiếp tục sau khi container đầu đã bị loại bỏ và có dòng `source_removed=true`. Nhập đúng hai giá trị vừa lưu. Không tính lại từ tệp nhận được để tự chứng thực.

Save both printed digests independently. Wait until the source container has exited and been removed. Confirm `source_removed=true`. Enter the original trusted values, never values recomputed from the received files.

```bash
read -rp 'snapshot.zip SHA-256: ' archive
read -rp 'latest.sqlite3 SHA-256: ' authority
docker run "${qa[@]}" --network none -v "$store:/offsite:ro" "$image" \
  python -m qa.recover restore /offsite/offsite "$archive" "$authority"
```

[Diễn tập](../qa/recover.py) tạo bản sao lưu trước khi thu hồi một quyền và tạo bản kiểm soát quyền sau đó. Container thứ hai chỉ đọc vùng trung chuyển. Kỳ vọng từ chối khi thiếu căn cứ quyền, khôi phục đúng tệp, không khôi phục phiên cũ, quyền vẫn bị thu hồi, chuỗi nhật ký và khóa ngoại hợp lệ. Hai container dùng chung một Docker Engine. Dữ liệu ngoài máy trong vận hành phải nằm trên thiết bị độc lập.

The first snapshot predates the revocation. The separate database records the final access state. The new container must refuse stale authority, restore attachment bytes, preserve revocation, discard sessions and validate the audit chain and foreign keys. The transfer volume simulates separate storage within one Docker engine. See [operations](OPERATIONS.md) for off-host requirements.

## 3. Quét thật · Real ClamD

Chỉ FreshClam cần mạng khi chạy. Dùng volume mới, cơ sở chữ ký chính thức và thêm dấu kiểm soát SHA-256 của một dòng văn bản vô hại. Không đưa dấu này vào hệ thống thật. Không mở cổng ra máy chủ.

Allow network access for FreshClam updates. Use an empty definitions volume. The extra hash matches only the harmless text fixture in [qa/clamd.py](../qa/clamd.py). Keep it out of operational definitions. No host ports are needed.

```bash
av='clamav/clamav@sha256:cc5dfc094ba3afcec914ce00a860e9263d24ac6625131fc69c943cdd2bae5f56'
defs=$(docker volume create)
scanner="$project-clamd"
docker run --rm -v "$defs:/var/lib/clamav" --entrypoint freshclam "$av" --stdout
docker run --rm -d --name "$scanner" --network none --user 100:101 --memory 3g \
  --health-cmd 'clamdscan -c /tmp/qa.conf --ping=1' --health-interval 8s \
  --health-start-period 45s --health-timeout 5s -v "$defs:/var/lib/clamav" \
  --entrypoint sh "$av" -ec '
echo "7cb532fb02481c04cdfd20da12a5c881df27da1f587457ad26a188ab47e72ca8:59:CmmsSyntheticQA" >/var/lib/clamav/cmms-qa.hsb
cat >/tmp/qa.conf <<CONFIG
LocalSocket /tmp/clamd.sock
TCPSocket 3310
TCPAddr 127.0.0.1
Foreground yes
AlertEncryptedDoc yes
AlertEncryptedArchive yes
AlertExceedsMax yes
MaxFileSize 8M
DatabaseDirectory /var/lib/clamav
CONFIG
exec clamd -c /tmp/qa.conf'
trap 'docker stop "$scanner" >/dev/null' EXIT
for i in {1..60}; do
  state=$(docker inspect -f '{{.State.Health.Status}}' "$scanner")
  if [[ $state == healthy ]]; then break; fi
  sleep 2
done
[[ $state == healthy ]]
docker run "${qa[@]}" --network "container:$scanner" "$image" python -m qa.clamd
docker stop "$scanner"
trap - EXIT
```

Kỳ vọng chữ ký không quá 72 giờ, 7 định dạng sạch trùng mã băm sau tải, tệp đối chứng bị chặn, mất máy quét trả 423, quét lại thành công sau kết nối. Verify freshness within 72 hours, seven byte-identical downloads, blocked synthetic control, HTTP 423 on outage and successful recheck after reconnect.

## 4. Bản vá ZIP · Patched scanner

```bash
docker build -f Dockerfile.scanner --target native-qualification -t "$project-native" .
native=$(docker volume create)
docker run --rm --cpus 1 --memory 2g --memory-swap 2g -v "$native:/var/data" \
  "$project-native"
```

Đối chiếu [mã kiểm tra](../ci/native_backup_qualification.py). Các ca giới hạn ZIP và kiểm tra tiến trình dùng đồng hồ chính sách giả lập ở một số bước. Mốc thời gian thật được kiểm riêng ở mục 3. Bản cài nhanh không tự bật máy quét. Ghi lại kết quả và liệt kê tài nguyên thử trước khi dọn riêng từng volume.

The native test uses a fixture clock for part of the policy check. Section 3 verifies actual signature age. A smoke-test result leaves the exclusions listed in the report. The quick start does not enable the scanner. Record results and review the exact disposable resources before cleanup. Never prune shared storage.

```bash
docker compose -p "$project" --profile demo --profile test down
docker volume inspect "$store" "$defs" "$native" "${project}_records" --format '{{.Name}}'
```

## 5. Tải theo lịch · Scheduled download

Chạy sau khi mục 4 đã tải thành công chữ ký và kết thúc. Gắn volume của mục 4 chỉ đọc để lấy chữ ký đã được kiểm tra. Lệnh tạo volume dữ liệu tạm trống, tự hủy khi thoát. Mạng ngoài bị tắt. Không truyền bất kỳ thông tin xác thực thật nào.

Run after the native test has synchronized definitions and exited. Reuse only its verified definitions from a read-only test volume. The anonymous data volume is empty and discarded on exit. No external network, existing accounts or operational secrets are needed.

```bash
docker run --rm --network none --cpus 1 --memory 2g --memory-swap 2g \
  --cap-drop ALL --security-opt no-new-privileges --mount type=volume,dst=/var/data \
  -v "$native:/prior:ro" -v "$PWD/qa:/opt/cmms/qa:ro" "$project-native" python -B -m qa.scheduled
```

[Bài thử](../qa/scheduled.py) chạy tiến trình web và bộ lập lịch thật, kiểm tra SHA-256 cùng CRC của gói tải và vô hiệu hóa định danh máy thử. Yêu cầu tiếp theo phải trả 401. Không ghi thông tin xác thực vào báo cáo.

The drill runs the web process, scheduler and scanner. The first download must match the receipt and hash header and pass a ZIP integrity check. A second request after disabling the test client must return 401.

## 6. Mở rộng phép đo · Longer sample

```bash
docker run "${qa[@]}" --network none "$image" python -B -c 'from qa.load import run; run(10,rounds=50)'
```

10 phiên × 50 vòng × 3 lượt đọc. Đo lại trong điều kiện tài nguyên tương đương trước khi so sánh. This yields 1,500 requests. Repeat with comparable resource contention before comparing latency.
