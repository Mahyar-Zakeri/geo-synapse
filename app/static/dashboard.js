const state = {
  stationId: '',
  stations: [],
  station: null,
  points: [],
  images: [],
  selected: null,
  reviewId: null,
  settings: {},
  rubrics: {},
  result: null,
  pointPage: 1,
  map: null,
  markers: [],
  addPointMode: false,
  setCenterMode: false,
  transitStations: [],
  metroLayer: null,
  brtLayer: null,
  showMetroLayer: true,
  showBrtLayer: true,
  searchMarker: null,
  spatialResult: null,
  pointTextReports: {},
  captureMessages: new Map()
};

const $ = (selector) => document.querySelector(selector);
const esc = (text) => text == null ? '' : String(text).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fa = (value) => value == null ? '' : String(value).replace(/[0-9]/g, d => '۰۱۲۳۴۵۶۷۸۹'[d]);

const labels = {
  AVAILABLE: 'دارای تصویر',
  NO_COVERAGE: 'فاقد تصویر',
  UNCHECKED: 'بررسی‌نشده',
  PENDING_REVIEW: 'در انتظار بازبینی',
  ACCEPTED: 'تأییدشده',
  REJECTED: 'ردشده',
  ACCESS_RESTRICTED: 'دسترسی محدود',
  NOT_CONFIGURED: 'تنظیم نشده',
  MANUAL_REVIEW: 'در انتظار بررسی دستی',
  ERROR: 'خطای دسترسی',
  COMPLETE: 'دارای عکس تأییدشده',
  PARTIAL: 'دارای عکس تأییدشده',
  NO_IMAGERY: 'فاقد تصویر معتبر',
  NEEDS_COLLECTION: 'نیازمند تصویر',
  NOT_APPLICABLE: 'نامربوط',
  LOW_QUALITY: 'کیفیت پایین',
  MODERATE_QUALITY: 'کیفیت متوسط',
  HIGH_QUALITY: 'کیفیت بالا',
  INSUFFICIENT_DATA: 'داده ناکافی'
};

const sourceNames = {
  GOOGLE_STREETVIEW: 'نمای خیابان گوگل',
  FIELD_PHOTO: 'عکس میدانی'
};

const promptNames = {BASE: 'ساده', GUIDED: 'متوسط', EXPERT: 'پیشرفته'};

const cardinalMap = {
  0: 'شمال (۰°)',
  90: 'شرق (۹۰°)',
  180: 'جنوب (۱۸۰°)',
  270: 'غرب (۲۷۰°)',
  360: 'پانورامای ۳۶۰°'
};

const tone = (status) => ({
  AVAILABLE: 'tone-green',
  ACCEPTED: 'tone-green',
  COMPLETE: 'tone-green',
  HIGH_QUALITY: 'tone-green',
  PARTIAL: 'tone-green',
  PENDING_REVIEW: 'tone-amber',
  MODERATE_QUALITY: 'tone-amber',
  REJECTED: 'tone-amber',
  NO_COVERAGE: 'tone-red',
  NO_IMAGERY: 'tone-red',
  LOW_QUALITY: 'tone-red',
  NEEDS_COLLECTION: 'tone-blue'
}[status] || 'tone-blue');

const formatImageDate = (iso) => {
  if (!iso) return 'نامشخص';
  if (/^\d{4}(?:-\d{2})?$/.test(iso)) return fa(iso);
  const hasTime = iso.includes('T');
  try {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return new Intl.DateTimeFormat('fa-IR', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      timeZone: hasTime ? 'Asia/Tehran' : 'UTC',
      ...(hasTime ? {hour: '2-digit', minute: '2-digit'} : {})
    }).format(d);
  } catch (_) {
    return String(iso).slice(0, 16).replace('T', ' ');
  }
};

const pill = (status) => `<span class="pill ${tone(status)}">${esc(labels[status] || status)}</span>`;
const date = (value) => value ? esc(value) : 'نامشخص';
const metricValue = (value) => value == null ? '—' : fa(value);

async function api(path, options = {}) {
  const response = await fetch(path, options);
  let data;
  try {
    data = await response.json();
  } catch (_) {
    throw new Error('پاسخ سرور قابل خواندن نیست.');
  }
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'اطلاعات ارسالی معتبر نیست.');
  }
  return data;
}

const post = (path, body) => api(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
const put = (path, body) => api(path, {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});

function notice(message, error = false) {
  const el = $('#notice');
  if (!el) return;
  el.innerHTML = `<span style="margin-left: 8px; font-size: 15px;">${error ? '⚠️' : '✓'}</span><span>${esc(message)}</span>`;
  el.hidden = false;
  el.classList.toggle('error', error);
  clearTimeout(notice._timer);
  notice._timer = setTimeout(() => { el.hidden = true; }, 4000);
}

function safeLink(url, text) {
  return /^https:\/\//.test(url || '') ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(text)} ↗</a>` : '';
}

async function busy(button, action) {
  if (!button) return;
  button.disabled = true;
  const origHtml = button.innerHTML;
  try {
    await action();
  } catch (error) {
    notice(error.message, true);
  } finally {
    button.disabled = false;
    button.innerHTML = origHtml;
  }
}

function switchTab(name) {
  if (!state.stationId && name !== 'method') return;
  document.querySelectorAll('.tab-panel').forEach(p => { p.hidden = p.id !== name; });
  document.querySelectorAll('[data-tab]').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  $('#page-title').textContent = {
    collection: 'گردآوری تصاویر پیاده‌رو',
    images: 'تصاویر تأییدشده',
    results: 'ارزیابی و نتایج',
    method: 'روش و چارچوب پژوهش'
  }[name];
  if (name === 'collection' && state.map) state.map.invalidateSize();
  $('#metrics').hidden = name !== 'collection';
  $('#station-exports').hidden = name !== 'collection';
  if (name === 'results') showResultView($('.result-switch [aria-pressed=true]').getAttribute('aria-controls'));
}

function showResultView(id) {
  for (const button of document.querySelectorAll('.result-switch button')) {
    const pane = document.getElementById(button.getAttribute('aria-controls'));
    pane.hidden = pane.id !== id;
    button.setAttribute('aria-pressed', String(!pane.hidden));
  }
  if ($('#results').hidden) return;
  if (id === 'gis') {
    if (gis.layer) renderPilotMap();
    else loadPilotMap();
  }
  if (id === 'human') loadValidation().catch(e => notice(e.message, true));
}

for (const button of document.querySelectorAll('.result-switch button')) {
  button.addEventListener('click', () => showResultView(button.getAttribute('aria-controls')));
}

async function loadStation() {
  const sid = state.stationId;
  if (!sid) return;
  resetPilotMap();
  resetBenchmark();

  const stationPath = `/api/stations/${encodeURIComponent(sid)}`;
  const [data, images] = await Promise.all([
    api(stationPath + '/points'),
    api(`/api/images/list?station_id=${encodeURIComponent(sid)}`)
  ]);
  if (sid !== state.stationId) return;
  state.station = data.station;
  state.points = data.points;
  state.images = images.images;
  const validation = state.images.some(image => image.review_status === 'ACCEPTED' && image.dataset_split === 'validation');
  $('.result-switch [aria-controls=human]').hidden = !validation;
  if ($('#results').dataset.station !== sid || (!validation && !$('#human').hidden)) {
    $('#results').dataset.station = sid;
    const hasPilot = state.images.some(image => image.review_status === 'ACCEPTED' && image.dataset_split === 'pilot');
    const hasMain = state.images.some(image => image.review_status === 'ACCEPTED' && image.dataset_split === 'main');
    $('#gis-split').value = !hasPilot && hasMain ? 'main' : 'pilot';
    showResultView(validation && !hasPilot && !hasMain ? 'human' : 'gis');
  } else if (!$('#results').hidden) {
    showResultView($('.result-switch [aria-pressed=true]').getAttribute('aria-controls'));
  }

  const bufferRad = state.station.buffer_radius_meters || 500;
  $('#station-description').textContent = `${data.station.station_name_fa} • حریم ${fa(bufferRad)} متری • ${fa(state.points.length)} نقطه ثبت‌شده`;
  $('#map-radius-legend').textContent = `حریم دایره‌ای ${fa(bufferRad)} متری`;
  $('#export-csv').href = `/api/stations/${encodeURIComponent(sid)}/export?format=csv`;
  $('#export-geo').href = `/api/stations/${encodeURIComponent(sid)}/export?format=geojson`;
  $('#geometry-note').textContent = state.points.length
    ? state.station.archived
      ? 'آرشیو جانمایی قبلی. برای گردآوری و ارزیابی، ایستگاه فعال را انتخاب کنید.'
      : state.station.pilot
        ? 'خطوط سبز مسیرهای نمونه‌برداری‌اند. حریم دایره‌ای برای نمایش موقعیت است.'
        : 'نقاط دستیِ بدون مشاهده را می‌توانید روی نقشه جابه‌جا کنید.'
    : 'نقطه‌ای وجود ندارد. دکمه «📍 افزودن نقطه» را فعال کرده و روی نقشه کلیک کنید.';

  const s = data.summary;
  $('#metrics').innerHTML = `
    <div class="metric card-blue">
      <div class="metric-head">
        <span class="metric-label">نقاط نمونه‌برداری فعال</span>
        <span class="metric-icon">📍</span>
      </div>
      <strong>${fa(state.points.length)}</strong>
      <span class="metric-caption">حریم ${fa(bufferRad)} متری ایستگاه</span>
    </div>
    <div class="metric card-green">
      <div class="metric-head">
        <span class="metric-label">نقاط دارای تصویر معتبر</span>
        <span class="metric-icon">✅</span>
      </div>
      <strong>${fa(s.points_with_accepted_images ?? 0)}</strong>
      <span class="metric-caption">${fa(state.points.filter(p => p.accepted_directions_count >= 2).length)} نقطه با دست‌کم دو جهت تأییدشده</span>
    </div>
    <div class="metric card-amber">
      <div class="metric-head">
        <span class="metric-label">تصاویر در انتظار بازبینی</span>
        <span class="metric-icon">⏳</span>
      </div>
      <strong>${fa(s.pending_review ?? 0)}</strong>
      <span class="metric-caption">${fa(s.total_images ?? 0)} تصویر ثبت‌شده</span>
    </div>
  `;
  updateAddPointUi();

  $('#toggle-add-point').hidden = !!state.station.archived;
  const geometryFixed = state.station.archived || state.station.pilot || state.station.corridors?.length || s.total_images ||
    Object.values(s.sources).some(source => Object.keys(source.statuses).some(status => status !== 'UNCHECKED'));
  $('#toggle-set-center').hidden = !!geometryFixed;
  $('#btn-clear-points').hidden = !!state.station.archived || !state.points.some(p => p.segment_id === 'SEG_USER');
  renderPoints();
  renderMap();
  renderImages();
  renderPointTextBundle();
  renderPointTextResult();
  if (state.selected && state.points.some(p => p.point_id === state.selected)) selectPoint(state.selected);
  else {
    state.selected = null;
    $('#point-inspector').innerHTML = '<div class="empty-state"><h2>انتخاب نقطه</h2><p>روی یک نقطه در نقشه یا جدول بزنید.</p></div>';
  }
}

function reviewState(point) {
  if (point.pending_review_count) return 'PENDING_REVIEW';
  if (point.accepted_directions_count >= 2) return 'READY';
  if (point.accepted_directions_count === 1) return 'SINGLE';
  return 'NEEDS_COLLECTION';
}

const reviewStates = {
  READY: {label: 'دو جهت یا بیشتر', style: 'complete'},
  SINGLE: {label: 'تک‌جهت', style: 'partial'},
  PENDING_REVIEW: {label: 'در انتظار بازبینی', style: 'pending'},
  NEEDS_COLLECTION: {label: 'بدون نمای تأییدشده', style: 'needs'}
};

function renderStatusBadge(point) {
  const {style, label} = reviewStates[reviewState(point)];
  return `<span class="status-pill status-${style}">${label}</span>`;
}

function renderAcceptedCounterBadge(point) {
  const pending = point.pending_review_count;
  const rejected = point.rejected_images_count;
  const counts = [`${fa(point.accepted_images_count)} تأییدشده`];
  if (pending) counts.push(`${fa(pending)} در انتظار`);
  if (rejected) counts.push(`${fa(rejected)} ردشده`);
  return counts.join(' · ');
}

function renderPointCell(p) {
  return `
    <button class="point-cell-btn point-select" data-select="${esc(p.point_id)}" title="انتخاب نقطه ${esc(p.point_id)} روی نقشه">
      <div class="point-chip-row">
        <span class="point-chip-id"><span class="pin-icon">📍</span><code>${esc(p.point_id)}</code></span>
      </div>
      <div class="point-chip-sub">
        <span class="point-street-label">${esc(p.street_name || 'بدون نام معبر')}</span>
      </div>
    </button>
  `;
}

function updateStatusFilterCounts() {
  const total = state.points.length;
  const counts = {};
  for (const point of state.points) {
    const status = reviewState(point);
    counts[status] = (counts[status] || 0) + 1;
  }
  for (const option of $('#status-filter').options) {
    const key = option.value;
    option.text = key ? `${reviewStates[key].label} (${fa(counts[key] || 0)})` : `همهٔ وضعیت‌ها (${fa(total)})`;
  }
  $('#table-total-badge').textContent = `${fa(total)} نقطه تعریف‌شده`;
}

function filteredPoints() {
  const term = $('#search').value.trim().toLowerCase();
  const status = $('#status-filter').value;
  return state.points.filter(point => {
    const matchTerm = !term || `${point.point_id} ${point.street_name}`.toLowerCase().includes(term);
    return matchTerm && (!status || reviewState(point) === status);
  });
}


function updateAddPointUi() {
  const toggleBtn = $('#toggle-add-point');
  const banner = $('#map-mode-banner');
  const mapEl = $('#map');
  if (toggleBtn) {
    toggleBtn.classList.toggle('btn-active-mode', Boolean(state.addPointMode));
    toggleBtn.classList.toggle('active-tool', Boolean(state.addPointMode));
    const label = toggleBtn.querySelector('.tool-label');
    const icon = toggleBtn.querySelector('.tool-icon');
    if (state.addPointMode) {
      if (icon) icon.textContent = '✓';
      if (label) label.textContent = 'پایان افزودن';
    } else {
      if (icon) icon.textContent = '＋';
      if (label) label.textContent = 'افزودن نقطه';
    }
  }
  if (banner) {
    banner.hidden = !state.addPointMode && !state.setCenterMode;
    if (state.addPointMode) {
      banner.textContent = 'روی نقشه کلیک کنید و جهت پیاده‌رو را انتخاب کنید.';
    }
  }
  if (mapEl) {
    mapEl.classList.toggle('crosshair-cursor', Boolean(state.addPointMode || state.setCenterMode));
  }
}

function canMovePoint(point) {
  return !state.station.archived && point.segment_id === 'SEG_USER' &&
    !point.images_collected_count && Object.values(point.sources).every(source => source.status === 'UNCHECKED');
}

const viewRoles = {left:'چپ', center:'مستقیم', right:'راست'};

// The same chooser handles a new pin, a drag, and an existing point.
// Only the selection and panorama metadata are sent back to the service.
async function previewPoint(latitude, longitude, pointId = null, streetName = null, existing = false) {
  const dialog = $('#directed-dialog');
  if (dialog.open) return;
  const stationId = state.stationId;
  const base = '/api/stations/' + encodeURIComponent(stationId);
  const submit = $('#directed-submit'), onlyPoint = $('#position-only'), retry = $('#directed-retry');
  const guide = $('#directed-guide'), refs = $('#directed-refs'), feedback = $('#directed-feedback');
  const angles = $('#directed-angles');
  let preview, heading, saving = false, loading = false;
  const controller = new AbortController();
  const active = () => !controller.signal.aborted && dialog.open && state.stationId === stationId;
  $('#directed-id').textContent = pointId || 'نقطهٔ جدید';
  onlyPoint.hidden = existing;
  onlyPoint.textContent = pointId ? 'فقط جابه‌جایی نقطه' : 'فقط ثبت نقطه';
  submit.textContent = existing ? 'دریافت و ذخیرهٔ ۳ نما' : 'ثبت نقطه و دریافت ۳ نما';
  dialog.oncancel = e => { if (saving) e.preventDefault(); };
  dialog.onclose = () => {
    controller.abort();
    refs.replaceChildren();
    preview = null;
    submit.onclick = retry.onclick = onlyPoint.onclick = null;
    dialog.onclose = dialog.oncancel = null;
  };
  function choose(view) {
    heading = view.heading;
    for (const button of refs.children) {
      button.setAttribute('aria-pressed', String(Number(button.dataset.angle) === heading));
    }
    angles.textContent = view.views.map(v => viewRoles[v.role] + ' ' + fa(v.heading) + '°').join('　·　');
    submit.disabled = false;
  }
  async function load() {
    if (loading || saving) return;
    loading = true;
    heading = null;
    preview = null;
    submit.disabled = true;
    retry.hidden = true;
    angles.textContent = feedback.textContent = '';
    refs.replaceChildren();
    guide.textContent = 'در حال دریافت پیش‌نمایش از نمای خیابان گوگل…';
    try {
      const response = await api(base + '/sidewalk-preview', {
        method:'POST', headers:{'Content-Type':'application/json'}, signal:controller.signal,
        body:JSON.stringify({latitude,longitude,point_id:pointId})
      });
      if (!active() || saving) return;
      preview = response;
      if (response.resume_heading != null) {
        guide.textContent = 'جهت قبلی حفظ شده است. فقط نماهای دریافت‌نشده را دوباره می‌گیریم.';
        submit.textContent = 'دریافت نماهای باقی‌مانده';
        choose({heading:response.resume_heading,views:response.views});
        return;
      }
      guide.textContent = 'عکسی را انتخاب کنید که پیاده‌رو در آن واضح‌تر است. فقط سه نمای نهایی ذخیره می‌شوند.';
      for (const view of response.previews) {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.angle = view.heading;
        button.setAttribute('aria-pressed','false');
        const img = document.createElement('img');
        img.alt = '';
        img.src = 'data:image/jpeg;base64,' + view.jpeg;
        button.append(img,cardinalMap[view.heading]);
        button.onclick = () => choose(view);
        refs.append(button);
      }
      if (response.previews.length < 4) {
        feedback.textContent = 'بعضی جهت‌ها دریافت نشدند. می‌توانید از همین عکس‌ها انتخاب کنید یا دوباره تلاش کنید.';
        retry.hidden = false;
      }
    } catch (error) {
      if (!active()) return;
      guide.textContent = '';
      feedback.textContent = error.message;
      retry.hidden = false;
    } finally { loading = false; }
  }
  async function save(positionOnly) {
    if (saving || (!positionOnly && (!preview || heading == null))) return;
    saving = true;
    feedback.textContent = '';
    const original = submit.textContent;
    for (const button of dialog.querySelectorAll('button')) button.disabled = true;
    if (!positionOnly) submit.textContent = 'در حال دریافت و ذخیره…';
    try {
      if (!existing) {
        const fields = {latitude,longitude,street_name:streetName,
          checked_google_panorama_id:positionOnly ? null : preview.panorama_id};
        const path = base + '/custom-points';
        const result = pointId ? await put(path+'/'+encodeURIComponent(pointId),fields) : await post(path,fields);
        pointId = result.point.point_id;
        existing = true;
        onlyPoint.hidden = true;
        $('#directed-id').textContent = pointId;
        state.selected = pointId;
        state.captureMessages.delete(stationId+'/'+pointId);
      }
      if (!positionOnly) {
        const result = await post(base+'/points/'+encodeURIComponent(pointId)+'/capture-directed',
          {preview_id:preview.preview_id, heading});
        const message = fa(result.images.length)+' نما ثبت شده است. ' +
          (result.failed.length ? result.failed.map(f => fa(f.heading)+'° — '+f.reason).join(' ') :
            'برای بازبینی روی هر عکس بزنید.');
        state.captureMessages.set(stationId+'/'+pointId,{message,error:!!result.failed.length});
      }
      dialog.close();
      if (stationId === state.stationId) await loadStation();
    } catch (error) {
      if (!active()) return notice(error.message,true);
      feedback.textContent = error.message;
      retry.hidden = submit.hidden;
      if (existing) await loadStation();
    } finally {
      saving = false;
      for (const button of dialog.querySelectorAll('button')) button.disabled = false;
      submit.disabled = heading == null;
      submit.textContent = existing && original.startsWith('ثبت نقطه') ? 'دریافت و ذخیرهٔ ۳ نما' : original;
    }
  }
  onlyPoint.onclick = () => save(true);
  submit.onclick = () => save(false);
  retry.onclick = load;
  dialog.showModal();
  if (!existing && $('#field-mode').checked) {
    guide.textContent = 'برای برداشت میدانی، مکان را ثبت و سپس عکس را از پروندهٔ نقطه وارد کنید.';
    submit.hidden = true;
    retry.hidden = true;
    onlyPoint.textContent = pointId ? 'ثبت جابه‌جایی' : 'ثبت نقطه';
    return;
  }
  submit.hidden = false;
  await load();
}

function renderPoints() {
  updateStatusFilterCounts();
  const points = filteredPoints();
  const pages = Math.max(1, Math.ceil(points.length / 20));
  state.pointPage = Math.max(1, Math.min(state.pointPage, pages));
  const visible = points.slice((state.pointPage - 1) * 20, state.pointPage * 20);

  if (visible.length === 0) {
    $('#points-body').innerHTML = '<tr><td colspan="3" style="text-align:center; padding: 36px; color: var(--text-muted); font-size: 13px;">موردی با این فیلتر یا جستجو یافت نشد. برای افزودن نقطه جدید از ابزار بالای نقشه استفاده کنید.</td></tr>';
  } else {
    $('#points-body').innerHTML = visible.map(p => {
      return `
      <tr data-point="${esc(p.point_id)}" class="${state.selected === p.point_id ? 'selected' : ''}">
        <td>${renderPointCell(p)}</td>
        <td>${renderAcceptedCounterBadge(p)}</td>
        <td>${renderStatusBadge(p)}</td>
      </tr>`;
    }).join('');
  }

  $('#table-count').innerHTML = `
    <span class="table-count-label">نمایش <b>${fa(visible.length)}</b> از کل <b>${fa(points.length)}</b> نقطه • صفحه <b>${fa(state.pointPage)}</b> از <b>${fa(pages)}</b></span>
    <span class="actions table-page-actions">
      <button class="page-nav-btn" data-page="-1" ${state.pointPage===1?'disabled':''}>قبلی ‹</button>
      <button class="page-nav-btn" data-page="1" ${state.pointPage===pages?'disabled':''}>› بعدی</button>
    </span>`;
}

function pointColor(p) {
  return ['COMPLETE','PARTIAL'].includes(p.status) ? '#10b981' : p.status === 'PENDING_REVIEW' ? '#f59e0b' : p.status === 'NO_IMAGERY' ? '#ef4444' : '#38bdf8';
}

function loadMapLibrary() {
  if (typeof L !== 'undefined') {
    if (state.station) renderMap();
    return;
  }
  const css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = '/static/vendor/leaflet.css';
  document.head.append(css);

  const script = document.createElement('script');
  script.src = '/static/vendor/leaflet.js';
  script.async = true;
  script.onload = () => { if (state.station) renderMap(); };
  script.onerror = () => { $('#map-fallback-note').hidden = false; };
  document.head.append(script);
}

function renderMap() {
  if (!state.station) return;
  if (typeof L === 'undefined') return;

  if (!state.map) {
    $('#map').innerHTML = '';
    state.map = L.map('map', {scrollWheelZoom: true}).setView(
      [state.station.center_lat, state.station.center_lon], state.station.pilot ? 17 : 16
    );

    // Standard OpenStreetMap ONLY
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
    }).addTo(state.map);

    // Map click handler for interactive actions
    state.map.on('click', async (e) => {
      const lat = Number(e.latlng.lat.toFixed(7));
      const lon = Number(e.latlng.lng.toFixed(7));

      // 1. Move Center & Buffer Mode
      if (state.setCenterMode) {
        notice('در حال انتقال مرکز ایستگاه و بافر...', false);
        try {
          const radius = state.station.buffer_radius_meters || 500;
          await post(`/api/stations/${encodeURIComponent(state.stationId)}/center`, {
            center_lat: lat,
            center_lon: lon,
            radius: radius
          });
          notice(`مرکز ایستگاه و حریم ${fa(radius)} متری به مختصات ${lat}, ${lon} منتقل شد.`);
          state.setCenterMode = false;
          $('#toggle-set-center')?.classList.remove('active-tool');
          $('#map-mode-banner').hidden = true;
          $('#map').classList.remove('crosshair-cursor');
          await loadStation();
        } catch (err) {
          notice(err.message, true);
        }
        return;
      }

      // 2. Add Point Mode
      if (state.addPointMode) {
        await previewPoint(lat, lon);
      }
    });
  }

  // Clear previous markers
  if (!state.markers) state.markers = [];
  state.markers.forEach(m => m.remove());
  state.markers = [];

  // 1. Station Catchment Buffer Circle
  const stationRadius = state.station.buffer_radius_meters || 500;
  const catchmentBuffer = L.circle([state.station.center_lat, state.station.center_lon], {
    radius: stationRadius,
    color: '#10b981',
    weight: 2,
    dashArray: '6, 8',
    fillColor: '#10b981',
    fillOpacity: 0.08
  }).addTo(state.map);
  catchmentBuffer.bindTooltip(`حریم دایره‌ای ${fa(stationRadius)} متری ایستگاه ${esc(state.station.station_name_fa)}`);
  state.markers.push(catchmentBuffer);

  // 2. Station Center Marker Pin
  const stationIcon = L.divIcon({
    className: 'station-div-icon',
    html: `<div class="station-marker-pin" title="${esc(state.station.station_name_fa)}">📍 ${esc(state.station.station_name_fa)}</div>`,
    iconSize: [160, 36],
    iconAnchor: [80, 18]
  });
  const stationMarker = L.marker([state.station.center_lat, state.station.center_lon], {icon: stationIcon}).addTo(state.map);
  stationMarker.bindPopup(`<b>${esc(state.station.station_name_fa)}</b><br><small>مرکز حریم پیاده‌روی (${fa(stationRadius)} متر)</small>`);
  state.markers.push(stationMarker);

  for (const corridor of state.station.corridors || []) {
    const line = L.polyline(corridor.vertices || [corridor.start, corridor.end], {
      color: '#0d9488', weight: 5, opacity: 0.85
    }).addTo(state.map);
    line.bindTooltip(esc(corridor.street_name));
    state.markers.push(line);
  }

  // Sample points and local review buffers.
  state.points.forEach((p, idx) => {
    const pointSeq = p.point_id.split('-').pop() || String(idx + 1);
    const isSelected = state.selected === p.point_id;
    const canMove = canMovePoint(p);
    // Color Hierarchy:
    // 1. GREEN if at least 1 image is accepted
    // 2. YELLOW if has images collected in pending review
    // 3. BLUE by default when newly created / waiting for images
    const isAccepted = (p.accepted_images_count > 0) || (p.status === 'COMPLETE') || (p.status === 'ACCEPTED');
    const isPending = p.pending_review_count > 0;
    const pointColor = isAccepted ? '#10b981' : (isPending ? '#f59e0b' : '#2563eb');
    const markerToneClass = isAccepted ? 'tone-green' : (isPending ? 'tone-amber' : 'tone-blue');
    const statusLabel = isAccepted ? 'دارای عکس تأییدشده' : (isPending ? 'در انتظار بررسی' : 'بدون عکس تأییدشده');

    // 10-meter Buffer Circle around each sample point
    const pointBuffer = L.circle([p.latitude, p.longitude], {
      radius: 10, // Exactly 10 meters buffer!
      color: isSelected ? '#38bdf8' : pointColor,
      weight: isSelected ? 2.5 : 1.5,
      dashArray: '3, 4',
      fillColor: isSelected ? '#38bdf8' : pointColor,
      fillOpacity: isSelected ? 0.35 : 0.2
    }).addTo(state.map);
    pointBuffer.bindTooltip(`بافر ۱۰ متری نقطه شماره ${fa(pointSeq)} (${isAccepted ? 'تأییدشده' : 'در انتظار'})`);
    state.markers.push(pointBuffer);

    // Draggable Marker with Sequence Badge (Green if accepted, Yellow if pending/new)
    const markerIcon = L.divIcon({
      className: 'point-marker-div',
      html: `<div class="point-drag-marker ${markerToneClass} ${isSelected ? 'selected' : ''}" style="background: ${pointColor};" title="نقطه ${pointSeq} (${statusLabel})">${fa(pointSeq)}</div>`,
      iconSize: [26, 26],
      iconAnchor: [13, 13]
    });

    const marker = L.marker([p.latitude, p.longitude], {
      draggable: canMove,
      icon: markerIcon
    }).addTo(state.map);

    marker._pointId = p.point_id;
    marker._bufferCircle = pointBuffer;

    marker.on('click', () => selectPoint(p.point_id));

    // Move 10m buffer circle in real-time as marker is dragged
    marker.on('drag', (e) => {
      const pos = e.target.getLatLng();
      pointBuffer.setLatLng(pos);
    });

    // Keep the saved marker in place until the user confirms the candidate.
    marker.on('dragend', (e) => {
      const pos = e.target.getLatLng();
      const newLat = Number(pos.lat.toFixed(7));
      const newLon = Number(pos.lng.toFixed(7));
      marker.setLatLng([p.latitude, p.longitude]);
      pointBuffer.setLatLng([p.latitude, p.longitude]);
      previewPoint(newLat, newLon, p.point_id);
    });

    state.markers.push(marker);
  });

  // Fit bounds if points exist; otherwise center on station
  if (state.points.length > 0) {
    const latlngs = state.points.map(p => [p.latitude, p.longitude]);
    latlngs.push([state.station.center_lat, state.station.center_lon]);
    state.map.fitBounds(latlngs, {padding: [48, 48]});
  } else {
    state.map.setView([state.station.center_lat, state.station.center_lon], 16);
  }

  // Render Metro & BRT transit stations layer
  renderTransitLayer();
  initMapSearch();
}

async function loadTransitStations() {
  if (state.transitStations && state.transitStations.length > 0) return;
  try {
    const res = await api('/api/transit/stations');
    state.transitStations = res || [];
    renderTransitLayer();
  } catch (err) {
    console.warn('Could not load transit stations:', err);
  }
}

function renderTransitLayer() {
  if (!state.map || typeof L === 'undefined') return;

  if (state.metroLayer) {
    state.metroLayer.clearLayers();
  } else {
    state.metroLayer = L.layerGroup();
  }

  if (state.brtLayer) {
    state.brtLayer.clearLayers();
  } else {
    state.brtLayer = L.layerGroup();
  }

  (state.transitStations || []).forEach(st => {
    const isMetro = st.type === 'metro';
    if (isMetro && !state.showMetroLayer) return;
    if (!isMetro && !state.showBrtLayer) return;

    const line = isMetro ? st.line : st.line.replace(/\s+BRT$/i, '');
    const iconHtml = `<div class="transit-marker ${isMetro ? 'metro-marker' : 'brt-marker'}" title="${esc(st.name_fa)} (${esc(line)})"><span>${isMetro ? '🚇' : '🚌'}</span></div>`;
    const icon = L.divIcon({
      className: 'transit-div-icon',
      html: iconHtml,
      iconSize: isMetro ? [22, 22] : [20, 20],
      iconAnchor: isMetro ? [11, 11] : [10, 10]
    });

    const marker = L.marker([st.lat, st.lon], { icon });
    const popupHtml = `
      <div class="transit-popup">
        <h4>${isMetro ? '🚇' : '🚌'} ایستگاه ${esc(st.name_fa)}</h4>
        <p class="transit-line">${esc(line)}</p>
        <div class="transit-actions">
          <button type="button" class="btn-set-station-from-transit" data-name="${esc(st.name_fa)}" data-lat="${st.lat}" data-lon="${st.lon}">🎯 تنظیم به عنوان ایستگاه مطالعه</button>
          <button type="button" class="btn-add-point-at-transit" data-name="${esc(st.name_fa)}" data-lat="${st.lat}" data-lon="${st.lon}">📍 افزودن نقطه نمونه‌برداری اینجا</button>
        </div>
      </div>
    `;
    marker.bindPopup(popupHtml);
    if (isMetro) {
      state.metroLayer.addLayer(marker);
    } else {
      state.brtLayer.addLayer(marker);
    }
  });

  if (state.showMetroLayer) {
    if (!state.map.hasLayer(state.metroLayer)) state.metroLayer.addTo(state.map);
  } else {
    if (state.map.hasLayer(state.metroLayer)) state.map.removeLayer(state.metroLayer);
  }

  if (state.showBrtLayer) {
    if (!state.map.hasLayer(state.brtLayer)) state.brtLayer.addTo(state.map);
  } else {
    if (state.map.hasLayer(state.brtLayer)) state.map.removeLayer(state.brtLayer);
  }
}

let searchDebounceTimer = null;
function initMapSearch() {
  const searchInput = $('#map-search-input');
  const clearBtn = $('#clear-map-search');
  const resultsDropdown = $('#map-search-results');
  if (!searchInput || searchInput._initialized) return;
  searchInput._initialized = true;

  searchInput.addEventListener('input', () => {
    const q = searchInput.value.trim().toLowerCase();
    if (clearBtn) clearBtn.hidden = !q;

    if (!q) {
      if (resultsDropdown) resultsDropdown.hidden = true;
      return;
    }

    clearTimeout(searchDebounceTimer);
    searchDebounceTimer = setTimeout(async () => {
      // 1. Local search in Metro & BRT stations
      const localMatches = (state.transitStations || []).filter(s => {
        return (s.name_fa && s.name_fa.toLowerCase().includes(q)) ||
               (s.name_en && s.name_en.toLowerCase().includes(q)) ||
               (s.line && s.line.toLowerCase().includes(q));
      }).slice(0, 8);

      let items = localMatches.map(st => ({
        title: st.name_fa,
        subtitle: st.line,
        type: st.type === 'metro' ? 'مترو' : 'BRT',
        badgeClass: st.type === 'metro' ? 'badge-metro' : 'badge-brt',
        icon: st.type === 'metro' ? '🚇' : '🚌',
        lat: st.lat,
        lon: st.lon
      }));

      // 2. OpenStreetMap Nominatim search for streets/neighborhoods if query is longer
      if (q.length >= 2 && items.length < 8) {
        try {
          const osmUrl = `https://nominatim.openstreetmap.org/search?format=json&q=${encodeURIComponent(q + ' تهران')}&viewbox=51.1,35.5,51.6,35.9&bounded=1&countrycodes=ir&limit=5`;
          const res = await fetch(osmUrl, {headers: {'Accept-Language': 'fa'}});
          if (res.ok) {
            const data = await res.json();
            data.forEach(p => {
              const displayName = p.display_name.split(',')[0];
              if (!items.some(it => it.title === displayName)) {
                items.push({
                  title: displayName,
                  subtitle: p.display_name.split(',').slice(1, 3).join('، '),
                  type: 'معبر / مکان',
                  badgeClass: 'badge-osm',
                  icon: '📍',
                  lat: parseFloat(p.lat),
                  lon: parseFloat(p.lon)
                });
              }
            });
          }
        } catch (_) {}
      }

      if (resultsDropdown) {
        if (items.length === 0) {
          resultsDropdown.innerHTML = '<div class="search-item"><span class="search-item-title">موردی یافت نشد</span></div>';
        } else {
          resultsDropdown.innerHTML = items.map(it => `
            <div class="search-item" data-search-lat="${it.lat}" data-search-lon="${it.lon}" data-search-title="${esc(it.title)}">
              <div class="search-item-info">
                <span>${it.icon}</span>
                <span class="search-item-title">${esc(it.title)}</span>
                <small class="search-item-sub">${esc(it.subtitle)}</small>
              </div>
              <span class="search-item-badge ${it.badgeClass}">${it.type}</span>
            </div>
          `).join('');
        }
        resultsDropdown.hidden = false;
      }
    }, 280);
  });

  if (clearBtn) {
    clearBtn.addEventListener('click', () => {
      searchInput.value = '';
      clearBtn.hidden = true;
      if (resultsDropdown) resultsDropdown.hidden = true;
    });
  }

  // Click on search item
  if (resultsDropdown) {
    resultsDropdown.addEventListener('click', (e) => {
      const item = e.target.closest('.search-item');
      if (item && item.dataset.searchLat) {
        const lat = parseFloat(item.dataset.searchLat);
        const lon = parseFloat(item.dataset.searchLon);
        const title = item.dataset.searchTitle;

        resultsDropdown.hidden = true;
        searchInput.value = title;

        state.map.flyTo([lat, lon], 17, {duration: 1.2});

        // Drop temporary search marker with actions
        if (state.searchMarker) state.searchMarker.remove();
        const sIcon = L.divIcon({
          className: 'search-target-icon',
          html: `<div class="search-target-pulse">📍</div>`,
          iconSize: [30, 30],
          iconAnchor: [15, 15]
        });
        state.searchMarker = L.marker([lat, lon], {icon: sIcon}).addTo(state.map);
        state.searchMarker.bindPopup(`
          <div class="transit-popup">
            <h4>📍 ${esc(title)}</h4>
            <div class="transit-actions">
              <button type="button" class="btn-set-station-from-transit" data-name="${esc(title)}" data-lat="${lat}" data-lon="${lon}">🎯 تنظیم به عنوان مرکز ایستگاه مطالعه</button>
              <button type="button" class="btn-add-point-at-transit" data-name="${esc(title)}" data-lat="${lat}" data-lon="${lon}">📍 افزودن نقطه نمونه‌برداری اینجا</button>
            </div>
          </div>
        `).openPopup();
      }
    });
  }

  // Hide search dropdown on click outside
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#map-search-container')) {
      if (resultsDropdown) resultsDropdown.hidden = true;
    }
  });
}

function selectPoint(id) {
  const point = state.points.find(p => p.point_id === id);
  if (!point) { state.selected = null; return; }
  state.selected = id;

  const pointIndex = state.points.findIndex(p => p.point_id === id);
  const pointSeq = point.point_id.split('-').pop() || String(pointIndex + 1);

  const pointImages = state.images.filter(img => img.point_id === point.point_id);
  const roles = ['left','center','right'];
  pointImages.sort((a,b) => roles.indexOf(a.directed_capture?.role) - roles.indexOf(b.directed_capture?.role));
    const cardinalNames = {
    0: 'شمال (۰°)',
    90: 'شرق (۹۰°)',
    180: 'جنوب (۱۸۰°)',
    270: 'غرب (۲۷۰°)',
    360: 'پانورامای ۳۶۰° (کامل)'
  };

  const imageGalleryHtml = pointImages.length ? `
    <div class="point-images-preview" style="margin: 14px 0;">
      <div class="preview-title" style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
        <span style="font-weight: 700;">تصاویر ثبت‌شده این نقطه (${fa(pointImages.length)})</span>
        <small style="color: var(--text-muted);">جهت‌ها و وضعیت بررسی</small>
      </div>
      <div class="preview-grid" style="display: grid; grid-template-columns: repeat(auto-fill, minmax(130px, 1fr)); gap: 10px;">
        ${pointImages.map(img => {
          const hRound = Math.round(img.azimuth_heading || 0) % 360;
          const hLabel = img.directed_capture
            ? viewRoles[img.directed_capture.role] + ' ' + fa(hRound) + '°'
            : cardinalNames[hRound] || `${fa(img.azimuth_heading)}°`;
          const isAccepted = img.review_status === 'ACCEPTED';
          const isRejected = img.review_status === 'REJECTED';
          const statusBg = isAccepted ? '#059669' : isRejected ? '#dc2626' : '#d97706';
          const statusText = isAccepted ? 'تأییدشده' : isRejected ? 'ردشده' : 'در انتظار';
          return `
          <div class="preview-card" style="background: var(--surface-2, #182232); border-radius: 8px; overflow: hidden; border: 1px solid var(--border); display: flex; flex-direction: column;">
            <button type="button" class="preview-img-wrap" data-review="${esc(img.image_id)}" style="cursor: pointer; position: relative; height: 95px; background: #000;" title="کلیک جهت مشاهده بزرگ و بازبینی تصویر (تاریخ و زمان ثبت: ${formatImageDate(img.captured_at)})">
              <img src="${esc(img.file_url)}" alt="${esc(img.street_name)}" loading="lazy" style="width: 100%; height: 100%; object-fit: cover;">
              <span style="position: absolute; top: 4px; right: 4px; background: rgba(0,0,0,0.8); color: #fff; font-size: 10px; padding: 2px 6px; border-radius: 4px; font-weight: 600; box-shadow: 0 1px 4px rgba(0,0,0,0.5);">
                🧭 ${hLabel}
              </span>
              <span style="position: absolute; bottom: 4px; left: 4px; background: ${statusBg}; color: #fff; font-size: 10px; padding: 1px 6px; border-radius: 4px; font-weight: 700; box-shadow: 0 1px 4px rgba(0,0,0,0.5);">
                ${statusText}
              </span>
            </button>
            <div style="padding: 3px 6px; font-size: 9.5px; color: var(--text-muted, #94a3b8); display: flex; align-items: center; justify-content: space-between; background: rgba(0,0,0,0.25); border-bottom: 1px solid rgba(255,255,255,0.06);">
              <span>برداشت:</span>
              <span style="color: #cbd5e1; font-weight: 600;">${formatImageDate(img.captured_at)}</span>
            </div>
          </div>`;
        }).join('')}
      </div>
    </div>
  ` : '';

  const capture = state.captureMessages.get(`${state.stationId}/${id}`);
  const activePlan = pointImages.find(i => i.directed_capture && i.review_status !== 'REJECTED')?.directed_capture.plan;
  const viewCount = activePlan ? new Set(pointImages.filter(i => i.directed_capture &&
    i.panorama_id === activePlan.panorama_id && i.directed_capture.plan.bearing_deg === activePlan.bearing_deg)
    .map(i => i.directed_capture.role)).size : 0;
  const intake = state.station.archived ? '' : `
    <button type="button" id="open-directed" class="primary sidewalk-action" ${viewCount === 3 ? 'disabled' : ''}>
      ${viewCount === 3 ? '✓ هر سه نما ثبت شده‌اند' : viewCount ? 'تکمیل نماهای پیاده‌رو' : 'انتخاب جهت پیاده‌رو'}
    </button>
    <button type="button" id="field-photo" class="secondary">افزودن عکس میدانی</button>
    ${capture?.error ? `<p class="form-error" role="alert">${esc(capture.message)}</p>` : ''}`;

  $('#point-inspector').innerHTML = `
    <div class="sample-heading">
      <div><h2>${esc(point.street_name || 'نقطهٔ '+fa(pointSeq))}</h2><bdi>${esc(point.point_id)}</bdi></div>
      ${!state.station.archived && point.segment_id === 'SEG_USER'
        ? `<button type="button" class="quiet danger-link" data-delete-point="${esc(point.point_id)}">حذف نقطه</button>` : ''}
    </div>
    <dl class="sample-coordinates">
      <div><dt>عرض جغرافیایی</dt><dd dir="ltr">${point.latitude}</dd></div>
      <div><dt>طول جغرافیایی</dt><dd dir="ltr">${point.longitude}</dd></div>
    </dl>
    <button type="button" class="quiet copy-pair" data-copy-coords="${point.latitude}, ${point.longitude}">
      <span class="copy-label">کپی مختصات</span>
    </button>
    ${intake}
    ${imageGalleryHtml}
  `;
  $('#point-inspector').closest('.inspector-panel').scrollTop = 0;

  renderPoints();

  // Highlight marker
  if (state.map) {
    state.markers.forEach(m => {
      if (m instanceof L.Marker && m._pointId) {
        const el = m.getElement();
        if (el) {
          const badge = el.querySelector('.point-drag-marker');
          if (badge) {
            badge.classList.toggle('selected', m._pointId === point.point_id);
          }
        }
      }
    });
    state.map.panTo([point.latitude, point.longitude], {animate: true});
    setTimeout(() => {
      try { state.map.invalidateSize(); } catch (_) {}
    }, 60);
  }
}

function renderImages() {
  const images = state.images.filter(image => image.review_status === 'ACCEPTED');
  $('#stat-accepted-val').textContent = `(${fa(images.length)})`;
  const cardinalMap = {0: 'شمال (۰°)', 90: 'شرق (۹۰°)', 180: 'جنوب (۱۸۰°)', 270: 'غرب (۲۷۰°)', 360: 'پانورامای ۳۶۰° (کامل)'};

  $('#image-grid').innerHTML = images.map(i => {
    const hRound = Math.round(i.azimuth_heading || 0) % 360;
    const isPano = Math.round(i.azimuth_heading || 0) === 360 || i.width >= i.height * 1.8;
    const author = (i.attribution || '').replace('Google Maps / ', '').trim();

    return `
    <article class="image-card ${isPano ? 'is-pano-card' : ''}" data-img-id="${esc(i.image_id)}">
      <!-- Thumbnail & Overlays -->
      <div class="image-card-thumb-wrap" data-review="${esc(i.image_id)}" title="مشاهدهٔ تصویر">
        <img src="${esc(i.file_url)}" alt="${esc(i.street_name || i.point_id)}" loading="lazy">
        <div class="thumb-gradient-scrim"></div>

        <!-- Top Right: Direction Badge -->
        <div class="thumb-top-badges">
          ${isPano ? `
            <span class="badge-tag pano-tag">
              <span class="tag-icon">🌐</span>
              <span>پانورامای ۳۶۰°</span>
            </span>
          ` : `
            <span class="badge-tag compass-tag">
              <span class="tag-icon">🧭</span>
              <span>${cardinalMap[hRound] || `زاویه ${fa(i.azimuth_heading)}°`}</span>
            </span>
          `}
        </div>

        <!-- Top Left: Date/Time Badge -->
        <div class="thumb-top-left-badge">
          <span class="badge-tag date-tag">
            <span class="tag-icon">🕒</span>
            <span>${formatImageDate(i.captured_at)}</span>
          </span>
        </div>

        <!-- Bottom Right: Resolution Chip -->
        <div class="thumb-res-badge">
          <span class="badge-tag res-tag">📐 ${fa(i.width)} × ${fa(i.height)}</span>
        </div>
      </div>

      <!-- Card Content -->
      <div class="image-card-body">
        <!-- Point Identity Row -->
        <div class="image-card-header">
          <div class="point-badge-group">
            <span class="point-chip">📍 ${esc(i.point_id)}</span>
            <span class="street-name-text" title="${esc(i.street_name)}">${esc(i.street_name || 'نقطه نمونه‌برداری')}</span>
          </div>
        </div>

        <!-- Meta Tags Row -->
        <div class="image-meta-chips">
          <span class="meta-chip chip-source" title="منبع برداشت">🌐 ${esc(sourceNames[i.source] || i.source)}</span>
          ${author ? `<span class="meta-chip chip-author" title="عکاس: ${esc(i.attribution)}">👤 ${esc(author)}</span>` : ''}
        </div>

        <!-- Source View Link -->
        <div class="card-link-container">
          ${safeLink(i.source_url, 'مشاهده منشأ تصویر')}
        </div>

        <!-- Action Buttons Bar (Sleek, Prominent, Full-Width) -->
        <div class="image-card-action-bar">
          <button type="button" class="btn-card-review-action" data-review="${esc(i.image_id)}">
            <span class="btn-icon">🔍</span>
            <span>مشاهدهٔ تصویر</span>
          </button>

        </div>
      </div>
    </article>
    `;
  }).join('') || '<div class="empty-state"><h2>هنوز تصویری تأیید نشده است.</h2><p>در گردآوری، یک نقطه و تصویر آن را باز کنید و بازبینی را ثبت کنید.</p><button class="secondary" data-tab="collection">رفتن به گردآوری</button></div>';
}

$('#field-form').addEventListener('submit', event => {
  event.preventDefault();
  const form = event.currentTarget;
  submitDialog(form, async () => {
    const body = new FormData(form);
    body.set('station_id', form.dataset.station);
    body.set('point_id', form.dataset.point);
    body.set('source', 'FIELD_PHOTO');
    const result = await api('/api/images/upload', {method:'POST', body});
    notice(result.duplicate ? 'این عکس قبلاً ثبت شده است.' : 'عکس میدانی در انتظار بازبینی است.');
  });
});

async function openReview(imageId, readOnly = false) {
  if (!imageId) return;
  state.reviewId = imageId;
  const image = state.images.find(i => i.image_id === imageId);
  if (!image) return;

  const dialog = $('#review-dialog');
  if (!dialog) return;

  const form = $('#review-form');
  if (form) {
    form.reset();
    const errEl = form.querySelector('.form-error');
    if (errEl) errEl.textContent = '';
    const review = image.review || {};
    form.elements.status.value = image.review_status === 'REJECTED' ? 'REJECTED' : 'ACCEPTED';
    form.elements.rejection_reason.value = review.rejection_reason || '';
    form.elements.observation.value = review.sidewalk_absent ? 'absent' : review.sidewalk_visible ? 'visible' : '';
    form.elements.reviewed_segment_id.value = review.reviewed_segment_id || '';
    form.elements.dataset_split.value = image.dataset_split || 'pilot';
    updateReviewFields();
    for (const key of ['location_verified', 'privacy_checked', 'rights_confirmed']) {
      form.elements[key].checked = review[key] === true;
    }
    form.elements.notes.value = review.notes || '';
    $('#review-fields').hidden = readOnly || !!state.station.archived;
  }

  const imgEl = dialog.querySelector('#review-image') || dialog.querySelector('#review-img');
  if (imgEl) {
    const fileSrc = image.file_url || (image.file_name ? '/uploads/' + image.file_name : '');
    imgEl.src = fileSrc;
    imgEl.alt = image.street_name || image.point_id || 'تصویر تحت بازبینی کیفیت';
  }

  const titleEl = dialog.querySelector('#review-title') || dialog.querySelector('h2');
  if (titleEl) {
    const title = readOnly ? 'تصویر تأییدشده' : 'بازبینی و کنترل کیفیت تصویر';
    titleEl.textContent = `${title} • ${image.point_id}`;
  }

  const statusEl = dialog.querySelector('#review-status');
  if (statusEl) {
    const isAcc = image.accepted || image.review_status === 'ACCEPTED';
    const stClass = isAcc ? 'status-complete' : image.review_status === 'REJECTED' ? 'status-rejected' : 'status-pending';
    const stLabel = labels[image.review_status];
    statusEl.innerHTML = `<span class="status-pill ${stClass}">${stLabel}</span>`;
  }

  const metaEl = dialog.querySelector('#review-meta');
  if (metaEl) {
    const h = Math.round(image.azimuth_heading ?? image.heading ?? 0) % 360;
    const hLabel = (typeof cardinalMap !== 'undefined' && cardinalMap[h]) ? cardinalMap[h] : `زاویه ${fa(h)}°`;
    metaEl.innerHTML = `
      <div style="display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; font-size: 11px; background: rgba(255,255,255,0.03); padding: 8px 12px; border-radius: 8px; border: 1px solid var(--border);">
        <div style="display: flex; flex-wrap: wrap; gap: 8px; align-items: center;">
          <span>📍 <strong style="color: var(--teal);">${esc(image.point_id)}</strong> ${image.street_name ? `(${esc(image.street_name)})` : ''}</span>
          <span style="opacity: 0.3;">|</span>
          <span>🧭 <strong>${esc(hLabel)}</strong></span>
          <span style="opacity: 0.3;">|</span>
          <span>📐 <strong>${fa(image.width)} × ${fa(image.height)}</strong></span>
          <span style="opacity: 0.3;">|</span>
          <span>🕒 <strong>برداشت ${formatImageDate(image.captured_at)}</strong></span>
        </div>
        ${safeLink(image.source_url, 'مشاهده منشأ تصویر')}
      </div>
      <div class="review-provenance">
        <span>${esc(sourceNames[image.source] || image.source)} · ${esc(image.attribution)}</span>
        ${image.review?.sidewalk_absent ? '<span>نبود پیاده‌رو ثبت شده است</span>' : ''}
        ${image.review?.reviewed_segment_id ? '<bdi>' + esc(image.review.reviewed_segment_id) + '</bdi>' : ''}
        <span>${esc(image.license_note)}</span>
        ${image.directed_capture ? '<strong>نمای جهت‌دار · '+viewRoles[image.directed_capture.role]+' · '+
          (['preview_heading','reference_heading'].includes(image.directed_capture.plan.method) ? 'جهت عکس مرجع' : image.camera_location_source === 'manual_map' ? 'مکان تخمینی دوربین از نقشه' : 'موقعیت دوربین از گوگل')+'</strong>' : ''}
        <span>${image.camera_location_source === 'sample_point'
          ? 'مختصات ثبت‌شده مربوط به نقطهٔ نمونه است. مختصات دقیق دوربین در دسترس نبود.'
          : `فاصلهٔ دوربین از نقطه ${fa(image.coordinate_offset_meters)} متر`}</span>
        <span>${(image.quality_warnings || []).map(esc).join(' · ')}</span>
      </div>
    `;
  }

  $('#review-dialog').showModal();
}

async function loadValidation() {
  const stationId = state.stationId;
  if (!stationId) return;
  const experiment = $('#experiment').value;
  const data = await api(`/api/stations/${encodeURIComponent(stationId)}/validation${experiment ? '?experiment_id='+encodeURIComponent(experiment) : ''}`);
  if (stationId !== state.stationId || experiment !== $('#experiment').value) return;
  state.result = data;
  state.spatialResult = null;
  $('#spatial-results').replaceChildren();
  const select = $('#experiment');
  select.replaceChildren(new Option('انتخاب آزمایش مدل', ''));
  for (const id of data.experiments) {
    select.add(new Option(`${data.experiment_models[id] || 'مدل'} · ${id.slice(0, 10)}`, id));
  }
  select.value = data.experiment_id || '';
  select.disabled = data.experiments.length === 0;
  for (const option of $('#spatial-prompt').options) {
    option.disabled = !!option.value && !data.prompt_levels.includes(option.value);
  }
  renderValidation();
}

function renderPointTextBundle() {
  const form = $('#point-text-export-form');
  const picker = $('#text-capture-mode');
  const kinds = new Set(state.images.filter(i => i.review_status === 'ACCEPTED').map(i => i.directed_capture ? 'directed' : 'original'));
  if (kinds.size < 2) picker.value = kinds.has('original') ? 'original' : 'directed';
  picker.hidden = $('label[for=text-capture-mode]').hidden = kinds.size < 2;
  const mode = picker.value;
  $('#directed-geojson').hidden = !state.images.some(i => i.directed_capture?.plan.target && i.review_status === 'ACCEPTED');
  $('#directed-geojson').href = '/api/stations/' + encodeURIComponent(state.stationId) + '/directed-targets';
  const former = new Set();
  if (form.dataset.stationId === state.stationId && form.dataset.mode === mode) {
    for (const row of form.querySelectorAll('[data-bundle-point]')) {
      if (row.querySelector('input[type=checkbox]').checked) former.add(row.dataset.bundlePoint);
    }
  }
  form.dataset.stationId = state.stationId;
  form.dataset.mode = mode;
  const counts = new Map();
  for (const image of state.images) {
    if (Boolean(image.directed_capture) !== (mode === 'directed')) continue;
    if (image.review_status === 'ACCEPTED' && image.review?.rights_confirmed === true) {
      counts.set(image.point_id, (counts.get(image.point_id) || 0) + 1);
    }
  }
  $('#point-text-points').innerHTML = state.points.filter(point => counts.has(point.point_id)).map(point => {
    return `<div class="point-text-row" data-bundle-point="${esc(point.point_id)}">
      <label><input type="checkbox" ${former.has(point.point_id) ? 'checked' : ''}>
        <span><bdi>${esc(point.point_id)}</bdi> · ${fa(counts.get(point.point_id))} نمای تأییدشده</span>
      </label>
    </div>`;
  }).join('') || '<p class="hint">پس از تأیید عکس در گردآوری، نقطهٔ آن در این فهرست دیده می‌شود.</p>';
  updatePointTextSelection();
}

function updatePointTextSelection() {
  const form = $('#point-text-export-form');
  const eligible = form.querySelectorAll('input[type=checkbox]').length;
  const count = form.querySelectorAll('input[type=checkbox]:checked').length;
  $('#select-all-point-text').disabled = !eligible || count === eligible;
  $('#download-point-text').disabled = !count || form.dataset.downloading === 'true';
  $('#point-text-bundle-status').textContent = `${fa(count)} از ${fa(eligible)} نقطهٔ قابل بسته‌بندی انتخاب شده`;
}

$('#text-capture-mode').addEventListener('change', renderPointTextBundle);
$('#select-all-point-text').addEventListener('click', () => {
  for (const checkbox of $('#point-text-points').querySelectorAll('input[type=checkbox]')) checkbox.checked = true;
  updatePointTextSelection();
});
$('#point-text-export-form').addEventListener('change', updatePointTextSelection);
$('#point-text-export-form').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const stationId = state.stationId;
  const points = Object.fromEntries([...form.querySelectorAll('[data-bundle-point]')]
    .filter(row => row.querySelector('input[type=checkbox]').checked)
    .map(row => [row.dataset.bundlePoint, '']));
  if (!Object.keys(points).length || form.dataset.downloading === 'true') return;
  form.dataset.downloading = 'true';
  const capture_mode = $('#text-capture-mode').value;
  updatePointTextSelection();
  try {
    const response = await fetch(`/api/stations/${encodeURIComponent(stationId)}/point-text-bundle`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({points, capture_mode})
    });
    if (!response.ok) {
      const failure = await response.json();
      throw new Error(typeof failure.detail === 'string' ? failure.detail : 'ساخت بستهٔ تصاویر ممکن نشد.');
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = `${stationId}-${capture_mode === 'directed' ? 'directed-' : ''}point-text.zip`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    notice(error.message, true);
  } finally {
    delete form.dataset.downloading;
    updatePointTextSelection();
  }
});

function pointTextPhoto(imageId, direction, view, image) {
  const label = direction ? `نمای ${direction}` : imageId;
  const verified = image?.file_url && (!view?.sha256 || view.sha256 === image.stored_sha256);
  return `<figure class="point-result-photo" title="${esc(imageId)}">
    ${verified ? `<a href="${esc(image.file_url)}" target="_blank" rel="noopener">
      <img src="${esc(image.file_url)}" alt="${esc(label)}" loading="lazy">
    </a>` : ''}
    <span class="point-result-photo-unavailable" ${verified ? 'hidden' : ''}>تصویر در دسترس نیست</span>
    <figcaption><bdi>${esc(label)}</bdi></figcaption>
  </figure>`;
}

function renderPointTextResult() {
  const selector = $('#point-text-result-point');
  const reports = Object.values(state.pointTextReports);
  const ids = [...new Set(reports.flatMap(pointTextIds))].sort((a, b) => a.localeCompare(b, 'en', {numeric: true}));
  const previous = selector.value;
  selector.replaceChildren(...ids.map(id => new Option(id, id)));
  if (ids.includes(previous)) selector.value = previous;
  selector.hidden = !ids.length;

  const hashes = reports.map(report => report.run?.manifest_sha256);
  const comparisonStatus = $('#point-text-comparison-status');
  const differentBundles = hashes.length === 2 && hashes.every(Boolean) && hashes[0] !== hashes[1];
  comparisonStatus.hidden = !differentBundles;
  comparisonStatus.textContent = differentBundles ? 'تصاویر یا پرامپت‌های دو بسته متفاوت‌اند. برای مقایسهٔ مستقیم، از خروجی‌های یک ZIP استفاده کنید.' : '';
  for (const slot of pointTextSlots) {
    const size = slot.dataset.pointTextModel;
    renderPointTextModel(slot, state.pointTextReports[size], selector.value);
  }
}

function pointTextIds(report) {
  return [...new Set([...Object.keys(report.points), ...Object.keys(report.partial_points || {}), ...Object.keys(report.errors)])];
}

function renderPointTextModel(slot, report, id) {
  const status = slot.querySelector('.point-text-load-status');
  const output = slot.querySelector('.point-text-model-output');
  if (!report) {
    status.innerHTML = `فایل <bdi>point-text-results-v7-${slot.dataset.pointTextModel}.json</bdi>`;
    output.replaceChildren();
    return;
  }

  const partial = report.partial_points || {};
  const ids = pointTextIds(report);
  const done = Object.keys(report.points).length;
  const failed = Object.keys(report.errors).length;
  const incomplete = ids.length - done - failed;
  const total = Number.isSafeInteger(report.bundle_point_count) && report.bundle_point_count >= ids.length
    ? report.bundle_point_count : null;
  const pending = total === null ? '' : ` · ${fa(total - ids.length)} نقطهٔ پردازش‌نشده از ${fa(total)} نقطهٔ بسته`;
  status.textContent = `${fa(done)} نقطهٔ کامل · ${fa(failed)} نقطهٔ دارای خطا${incomplete ? ` · ${fa(incomplete)} نقطهٔ ناتمام` : ''}${pending}`;
  if (!ids.includes(id)) {
    output.textContent = id ? 'برای نقطهٔ انتخاب‌شده در این فایل نتیجه‌ای ثبت نشده است.'
      : 'در این فایل هنوز نتیجه یا خطایی برای هیچ نقطه ثبت نشده است.';
    return;
  }

  const point = Object.hasOwn(report.points, id) ? report.points[id] : Object.hasOwn(partial, id) ? partial[id] : null;
  const error = Object.hasOwn(report.errors, id) ? report.errors[id] : null;
  const promptErrors = error?.levels || (error?.prompt_level ? {[error.prompt_level]: error} : {});
  const inputError = error && !error.levels && !error.prompt_level;
  const showRaw = !report.run?.recommendation_protocol;
  const model = typeof report.run?.model?.name === 'string' ? report.run.model.name : '';
  const views = new Map((point?.views || []).map(view => [view.image_id, view]));
  const images = new Map(state.images.filter(image => image.point_id === id).map(image => [image.image_id, image]));
  const headingLabel = heading => heading == null ? '' : cardinalMap[heading] ?? fa(heading) + '°';
  const imageDirection = imageId => headingLabel(views.get(imageId)?.azimuth_heading ?? images.get(imageId)?.azimuth_heading);
  const photo = imageId => pointTextPhoto(imageId, imageDirection(imageId), views.get(imageId), images.get(imageId));
  const withViewDirections = value => value.replace(/\bV([1-9]\d*)\b/gi,
    (ref, index) => headingLabel(point?.views?.[Number(index) - 1]?.azimuth_heading) || ref);
  output.innerHTML = `
    <div class="point-result-meta">
      <strong><bdi>${esc(id)}</bdi></strong>
      ${model ? `<span>مدل <bdi>${esc(model)}</bdi></span>` : ''}
    </div>
    ${inputError ? `<div class="point-result-error"><strong>خطای پردازش نقطه</strong>${pointTextError(error, showRaw)}</div>` : ''}
    ${point || Object.keys(promptErrors).length ? `<div class="point-result-grid">
      ${Object.entries(promptNames).map(([key, label]) => {
        const promptError = Object.hasOwn(promptErrors, key) ? promptErrors[key] : null;
        const recovered = recoverPointTextDescription(point, promptError);
        const record = point?.texts[key] || recovered;
        if (!record) return `<article class="point-result-card ${promptError ? 'point-result-error' : ''}"><h3>پرامپت ${label}</h3>
          ${promptError ? pointTextError(promptError, showRaw) : '<p>خروجی این سطح هنوز ذخیره نشده است.</p>'}</article>`;
        const evidence = [...new Set(record.evidence_image_ids || [])].map(photo).join('');
        return `<article class="point-result-card">
          <h3>پرامپت ${label}</h3>
          ${recovered ? '<p class="hint">این توضیح از پاسخ ذخیره‌شدهٔ اجرای قبلی بازیابی شد.</p>' : ''}
          ${record.physical_fa && record.visual_fa ? `
            <h4>کیفیت کالبدی</h4><p>${esc(withViewDirections(record.physical_fa))}</p>
            <h4>کیفیت بصری</h4><p>${esc(withViewDirections(record.visual_fa))}</p>`
            : `<p dir="auto">${esc(withViewDirections(record.description_fa))}</p>`}
          ${record.unjudgeable_fa ? `<p><strong>محدودیت مشاهده</strong><br><span dir="auto">${esc(withViewDirections(record.unjudgeable_fa))}</span></p>` : ''}
          <h4>عکس‌های مرتبط با توضیح</h4>
          ${evidence ? `<div class="point-result-evidence">${evidence}</div>` : '<p>مدل برای این توضیح عکسی مشخص نکرده است.</p>'}
        </article>`;
      }).join('')}
    </div>` : ''}`;
}

const oldSuggestionError = 'A recommendation decision has an invalid criterion or missing evidence.';

function recoverPointTextDescription(point, error) {
  if (!point || error?.detail !== oldSuggestionError || !error.raw_response) return null;
  try {
    const raw = JSON.parse(error.raw_response);
    if (!Array.isArray(raw?.evidence_refs)) return null;
    const images = raw.evidence_refs.map(ref => {
      const match = typeof ref === 'string' && /^V([1-9]\d*)$/.exec(ref);
      return match && point.views?.[Number(match[1]) - 1]?.image_id;
    });
    const description_fa = raw.description_fa?.trim?.();
    const unjudgeable_fa = raw.unjudgeable_fa?.trim?.();
    if (!description_fa || !/[\u0621-\u06cc]/u.test(description_fa) ||
        images.some(id => !id) || (!images.length && !unjudgeable_fa)) return null;
    return {description_fa, unjudgeable_fa, evidence_image_ids: images};
  } catch (_) {
    return null;
  }
}

function pointTextError(error, showRaw) {
  const messages = new Map([
    ['The model did not return complete text in Persian script.', 'پاسخ مدل از بررسی زبان فارسی عبور نکرد.'],
    ['The model response was cut off.', 'مدل پیش از کامل کردن توضیح به سقف طول پاسخ رسید. این سطح را با دفترچهٔ جدید Colab دوباره اجرا کنید.'],
    ['The model must cite a view or explain the limits of what is visible.', 'مدل عکس مرتبط یا دلیل محدودیت دید را ثبت نکرده است.'],
    [oldSuggestionError, 'در اجرای قبلی، پردازش این توضیح کامل نشد. برای تولید دوباره از دفترچهٔ جدید Colab استفاده کنید.'],
  ]);
  const detail = error.kind === 'ollama_request'
    ? 'درخواست مدل در Ollama موفق نبود. وضعیت اجرای مدل را در Colab بررسی کنید.'
    : messages.get(error.detail) || error.detail;
  return `<p dir="auto">${esc(detail)}</p>
    ${showRaw && error.raw_response ? `<details><summary>متن کامل خطای مدل</summary><pre dir="auto">${esc(error.raw_response)}</pre></details>` : ''}`;
}

function isPointTextObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function validPointTextEntry(entry) {
  return typeof entry?.description_fa === 'string' &&
    (entry.physical_fa == null || typeof entry.physical_fa === 'string') &&
    (entry.visual_fa == null || typeof entry.visual_fa === 'string') &&
    (entry.unjudgeable_fa == null || typeof entry.unjudgeable_fa === 'string') &&
    (entry.evidence_image_ids === undefined || Array.isArray(entry.evidence_image_ids) &&
      entry.evidence_image_ids.every(id => typeof id === 'string'));
}

const validPointTextError = error => typeof error?.detail === 'string' &&
  (error.raw_response == null || typeof error.raw_response === 'string');

function validPointTextPoint(point, complete) {
  return isPointTextObject(point?.texts) &&
    (point.target_sidewalk == null || typeof point.target_sidewalk === 'string') &&
    (point.views === undefined || Array.isArray(point.views) && point.views.every(view =>
      typeof view?.image_id === 'string' && (view.azimuth_heading == null || Number.isFinite(view.azimuth_heading)) &&
      (view.sha256 == null || typeof view.sha256 === 'string'))) &&
    Object.keys(promptNames).every(level => (!complete && !Object.hasOwn(point.texts, level)) ||
      validPointTextEntry(point.texts[level]));
}

$('#point-text-result-output').addEventListener('error', event => {
  const image = event.target;
  if (!image.matches('.point-result-photo img')) return;
  image.closest('figure').querySelector('.point-result-photo-unavailable').hidden = false;
  image.closest('a').hidden = true;
}, true);

const pointTextSlots = $('#point-text-result-output').querySelectorAll('[data-point-text-model]');
$('#point-text-result-point').addEventListener('change', renderPointTextResult);
for (const slot of pointTextSlots) {
  const input = slot.querySelector('input[type=file]');
  let latestLoad = 0;
  slot.querySelector('.point-text-load').addEventListener('click', () => input.click());
  input.addEventListener('change', () => {
    const loadId = ++latestLoad;
    loadPointTextResult(slot, input, () => loadId === latestLoad);
  });
}

async function loadPointTextResult(slot, input, isLatest) {
  const file = input.files[0];
  input.value = '';
  if (!file) return;
  const stationId = state.stationId;
  const reports = state.pointTextReports;
  const fileError = slot.querySelector('.point-text-file-error');
  fileError.hidden = true;
  const size = slot.dataset.pointTextModel;
  try {
    let report;
    try {
      report = JSON.parse((await file.text()).replace(/^\uFEFF/, ''));
    } catch (_) {
      throw new Error('این فایل JSON قابل خواندن نیست.');
    }
    if (reports !== state.pointTextReports || !isLatest()) return;
    if (report?.schema_version !== 1 || !isPointTextObject(report.points) || !isPointTextObject(report.errors)) {
      throw new Error('فایل JSON خروجی توصیف نقطه را انتخاب کنید.');
    }
    if (report.station_id !== stationId) {
      throw new Error(`این فایل برای ایستگاه ${typeof report.station_id === 'string' ? report.station_id : 'نامشخص'} است.`);
    }
    const model = report.run?.model?.name;
    if (model !== `qwen3-vl:${size}-instruct`) {
      const actual = typeof model === 'string' ? model : 'نامشخص';
      throw new Error(`مدل این فایل ${actual} است. خروجی مدل ${size.toUpperCase()} را در این بخش باز کنید.`);
    }
    const complete = Object.values(report.points).every(point => validPointTextPoint(point, true));
    const partial = report.partial_points === undefined || isPointTextObject(report.partial_points) &&
      Object.entries(report.partial_points).every(([id, point]) =>
        !Object.hasOwn(report.points, id) && validPointTextPoint(point, false));
    if (!complete || !partial || !Object.values(report.errors).every(error => validPointTextError(error) ||
      isPointTextObject(error?.levels) && Object.entries(error.levels).every(([level, entry]) =>
        Object.hasOwn(promptNames, level) && validPointTextError(entry)))) {
      throw new Error('ساختار نتیجه یا خطاهای این فایل معتبر نیست.');
    }
    reports[size] = report;
    renderPointTextResult();
  } catch (error) {
    if (reports === state.pointTextReports && isLatest()) {
      fileError.textContent = error.message;
      fileError.hidden = false;
    }
  }
}

function renderValidation() {
  const data = state.result;
  if (!data) return;
  const key = $('#indicator').value;
  $('#validation-status').textContent = data.validation_images
    ? `${fa(data.validation_images)} تصویر اعتبارسنجی پذیرفته‌شده. ${data.message}`
    : 'پس از تعیین عکس‌های اعتبارسنجی و ثبت ارزیابی مستقل کارشناسان، مقایسهٔ امتیازها اینجا نمایش داده می‌شود.';
  const rows = Object.entries(data.groups).map(([group,metrics]) => {
    const m = metrics[key];
    return data.prompt_levels.map(level => {
      const values = m[level.toLowerCase()];
      return `<tr><td>${group === 'CITIZEN' ? 'شهروندان' : 'کارشناسان'}</td>
        <td>${promptNames[level]}</td><td>${fa(values.sample_count)}</td>
        <td>${fa(m.model_judgeable_counts[level])} از ${fa(m.complete_run_images)}</td>
        <td>${metricValue(values.mae)}</td><td>${metricValue(values.rmse)}</td>
        <td>${metricValue(values.qwk)}</td><td>${metricValue(m.ordinal_alpha)}</td></tr>`;
    }).join('');
  }).join('');
  $('#group-metrics').innerHTML = rows;
}

let benchmark = null;
let benchmarkRequest = 0;

function resetBenchmark() {
  benchmark = null;
  benchmarkRequest++;
  $('#benchmark-survey').hidden = true;
  panelRequest++;
  $('#panel-progress').hidden = true;
  $('#panel-counts').textContent = '';
  $('#benchmark-status').textContent = 'دفترچه با تنظیم خودکار، نوع بسته را تشخیص می‌دهد.';
  renderBenchmark();
}

function setBenchmarkSurvey(station, cohort) {
  const link = $('#benchmark-survey');
  link.href = `/survey?${new URLSearchParams({station, cohort_id: cohort})}`;
  link.hidden = false;
  $('#panel-progress').hidden = false;
  $('#panel-progress').dataset.cohort = cohort;
  refreshPanel();
}

let panelRequest = 0;
async function refreshPanel() {
  const request = ++panelRequest;
  const station = state.stationId;
  const panel = $('#panel-progress');
  const cohort = panel.dataset.cohort;
  const counts = $('#panel-counts');
  counts.textContent = 'در حال بررسی فرم‌های این مجموعه…';
  try {
    const response = await fetch(`/api/stations/${encodeURIComponent(station)}/panel-status?${new URLSearchParams({cohort_id: cohort})}`, {cache: 'no-store'});
    const report = await response.json();
    if (request !== panelRequest || station !== state.stationId) return;
    if (!response.ok || report.cohort_id !== cohort) throw new Error(report.detail || 'وضعیت مجموعه معتبر نیست.');
    counts.textContent = `فرم باقی‌مانده برای کارشناسان ${fa(report.groups.URBAN_EXPERT.remaining)} و برای شهروندان ${fa(report.groups.CITIZEN.remaining)} · ${fa(report.complete_images_both_groups)} از ${fa(report.image_count)} تصویر دارای هر شش فرم`;
  } catch (error) {
    if (request === panelRequest && station === state.stationId) counts.textContent = error.message;
  }
}
$('#panel-refresh').addEventListener('click', event => busy(event.currentTarget, refreshPanel));

function responseWarnings(report) {
  const qc = report.response_review;
  let notice = report.identity_check === 'legacy_unknown'
    ? ' · بررسی پایان اجرای مدل در فایل پیشین ثبت نشده است.' : '';
  if (qc?.missing_overall) notice += ` · ${fa(qc.missing_overall)} پاسخ بدون نمرهٔ کلی است.`;
  if (!qc?.flagged) return notice;
  const counts = qc.counts;
  return notice + ` · ${fa(qc.flagged)} پاسخ نیازمند بازبینی است. امتیاز یکنواخت ${fa(counts.uniform_all_indices || 0)}، دلیل تکراری ${fa(counts.repeated_reason || 0)} و زبان نامطمئن ${fa(counts.check_language || 0)}. جزئیات در بخش response_review گزارش است. هیچ پاسخی خودکار حذف نشد.`;
}

function renderBenchmark() {
  $('#benchmark-results').hidden = !benchmark;
  $('#benchmark-export').disabled = !benchmark;
  if (!benchmark) return;
  const indicator = $('#benchmark-indicator').value;
  const unit = $('#benchmark-unit').value;
  const groups = Object.entries(benchmark.groups);
  $('#benchmark-coverage').textContent = groups.map(([group, indicators]) => {
    const coverage = indicators[indicator];
    const name = group === 'URBAN_EXPERT' ? 'کارشناسان' : 'شهروندان';
    const alpha = metricValue(coverage.ordinal_alpha);
    return `${name} · ${fa(coverage.reference_images)} تصویر با مرجع قابل قضاوت · ${fa(coverage.common_image_ids.length)} تصویر مشترک · ${fa(coverage.points_with_one_view)} نقطه با فقط یک نمای مشترک · آلفا ${alpha}`;
  }).join(' | ');
  $('#prompt-rows').innerHTML = groups.flatMap(([group, indicators]) =>
    Object.entries(indicators[indicator].prompt_effects).map(([model, effect]) => {
      const interval = effect.ci95 ? effect.ci95.map(gisNumber).join(' … ') : '—';
      return `<tr><td>${group === 'URBAN_EXPERT' ? 'کارشناسان' : 'شهروندان'}</td>
        <td><bdi>${esc(model)}</bdi></td><td>${fa(effect.image_count)}</td><td>${fa(effect.cluster_count)}</td>
        <td dir="ltr">${gisNumber(effect.delta_mae)}</td><td dir="ltr">${interval}</td></tr>`;
    })).join('');
  $('#benchmark-metrics').innerHTML = groups.flatMap(([group, indicators]) => {
    const stats = indicators[indicator];
    return stats.conditions.map(condition => {
      const metric = condition[unit];
      return `<tr>
        <td>${group === 'URBAN_EXPERT' ? 'کارشناسان' : 'شهروندان'}</td>
        <td><bdi>${esc(condition.model)}</bdi></td><td>${esc(promptNames[condition.level])}</td>
        <td>${fa(metric.sample_count)}</td><td>${fa(condition.judgeable)} از ${fa(stats.images_eligible)}</td>
        <td>${metricValue(metric.mae)}</td><td>${metricValue(metric.rmse)}</td>
        <td>${metricValue(metric.qwk)}</td><td>${metricValue(stats.ordinal_alpha)}</td></tr>`;
    });
  }).join('');
}

async function downloadScoringBundle(split) {
  const station = state.stationId;
  const response = await fetch(`/api/stations/${encodeURIComponent(station)}/${split}-bundle`, {method: 'POST'});
  if (!response.ok) throw new Error((await response.json()).detail);
  const blob = await response.blob();
  if (station !== state.stationId) return;
  const cohort = response.headers.get('X-Cohort-Id');
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `${station}-${cohort.slice(0, 10)}-${split}.zip`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  return cohort;
}

$('#benchmark-bundle').addEventListener('click', event => busy(event.currentTarget, async () => {
  const station = state.stationId;
  resetBenchmark();
  const request = benchmarkRequest;
  const cohort = await downloadScoringBundle('validation');
  if (!cohort || request !== benchmarkRequest) return;
  setBenchmarkSurvey(station, cohort);
  $('#benchmark-status').textContent = 'مجموعه ثبت شد. فرم همین مجموعه را به ارزیابان بدهید و بسته را با اسکریپت امتیازدهی به‌صورت محلی یا در کولب اجرا کنید.';
}));
$('#benchmark-open').addEventListener('click', () => $('#benchmark-file').click());
$('#benchmark-file').addEventListener('change', async event => {
  const input = event.currentTarget;
  const file = input.files[0];
  input.value = '';
  if (!file) return;
  const station = state.stationId;
  const request = ++benchmarkRequest;
  try {
    const submission = JSON.parse((await file.text()).replace(/^\uFEFF/, ''));
    const report = await post(`/api/stations/${encodeURIComponent(station)}/validation-comparison`, submission);
    if (station !== state.stationId || request !== benchmarkRequest) return;
    benchmark = report;
    setBenchmarkSurvey(station, report.cohort_id);
    $('#benchmark-status').textContent = `${fa(report.manifest.images.length)} تصویر ثابت · ${fa(report.human_complete_images.URBAN_EXPERT)} تصویر با سه ارزیابی کارشناسی · ${fa(report.human_complete_images.CITIZEN)} تصویر با سه ارزیابی شهروندی` + responseWarnings(report);
    renderBenchmark();
  } catch (error) {
    if (station === state.stationId && request === benchmarkRequest) notice(error.message, true);
  }
});
$('#benchmark-unit').addEventListener('change', renderBenchmark);
$('#benchmark-indicator').addEventListener('change', renderBenchmark);
$('#benchmark-export').addEventListener('click', () => {
  if (benchmark) downloadJson(`${state.stationId}-validation-comparison.json`, benchmark);
});

const gis = {map: null, markers: null, layer: null, report: null, request: 0};
const gisNumber = value => value == null ? '—' : value.toLocaleString('fa-IR', {maximumFractionDigits: 3});
const modelSize = model => model.includes(':2b') ? '۲B' : '۸B';
const pairLabel = key => promptNames[key] ? `۲B و ۸B · ${promptNames[key]}` : `${modelSize(key)} · ساده و پیشرفته`;
const conditionLabel = ([model, level]) => `${modelSize(model)} · ${promptNames[level]}`;

function resetPilotMap() {
  gis.request++;
  gis.layer = null;
  gis.report = null;
  gis.markers?.clearLayers();
  $('#gis-steps').hidden = false;
  for (const label of document.querySelectorAll('#gis-controls label')) label.hidden = false;
  for (const id of ['gis-controls', 'gis-report', 'gis-metrics', 'gis-points']) $('#' + id).hidden = true;
  for (const id of ['gis-summary', 'gis-note', 'gis-count', 'gis-legend', 'gis-status']) $('#' + id).replaceChildren();
  $('#gis-export').disabled = true;
  $('#gis-bundle').disabled = true;
  $('#gis-title').textContent = 'پوشش جهت‌های دوربین';
}

async function loadPilotMap(file = null) {
  resetPilotMap();
  const request = gis.request;
  const station = encodeURIComponent(state.stationId);
  const split = $('#gis-split').value;
  $('#gis-filename').textContent = split + '-scores.json';
  $('#gis-zip').textContent = split + '.zip';
  $('#gis-command').textContent = `python app/static/research/run_validation_scores.py ${split}.zip --output ${split}-scores.json`;
  const status = $('#gis-status');
  status.setAttribute('role', 'status');
  status.textContent = 'در حال بررسی داده‌ها…';
  try {
    if (file) {
      const payload = JSON.parse((await file.text()).replace(/^\uFEFF/, ''));
      if (!payload?.predictions) throw new Error('فایل امتیازدهی همین ایستگاه و گروه را انتخاب کنید.');
      const report = await post(`/api/stations/${station}/${split}-comparison`, payload);
      if (request !== gis.request) return;
      gis.report = report;
      gis.layer = report.manifest.coverage;
      const pairs = report.indicators.overall_quality.pairs;
      $('#gis-pair').replaceChildren(...Object.keys(pairs).map(key => new Option(pairLabel(key), key)));
      $('#gis-indicator').value = 'overall_quality';
      const expected = report.manifest.images.length * 6;
      status.textContent = `بستهٔ ${report.cohort_id.slice(0, 10)} · ${fa(report.completed)} از ${fa(expected)} پاسخ ثبت شده است.` +
        (expected === report.completed ? '' : ' برای تکمیل، امتیازدهی را با همین بسته و همان تنظیمات ادامه دهید.') + responseWarnings(report);
    } else {
      const layer = await api(`/api/stations/${station}/${split}-coverage`);
      if (request !== gis.request) return;
      gis.layer = layer;
      status.textContent = '';
    }
    const points = gis.layer.features.map(feature => feature.properties);
    const images = points.reduce((total, point) => total + point.images, 0);
    const count = minimum => points.filter(point => point.directions >= minimum).length;
    $('#gis-count').textContent = images
      ? `${fa(images)} عکس در ${fa(count(1))} نقطه · ${fa(count(2))} نقطه با دست‌کم دو جهت · ${fa(images * 6)} پاسخ مورد انتظار`
      : 'برای شروع، عکس‌های مناسب را در «گردآوری تصاویر» تأیید کنید.';
    $('#gis-bundle').disabled = !images;
    $('#gis-steps').hidden = !!file;
    $('#gis-export').disabled = !points.length;
    for (const id of ['gis-controls', 'gis-report', 'gis-metrics']) $('#' + id).hidden = !file;
    $('#gis-title').textContent = file ? 'اختلاف امتیاز در نقاط نمونه' : 'پوشش جهت‌های دوربین';
    renderPilotMap();
  } catch (error) {
    if (request !== gis.request) return;
    status.setAttribute('role', 'alert');
    status.textContent = error instanceof SyntaxError ? 'ساختار فایل JSON معتبر نیست.' : error.message;
    $('#gis-controls').hidden = false;
    $('#gis-pair').closest('label').hidden = true;
    $('#gis-indicator').closest('label').hidden = true;
  }
}

function pilotLayer() {
  if (!gis.report) return gis.layer;
  const key = $('#gis-indicator').value;
  const stats = gis.report.indicators[key];
  const pair = stats.pairs[$('#gis-pair').value];
  return {type: 'FeatureCollection', features: gis.layer.features.map(feature => {
    const id = feature.properties.point_id;
    const headings = stats.used_headings[id] || [];
    const scores = pair.points[id];
    return {...feature, properties: {...feature.properties, cohort_id: gis.report.cohort_id,
      indicator: key, left_model: pair.left[0], left_prompt: pair.left[1], right_model: pair.right[0],
      right_prompt: pair.right[1], common_dirs: headings.length, common_headings: headings.join(','),
      left_score: scores?.left_score ?? null, right_score: scores?.right_score ?? null,
      delta: scores?.delta ?? null, gap: scores?.gap ?? null, status: scores ? 'paired' : 'insufficient'}};
  })};
}

function renderPilotViews(pair, stats) {
  const key = $('#gis-indicator').value;
  const common = new Set(stats.common_image_ids);
  const images = new Map(state.images.map(image => [image.image_id, image]));
  const cell = (id, [model, level]) => {
    const record = gis.report.scores[model][id]?.[level];
    if (!record) return 'بدون پاسخ معتبر';
    const overall = key === 'overall_quality';
    const score = overall ? record.overall_quality : record[key].score;
    const reason = overall ? record.visual_evidence_summary : record[key].reason;
    return `<strong>${score == null ? 'غیرقابل قضاوت' : fa(score)}</strong> · ${esc(reason)}`;
  };
  const rows = gis.report.manifest.images.map(view => {
    const id = view.image_id;
    const direction = cardinalMap[view.azimuth_heading] ?? fa(view.azimuth_heading) + '°';
    return `<tr><td><bdi>${esc(view.point_id)}</bdi>${pointTextPhoto(id, direction, view, images.get(id))}</td>
      <td>${cell(id, pair.left)}</td><td>${cell(id, pair.right)}</td><td>${common.has(id) ? 'بله' : 'خیر'}</td></tr>`;
  });
  $('#gis-views').innerHTML = `<thead><tr><th>نقطه و جهت</th><th>${conditionLabel(pair.left)}</th>
    <th>${conditionLabel(pair.right)}</th><th>مشترک در شش حالت</th></tr></thead><tbody>${rows.join('')}</tbody>`;
}

function renderPilotMap() {
  if (!gis.layer || $('#gis').hidden || $('#results').hidden) return;
  const layer = pilotLayer();
  const points = layer.features.map(feature => feature.properties);
  const stats = gis.report?.indicators[$('#gis-indicator').value];
  const pair = stats?.pairs[$('#gis-pair').value];
  const columns = ['نقطه', 'فاصلهٔ مستقیم (متر)', 'جهت‌های عکس (درجه)'];
  const colors = ['#64748b', '#0284c7', '#7c3aed', '#c0267a'];
  const legend = pair ? ['دادهٔ ناکافی', 'اختلاف کمتر از ۱', '۱ تا کمتر از ۲', '۲ تا ۴ امتیاز'] : ['بدون عکس تأییدشده', 'یک جهت', 'دو جهت', 'سه جهت یا بیشتر'];
  $('#gis-legend').innerHTML = legend.map((name, index) => `<span><i style="background:${colors[index]}"></i>${name}</span>`).join('');
  if (pair) {
    columns.push('جهت‌های مشترک', conditionLabel(pair.left), conditionLabel(pair.right), 'اختلاف مطلق');
    $('#gis-summary').textContent = `${fa(stats.common_image_ids.length)} عکس دارای امتیاز در هر شش حالت · ${fa(Object.keys(pair.points).length)} نقطه با دست‌کم دو جهت مشترک · ${fa(stats.mixed_segment_points.length)} نقطه با انتساب متفاوت یا ناقص به قطعه، کنارگذاشته‌شده از میانگین نقطه‌ای`;
    $('#gis-note').textContent = 'ابتدا عکس‌های هم‌جهت میانگین‌گیری می‌شوند. هر جهت مشترک وزن برابر دارد. رنگ، اختلاف مطلق دو میانگین نقطه را نشان می‌دهد. خط تیره یعنی داده یا تنوع امتیاز برای محاسبه کافی نیست.';
    $('#gis-pairs').innerHTML = Object.entries(stats.pairs).map(([key, row]) => `<tr><td>${pairLabel(key)}</td>
      <td>${fa(row.image.sample_count)}</td><td>${[row.image.higher, row.image.equal, row.image.lower].map(fa).join(' / ')}</td>
      ${[row.image.mae, row.image.rmse, row.image.qwk, row.mean_point_gap].map(number => `<td>${gisNumber(number)}</td>`).join('')}</tr>`).join('');
    renderPilotViews(pair, stats);
    $('#gis-coverage').innerHTML = stats.coverage.map(row => `<tr><td>${conditionLabel([row.model, row.level])}</td>
      <td>${fa(row.judgeable)}</td><td>${fa(row.completed - row.judgeable)}</td><td>${fa(gis.report.manifest.images.length - row.completed)}</td>
      ${[0, 90, 180, 270].map(angle => `<td>${gisNumber(row.omit_heading[angle])}</td>`).join('')}</tr>`).join('');
    const fourViews = stats.cardinal_points.length > 0;
    $('#gis-sensitivity').hidden = !fourViews;
    for (const row of $('#gis-coverage').closest('table').rows) {
      for (const cell of [...row.cells].slice(4)) cell.hidden = !fourViews;
    }
    $('#gis-sensitivity').textContent = `میانگین تغییر مطلق امتیاز پس از حذف یک جهت، روی ${fa(stats.cardinal_points.length)} نقطه با چهار جهت اصلی مشترک محاسبه شده است.`;
  } else {
    const count = key => fa(points.reduce((sum, point) => sum + (point[key] || 0), 0));
    $('#gis-summary').textContent = `${fa(points.filter(point => point.sidewalk_views === 3).length)} نقطه با سه نمای پیاده‌رو · ${count('unknown_dates')} عکس با تاریخ نامعلوم · ${count('sample_location_only')} عکس با مختصات تقریبی دوربین · ${count('field_photos')} عکس میدانی · ${count('observed_absences')} نمای بدون پیاده‌رو · ${count('assigned_views')} نمای منتسب به قطعه`;
    $('#gis-note').textContent = 'نقطه‌های دارای دو یا سه جهت هم وارد مقایسه می‌شوند. تک‌نما امتیاز عکس می‌گیرد. امتیاز نقطه برای هر شاخص به دست‌کم دو جهت قابل قضاوت در هر شش حالت نیاز دارد.';
  }
  if (!gis.map && typeof L !== 'undefined') {
    gis.map = L.map('gis-map', {scrollWheelZoom: false, maxZoom: 20});
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxNativeZoom: 19, maxZoom: 20,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'}).addTo(gis.map);
    gis.markers = L.layerGroup().addTo(gis.map);
  }
  gis.markers?.clearLayers();
  const locations = [];
  const rows = layer.features.map(({properties: point, geometry}) => {
    const values = [point.point_id, fa(point.distance_m), fa(point.headings) || '—'];
    let color = Math.min(point.directions, 3);
    if (pair) {
      values.push(fa(point.common_headings) || '—', ...[point.left_score, point.right_score, point.gap].map(gisNumber));
      color = point.gap == null ? 0 : Math.min(3, 1 + Math.floor(point.gap));
    }
    const location = [...geometry.coordinates].reverse();
    locations.push(location);
    if (gis.map) {
      L.circleMarker(location, {radius: 9, weight: 2, color: '#fff', fillColor: colors[color], fillOpacity: 1})
        .bindPopup(values.map((value, index) => `${columns[index]} · <bdi>${esc(value)}</bdi>`).join('<br>')).addTo(gis.markers);
    }
    return `<tr>${values.map(value => `<td><bdi>${esc(value)}</bdi></td>`).join('')}</tr>`;
  });
  if (gis.map) {
    gis.map.invalidateSize();
    if (locations.length) gis.map.fitBounds(locations, {padding: [28, 28], maxZoom: 19});
    else gis.map.setView([state.station.center_lat, state.station.center_lon], 17);
  }
  $('#gis-points').hidden = false;
  $('#gis-points').innerHTML = `<thead><tr>${columns.map(name => `<th>${name}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody>`;
}

$('#gis-bundle').addEventListener('click', event => busy(event.currentTarget, async () => {
  const split = $('#gis-split').value;
  const request = gis.request;
  const cohort = await downloadScoringBundle(split);
  if (cohort && request === gis.request) $('#gis-status').textContent = `بستهٔ ${cohort.slice(0, 10)} ثبت شد. با همین ZIP امتیازدهی محلی یا کولب را اجرا کنید.`;
}));
$('#gis-open').addEventListener('click', () => $('#gis-file').click());
$('#gis-file').addEventListener('change', event => {
  const file = event.target.files[0];
  event.target.value = '';
  if (file) loadPilotMap(file);
});
$('#gis-split').addEventListener('change', () => loadPilotMap());
$('#gis-reset').addEventListener('click', () => loadPilotMap());
$('#gis-indicator').addEventListener('change', renderPilotMap);
$('#gis-pair').addEventListener('change', renderPilotMap);
$('#gis-export').addEventListener('click', () => {
  const suffix = gis.report ? `${$('#gis-indicator').value}-${$('#gis-pair').selectedIndex + 1}` : 'coverage';
  downloadJson(`${state.stationId}-${$('#gis-split').value}-${suffix}.geojson`, pilotLayer());
});
$('#gis-report').addEventListener('click', () => downloadJson(`${state.stationId}-${$('#gis-split').value}-report.json`, gis.report));

async function loadSpatial() {
  const stationId = state.stationId;
  const experiment = $('#experiment').value;
  const prompt = $('#spatial-prompt').value;
  const params = new URLSearchParams({experiment_id: experiment, prompt_type: prompt});
  const result = await api(`/api/stations/${encodeURIComponent(stationId)}/spatial?${params}`);
  if (stationId !== state.stationId || experiment !== $('#experiment').value || prompt !== $('#spatial-prompt').value) return;
  state.spatialResult = result;
  const score = result.station_weighted_quality;
  const sensitivity = result.spatial_sensitivity.radii;
  const inferenceRows = sensitivity.map(row => {
    const global = row.global;
    const usable = row.local.filter(c => c.status === 'OK' && c.cluster_type !== 'RESOLUTION_LIMIT');
    const cold = usable.filter(c => c.cluster_type === 'COLDSPOT_LOW_QUALITY').length;
    return `<tr><td>${fa(row.radius_meters)}</td><td>${global.supported_count == null ? '—' : fa(global.supported_count)} از ${fa(global.sample_count)}</td>
      <td>${gisNumber(global.morans_i)}</td><td>${gisNumber(global.adjusted_p_value)}</td>
      <td>${usable.length ? fa(cold) : '—'}</td></tr>`;
  }).join('');
  const hasClusters = sensitivity.some(row => row.local.some(c => c.status === 'OK'));
  const rows = result.segments.map(segment => `<tr>
    <td>${esc(segment.street_name)}</td><td>${fa(segment.valid_images_count)}</td>
    <td>${metricValue(segment.mean_overall_quality)}</td><td>${pill(segment.quality_class)}</td>
  </tr>`).join('');
  $('#spatial-results').innerHTML = `
    <section class="panel">
      <h3>کیفیت قطعات نمونه</h3>
      <p>${result.status === 'OK' ? esc(result.message) : 'داده ناکافی برای انتشار امتیاز مکانی. آزمایش و پرامپت را پس از اعتبارسنجی انتخاب کنید.'}</p>
      <p>امتیاز وزنی ${gisNumber(score.station_score)} · سهم طول قطعات دارای نمونه ${fa(Math.round(score.length_coverage_fraction * 100))}٪</p>
      <h4>حساسیت به شعاع همسایگی</h4>
      <p>فاصله‌ها مستقیم‌اند. خط تیره به معنی نبود برآورد معتبر است. تعداد نقاط کم‌امتیازِ خوشه‌ای پس از تصحیح هولم گزارش می‌شود.</p>
      <div class="table-wrap"><table><thead><tr><th>متر</th><th>نقاط دارای همسایه</th><th>Moran’s I</th><th>p اصلاح‌شده</th><th>نقاط خوشهٔ سرد</th></tr></thead>
        <tbody>${inferenceRows}</tbody></table></div>
      ${hasClusters ? '<button id="export-local-map" class="secondary" type="button">خروجی نقاط سه شعاع (GeoJSON)</button>' : ''}
      <div class="table-wrap"><table><thead><tr><th>قطعه</th><th>تصاویر</th><th>میانگین</th><th>رده</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="4">داده ناکافی</td></tr>'}</tbody></table></div>
      ${result.status === 'OK' ? '<button id="export-quality-map" class="secondary" type="button">خروجی لایه کیفیت (GeoJSON)</button>' : ''}
    </section>`;
}

function downloadJson(filename, data) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'}));
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function initTheme() {
  const saved = localStorage.getItem('didehrah-theme') || 'dark';
  applyTheme(saved);
  const btn = $('#theme-toggle');
  if (btn) {
    btn.addEventListener('click', () => {
      const current = document.documentElement.getAttribute('data-theme') || 'dark';
      const next = current === 'dark' ? 'light' : 'dark';
      applyTheme(next);
      localStorage.setItem('didehrah-theme', next);
    });
  }
}

function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  if (theme === 'dark') {
    document.body.classList.add('dark-theme');
  } else {
    document.body.classList.remove('dark-theme');
  }
  const icon = document.querySelector('.theme-icon');
  const label = document.querySelector('.theme-label');
  if (icon) icon.textContent = theme === 'dark' ? '☀️' : '🌙';
  if (label) label.textContent = theme === 'dark' ? 'حالت روشن' : 'حالت تیره';
}

// Global click event handlers
document.addEventListener('click', async (event) => {
  // Toggle Metro transit layer
  const toggleMetroBtn = event.target.closest('#toggle-metro-layer');
  if (toggleMetroBtn) {
    state.showMetroLayer = !state.showMetroLayer;
    toggleMetroBtn.classList.toggle('active-tool', state.showMetroLayer);
    renderTransitLayer();
    notice(state.showMetroLayer ? 'لایه ایستگاه‌های مترو فعال شد.' : 'لایه ایستگاه‌های مترو پنهان شد.');
    return;
  }

  // Toggle BRT transit layer
  const toggleBrtBtn = event.target.closest('#toggle-brt-layer');
  if (toggleBrtBtn) {
    state.showBrtLayer = !state.showBrtLayer;
    toggleBrtBtn.classList.toggle('active-tool', state.showBrtLayer);
    renderTransitLayer();
    notice(state.showBrtLayer ? 'لایه خطوط و ایستگاه‌های BRT فعال شد.' : 'لایه خطوط و ایستگاه‌های BRT پنهان شد.');
    return;
  }

  // Set station from transit marker or search result
  const setStationFromTransitBtn = event.target.closest('.btn-set-station-from-transit');
  if (setStationFromTransitBtn) {
    const lat = parseFloat(setStationFromTransitBtn.dataset.lat);
    const lon = parseFloat(setStationFromTransitBtn.dataset.lon);
    const name = setStationFromTransitBtn.dataset.name;
    busy(setStationFromTransitBtn, async () => {
      const radius = state.station.buffer_radius_meters || 500;
      await post(`/api/stations/${encodeURIComponent(state.stationId)}/center`, {
        center_lat: lat,
        center_lon: lon,
        radius: radius
      });
      notice(`مرکز ایستگاه مطالعه بر روی «${name}» تنظیم شد.`);
      if (state.searchMarker) state.searchMarker.remove();
      state.map.closePopup();
      await loadStation();
    });
    return;
  }

  // Add point at transit marker or search result
  const addPointAtTransitBtn = event.target.closest('.btn-add-point-at-transit');
  if (addPointAtTransitBtn) {
    const lat = parseFloat(addPointAtTransitBtn.dataset.lat);
    const lon = parseFloat(addPointAtTransitBtn.dataset.lon);
    const name = addPointAtTransitBtn.dataset.name;
    state.map.closePopup();
    await previewPoint(lat, lon, null, `پیرامون ${name}`);
    return;
  }

  if (event.target.closest('#field-photo')) {
    const point = state.points.find(p => p.point_id === state.selected);
    if (!point) return;
    const form = $('#field-form');
    form.reset();
    form.dataset.station = state.stationId;
    form.dataset.point = point.point_id;
    form.elements.image_latitude.value = point.latitude;
    form.elements.image_longitude.value = point.longitude;
    form.querySelector('.form-error').textContent = '';
    $('#field-point').textContent = point.point_id;
    $('#field-dialog').showModal();
    return;
  }

  if (event.target.closest('#open-directed')) {
    const point = state.points.find(p => p.point_id === state.selected);
    if (point) await previewPoint(point.latitude, point.longitude, point.point_id, null, true);
    return;
  }

    // Copy coordinates
  const copyBtn = event.target.closest('[data-copy-coords]');
  if (copyBtn) {
    try { await navigator.clipboard.writeText(copyBtn.dataset.copyCoords); }
    catch { return notice('مرورگر اجازهٔ کپی نداد. مختصات را انتخاب و کپی کنید.',true); }
    copyBtn.classList.add('copied');
    const label = copyBtn.querySelector('.copy-label');
    if (label) {
      const orig = label.dataset.origText || label.textContent;
      label.dataset.origText = orig;
      label.textContent = 'کپی شد ✓';
      setTimeout(() => {
        copyBtn.classList.remove('copied');
        label.textContent = orig;
      }, 2000);
    }
  }

  const delBtn = event.target.closest('[data-delete-point]');
  if (delBtn) {
    const pid = delBtn.dataset.deletePoint;
    const sid = state.stationId;
    const count = state.images.filter(i => i.point_id === pid).length;
    confirmRemoval('حذف نقطه', `نقطهٔ ${pid} و ${fa(count)} عکس آن از «${state.station.station_name_fa}» حذف می‌شوند.`, async () => {
      await api(`/api/stations/${encodeURIComponent(sid)}/custom-points/${encodeURIComponent(pid)}`, {method:'DELETE'});
      state.captureMessages.delete(sid+'/'+pid);
      state.selected = null;
      await loadStation();
    });
    return;
  }

  // Toggle center placement
  const setCenterBtn = event.target.closest('#toggle-set-center');
  if (setCenterBtn) {
    state.setCenterMode = !state.setCenterMode;
    state.addPointMode = false;
    $('#toggle-add-point')?.classList.remove('active-tool');
    setCenterBtn.classList.toggle('active-tool', state.setCenterMode);
    const banner = $('#map-mode-banner');
    if (banner) {
      banner.hidden = !state.setCenterMode;
      banner.innerHTML = '<span>🎯</span> <span><b>حالت تنظیم مرکز و بافر فعال است:</b> روی هر نقطه از نقشه کلیک کنید تا مرکز ایستگاه و بافر به آنجا منتقل شود.</span>';
    }
    $('#map')?.classList.toggle('crosshair-cursor', state.setCenterMode);
    notice(state.setCenterMode ? 'روی نقشه کلیک کنید تا مرکز ایستگاه تنظیم شود.' : 'حالت تنظیم مرکز غیرفعال شد.');
    return;
  }

  // Toggle add point
  const toggleBtn = event.target.closest('#toggle-add-point');
  if (toggleBtn) {
    state.addPointMode = !state.addPointMode;
    state.setCenterMode = false;
    $('#toggle-set-center')?.classList.remove('active-tool');
    updateAddPointUi();
    notice(state.addPointMode ? 'روی پیاده‌رو کلیک کنید تا نمای گوگل بررسی شود.' : 'حالت افزودن نقطه به پایان رسید.');
    return;
  }

  if (event.target.closest('#btn-clear-points')) {
    const sid = state.stationId;
    const ids = new Set(state.points.filter(p => p.segment_id === 'SEG_USER').map(p => p.point_id));
    const photos = state.images.filter(i => ids.has(i.point_id)).length;
    confirmRemoval('حذف همهٔ نقاط دستی', `هر ${fa(ids.size)} نقطهٔ دستی و ${fa(photos)} عکس آن‌ها در «${state.station.station_name_fa}» حذف می‌شوند. خود ایستگاه می‌ماند.`,async () => {
      await api('/api/stations/'+encodeURIComponent(sid)+'/custom-points', {method:'DELETE'});
      for (const id of ids) state.captureMessages.delete(sid+'/'+id);
      state.selected = null;
      await loadStation();
    });
    return;
  }

  // Open add station modal
  const openAddStationBtn = event.target.closest('#btn-add-station, [data-new-station]');
  if (openAddStationBtn) {
    $('#station-form').reset();
    $('#station-form .form-error').textContent = '';
    $('#station-dialog').showModal();
    return;
  }



  const pagination = event.target.closest('[data-page]');
  if (pagination) {
    state.pointPage += Number(pagination.dataset.page);
    renderPoints();
  }

  const tab = event.target.closest('[data-tab]');
  if (tab) switchTab(tab.dataset.tab);

  const point = event.target.closest('[data-point]');
  if (point) selectPoint(point.dataset.point);

  const mapPoint = event.target.closest('[data-map-point]');
  if (mapPoint) selectPoint(mapPoint.dataset.mapPoint);

  if (event.target.closest('.close-dialog')) event.target.closest('dialog').close();

  const review = event.target.closest('[data-review]');
  if (review) openReview(review.dataset.review, !!review.closest('#image-grid'));

  if (event.target.closest('#export-local-map') && state.spatialResult?.status === 'OK') {
    const {experiment_id, prompt_type, spatial_sensitivity} = state.spatialResult;
    const features = spatial_sensitivity.radii.flatMap(row => row.local.map(({latitude, longitude, ...properties}) => ({
      type: 'Feature', geometry: {type: 'Point', coordinates: [longitude, latitude]},
      properties: {...properties, experiment_id, prompt_type, radius_meters: row.radius_meters}
    })));
    downloadJson(state.stationId + '-clusters.geojson', {type: 'FeatureCollection', features});
  }

  if (event.target.closest('#export-quality-map') && state.spatialResult?.status === 'OK') {
    const features = state.spatialResult.segments.map(({geometry, ...properties}) => ({
      type: 'Feature',
      geometry: {type: 'LineString', coordinates: geometry.vertices.map(([lat, lon]) => [lon, lat])},
      properties
    }));
    downloadJson(state.stationId + '-quality.geojson', {type: 'FeatureCollection', features});
  }
});

// Station creation form submit
$('#station-form')?.addEventListener('submit', async (e) => {
  e.preventDefault();
  const form = e.target;
  const button = form.querySelector('button[type=submit]');
  button.disabled = true;
  form.querySelector('.form-error').textContent = '';

  try {
    const data = Object.fromEntries(new FormData(form));
    const created = await post('/api/stations', {
      station_id: data.station_id.trim().toUpperCase(),
      station_name_fa: data.station_name_fa.trim(),
      center_lat: parseFloat(data.center_lat),
      center_lon: parseFloat(data.center_lon),
      buffer_radius_meters: parseFloat(data.buffer_radius_meters) || 100,
      point_prefix: data.point_prefix ? data.point_prefix.trim().toUpperCase() : undefined
    });

    notice(`ایستگاه جدید «${created.station.station_name_fa}» با موفقیت ایجاد شد.`);
    form.closest('dialog').close();

    await setStations((await api('/api/stations')).stations, created.station.station_id);
  } catch (err) {
    form.querySelector('.form-error').textContent = err.message;
  } finally {
    button.disabled = false;
  }
});

// Fixed Refresh Button with spinning animation
$('#refresh')?.addEventListener('click', async () => {
  const btn = $('#refresh');
  btn.disabled = true;
  btn.classList.add('spinning');
  try {
    await loadStation();
    notice('اطلاعات با موفقیت به‌روزرسانی شد.');
  } catch (err) {
    notice(err.message, true);
  } finally {
    btn.disabled = false;
    btn.classList.remove('spinning');
  }
});

async function setStations(stations, preferred) {
  state.stations = stations;
  const picker = $('#station');
  picker.replaceChildren(...stations.map(s => new Option(s.station_name_fa, s.station_id)));
  const empty = !stations.length;
  picker.disabled = $('#refresh').disabled = empty;
  $('#no-stations').hidden = !empty;
  for (const tab of document.querySelectorAll('.sidebar [data-tab]')) tab.disabled = empty;
  if (empty) {
    picker.add(new Option('بدون ایستگاه',''));
    state.stationId = '';
    state.station = state.selected = null;
    state.images = [];
    state.points = [];
    resetPilotMap();
    if (state.map) state.map.closePopup();
    $('#btn-delete-station').disabled = true;
    $('#page-title').textContent = 'ایستگاه‌های مطالعه';
    $('#station-description').textContent = '';
    for (const el of document.querySelectorAll('.tab-panel,#metrics,#station-exports')) el.hidden = true;
    return;
  }
  picker.value = preferred || stations[0].station_id;
  await selectStation(picker.value);
}

$('#station').addEventListener('change', e => selectStation(e.target.value));
async function selectStation(sid) {
  state.stationId = sid;
  $('#btn-delete-station').disabled = true;
  $('#search').value = $('#status-filter').value = '';
  switchTab('collection');
  state.selected = null;
  state.pointPage = 1;
  $('#experiment').value = '';
  $('#spatial-prompt').value = '';
  $('#spatial-results').replaceChildren();
  state.spatialResult = null;
  state.result = null;
  state.pointTextReports = {};
  $('#text-capture-mode').value = 'directed';
  for (const slot of pointTextSlots) slot.querySelector('.point-text-file-error').hidden = true;
  renderPointTextResult();
  resetBenchmark();
  state.setCenterMode = false;
  state.addPointMode = false;
  $('#point-inspector').innerHTML = '<div class="empty-state">نقطه‌ای را از روی نقشه انتخاب کنید.</div>';
  try {
    await loadStation();
    if (state.stationId !== sid) return;
    $('#btn-delete-station').disabled = false;
    if (state.map) state.map.invalidateSize();
    else loadMapLibrary();
  } catch(error) {
    notice(error.message, true);
  }
}

$('#search')?.addEventListener('input', () => { state.pointPage = 1; renderPoints(); });
$('#status-filter')?.addEventListener('change', () => { state.pointPage = 1; renderPoints(); });
$('#indicator').addEventListener('change', renderValidation);
$('#experiment').addEventListener('change', e => busy(e.target, loadValidation));
$('#load-results').addEventListener('click', e => busy(e.target, loadValidation));
$('#spatial-button').addEventListener('click', e => busy(e.target, loadSpatial));
$('#spatial-prompt').addEventListener('change', () => {
  $('#spatial-results').replaceChildren();
  state.spatialResult = null;
});
$('#export-results').addEventListener('click', async e => {
  const stationId = state.stationId;
  const spatial = state.spatialResult;
  if (!stationId) return;
  await busy(e.target, async () => {
    const modelRuns = await api('/api/evaluations/list?evaluator_type=MLLM&station_id=' + encodeURIComponent(stationId));
    if (stationId !== state.stationId) return;
    downloadJson(stationId + '-research.json', {station_id: stationId, validation: state.result, spatial, model_runs: modelRuns.evaluations});
  });
});

function confirmRemoval(title, description, remove) {
  const dialog = $('#confirm-delete');
  const cancel = dialog.querySelector('.cancel-delete');
  const confirm = dialog.querySelector('.confirm-remove');
  const error = dialog.querySelector('.form-error');
  $('#delete-title').textContent = title;
  $('#delete-description').textContent = description+' این کار قابل بازگشت نیست.';
  error.textContent = '';
  confirm.textContent = title;
  dialog.oncancel = e => { if (confirm.disabled) e.preventDefault(); };
  cancel.onclick = () => dialog.close();
  confirm.onclick = async () => {
    confirm.disabled = cancel.disabled = true;
    try {
      await remove();
      dialog.close();
      notice(title+' انجام شد.');
    } catch (e) {
      error.textContent = e.message;
    } finally { confirm.disabled = cancel.disabled = false; }
  };
  dialog.showModal();
  cancel.focus();
}

$('#btn-quick-delete').addEventListener('click', () => {
  const id = state.reviewId;
  const image = state.images.find(i => i.image_id === id);
  if (!image) return;
  confirmRemoval('حذف عکس', `نمای ${fa(image.azimuth_heading)} درجه از نقطهٔ ${image.point_id} و ارزیابی‌های آن حذف می‌شوند.`, async () => {
    await api('/api/images/'+encodeURIComponent(id), {method:'DELETE'});
    $('#review-dialog').close();
    state.captureMessages.delete(state.stationId+'/'+image.point_id);
    await loadStation();
  });
});

$('#btn-delete-station').addEventListener('click', async () => {
  const sid = state.stationId;
  if (!sid || state.station?.station_id !== sid) return;
  if (!state.settings?.checked_station_delete) {
    // A tab may have been opened before the server was restarted.
    try {
      state.settings = await api('/api/settings/status');
    } catch (error) {
      return notice(error.message, true);
    }
    if (sid !== state.stationId || state.station?.station_id !== sid) return;
    if (!state.settings.checked_station_delete) {
      return notice('سرور هنوز نسخهٔ قبلی است. برای حذف ایستگاه ابتدا سرویس را دوباره اجرا کنید.', true);
    }
  }
  const name = state.station.station_name_fa;
  const points = state.points.length, images = state.images.length;
  confirmRemoval('حذف ایستگاه', `ایستگاه «${name}» با ${fa(points)} نقطه، ${fa(images)} عکس و ارزیابی‌های آن حذف می‌شود.`, async () => {
    const query = new URLSearchParams({expected_points:points, expected_images:images});
    await api('/api/stations/'+encodeURIComponent(sid)+'?'+query, {method:'DELETE'});
    for (const key of state.captureMessages.keys()) if (key.startsWith(sid+'/')) state.captureMessages.delete(key);
    await setStations((await api('/api/stations')).stations);
  });
});

function updateReviewFields() {
  const form = $('#review-form');
  const status = form.elements.status.value;
  const save = form.querySelector('[type=submit]');
  save.textContent = {ACCEPTED:'تأیید عکس', REJECTED:'ثبت رد عکس', PENDING_REVIEW:'ذخیره برای بعد'}[status];
  save.classList.toggle('confirm-remove',status === 'REJECTED');
  for (const box of form.querySelectorAll('.checklist input')) box.required = status === 'ACCEPTED';
  $('#reject-reason').hidden = status !== 'REJECTED';
  form.querySelector('.checklist').hidden = status !== 'ACCEPTED';
  $('#study-fields').hidden = status !== 'ACCEPTED';
  for (const input of form.querySelectorAll('#study-fields input, #study-fields select')) {
    input.disabled = status !== 'ACCEPTED';
  }
  $('#review-hint').textContent = {
    ACCEPTED: 'مسیر پنهان یا خارج از کادر را رد کنید یا برای بعد بگذارید. همهٔ نماهای یک نقطه باید در یک گروه بمانند.',
    REJECTED: 'عکس و دلیل رد در گردآوری می‌مانند و عکس از بستهٔ تحلیل کنار گذاشته می‌شود.',
    PENDING_REVIEW: 'تا زمان تأیید، این عکس وارد بستهٔ تحلیل نمی‌شود.'
  }[status];
}

$('#review-form').addEventListener('change', e => {
  if (e.target.name === 'status') updateReviewFields();
});
$('#review-form')?.addEventListener('submit', e => {
  e.preventDefault();
  submitDialog(e.target, async () => {
    const data = Object.fromEntries(new FormData(e.target));
    data.sidewalk_visible = data.observation === 'visible';
    data.sidewalk_absent = data.observation === 'absent';
    delete data.observation;
    ['location_verified','privacy_checked','rights_confirmed'].forEach(k => data[k] = e.target.elements[k].checked);
    await post(`/api/images/${encodeURIComponent(state.reviewId)}/review`, data);
    notice('بازبینی تصویر ثبت شد.');
  });
});

async function submitDialog(form, action) {
  const button = form.querySelector('button[type=submit]');
  button.disabled = true;
  form.querySelector('.form-error').textContent = '';
  try {
    await action();
    form.closest('dialog').close();
    await loadStation();
  } catch(error) {
    form.querySelector('.form-error').textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

(async function init() {
  initTheme();
  try {
    const [stationsData, settings, rubrics] = await Promise.all([
      api('/api/stations'),
      api('/api/settings/status'),
      api('/api/rubrics')
    ]);
    state.settings = settings;
    state.rubrics = rubrics;
    for (const [category, label] of [['physical', 'کیفیت کالبدی'], ['visual', 'کیفیت بصری']]) {
      const indices = Object.entries(rubrics).filter(([, index]) => index.category === category);
      for (const selector of ['#gis-indicator', '#indicator', '#benchmark-indicator']) {
        const group = document.createElement('optgroup');
        group.label = label;
        for (const [key, index] of indices) group.append(new Option(index.name_fa, key));
        $(selector).append(group);
      }
      const section = document.createElement('section');
      section.innerHTML = `<h2>${label}</h2><div class="rubrics-grid">${indices.map(([, index]) => `
        <details class="panel"><summary>${esc(index.name_fa)}</summary>
          <ol>${Object.values(index.rubric).map(level => `<li>${esc(level)}</li>`).join('')}</ol>
        </details>`).join('')}</div>`;
      $('#rubric-list').append(section);
    }
    await loadTransitStations();
    const requestedStation = new URLSearchParams(location.search).get('station');
    await setStations(stationsData.stations, stationsData.stations.find(s => s.station_id === requestedStation)?.station_id);
    if (state.station?.primary_study && state.points.length === 1) selectPoint(state.points[0].point_id);
  } catch(error) {
    notice(error.message, true);
  }
})();
