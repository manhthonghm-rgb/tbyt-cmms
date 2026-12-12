# Hướng dẫn theo phân hệ · Module guide

Ảnh chụp trên Docker bằng dữ liệu giả lập. Giao diện tiếng Việt. Tài khoản mẫu có 18 mục điều hướng. Một số mục chỉ có trong bản thử hoặc cần cấu hình, kích hoạt và cấp quyền riêng.

Docker screenshots use invented records. The UI is in Vietnamese. The sample account has 18 navigation entries. Some are trial tools or require separate activation and permissions.

| # | Phân hệ · Module | Minh họa · Screenshot | Kiểm tra liên quan · Related test |
|---|---|---|---|
| 01 | Tổng quan · Dashboard | [Ảnh · Image](images/overview.jpg) | [`test_dashboard`](../tests/test_dashboard.py) |
| 02 | Báo cáo · Reports | [Ảnh · Image](images/reports.jpg) | [`test_reports`](../tests/test_reports.py) |
| 03 | Thiết bị tại khoa · Department equipment | [Ảnh · Image](images/department.jpg) | [`test_department_monthly`](../tests/test_department_monthly.py) |
| 04 | Danh mục tài sản · Asset register | [Ảnh · Image](images/registry.jpg) | [`test_registry_filters`](../tests/test_registry_filters.py) |
| 05 | Sổ lý lịch · Device logbook | [Ảnh · Image](images/logbook.jpg) | [`test_logbook_standard_export`](../tests/test_logbook_standard_export.py) |
| 06 | Báo hỏng và sửa chữa · Faults and repairs | [Ảnh · Image](images/orders.jpg) | [`test_repair_routes`](../tests/test_repair_routes.py) |
| 07 | Bảo trì, bảo dưỡng · Preventive maintenance | [Ảnh · Image](images/maintenance.jpg) | [`test_maintenance_simple`](../tests/test_maintenance_simple.py) |
| 08 | Kiểm định · Inspections and certification | [Ảnh · Image](images/certification.jpg) | [`test_inspection_operational`](../tests/test_inspection_operational.py) |
| 09 | Linh kiện, Phụ kiện · Parts and accessories | [Ảnh · Image](images/catalogpart.jpg) | [`test_parts`](../tests/test_parts.py) |
| 10 | Hợp đồng và bảo hành · Contracts and warranties | [Ảnh · Image](images/contracts.jpg) | [`test_contracts_warranty`](../tests/test_contracts_warranty.py) |
| 11 | Kho thanh lý · Disposal register | [Ảnh · Image](images/liquidation.jpg) | [`test_lifecycle_production`](../tests/test_lifecycle_production.py) |
| 12 | Đơn vị và nhân sự · Departments and staff | [Ảnh · Image](images/catalogs.jpg) | [`test_catalog_import`](../tests/test_catalog_import.py) |
| 13 | Hồ sơ liên thông · Linked records | [Ảnh · Image](images/standard.jpg) | [`test_standard_linked`](../tests/test_standard_linked.py) |
| 14 | Dữ liệu và đối soát · Reconciliation and backups | [Ảnh · Image](images/data.jpg) | [`test_backup_automation`](../tests/test_backup_automation.py) |
| 15 | Nhật ký · Audit log | [Ảnh · Image](images/audit.jpg) | [`test_audit_timestamp_queries`](../tests/test_audit_timestamp_queries.py) |
| 16 | Việc nhóm · Team assignments | [Ảnh · Image](images/assignment.jpg) | [`test_assignment`](../tests/test_assignment.py) |
| 17 | Tài khoản và quyền · Accounts and access | [Ảnh · Image](images/accounts.jpg) | [`test_account_activation`](../tests/test_account_activation.py) |
| 18 | Chính sách và nguồn · Policies and evidence | [Ảnh · Image](images/policies.jpg) | [`test_policy_sources`](../tests/test_policy_sources.py) |

Tên kiểm thử chỉ nhóm đã đối chiếu. Một ảnh hoặc một ca đạt không chứng minh mọi thao tác, vai trò hay ngoại lệ. Xem [phạm vi kiểm tra](VALIDATION.md).

Test names identify related checks. A screen or passing case does not establish every role, transition or exception. See [validation](VALIDATION.md).

## Tự kiểm tra với bản demo · Try the demo

1. Đăng nhập theo [hướng dẫn Docker](OPERATIONS.md). Vào **Danh mục tài sản**, chọn **Thêm hồ sơ nháp** và nhập một mã serial giả chưa dùng, ví dụ `DEMO-0001`. Chỉ dùng thông tin giả ở tất cả các trường. Điền các trường bắt buộc và xác nhận phạm vi thử nghiệm. Lưu bản nháp.
2. Lọc theo serial, mở hồ sơ và xem phiên bản đầu tiên. Trở về **Tổng quan**, làm mới và mở **Xem bảng số liệu** ở cuối trang. Đối chiếu tổng mới với danh mục. Bản nháp có thể thuộc nhóm chưa đủ căn cứ.
3. Chọn một phiếu có sẵn trong **Báo hỏng & sửa chữa**. Đối chiếu máy, khoa, bước xử lý và người được giao. Người sửa, người kiểm tra độc lập và người được quyền xác nhận tại khoa có trách nhiệm riêng. Dùng dữ liệu thử để kiểm tra cả trường hợp bị từ chối.

1. Sign in with the [Docker guide](OPERATIONS.md). Open the asset register, add a device with an unused fictitious serial such as `DEMO-0001`, complete the required fields and acknowledge the trial scope. Save the draft.
2. Filter by serial and open the first revision. Refresh the dashboard. Expand the data table below the chart and reconcile the count with the register. A draft may remain unclassified.
3. Open an existing fault ticket and verify the device, department, stage and assignee. Distinguish repair, independent verification and the department’s authorized release decision. Include negative permission cases when testing.

## Tổng quan · Dashboard

Chọn cơ sở và khoa. Mở từng chỉ số để xem hồ sơ cấu thành. Kiểm tra kỳ, mẫu số và mục chưa xác định trước khi so sánh biểu đồ.

Choose a site and department. Drill into each count. Check the period, denominator and unknown states before comparing charts.

![Tổng quan · Dashboard](images/overview.jpg)

## Báo cáo · Reports

Chọn kỳ và phạm vi, mở một trong bảy báo cáo hoặc bản tổng hợp. Kiểm tra nguồn rồi xuất Excel, Word tổng hợp hoặc in PDF.

Select a date range and scope. Open a detail report or the summary. Reconcile sources before exporting Excel, summary Word or printing to PDF.

![Báo cáo · Reports](images/reports.jpg)

## Thiết bị tại khoa · Department equipment

Chọn ngày và nhóm tình trạng. Tra máy, ghi nhận theo ca, xem ghi chú và đối chiếu báo cáo tháng. Chuyển sự cố sang phiếu báo hỏng.

Select a date and status. Record observations, review notes and reconcile the monthly record. Start a fault report for an issue.

![Thiết bị tại khoa · Department equipment](images/department.jpg)

## Danh mục tài sản · Asset register

Tìm bằng mã tài sản, mã BHXH, tên hoặc serial. Chọn dòng để xem phiên bản. Tạo nháp, rà mã, đơn vị, cấu thành, số lượng và nguyên giá trước khi chốt.

Search by either code, name or serial. Inspect the revision. Save a draft and reconcile identifiers, unit, components, quantity and acquisition cost before confirmation.

![Danh mục tài sản · Asset register](images/registry.jpg)

## Sổ lý lịch · Device logbook

Tìm thiết bị, đối chiếu dữ liệu nguồn và thông tin bổ sung. Mở lịch sử sửa chữa, bảo dưỡng và hồ sơ. Xuất Word, JSON hoặc tem QR theo quyền.

Find a device and reconcile recorded and supplemental values. Review its service history and files. Export Word, JSON or QR labels within scope.

![Sổ lý lịch · Device logbook](images/logbook.jpg)

## Báo hỏng và sửa chữa · Faults and repairs

Chọn máy, mô tả hiện tượng, mức ảnh hưởng và thời điểm. Theo dõi phiếu qua phân công, tiếp nhận, xử lý, kiểm tra và bàn giao. Giữ lý do khi đính chính hoặc hủy.

Select the device and record symptoms, impact and time. Follow assignment, receipt, work, verification and handover. Retain reasons for corrections or cancellation.

![Báo hỏng và sửa chữa · Faults and repairs](images/orders.jpg)

## Bảo trì, bảo dưỡng · Preventive maintenance

Lọc theo ngày đến hạn và người phụ trách. Đối chiếu công việc, lịch nhắc và hồ sơ thực hiện. Chỉ ghi hoàn thành khi có kết quả thực tế.

Filter by due date and assignee. Compare planned work, reminders and service history. Record completion only when supported by actual results.

![Bảo trì, bảo dưỡng · Preventive maintenance](images/maintenance.jpg)

## Kiểm định · Inspections and certification

Chọn nhóm, thiết bị hoặc khu vực. Kiểm tra loại, phạm vi, chứng thư, hiệu lực và lịch sử. Phân biệt kiểm định thiết bị bức xạ với kiểm xạ khu vực.

Select a group, device or area. Review classification, scope, certificate, validity and history. Keep radiation equipment inspections separate from area surveys.

![Kiểm định · Inspections and certification](images/certification.jpg)

## Linh kiện, Phụ kiện · Parts and accessories

Tra danh mục, chọn hãng và model áp dụng. Đối chiếu vị trí lắp, hồ sơ thay và chu kỳ theo từng máy. Xem căn cứ trước khi tổng hợp dự trù.

Review the catalogue and compatible models. Confirm installed positions, replacements and cycles per device. Review the basis of the procurement plan.

![Linh kiện, Phụ kiện · Parts and accessories](images/catalogpart.jpg)

## Hợp đồng và bảo hành · Contracts and warranties

Tìm hợp đồng, kiểm tra nhà cung cấp, thiết bị liên kết và thời hạn chung. Đọc ngoại lệ từng máy trước khi xác định phạm vi bảo hành.

Locate a contract, supplier, covered devices and common term. Inspect per-device overrides before assessing warranty coverage.

![Hợp đồng và bảo hành · Contracts and warranties](images/contracts.jpg)

## Kho thanh lý · Disposal register

Tách hồ sơ chờ xử lý và đã thanh lý. Kiểm tra trạng thái dừng sử dụng, quyết định, nguồn và lịch sử điều chuyển trước khi ghi thay đổi.

Separate pending and completed disposals. Verify withdrawal from service, authority, evidence and transfer history before changing status.

![Kho thanh lý · Disposal register](images/liquidation.jpg)

## Đơn vị và nhân sự · Departments and staff

Rà mã và tên theo cơ sở. Xem trước Excel, xử lý bản ghi trùng và kiểm tra liên kết danh tính. Không suy quyền từ tên hiển thị.

Check site, code and name. Preview Excel imports and resolve duplicates. Verify identity links independently of display names.

![Đơn vị và nhân sự · Departments and staff](images/catalogs.jpg)

## Hồ sơ liên thông · Linked records

Tìm máy, kiểm tra hai mã độc lập, hồ sơ nguồn và sai khác. Chuyển tới tác vụ theo quyền hoặc xuất danh sách theo bộ lọc.

Find the device and check both identifiers, source evidence and conflicts. Follow authorized links or export the filtered list.

![Hồ sơ liên thông · Linked records](images/standard.jpg)

## Dữ liệu và đối soát · Reconciliation and backups

Xem kết quả so khớp nguồn, các bản sao và trạng thái lịch. Xác minh tệp đính kèm, ngoại lệ và khả năng khôi phục ở môi trường riêng.

Review source matching, snapshots and schedules. Validate attachments, exclusions and recovery in a separate environment.

![Dữ liệu và đối soát · Reconciliation and backups](images/data.jpg)

## Nhật ký · Audit log

Lọc theo khoảng ngày, hành động và người thực hiện. Đối chiếu thời gian UTC+7, đối tượng và chuỗi sự kiện. Xuất theo phạm vi quyền.

Filter by date, action and actor. Verify UTC+7 times, affected records and the sequence of events. Export within scope.

![Nhật ký · Audit log](images/audit.jpg)

## Việc nhóm · Team assignments

Đối chiếu khoa với người phụ trách. Xem việc chờ nhận, xác nhận tiếp nhận, phân công hỗ trợ và theo dõi ngoại lệ không khớp.

Map the department to its lead. Check pending tasks, acknowledge receipt, assign support and resolve routing exceptions.

![Việc nhóm · Team assignments](images/assignment.jpg)

## Tài khoản và quyền · Accounts and access

Xác minh danh tính, liên kết nhân sự và phạm vi khoa, cơ sở. Cấp quyền có căn cứ và thời hạn. Kiểm tra lại sau khi thu hồi.

Verify identity, staff links and site or department scope. Grant time-bound access with authority and retest after revocation.

![Tài khoản và quyền · Accounts and access](images/accounts.jpg)

## Chính sách và nguồn · Policies and evidence

Chọn nghiệp vụ, gắn tài liệu nguồn và soạn đề xuất. Người đủ thẩm quyền đối chiếu trước khi kích hoạt. Kiểm tra trạng thái quét tệp.

Select a workflow, attach supporting evidence and submit a proposal for authorized review. Check the file scan verdict before use.

![Chính sách và nguồn · Policies and evidence](images/policies.jpg)

## Cơ cấu vòng đời · Life cycle breakdown

Nhấn Xem bảng số liệu để đối chiếu với biểu đồ. 48 hoạt động, 12 đang sửa, 12 không sửa được, 12 chờ thanh lý, 0 đã thanh lý và 18 chưa đủ căn cứ, tổng cộng 102 hồ sơ mẫu.

Expand the data table to reconcile the chart. 48 active, 12 under repair, 12 beyond repair, 12 pending disposal, 0 disposed and 18 unclassified add up to 102 sample records.

![Cơ cấu vòng đời · Life cycle breakdown](images/chart.jpg)

## Đăng nhập · Sign in

Mở trang chào, dùng tài khoản mẫu và mật khẩu tạm.

Open the welcome page and use the temporary demo credentials.

![Đăng nhập · Sign in](images/login.jpg)

## Tạo hồ sơ nháp · Create a draft

Nhập tên thiết bị, cơ sở, model, serial và lý do. Hoàn tất xác nhận trong bản thử trước khi lưu.

Enter the device, site, model, serial and reason. Acknowledge the sandbox scope before saving.

![Tạo hồ sơ nháp · Create a draft](images/create.jpg)

## Tìm theo serial · Filter by serial

Nhập DEMO-0001 và chọn Lọc sau khi lưu hồ sơ mẫu.

Filter for DEMO-0001 after saving the sample record.

![Tìm theo serial · Filter by serial](images/filter.jpg)

## Chi tiết và phiên bản · Details and revision

Đối chiếu model, serial, trạng thái và phiên bản sau khi lưu.

Check the model, serial, status and revision after saving.

![Chi tiết và phiên bản · Details and revision](images/detail.jpg)

## Dự trù linh kiện · Parts plan

Danh mục rỗng chưa phát sinh dự trù. Cần ghi nhận hạng mục và căn cứ thay.

An empty catalogue has no planned demand. Record the item and replacement basis first.

![Dự trù linh kiện · Parts plan](images/parts.jpg)

## Chi tiết xử lý · Work order detail

Đối chiếu phiếu, bước hiện tại và quyền thực hiện.

Check the request, current stage and assigned authority.

![Chi tiết xử lý · Work order detail](images/repairdetail.jpg)

## Theo dõi bức xạ · Radiation records

Đối chiếu đối tượng và thời hạn trước khi bổ sung hồ sơ.

Verify the subject and expiry before adding records.

![Theo dõi bức xạ · Radiation records](images/radiation.jpg)

## Báo cáo chi tiết · Report details

Đọc điều kiện tính và phạm vi trước khi dùng số liệu.

Inspect metric definitions and scope before using the values.

![Báo cáo chi tiết · Report details](images/reportdetail.jpg)

## Các tình huống bổ sung · Worked examples

Bản thử chạy trong Docker. Mỗi hình ghi lại một bước, gồm cả các trường hợp thiếu quyền. Mã ngẫu nhiên và thời điểm chỉ thuộc dữ liệu thử.

Docker demo using synthetic identifiers and timestamps. Individual screenshots include blocked actions as well as completed steps.

### Tác vụ theo máy · Device actions

Kiểm tra mã, khoa và trạng thái trước khi mở tác vụ. Ví dụ dưới đây dùng máy mẫu 009.

Confirm the identifier, department and state before opening an action. The walkthrough uses sample device 009.

![Tác vụ theo máy · Device actions](images/actions.jpg)

### Xem trước Excel · Excel preview

Chọn tệp mẫu và xem trước. Kiểm tra các mã độc lập, dòng trùng và ngoại lệ trước khi áp dụng.

Preview a synthetic workbook. Review both codes, duplicates and exceptions before committing.

![Xem trước Excel · Excel preview](images/importpreview.jpg)

### Tạo phiên bản mới · Create a revision

Sửa đúng máy, ghi nguồn và lý do. Nếu dữ liệu thay đổi đồng thời, tải lại để đối chiếu phiên bản.

Edit the correct device and document the source and reason. Reload on a revision conflict.

![Tạo phiên bản mới · Create a revision](images/revision.jpg)

### Đính kèm tài liệu · Attach a document

Chọn thư mục, quyền, nguồn và tệp. Kiểm tra trạng thái quét trước khi sử dụng.

Choose folder, access level, evidence and file. Check the scan verdict before use.

![Đính kèm tài liệu · Attach a document](images/attachment.jpg)

### Định danh và QR thử · Identity and demo QR

Mở sổ từ hồ sơ. QR trong hình dẫn tới thiết bị mẫu trên máy cục bộ. Đăng nhập vẫn bắt buộc.

Open the logbook from the asset. The pictured QR targets a local sample device and requires authentication.

![Định danh và QR thử · Identity and demo QR](images/devicebook.jpg)

### Bổ sung sổ lý lịch · Supplement a logbook

Đối chiếu dữ liệu, tài liệu và căn cứ trước khi ghi lý do tạo phiên bản.

Reconcile supplemental data and documents. State why the revision is needed.

![Bổ sung sổ lý lịch · Supplement a logbook](images/bookedit.jpg)

### Sổ theo dõi tháng · Monthly register

Chọn tháng và đối chiếu trạng thái ngày với lịch ghi nhận. Có thể xuất Excel hoặc in ngang.

Select the month, check recorded daily states and export to Excel or print in landscape.

![Sổ theo dõi tháng · Monthly register](images/monthbook.jpg)

### Chi tiết theo ngày · Daily observation

Chọn ô giao giữa ngày và máy. Phân biệt chưa cập nhật với xác nhận bình thường.

Open the cell for the correct device and day. Missing observations and confirmed normal operation are distinct.

![Chi tiết theo ngày · Daily observation](images/shift.jpg)

### Quyền của người quản trị · Administrator scope

Trên máy mẫu 009, quản trị viên chưa có quyền báo hỏng tại khoa. Đọc thông báo giới hạn quyền.

The demo administrator lacks department reporting authority for device 009. Check the access message.

![Quyền của người quản trị · Administrator scope](images/faultaccess.jpg)

### Quyền của khoa · Reporting authority

Đăng nhập bằng qa-reporter và mở cùng thiết bị. Nút gửi báo hỏng hiện theo quyền và phạm vi được cấp.

Sign in as qa-reporter and open the same device. The report action appears within the assigned scope.

![Quyền của khoa · Reporting authority](images/faultallowed.jpg)

### Nhập hiện tượng · Describe the fault

Mô tả hiện tượng, ảnh hưởng và thời gian nếu biết. Không nhập định danh người bệnh. Chỉ dùng giả lập.

Describe symptoms, impact and time if known. Exclude patient identifiers and use only invented data.

![Nhập hiện tượng · Describe the fault](images/faultform.jpg)

### Sau khi báo hỏng · Submitted report

Kiểm tra sự kiện đã ghi. Tài khoản báo hỏng trong ví dụ không có quyền tiếp nhận và giao việc.

Check the recorded event. The sample reporter cannot accept and assign the work.

![Sau khi báo hỏng · Submitted report](images/faultsent.jpg)

### Chọn cách xử lý · Select a workflow

Đăng nhập bằng qa-dispatcher, mở đúng phiếu và kiểm tra thông tin ban đầu. Đối chiếu điều kiện trước khi chọn luồng.

As qa-dispatcher, locate the ticket and verify prerequisites before choosing a workflow.

![Chọn cách xử lý · Select a workflow](images/dispatch.jpg)

### Phân công kỹ thuật · Assign a technician

Ghi phạm vi, điều kiện thử và người xử lý. Các giá trị minh họa không phải chỉ dẫn kỹ thuật.

Record scope, test conditions and assignee. The pictured values are training data only.

![Phân công kỹ thuật · Assign a technician](images/dispatchdone.jpg)

### Đã tiếp nhận và giao · Assignment recorded

Kiểm tra người xử lý và bước tiếp theo. Việc giao không thay xác nhận của kỹ thuật viên hoặc quyền cho sử dụng lại.

Verify the assignee and next step. Assignment does not imply acceptance by the technician or a release decision.

![Đã tiếp nhận và giao · Assignment recorded](images/assigned.jpg)

### Lập hồ sơ kiểm định · Start an inspection file

Chọn đúng nhóm và phân biệt máy đã có, máy mới hoặc phòng. Tránh tạo trùng hồ sơ.

Select the group and distinguish existing equipment, a new device and a room. Avoid duplicate records.

![Lập hồ sơ kiểm định · Start an inspection file](images/radnew.jpg)

### Khai báo phòng hoặc khu vực · Register a room or area

Ghi vị trí, đơn vị và thông tin hồ sơ. Theo dõi kết quả khu vực riêng với chứng nhận thiết bị.

Record the location, department and evidence. Track area surveys separately from device certificates.

![Khai báo phòng hoặc khu vực · Register a room or area](images/room.jpg)

### Khai báo phụ kiện · Register an accessory

Ví dụ dùng QA-PK-01. Nhập tên, loại, đơn vị, hãng và mã phụ tùng. Chỉ điền chu kỳ khi có căn cứ.

Use QA-PK-01 as an example. Enter name, type, unit, manufacturer and part number. Leave an unsupported cycle blank.

![Khai báo phụ kiện · Register an accessory](images/filledpart.jpg)

### Kiểm tra sau lưu · Review a saved part

Kiểm tra lại mã vừa tạo, mở menu thao tác để xem lựa chọn sửa chu kỳ và thêm model.

Verify the new code and open the action menu for cycle changes and applicable models.

![Kiểm tra sau lưu · Review a saved part](images/partactions.jpg)

### Điều kiện thêm model · Compatibility prerequisites

Bản thử chưa có đủ hãng, model và máy tham chiếu hợp lệ nên không thể lưu. Cần bổ sung danh mục có căn cứ và đúng quyền.

No eligible reference machine is available in this fixture. Verify manufacturer, model, device and scope before saving.

![Điều kiện thêm model · Compatibility prerequisites](images/model.jpg)

### Danh sách hợp đồng · Contract list

Lọc theo số hợp đồng, nhà cung cấp, hiệu lực. DEMO-01 là hợp đồng mẫu.

Filter by contract number, supplier and term. DEMO-01 is a synthetic contract.

![Danh sách hợp đồng · Contract list](images/contractlist.jpg)

### Xem hợp đồng đã ký · Review a signed contract

Đối chiếu phạm vi, thiết bị liên kết và thời hạn. Chỉ sửa khi có văn bản hợp lệ.

Review coverage, linked devices and dates. Require valid authority for changes.

![Xem hợp đồng đã ký · Review a signed contract](images/contractedit.jpg)

### Điều chỉnh theo máy · Per-device changes

Mở đúng dòng bảo hành. Xác định ngày hiệu lực, phạm vi và lý do trước khi lưu ngoại lệ.

Open the warranty for the correct device. Verify effective dates, scope and reason before saving an exception.

![Điều chỉnh theo máy · Per-device changes](images/extend.jpg)
