const partsView = { version: 0, command: null };
const partsDrafts = new WeakMap();
const partsKinds = { LINH_KIEN: 'Linh kiện', PHU_KIEN: 'Phụ kiện' };
const partsHistoryLabels = { REPLACED: 'Đã thay', CORRECTED: 'Đính chính', VOIDED: 'Hủy hiệu lực' };
const partsCycle = 'type="number" min="1" max="1200" step="1"';
const partsQuantity = 'type="number" min="0" max="1000000" step="1"';

function partsActor() {
  if (partsView.catalogFilter && partsView.actor === S.current?.id) return;
  Object.assign(partsView, {
    actor: S.current?.id, deviceId: null, tab: 'catalog', previousTab: 'catalog', command: null, notice: '',
    catalogStatus: 'active', deleteMode: false,
    catalogFilter: { q: '', kind: '' }, deviceFilter: { q: '', status: '' }, historyFilter: { action: '' }
  });
}

function partsNavigationState() {
  partsActor();
  return { partsActor: partsView.actor, partsTab: partsView.tab, partsDeviceId: partsView.deviceId,
    partsPreviousTab: partsView.previousTab };
}

function restorePartsNavigation(state) {
  partsActor();
  const saved = S.current && state?.partsActor === S.current.id ? state : null;
  const deviceId = typeof saved?.partsDeviceId === 'string' && saved.partsDeviceId ? saved.partsDeviceId : null;
  if (partsView.deviceId !== deviceId) {
    partsView.deviceFilter = { q: '', status: '' };
    partsView.historyFilter = { action: '' };
  }
  partsView.deviceId = deviceId;
  partsView.tab = ['catalog', 'device', 'plan'].includes(saved?.partsTab) ? saved.partsTab : 'catalog';
  partsView.previousTab = saved?.partsPreviousTab === 'device' ? 'device' : 'catalog';
  partsView.deleteMode = false;
  partsView.notice = '';
}

function openDeviceParts(deviceId) {
  partsActor();
  if (partsView.deviceId !== deviceId) {
    partsView.deviceFilter = { q: '', status: '' };
    partsView.historyFilter = { action: '' };
  }
  partsView.deviceId = deviceId;
  partsView.tab = 'device';
  return go('parts');
}

function partsField(label, name, attrs = '', wide = false) {
  const required = /(^| )required( |$)/.test(attrs);
  return `<label class="field${wide ? ' parts-wide' : ''}">${partsLabel(label, required)}<input name="${name}" ${attrs}></label>`;
}

function partsLabel(label, required) {
  return '<span>' + esc(label) + (required ? ' <span class="parts-required" aria-hidden="true">*</span>' : '') + '</span>';
}

function partsOption(value, label) {
  return `<option value="${esc(value)}">${esc(label)}</option>`;
}

function partsSelect(label, name, options, placeholder, { required = true, wide = false } = {}) {
  return `<label class="field${wide ? ' parts-wide' : ''}">${partsLabel(label, required)}<select name="${name}" ${required ? 'required' : ''}>` +
    (placeholder ? partsOption('', placeholder) : '') + options + '</select></label>';
}

function partsOptions(values) {
  return Object.entries(values).map(([value, label]) => partsOption(value, label)).join('');
}

function partsItemOptions(items) {
  return items.map(item => partsOption(item.id, `${item.code} · ${item.name}`)).join('');
}

function partsDate(value) {
  return value ? esc(value.split('-').reverse().join('/')) : '—';
}

function partsQty(value) {
  return value == null || value === '' ? null : Number(value);
}

function partsTable(labels, rows, empty, actions, scroll = false) {
  if (!rows.length) return `<p class="parts-empty">${esc(empty)}</p>`;
  const escapedLabels = labels.map(label => esc(label));
  const headings = actions ? [...escapedLabels, esc('Thao tác')] : escapedLabels;
  return `<div class="table-wrap parts-table${scroll ? ' parts-scroll' : ''}"${scroll ? ' tabindex="0" aria-label="Bảng chi tiết dự trù"' : ''}>` +
    `<table${scroll ? '' : ' class="ui-responsive-table"'}><thead><tr>` +
    headings.map(label => `<th scope="col">${label}</th>`).join('') + '</tr></thead><tbody>' +
    rows.map((row, index) => '<tr>' + row.map((value, col) => `<td data-label="${escapedLabels[col] ?? ''}">${esc(String(value ?? '—'))}</td>`).join('') +
      (actions ? `<td data-label="Thao tác">${actions(index)}</td>` : '') + '</tr>').join('') + '</tbody></table></div>';
}

function partsFilterButtons() {
  return '<div class="actions"><button class="btn secondary" type="submit">Lọc</button>' +
    '<button class="btn secondary" type="button" data-clear>Xóa bộ lọc</button></div>';
}

function partsBindFilter(form, filters, draw) {
  for (const [name, value] of Object.entries(filters)) form.elements[name].value = value;
  const apply = () => {
    Object.assign(filters, Object.fromEntries(new FormData(form)));
    draw();
  };
  form.onsubmit = event => { event.preventDefault(); apply(); };
  form.querySelector('[data-clear]').onclick = () => { form.reset(); apply(); };
  draw();
}

function partsSearch(...values) {
  return values.join(' ').toLocaleLowerCase('vi').normalize('NFD').replace(/\p{M}/gu, '').replace(/đ/g, 'd');
}

function partsAction(action, label, id = '', style = 'secondary') {
  return `<button type="button" class="btn ${style}" data-parts-action="${action}"` +
    `${id ? ` data-parts-id="${esc(id)}"` : ''}>${esc(label)}</button>`;
}

function partsBind(form, submit, current, refresh) {
  const status = form.querySelector('.form-status');
  form.onsubmit = async event => {
    event.preventDefault();
    if (form.ariaBusy === 'true') return;
    const fields = Object.fromEntries(new FormData(form));
    const controls = [...form.elements].filter(control => !control.disabled);
    form.ariaBusy = 'true';
    for (const control of controls) control.disabled = true;
    status.textContent = 'Đang xử lý…';
    status.classList.remove('parts-error');
    try {
      const result = await submit(fields);
      if (current()) await refresh(result);
    } catch (error) {
      if (current()) {
        status.textContent = error.message;
        status.classList.add('parts-error');
      }
    } finally {
      form.ariaBusy = 'false';
      for (const control of controls) control.disabled = false;
    }
  };
}

function partsDiscard(form, close, confirmDraft = true) {
  if (form.ariaBusy === 'true') return;
  if (confirmDraft && partsDrafts.get(form) !== partsFormValues(form) && !window.confirm('Bỏ nội dung đang nhập?')) return;
  close();
}

function partsFormValues(form) {
  return JSON.stringify([...form.elements].filter(control => control.name)
    .map(control => [control.name, control.type === 'checkbox' ? control.checked : control.value]));
}

function partsRememberDraft(form) {
  partsDrafts.set(form, partsFormValues(form));
}

function partsEditor({ id, title, fields, submit, label = 'Lưu', cancelLabel = 'Hủy nhập', notice, setup, danger = false }, current) {
  const dialog = $('#parts-dialog');
  if (dialog.open) return;
  dialog.classList.toggle('parts-compact-dialog', id === 'parts-delete' || id === 'parts-restore');
  dialog.innerHTML = `<form id="${id}"><header class="dialog-head"><h2>${esc(title)}</h2>` +
    '<button class="btn secondary" type="button" data-back>Quay lại</button></header>' +
    `<div class="workspace-body"><div class="parts-fields">${fields}</div><p class="form-status" role="status"></p></div>` +
    `<footer class="dialog-foot"><button class="btn secondary" type="button" data-discard>${esc(cancelLabel)}</button>` +
    `<button class="btn ${danger ? 'parts-danger-solid' : 'primary'}" type="submit">${esc(label)}</button></footer></form>`;
  const form = dialog.querySelector('form');
  if (form.querySelector('[required]')) form.querySelector('.workspace-body').insertAdjacentHTML('afterbegin',
    '<p class="parts-required-note">Trường có dấu * là bắt buộc.</p>');
  const close = () => workspaceClose(dialog);
  form.querySelector('[data-back]').onclick = () => partsDiscard(form, close);
  form.querySelector('[data-discard]').onclick = () => partsDiscard(form, close, false);
  dialog.oncancel = event => { event.preventDefault(); partsDiscard(form, close); };
  dialog.onclose = () => { if (!dialog.open) dialog.replaceChildren(); };
  if (setup) setup(form);
  partsRememberDraft(form);
  partsBind(form, submit, () => current() && dialog.open, async () => {
    partsView.notice = notice;
    try { await partsPage(); } catch (error) {
      close();
      toast('Đã lưu. ' + error.message, true);
    }
  });
  workspaceOpen(dialog);
}

async function partsWrite(action, fields) {
  const signature = JSON.stringify([S.current?.id, action, fields]);
  if (partsView.command?.signature !== signature) {
    partsView.command = { signature, key: crypto.randomUUID() };
  }
  const command = partsView.command;
  const response = await api('/api/parts/action/' + action, {
    ...fields,
    request_key: command.key,
    ...(S.operational ? { operational_ack: true } : { simulation_ack: true })
  });
  if (partsView.command === command) partsView.command = null;
  return response;
}

function partsGroup(title, fields) {
  return `<fieldset class="parts-fields parts-group parts-wide"><legend>${esc(title)}</legend>${fields}</fieldset>`;
}

function partsEquipmentFields() {
  return partsSelect('Hãng sản xuất máy', 'manufacturer', '', 'Chọn hãng sản xuất') +
    partsSelect('Model máy', 'model', '', 'Chọn model') +
    partsSelect('Mã máy', 'reference_device_id', '', 'Chọn mã máy', { wide: true }) +
    '<p role="status" class="parts-picker-status parts-wide"></p>';
}

function bindPartsEquipment(form, current) {
  const names = ['manufacturer', 'model', 'reference_device_id'];
  const controls = names.map(name => form.elements[name]);
  const placeholder = controls.map(control => control.options[0].text);
  const submit = form.querySelector('button[type=submit]');
  const status = form.querySelector('.parts-picker-status');
  let generation = 0;

  async function load(step) {
    const request = ++generation;
    for (let index = step; index < controls.length; index++) {
      controls[index].innerHTML = partsOption('', placeholder[index]);
      controls[index].disabled = true;
    }
    submit.disabled = true;
    status.textContent = '';
    if (step && !controls[step - 1].value) return;
    const query = new URLSearchParams(names.slice(0, step).map((name, index) => [name, controls[index].value]));
    try {
      status.textContent = 'Đang tải lựa chọn…';
      const { options } = await api('/api/parts/equipment?' + query);
      if (request !== generation || !form.isConnected || !current()) return;
      controls[step].insertAdjacentHTML('beforeend', options.map(option => partsOption(option.value, option.label)).join(''));
      controls[step].disabled = options.length === 0;
      status.textContent = options.length ? '' : 'Không có lựa chọn phù hợp trong phạm vi được cấp.';
    } catch (error) {
      if (request === generation && form.isConnected && current()) status.textContent = error.message;
    }
  }

  controls[0].onchange = () => load(1);
  controls[1].onchange = () => load(2);
  controls[2].onchange = () => { submit.disabled = !controls[2].value; };
  load(0);
}

function showPartsDevicePicker(panel, current) {
  panel.innerHTML = '<header class="panel-head"><h2>Chọn máy</h2></header>' +
    `<form id="parts-pick-device" class="panel-body"><p class="parts-required-note">Trường có dấu * là bắt buộc.</p>` +
    partsGroup('Hãng, model và mã máy', partsEquipmentFields()) +
    '<div class="parts-form-actions"><button type="submit" class="btn primary">Mở hồ sơ linh kiện</button></div></form>';
  const form = $('#parts-pick-device');
  bindPartsEquipment(form, current);
  form.onsubmit = event => {
    event.preventDefault();
    const deviceId = form.elements.reference_device_id.value;
    if (deviceId && current()) {
      openDeviceParts(deviceId).catch(error => toast(error.message, true));
    }
  };
}

function partsChooseTab(tab) {
  if (tab === partsView.tab) return;
  const plan = $('#parts-preview');
  const change = () => {
    partsView.previousTab = partsView.tab;
    partsView.tab = tab;
    partsView.deleteMode = false;
    partsView.notice = '';
    rememberPage('parts', partsNavigationState(), true);
    partsPage().catch(error => toast(error.message, true));
  };
  if (plan) partsDiscard(plan, change);
  else change();
}

async function partsPage() {
  if (!S.partsEnabled) return;
  partsActor();
  const version = ++partsView.version;
  const stamp = sessionStamp();
  const current = () => partsView.version === version && S.page === 'parts' && sessionMatches(stamp);
  const pickingDevice = partsView.tab === 'device' && !partsView.deviceId;
  const catalog = pickingDevice ? null : await api('/api/parts/catalog');
  if (!current()) return;
  const dialog = $('#parts-dialog');
  if (dialog?.open) workspaceClose(dialog);
  const tabs = [['catalog', 'Danh mục'], ['device', 'Trong hồ sơ máy'], ['plan', 'Dự trù mua sắm']];
  $('#main').innerHTML = '<div class="parts-shell"><header class="parts-page-head"><h1>Linh kiện, Phụ kiện</h1>' +
    '<nav class="parts-tabs" aria-label="Màn hình linh kiện">' +
    tabs.map(([tab, label]) => `<button type="button" data-parts-tab="${tab}" aria-pressed="${partsView.tab === tab}">${label}</button>`).join('') +
    `</nav></header>${partsView.notice ? `<p role="status" class="parts-notice">${esc(partsView.notice)}</p>` : ''}` +
    '<section class="panel parts-work-area" id="parts-content" aria-label="Nội dung linh kiện"></section>' +
    '<dialog id="parts-dialog"></dialog></div>';
  partsView.notice = '';
  for (const button of document.querySelectorAll('[data-parts-tab]')) {
    button.onclick = () => partsChooseTab(button.dataset.partsTab);
  }
  const panel = $('#parts-content');
  if (partsView.tab === 'catalog') return showPartsCatalogue(panel, catalog, current);
  if (partsView.tab === 'plan') return showPartsPlan(panel, catalog, current);
  if (pickingDevice) return showPartsDevicePicker(panel, current);
  panel.innerHTML = '<p class="panel-body" role="status">Đang tải hồ sơ máy…</p>';
  try {
    const device = await api('/api/parts/device/' + encodeURIComponent(partsView.deviceId));
    if (current()) showPartsDevice(panel, catalog, device, current);
  } catch (error) {
    if (current()) panel.innerHTML = `<p class="panel-body parts-error" role="status">${esc(error.message)}</p>`;
  }
}

function partsCatalogueTable(rows, { manager, deleting, archived, empty }) {
  if (!rows.length) return `<p class="parts-catalog-empty">${esc(empty)}</p>`;
  const moment = new Intl.DateTimeFormat('vi-VN', {
    dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Ho_Chi_Minh'
  });
  const body = rows.map(({item, models}) => {
    const specs = [item.manufacturer, item.part_number && `P/N ${item.part_number}`].filter(Boolean).join(' · ');
    const modelText = models.length ? models.map(text => `<div>${esc(text)}</div>`).join('') :
      '<span class="parts-entry-note">Chưa khai báo</span>';
    let actions = '';
    if (manager) {
      if (archived) actions = partsAction('restore', 'Khôi phục', item.id);
      else if (deleting) actions = partsAction('delete', 'Xóa hạng mục', item.id, 'secondary parts-danger');
      else actions = '<details class="parts-catalog-actions"><summary>Thao tác <span aria-hidden="true">▾</span></summary>' +
        partsAction('cycle', 'Sửa chu kỳ', item.id) + partsAction('application', 'Thêm model áp dụng', item.id) + '</details>';
    }
    return `<tr data-part-code="${esc(item.code)}">
      <td class="parts-entry"><strong>${esc(item.name)}</strong>
        <div class="parts-entry-meta"><code>${esc(item.code)}</code><span>${esc(partsKinds[item.kind] || item.kind)}</span></div>
        ${specs ? `<small class="parts-entry-note">${esc(specs)}</small>` : ''}
      </td>
      <td class="parts-entry-cycle"><span class="parts-mobile-label">Đơn vị · Chu kỳ</span>${esc(item.unit)}
        <small class="parts-entry-note">${item.cycle_months ? `${esc(String(item.cycle_months))} tháng` : 'Chưa nhập chu kỳ'}</small></td>
      <td class="parts-entry-model"><span class="parts-mobile-label">Model áp dụng</span>${modelText}
        ${archived ? `<small class="parts-entry-note">Đã xóa lúc ${esc(moment.format(new Date(item.deleted_at)))}</small>` : ''}</td>
      ${manager ? `<td class="parts-entry-actions">${actions}</td>` : ''}
    </tr>`;
  }).join('');
  return '<table class="parts-catalog-table"><thead><tr><th scope="col">Hạng mục</th>' +
    '<th scope="col">Đơn vị · Chu kỳ</th><th scope="col">Model áp dụng</th>' +
    (manager ? '<th scope="col">Thao tác</th>' : '') + `</tr></thead><tbody>${body}</tbody></table>`;
}

function showPartsCatalogue(panel, catalog, current) {
  const manager = !S.read_only && catalog.can_manage;
  const kinds = partsOptions(partsKinds);
  const deleted = manager ? catalog.deleted_items : [];
  const items = new Map([...catalog.items, ...deleted].map(item => [item.id, item]));
  const entries = [...items.values()].map(item => {
    const models = item.applications.map(value => value.manufacturer + ' · ' + value.model);
    return { item, models, text:partsSearch(item.code, item.name, item.manufacturer, item.part_number, ...models) };
  });
  panel.innerHTML = '<header class="parts-catalog-head"><h2>Danh mục</h2>' +
    (manager ? '<div class="parts-catalog-controls">' +
      partsAction('delete-mode', 'Xóa dữ liệu', '', 'secondary parts-danger') +
      partsAction('add', 'Thêm hạng mục', '', 'primary') + '</div>' : '') + '</header>' +
    (manager ? '<div class="parts-catalog-status" role="group" aria-label="Trạng thái danh mục">' +
      `<button type="button" data-parts-action="active">Đang dùng <span>${catalog.items.length}</span></button>` +
      `<button type="button" data-parts-action="archived">Đã xóa <span>${deleted.length}</span></button></div>` : '') +
    '<form class="parts-catalog-filter" id="parts-catalog-filter" aria-label="Lọc danh mục">' +
    partsField('Tìm hạng mục', 'q', 'type="search" placeholder="Mã, tên, hãng, model hoặc P/N"') +
    partsSelect('Loại hạng mục', 'kind', kinds, 'Tất cả loại', { required: false }) + partsFilterButtons() +
    '</form><p class="parts-delete-guide" role="status" hidden>Chọn Xóa hạng mục tại dòng cần chuyển vào Đã xóa.</p>' +
    '<p class="parts-catalog-count" aria-live="polite"></p><div id="parts-items"></div>';
  const filter = partsView.catalogFilter;
  const draw = () => {
    const archived = manager && partsView.catalogStatus === 'archived';
    const deleting = manager && partsView.deleteMode && !archived;
    if (manager) {
      const toggle = panel.querySelector('[data-parts-action=delete-mode]');
      toggle.hidden = archived;
      toggle.textContent = deleting ? 'Thoát chế độ xóa' : 'Xóa dữ liệu';
      toggle.setAttribute('aria-pressed', deleting);
      panel.querySelector('[data-parts-action=add]').hidden = archived || deleting;
      panel.querySelector('[data-parts-action=active]').setAttribute('aria-pressed', !archived);
      panel.querySelector('[data-parts-action=archived]').setAttribute('aria-pressed', archived);
      panel.querySelector('.parts-delete-guide').hidden = !deleting;
    }
    const query = partsSearch(filter.q.trim());
    const group = entries.filter(({item}) => Boolean(item.deleted_at) === archived);
    const rows = group.filter(({item, text}) => (!filter.kind || item.kind === filter.kind) && text.includes(query));
    panel.querySelector('.parts-catalog-count').textContent = `${rows.length} / ${group.length} hạng mục`;
    $('#parts-items').innerHTML = partsCatalogueTable(rows, { manager, deleting, archived,
      empty:group.length ? 'Không tìm thấy hạng mục phù hợp.' : (archived ? 'Chưa có hạng mục đã xóa.' : 'Danh mục chưa có hạng mục.') });
  };
  partsBindFilter($('#parts-catalog-filter'), filter, draw);
  if (!manager) return;
  panel.onclick = event => {
    const button = event.target.closest('[data-parts-action]');
    if (!button) return;
    const action = button.dataset.partsAction;
    if (action === 'active' || action === 'archived') {
      partsView.catalogStatus = action;
      partsView.deleteMode = false;
      draw();
      return;
    }
    if (action === 'delete-mode') {
      partsView.deleteMode = !partsView.deleteMode;
      draw();
      return;
    }
    const item = items.get(button.dataset.partsId);
    const menu = button.closest('details');
    if (menu) {
      menu.querySelector('summary').focus({ preventScroll:true });
      menu.open = false;
    }
    if (action === 'add') {
      const fields = partsGroup('Thông tin hạng mục', partsField('Mã hạng mục', 'code', 'required maxlength="80"') +
        partsField('Tên hạng mục', 'name', 'required maxlength="250"') +
        partsSelect('Loại', 'kind', kinds, 'Chọn loại') +
        partsField('Đơn vị tính', 'unit', 'required maxlength="50" placeholder="Ví dụ: chiếc"')) +
        partsGroup('Thông tin kỹ thuật', partsField('Hãng sản xuất linh kiện, phụ kiện', 'manufacturer', 'maxlength="250"') +
        partsField('Mã phụ tùng (P/N)', 'part_number', 'maxlength="250"') +
        partsField('Chu kỳ (tháng)', 'cycle_months', partsCycle) +
        '<p class="parts-help">Để trống chu kỳ nếu chưa có căn cứ. Có thể bổ sung sau.</p>');
      partsEditor({ id:'parts-add', title:'Thêm hạng mục', fields, label:'Lưu hạng mục', notice:'Đã thêm hạng mục.',
        submit: data => partsWrite('catalog', { ...data, cycle_months: partsQty(data.cycle_months) }) }, current);
    } else if (item && button.dataset.partsAction === 'cycle') {
      partsEditor({ id:'parts-cycle', title:'Sửa chu kỳ danh mục',
        fields:`<p class="parts-context parts-wide">${esc(item.code + ' · ' + item.name)}</p>` +
          partsField('Chu kỳ (tháng)', 'cycle_months', partsCycle) +
          '<p class="parts-help parts-wide">Dùng để gợi ý khi xác nhận vị trí lắp mới. Chu kỳ đang áp dụng được quản lý trong hồ sơ máy.</p>',
        setup: form => { form.elements.cycle_months.value = item.cycle_months ?? ''; },
        submit: data => partsWrite('catalog-cycle', { part_id:item.id, cycle_months:partsQty(data.cycle_months),
          expected_cycle_months:item.cycle_months }), notice:'Đã cập nhật chu kỳ danh mục.' }, current);
    } else if (item && !item.deleted_at && action === 'delete') {
      partsEditor({ id:'parts-delete', title:'Xóa hạng mục đã lưu',
        fields:`<p class="parts-context parts-wide">${esc(item.code + ' · ' + item.name)}</p>` +
          '<p class="parts-wide">Hạng mục sẽ chuyển vào Đã xóa. Vị trí lắp, model áp dụng và lịch sử thay được lưu để tra cứu và khôi phục.</p>',
        submit: () => partsWrite('catalog-delete', { part_id:item.id }),
        label:'Xóa hạng mục', cancelLabel:'Giữ hạng mục', danger:true, notice:'Đã chuyển hạng mục vào Đã xóa.' }, current);
    } else if (item?.deleted_at && action === 'restore') {
      partsEditor({ id:'parts-restore', title:'Khôi phục hạng mục',
        fields:`<p class="parts-context parts-wide">${esc(item.code + ' · ' + item.name)}</p>` +
          '<p class="parts-wide">Hạng mục sẽ trở lại danh mục Đang dùng cùng các liên kết đã lưu.</p>',
        submit: () => partsWrite('catalog-restore', { part_id:item.id }),
        label:'Khôi phục', cancelLabel:'Hủy', notice:'Đã khôi phục hạng mục.' }, current);
    } else if (item && button.dataset.partsAction === 'application') {
      partsEditor({ id:'parts-application', title:'Thêm model áp dụng',
        fields:`<p class="parts-context parts-wide">${esc(item.code + ' · ' + item.name)}</p>` +
          partsGroup('Máy tham chiếu', partsEquipmentFields()) +
          '<p class="parts-help parts-wide">Hạng mục sẽ xuất hiện cho các máy cùng hãng và model. Khi lắp vẫn cần đối chiếu tài liệu của từng máy.</p>',
        setup: form => bindPartsEquipment(form, current),
        submit: data => partsWrite('catalog-application', { ...data, part_id:item.id }),
        notice:'Đã thêm model áp dụng.' }, current);
    }
  };
}

function showPartsDevice(panel, catalog, device, current) {
  const canWrite = !S.read_only && device.can_write;
  const missing = device.missing_equipment;
  const applicable = new Set(device.applicable_part_ids);
  const items = catalog.items.filter(item => applicable.has(item.id));
  const canConfirm = canWrite && !missing.length && items.length && device.documents.length && device.today;
  const positions = new Map(device.positions.map(row => [row.id, row]));
  const filter = partsView.deviceFilter;
  const historyFilter = partsView.historyFilter;
  const identity = [device.manufacturer, device.model, device.site].filter(Boolean).join(' · ');
  panel.innerHTML = `<header class="panel-head"><div><h2>${esc(device.device_code + ' · ' + (device.device_name || ''))}</h2>` +
    (identity ? `<p>${esc(identity)}</p>` : '') + '</div><div class="actions">' +
    partsAction('choose-device', 'Chọn máy khác') + partsAction('registry', 'Quay lại hồ sơ máy') +
    (canConfirm ? partsAction('confirm', 'Thêm vị trí lắp', '', 'primary') : '') +
    '</div></header><div class="panel-body">' +
    (device.blocked ? `<p class="warning-box">${esc(device.blocked)}</p>` : '') +
    (canWrite && !canConfirm ? '<p class="parts-help">' +
      (missing.length ? `Bổ sung ${esc(missing.join(', '))} trong hồ sơ máy để xác nhận vị trí lắp.` :
        !items.length ? 'Chưa có hạng mục áp dụng. Vào Danh mục, chọn Thêm model áp dụng cho hạng mục cần dùng.' :
        !device.documents.length ? 'Cần tài liệu kỹ thuật sẵn sàng trong hồ sơ máy để xác nhận vị trí lắp.' :
        'Cần xác nhận ngày nghiệp vụ để nhập ngày lắp.') + '</p>' : '') +
    '<h3>Vị trí lắp và hạn thay</h3><form id="parts-device-filter" class="query-filters" aria-label="Lọc vị trí lắp">' +
    partsField('Tìm vị trí hoặc hạng mục', 'q', 'type="search"') +
    partsSelect('Trạng thái', 'status', partsOptions({verified:'Đã xác nhận', pending:'Chờ xác minh', deleted:'Hạng mục đã xóa'}),
      'Tất cả trạng thái', { required: false }) + partsFilterButtons() +
    '</form><div id="parts-positions"></div><section class="parts-section"><h3>Lịch sử thay</h3>' +
    '<form id="parts-history-filter" class="query-filters" aria-label="Lọc lịch sử thay">' +
    partsSelect('Thao tác', 'action', partsOptions(partsHistoryLabels), 'Tất cả thao tác', { required: false }) +
    partsFilterButtons() + '</form><div id="parts-history"></div></section></div>';
  const positionStatus = row => row.catalog_deleted_at ? 'deleted' : (row.verified ? 'verified' : 'pending');
  const positionStatusText = { deleted:'Hạng mục đã xóa', verified:'Đã xác nhận', pending:'Chờ xác minh' };
  partsBindFilter($('#parts-device-filter'), filter, () => {
    const query = partsSearch(filter.q.trim());
    const rows = device.positions.filter(row => partsSearch(row.position, row.code, row.name).includes(query) &&
      (!filter.status || filter.status === positionStatus(row)));
    $('#parts-positions').innerHTML = partsTable(['Vị trí', 'Hạng mục', 'Chu kỳ (tháng)', 'Lắp/thay gần nhất', 'Hạn thay', 'Trạng thái'],
      rows.map(row => [row.position, row.code + ' · ' + row.name, row.cycle_months, partsDate(row.last_on),
        partsDate(row.next_due_on), positionStatusText[positionStatus(row)]]),
      device.positions.length ? 'Không có vị trí phù hợp.' : 'Chưa có vị trí lắp.', canWrite ? index => {
        const row = rows[index], danger = 'secondary parts-danger';
        const options =
          (!row.catalog_deleted_at && row.verified && device.today ? partsAction('replace', 'Ghi lần thay', row.id) : '') +
          (!row.catalog_deleted_at && device.documents.length && !missing.length ? partsAction('reconfirm', 'Xác minh lại', row.id) : '') +
          (row.effective_revision && device.today ?
            partsAction('correct', 'Đính chính', row.id) + partsAction('void', 'Hủy hiệu lực lần thay', row.id, danger) : '');
        return options ? `<details class="parts-row-menu"><summary>Thao tác</summary><div class="parts-row-actions">${options}</div></details>` : '—';
      } : null);
  });
  partsBindFilter($('#parts-history-filter'), historyFilter, () => {
    const rows = device.history.filter(row => !historyFilter.action || row.action === historyFilter.action);
    $('#parts-history').innerHTML = partsTable(['Vị trí', 'Ngày thay', 'Chứng từ', 'Thao tác', 'Lý do'],
      rows.map(row => [row.position, partsDate(row.replaced_on), row.source_ref, partsHistoryLabels[row.action], row.reason]),
      device.history.length ? 'Không có ghi nhận phù hợp.' : 'Chưa có lịch sử thay.');
  });
  panel.onclick = event => {
    const button = event.target.closest('[data-parts-action]');
    if (!button) return;
    const action = button.dataset.partsAction;
    if (action === 'registry') return registryDetail(device.device_id).catch(error => toast(error.message, true));
    if (action === 'choose-device') {
      partsView.deviceId = null;
      partsView.deviceFilter = { q:'', status:'' };
      partsView.historyFilter = { action:'' };
      rememberPage('parts', partsNavigationState(), true);
      return partsPage().catch(error => toast(error.message, true));
    }
    if (canWrite) openPartsDeviceEditor(action, positions.get(button.dataset.partsId), items, device, current);
  };
}

function openPartsDeviceEditor(action, row, items, device, current) {
  const base = { device_id: device.device_id, ...(row ? { position_id:row.id } : {}) };
  const context = `<p class="parts-context parts-wide">${esc(row ? row.position + ' · ' + row.code + ' · ' + row.name : device.device_code)}</p>`;
  const dates = device.today ? ` max="${esc(device.today)}"` : '';
  if (action === 'confirm' || action === 'reconfirm') {
    const isNew = action === 'confirm';
    const documents = new Map(device.documents.map(doc => [doc.version_id, doc]));
    let groups = '';
    for (const [technical, label] of [[true,'Tài liệu kỹ thuật'], [false,'Tài liệu khác trong hồ sơ máy']]) {
      const options = device.documents.filter(doc => doc.technical === technical)
        .map(doc => partsOption(doc.version_id, `${doc.title} · bản ${doc.revision}`)).join('');
      if (options) groups += `<optgroup label="${label}">${options}</optgroup>`;
    }
    const fields = context + (isNew ? partsGroup('Hạng mục và vị trí lắp',
      partsSelect('Hạng mục phù hợp với máy', 'part_id', partsItemOptions(items), 'Chọn hạng mục', { wide: true }) +
      partsField('Vị trí lắp', 'position', 'required maxlength="100"') +
      partsField('Ngày lắp thực tế', 'installed_on', 'type="date" required' + dates)) : '') +
      partsGroup('Căn cứ và chu kỳ thay', partsSelect('Tài liệu làm căn cứ', 'evidence', groups, 'Chọn tài liệu của máy', { wide: true }) +
      partsField('Trang hoặc mục tài liệu', 'source_location', 'required maxlength="250"') +
      partsField('Chu kỳ tại vị trí (tháng)', 'cycle_months', partsCycle + ' required') +
      (isNew ? '<p class="parts-help parts-wide">Đối chiếu hạng mục, vị trí và chu kỳ với trang tài liệu đã chọn.</p>' :
        partsField('Lý do xác minh lại', 'reason', 'required maxlength="250"', true)));
    partsEditor({ id: isNew ? 'parts-confirm' : 'parts-reconfirm', title:isNew ? 'Thêm vị trí lắp' : 'Xác minh lại vị trí',
      fields,
      setup: form => {
        form.elements.evidence.onchange = () => { form.elements.source_location.value = ''; };
        if (isNew) {
          form.elements.part_id.onchange = () => {
            form.elements.cycle_months.value = items.find(item => item.id === form.elements.part_id.value)?.cycle_months ?? '';
            form.elements.evidence.value = form.elements.source_location.value = '';
          };
        } else {
          form.elements.cycle_months.value = row.cycle_months;
          form.elements.source_location.value = row.source_location || '';
          if (documents.has(row.version_id)) form.elements.evidence.value = row.version_id;
        }
      },
      submit: data => {
        const doc = documents.get(data.evidence);
        if (!doc) throw new Error('Chọn tài liệu làm căn cứ.');
        const evidence = { document_id:doc.document_id, version_id:doc.version_id, source_location:data.source_location };
        const position = isNew ? { part_id:data.part_id, position:data.position, installed_on:data.installed_on } :
          { expected_basis_revision:row.basis_revision, reason:data.reason };
        return partsWrite(action, { ...base, ...position, evidence, expected_device_revision:device.device_revision,
          cycle_months:Number(data.cycle_months) });
      }, notice: isNew ? 'Đã lưu vị trí lắp.' : 'Đã cập nhật căn cứ vị trí lắp.' }, current);
    return;
  }
  const labels = { replace: ['Ghi lần thay', 'Đã ghi lần thay.'], correct: ['Đính chính ngày thay', 'Đã đính chính ngày thay.'],
    void: ['Hủy hiệu lực lần thay gần nhất', 'Đã hủy hiệu lực lần thay gần nhất.'] };
  const [title, notice] = labels[action];
  const fields = context + (action === 'void' ? `<p class="parts-wide">Lần thay ngày ${partsDate(row.last_on)} sẽ được ghi hủy hiệu lực.</p>` :
    partsField('Ngày thay thực tế', 'replaced_on', `type="date" required min="${esc(action === 'replace' ? row.last_on : row.installed_on)}"${dates}`)) +
    (action === 'replace' ? partsField('Chứng từ và dòng thực hiện', 'source_ref', 'required maxlength="250"') :
      partsField('Lý do', 'reason', 'required maxlength="250"', true));
  partsEditor({ id:'parts-' + action, title, fields,
    submit: data => partsWrite(action, { ...base, ...data, expected_revision:row.revision,
      ...(action === 'replace' ? { expected_basis_revision:row.basis_revision } : {}) }),
    label:action === 'void' ? 'Hủy hiệu lực' : 'Lưu', notice, danger:action === 'void' }, current);
}

function showPartsPlan(panel, catalog, current) {
  panel.innerHTML = '<header class="panel-head"><h2>Dự trù mua sắm</h2>' +
    '<button class="btn secondary" type="button" id="parts-plan-back">Quay lại</button></header>';
  const backTab = partsView.previousTab === 'device' ? 'device' : 'catalog';
  $('#parts-plan-back').onclick = () => partsChooseTab(backTab);
  if (!catalog.today || !catalog.items.length || S.read_only || !catalog.can_preview) {
    const message = !catalog.items.length ? 'Thêm hạng mục trong Danh mục trước khi tính dự trù.' :
      !catalog.today ? 'Cần xác nhận ngày nghiệp vụ trước khi tính dự trù.' : 'Tài khoản hiện tại chưa có quyền dự trù theo cơ sở.';
    panel.insertAdjacentHTML('beforeend', `<p class="panel-body">${message}</p>`);
    return;
  }
  const today = catalog.today;
  const endLimit = new Date(Date.parse(today) + 366 * 86400000).toISOString().slice(0, 10);
  const range = `type="date" required min="${esc(today)}" max="${esc(endLimit)}"`;
  const fields = partsSelect('Hạng mục', 'part_id', partsItemOptions(catalog.items), 'Chọn hạng mục') +
    partsSelect('Cơ sở', 'site', catalog.preview_sites.map(site => partsOption(site, site)).join(''),
      catalog.preview_sites.length > 1 ? 'Chọn cơ sở' : '') +
    partsField('Từ ngày', 'from_on', range + ` value="${esc(today)}"`) + partsField('Đến ngày', 'to_on', range);
  const stockFields = partsField('Căn cứ số chốt', 'stock_ref', 'required maxlength="250"', true) +
    partsField('Tồn khả dụng sau giữ chỗ', 'available', partsQuantity + ' required') +
    partsField('Mức dự phòng đã chốt', 'reserve', partsQuantity + ' required') +
    partsField('Lượng hàng về đã xác nhận', 'incoming', partsQuantity + ' required') +
    `<div id="parts-arrival" class="parts-fields parts-wide" hidden>${partsField('Ngày hàng về sẵn sàng', 'ready_on',
      `type="date" min="${esc(today)}" required`)}${partsField('Mã dòng hàng về', 'receipt_ref', 'required maxlength="250"')}</div>` +
    partsField('Thời gian cung ứng (ngày)', 'lead_days', 'type="number" min="0" max="730" step="1"') +
    partsField('Quy cách đóng gói', 'pack', 'type="number" min="1" max="1000000" step="1"') +
    partsField('Mức đặt tối thiểu', 'minimum', partsQuantity);
  panel.insertAdjacentHTML('beforeend', '<form id="parts-preview" class="panel-body">' +
    '<p class="parts-required-note">Trường có dấu * là bắt buộc.</p>' + partsGroup('Phạm vi dự trù', fields) +
    '<details class="parts-section"><summary>Nguồn hàng và điều kiện đặt mua</summary>' +
    '<label class="parts-check"><input type="checkbox" name="use_stock">Dùng số liệu nguồn hàng đã chốt</label>' +
    '<p class="parts-help">Chỉ ghi 0 khi đã xác nhận bằng 0. Có thể tính nhu cầu trước khi chốt nguồn hàng.</p>' +
    `<fieldset class="parts-fields" id="parts-stock" disabled hidden>${stockFields}</fieldset></details>` +
    '<div class="parts-form-actions"><button class="btn secondary" type="button" data-discard>Hủy nhập</button>' +
    '<button class="btn primary" type="submit">Tính dự trù</button></div><p class="form-status" role="status"></p></form>' +
    '<div class="panel-body" id="parts-result" aria-live="polite"></div>');
  const form = $('#parts-preview');
  const el = form.elements;
  const results = $('#parts-result');
  const status = form.querySelector('.form-status');
  let previewInput, sequence = 0;
  const sync = () => {
    el.to_on.min = el.from_on.value || today;
    if (el.to_on.value && el.to_on.value < el.to_on.min) el.to_on.value = '';
    $('#parts-stock').hidden = $('#parts-stock').disabled = !el.use_stock.checked;
    const hasArrival = Number(el.incoming.value) > 0;
    $('#parts-arrival').hidden = !hasArrival;
    el.ready_on.disabled = el.receipt_ref.disabled = !hasArrival;
    if (!hasArrival) el.ready_on.value = el.receipt_ref.value = '';
  };
  const clearResult = () => { sequence++; results.replaceChildren(); };
  sync();
  partsRememberDraft(form);
  form.addEventListener('input', () => { sync(); clearResult(); status.textContent = ''; });
  form.querySelector('[data-discard]').onclick = () => partsDiscard(form, () => {
    form.reset();
    clearResult();
    partsRememberDraft(form);
    form.hidden = true;
    partsChooseTab(backTab);
  }, false);
  partsBind(form, data => {
    clearResult();
    const stock = data.use_stock ? { as_of:today, source_ref:data.stock_ref,
      available:partsQty(data.available), reserve:partsQty(data.reserve),
      arrivals:Number(data.incoming) ? [{ ready_on:data.ready_on, quantity:partsQty(data.incoming), source_ref:data.receipt_ref }] : [] } : null;
    previewInput = { part_id:data.part_id, site:data.site, from_on:data.from_on, to_on:data.to_on, stock,
      lead_days:partsQty(data.lead_days), pack:partsQty(data.pack), minimum:partsQty(data.minimum) };
    return api('/api/parts/preview', previewInput);
  }, current, result => {
    partsRememberDraft(form);
    status.textContent = 'Đã tính theo ngày chốt ' + partsDate(result.as_of) + '.';
    const version = sequence;
    showPartsPlanResult(results, result, previewInput, () => current() && sequence === version);
  });
}

function showPartsPlanResult(box, result, input, current) {
  const unit = esc(result.part.unit);
  box.innerHTML = '<section class="parts-result-summary"><h3>Nhu cầu ' + esc(String(result.demand_total)) + ' ' + unit + '</h3>' +
    (result.purchase_total == null ? '' : '<p><strong>Mua đề xuất ' + esc(String(result.purchase_total)) + ' ' + unit + '</strong></p>') +
    (result.previous_demand ? '<p>Đã tính ' + esc(String(result.previous_demand)) + ' lượt cần trước kỳ khi cân đối nguồn.</p>' : '') +
    (result.pending ? '<p>' + esc(String(result.pending)) + ' vị trí chờ xác minh.</p>' : '') +
    (!result.proposal_ready ? '<p class="parts-help">Lượng mua cần rà soát.</p>' : '') + '</section>' +
    partsTable(['Ngày cần', 'Máy và mốc gốc', 'Lượt thay', 'Thiếu lũy kế tại mốc', 'Mua bổ sung', 'Ngày đặt',
      'Dự kiến sẵn sàng', 'Thiếu đúng hạn sau đề xuất'],
      result.rows.map(row => [partsDate(row.need_on) + (row.before_period ? ' · Trước kỳ' : ''),
        row.needs.map(partsNeed).join(', ') + (row.quantity > row.needs.length ? ' và các lượt khác' : ''),
        row.quantity, row.shortage, row.suggested_purchase, partsDate(row.order_by), partsDate(row.proposed_ready_on),
        row.projected_gap_on_need]), 'Không có nhu cầu theo kỳ đã chọn.', null, true) +
    (result.source_ref ? '<p>Nguồn số chốt ' + esc(result.source_ref) + '</p>' : '') +
    '<div class="actions" id="parts-trace-actions"></div><div id="parts-trace-result" aria-live="polite"></div>';
  const traceBox = box.querySelector('#parts-trace-result');
  const actions = box.querySelector('#parts-trace-actions');
  let activeTrace = 0;
  async function showTrace(date, offset = 0) {
    const token = ++activeTrace;
    traceBox.textContent = 'Đang tải truy vết…';
    try {
      const { trace } = await api('/api/parts/preview', { ...input, input_id:result.input_id, trace_on:date, trace_offset:offset });
      if (!current() || token !== activeTrace) return;
      traceBox.innerHTML = '<h4>Truy vết ngày ' + partsDate(trace.need_on) + '</h4>' +
        partsTable(['Mã máy', 'Vị trí', 'Ngày cần gốc', 'Điều kiện'], trace.needs.map(row =>
          [row.device_code, row.position, partsDate(row.original_due_on), row.depends_on_prior_replacement ? 'Nếu lần trước thay đúng lịch' : '']),
          'Không còn lượt thay.') +
        '<div class="actions"><button class="btn secondary" id="parts-trace-prev" type="button">Trang trước</button>' +
        '<button class="btn secondary" id="parts-trace-next" type="button">Trang sau</button></div>';
      const previous = $('#parts-trace-prev'), next = $('#parts-trace-next');
      previous.disabled = offset === 0;
      next.disabled = offset + 50 >= trace.total;
      previous.onclick = () => showTrace(date, Math.max(0, offset - 50));
      next.onclick = () => showTrace(date, offset + 50);
    } catch (error) {
      if (current() && token === activeTrace) traceBox.textContent = error.message;
    }
  }
  for (const row of result.rows.filter(row => row.quantity > row.needs.length)) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn secondary';
    button.textContent = `Xem ${row.quantity} lượt ngày ${partsDate(row.need_on)}`;
    button.onclick = () => showTrace(row.need_on);
    actions.append(button);
  }
}

function partsNeed(need) {
  return need.device_code + ' · ' + need.position + ' · ' + partsDate(need.original_due_on) +
    (need.depends_on_prior_replacement ? ' (nếu lần trước đúng lịch)' : '');
}
