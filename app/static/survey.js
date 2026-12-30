'use strict';
const $ = selector => document.querySelector(selector);
const params = new URLSearchParams(location.search);
const requested = params.get('station');
const pinned = params.has('cohort_id');
const cohortQuery = pinned ? '?cohort_id=' + encodeURIComponent(params.get('cohort_id')) : '';
const atPoint = ['point','image','mode'].some(key => params.has(key));
const note = params.get('mode') === 'note';
const locked = pinned || atPoint;
const point = params.get('point');
const pointBase = '/api/stations/' + encodeURIComponent(requested) + '/points/' + encodeURIComponent(point);
const form = $('#survey-form');
const station = $('#station');
const select = $('#survey-image');
const scene = $('#scene');
const ratings = $('#ratings');
const labels = {left:'چپ', center:'روبه‌رو', right:'راست'};
const number = n => n.toLocaleString('fa-IR');
let images = [];
let submitting = false;
let loadSequence = 0;

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $('#theme-toggle').textContent = theme === 'dark' ? 'حالت روشن' : 'حالت تیره';
}
applyTheme(localStorage.getItem('didehrah-theme') === 'dark' ? 'dark' : 'light');
$('#theme-toggle').onclick = () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  localStorage.setItem('didehrah-theme', next);
};

function notice(message, error = false) {
  const el = $('#notice');
  el.textContent = message;
  el.hidden = !message;
  el.classList.toggle('error', error);
  if (message) el.focus();
}
async function api(path, options = {}) {
  const response = await fetch(path, {cache:'no-store', ...options});
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'ورودی فرم معتبر نیست.');
  return data;
}
function validateLink() {
  if (!locked) return;
  const keys = atPoint ? ['station','point','image','mode'] : ['station','cohort_id'];
  if (keys.some(key => !params.get(key)?.trim() || params.getAll(key).length !== 1)
      || (atPoint && (pinned || !['validation','note'].includes(params.get('mode'))))) {
    throw new Error('پیوند ارزیابی معتبر نیست. پیوند را از صفحهٔ ایستگاه دوباره باز کنید.');
  }
  if (!atPoint) return;
  const back = '/?' + new URLSearchParams({station:requested, point});
  $('#finish').href = $('#back').href = back;
  $('#back').textContent = 'بازگشت به نقطه';
  if (note) {
    $('#participant').hidden = $('#participant').disabled = true;
    $('#title').textContent = 'یادداشت پژوهشگر برای تصویر';
    document.title = 'یادداشت پژوهشگر | GeoSynapse';
    $('#intro').textContent = 'برای هر تصویر فقط یک یادداشت ثبت می‌شود. این امتیازها از ارزیابی مستقل شهروندان و متخصصان جدا می‌مانند.';
    $('#submit-survey').textContent = 'ثبت یادداشت این تصویر';
  }
}
function approvedImages(data) {
  const views = data.images;
  const split = views?.[0]?.dataset_split;
  const allowed = note ? ['pilot','main'] : ['validation'];
  if (data.stage !== 'approved' || !Array.isArray(views) || views.length !== 3
      || !allowed.includes(split) || new Set(views.map(v => v.image_id)).size !== 3
      || !views.every(v => v.station_id === requested && v.point_id === point
          && v.review_status === 'ACCEPTED' && v.dataset_split === split)
      || !views.some(v => v.image_id === params.get('image'))) {
    throw new Error('این تصویر در سه نمای تأییدشدهٔ این نقطه و گروه ارزیابی پیدا نشد.');
  }
  return views;
}

function progress() {
  const count = [...form.querySelectorAll('[data-index]')].filter(row =>
    row.querySelector('select').value && row.querySelector('input').value.trim()).length;
  $('#done').value = count;
  $('#done-label').textContent = number(count) + ' از ۱۰';
}
function clearRatings() {
  for (const input of ratings.querySelectorAll('input, select, textarea')) {
    input.value = '';
    input.setCustomValidity('');
  }
  progress();
}
function resetView(message) {
  clearRatings();
  ratings.disabled = $('#submit-survey').disabled = true;
  scene.onload = scene.onerror = null;
  scene.hidden = $('#enlarge').hidden = true;
  scene.removeAttribute('src');
  $('#photo-label').textContent = '';
  $('#scene-empty').textContent = message;
  $('#scene-empty').hidden = false;
}
function showImage() {
  const image = images[select.selectedIndex];
  resetView('در حال دریافت تصویر…');
  if (!image) return;
  if (atPoint) {
    params.set('image', image.image_id);
    history.replaceState(null, '', '/survey?' + params);
  }
  const side = labels[image.directed_capture?.role];
  $('#photo-label').textContent = 'نمای ' + number(select.selectedIndex + 1) + ' از ' + number(images.length)
    + (side ? ' · ' + side : '') + ' · ' + number(image.azimuth_heading) + ' درجه';
  scene.onload = () => {
    $('#scene-empty').hidden = true;
    scene.hidden = $('#enlarge').hidden = false;
    ratings.disabled = $('#submit-survey').disabled = false;
  };
  scene.onerror = () => resetView('تصویر بارگیری نشد. دسترسی به فایل را بررسی کنید.');
  scene.src = image.file_url;
}
$('#enlarge').onclick = () => {
  $('#zoom img').src = scene.src;
  $('#zoom').showModal();
};

async function loadImages() {
  const id = ++loadSequence;
  images = [];
  notice('');
  select.disabled = true;
  select.replaceChildren();
  resetView('در حال دریافت تصویر…');
  try {
    if (locked && (!station.value || station.value !== requested)) {
      throw new Error('ایستگاه این پیوند در دسترس نیست.');
    }
    if (!station.value) return resetView('ایستگاه فعالی وجود ندارد.');
    const url = atPoint ? pointBase + '/field'
      : '/api/stations/' + encodeURIComponent(station.value) + '/survey-images' + cohortQuery;
    const data = await api(url);
    if (id !== loadSequence) return;
    images = atPoint ? approvedImages(data) : data.images;
    if (!images.length) return resetView('این ایستگاه هنوز تصویری در مجموعهٔ اعتبارسنجی ندارد.');
    for (const image of images) {
      const title = atPoint ? labels[image.directed_capture?.role] || 'نما' : image.point_id;
      const option = new Option(title + ' · جهت ' + number(image.azimuth_heading) + ' درجه', image.image_id);
      option.disabled = note && image.has_field_note;
      select.add(option);
    }
    if (atPoint) select.value = params.get('image');
    if (note && select.selectedOptions[0]?.disabled) {
      select.selectedIndex = [...select.options].findIndex(option => !option.disabled);
      if (select.selectedIndex < 0) {
        form.hidden = true;
        $('#finish').hidden = false;
        return notice('هر سه نمای این نقطه قبلاً ثبت شدند.');
      }
    }
    select.disabled = false;
    showImage();
  } catch (error) {
    if (id === loadSequence) fail(error);
  }
}
function fail(error) {
  resetView('امکان نمایش تصویر وجود ندارد.');
  notice(error.message, true);
}

station.onchange = loadImages;
select.onchange = () => { notice(''); showImage(); };
ratings.oninput = event => { event.target.setCustomValidity(''); progress(); };

function readRatings() {
  const data = new FormData(form);
  const score = key => data.get(key) === 'null' ? null : Number(data.get(key));
  const record = {overall_quality:score('overall_quality'),
    visual_evidence_summary:data.get('visual_evidence_summary').trim()};
  for (const row of ratings.querySelectorAll('[data-index]')) {
    const key = row.dataset.index;
    const value = score(key + '_score');
    record[key] = {score:value, is_judgeable:value !== null, reason:data.get(key + '_reason').trim()};
  }
  if (!note) Object.assign(record, {image_id:select.value, evaluator_type:data.get('evaluator_type'),
    evaluator_id:data.get('evaluator_id'), consent:form.elements.consent.checked});
  return record;
}

function advance() {
  // A deep link may start on any of the three views. Wrap once, skipping completed views.
  const current = select.selectedIndex;
  if (atPoint) select.options[current].disabled = true;
  for (let step = 1; step <= images.length; step++) {
    if (!atPoint && current + step >= images.length) break;
    const next = (current + step) % images.length;
    if (!select.options[next].disabled) {
      select.selectedIndex = next;
      showImage();
      return 'نمای بعدی آمادهٔ ارزیابی است.';
    }
  }
  clearRatings();
  if (atPoint) {
    form.hidden = true;
    $('#finish').hidden = false;
    return 'هر سه نمای این نقطه ثبت شدند.';
  }
  return 'به آخرین تصویر رسیدید.';
}

form.onsubmit = async event => {
  event.preventDefault();
  if (submitting || ratings.disabled || !select.value || form.hidden) return;
  for (const input of ratings.querySelectorAll('input, textarea')) {
    if (!input.value.trim()) {
      input.setCustomValidity('لطفاً توضیح کوتاهی بنویسید.');
      input.reportValidity();
      return;
    }
  }
  const path = note ? pointBase + '/field-notes/' + encodeURIComponent(select.value)
                    : '/api/evaluations/submit' + cohortQuery;
  const body = JSON.stringify(readRatings());
  submitting = true;
  station.disabled = select.disabled = ratings.disabled = $('#participant').disabled = true;
  try {
    await api(path, {method:'POST', headers:{'Content-Type':'application/json'}, body});
    const message = note ? 'یادداشت ثبت شد. ' : 'ارزیابی شما ثبت شد. ';
    notice(message + advance());
    window.scrollTo({top:0});
  } catch (error) {
    notice(error.message, true);
  } finally {
    submitting = false;
    station.disabled = locked;
    select.disabled = false;
    $('#participant').disabled = note;
    ratings.disabled = scene.hidden;
  }
};

(async () => {
  try {
    validateLink();
    const data = await api('/api/stations');
    for (const entry of data.stations) {
      if (entry.archived || (locked && entry.station_id !== requested)) continue;
      station.add(new Option(entry.station_name_fa, entry.station_id));
    }
    if (requested && [...station.options].some(option => option.value === requested)) station.value = requested;
    station.disabled = locked;
    await loadImages();
  } catch (error) {
    fail(error);
  }
})();
