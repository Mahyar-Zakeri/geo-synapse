// SPDX-License-Identifier: MIT
'use strict';
// The server owns the three-view batch. Only the four temporary previews live here.
window.showCapture = async function ({point, station, backend, api, run, goBack, step, esc, fa, ask, notice}) {
  const $ = selector => document.querySelector(selector);
  const pane = $('#pane'), photos = $('#photos');
  const sid = station.station_id, pid = point.point_id;
  const base = '/api/stations/' + encodeURIComponent(sid) + '/points/' + encodeURIComponent(pid);
  const url = base + '/field';
  const names = {0:'شمال',90:'شرق',180:'جنوب',270:'غرب'};
  const roles = {left:'چپ',center:'روبه‌رو',right:'راست'};
  const groups = {pilot:'آزمایشی', validation:'اعتبارسنجی', main:'مطالعهٔ اصلی'};
  const labels = {CITIZEN:'شهروند',URBAN_EXPERT:'متخصص شهری',FIELD_NOTE:'یادداشت پژوهشگر',
    MLLM_BASE:'مدل · ساده', MLLM_GUIDED:'مدل · راهنمایی‌شده', MLLM_EXPERT:'مدل · تخصصی'};
  const deg = angle => fa(angle) + '°';
  const file = (name,label) => `<label class="field-file">${label}
    <span><input name="${name}" type="file" accept="image/jpeg,image/png,image/webp" required>
      <svg class="icon" aria-hidden="true"><use href="#camera-icon"/></svg>
      <span dir="auto" aria-hidden="true">انتخاب عکس</span></span></label>`;
  const image = (src, label) => `<button class="zoom" type="button" title="بزرگ‌نمایی ${label}">
    <img alt="${label}" src="${esc(src)}"></button>`;
  const returnButton = '<button id="back-to-points" type="button" class="wide">بازگشت به نقاط روی نقشه</button>';
  function side(title, text, content) {
    pane.innerHTML = `<div class="intro"><span class="sub">${esc(station.station_name_fa)} · <bdi>${esc(pid)}</bdi></span>
      <h1>${title}</h1><p>${text}</p></div>${content}${returnButton}`;
    pane.parentElement.scrollTop = 0;
    $('#back-to-points').onclick = () => run(goBack, 'در حال بازیابی نقاط…');
  }
  function focusImages() {
    photos.scrollTop = 0;
    if (matchMedia('(max-width:900px)').matches) photos.scrollIntoView({block:'start'});
  }
  function placeholder(text) {
    photos.innerHTML = `<div class="placeholder"><svg class="icon" aria-hidden="true"><use href="#camera-icon"/></svg>
      <h2>${esc(point.street_name || pid)}</h2><p>${text}</p>
      <bdi dir="ltr">${esc(point.latitude.toFixed(6))}, ${esc(point.longitude.toFixed(6))}</bdi></div>`;
  }
  function submit(form, message, action) {
    for (const input of form.querySelectorAll('.field-file input')) {
      input.onchange = () => {
        const name = input.files[0]?.name;
        const output = input.parentElement.querySelector('span');
        output.textContent = name || 'انتخاب عکس';
        output.title = name || '';
        input.parentElement.classList.toggle('filled', !!name);
      };
    }
    form.onsubmit = event => {
      event.preventDefault();
      const data = new FormData(form);
      run(() => action(data), message);
    };
  }

  function start() {
    step(4);
    side('چهار جهت اصلی', 'ابتدا از یک محل، هر چهار جهت را ببینید. سپس نمای رو به پیاده‌رو را انتخاب کنید.',
      `<button id="google-preview" class="primary wide">دریافت چهار نما از گوگل</button>
      <div class="or">یا عکس‌های میدانی</div>
      <form id="manual-preview">
        <div class="pair">${file('north','شمال · ۰°')}${file('east','شرق · ۹۰°')}
        ${file('south','جنوب · ۱۸۰°')}${file('west','غرب · ۲۷۰°')}</div>
        <small>تصاویر JPEG، PNG یا WebP را مطابق جهت دوربین انتخاب کنید. چهار پیش‌نمایش در پروندهٔ ارزیابی ذخیره نمی‌شوند.</small>
        <button type="submit">نمایش چهار عکس میدانی</button>
      </form>`);
    placeholder('چهار پیش‌نمایش این نقطه اینجا نمایش داده می‌شوند.');
    $('#google-preview').onclick = () => run(async () => {
      choose(await api(url + '/preview', 'POST'), false);
    }, 'در حال دریافت چهار نمای خیابان…');
    submit($('#manual-preview'), 'در حال بررسی چهار عکس…', async data => {
      choose(await api(url + '/preview-upload', 'POST', data), true);
    });
    focusImages();
  }

  function choose(data, manual) {
    photos.innerHTML = `<h2>پیاده‌رو در کدام جهت است؟</h2><p>روی عکس بزنید تا بزرگ شود. جهت را با دکمهٔ زیر آن انتخاب کنید.</p>
      <div class="gallery">${data.previews.map(({heading, jpeg}) => `<figure class="shot">
        ${image('data:image/jpeg;base64,' + jpeg, names[heading])}
        <button type="button" data-heading="${heading}" aria-pressed="false">${names[heading]} · ${deg(heading)}</button>
      </figure>`).join('')}</div>`;
    side('انتخاب جهت پیاده‌رو', 'نمایی را انتخاب کنید که پیاده‌روی مسیر مورد بررسی در آن بهتر دیده می‌شود.',
      '<div id="direction" class="stack"><p class="tip">هنوز جهتی انتخاب نشده است.</p></div>' +
      '<button id="restart-preview">دریافت دوبارهٔ چهار نما</button>');
    $('#restart-preview').onclick = start;
    focusImages();
    const buttons = photos.querySelectorAll('[data-heading]');
    buttons.forEach(button => {
      button.onclick = () => {
        if (button.getAttribute('aria-pressed') === 'true') return;
        for (const btn of buttons) {
          btn.setAttribute('aria-pressed', String(btn === button));
          btn.closest('.shot').classList.toggle('selected', btn === button);
        }
        const heading = Number(button.dataset.heading);
        const selected = data.previews.find(v => v.heading === heading);
        const angles = selected.views.map(v => roles[v.role] + ' ' + deg(v.heading));
        const direction = $('#direction');
        direction.innerHTML = `<div class="info"><strong>رو به ${names[heading]} · ${deg(heading)}</strong>
          <p>${angles.join(' · ')}</p></div>`;
        if (!manual) {
          direction.insertAdjacentHTML('beforeend','<button id="google-capture" class="primary">دریافت سه نمای پیاده‌رو</button>');
          $('#google-capture').onclick = () => run(async () => {
            review(await api(url + '/capture','POST',{preview_id:data.preview_id, heading}));
          }, 'در حال دریافت سه نما از همان پانوراما…');
        } else {
          direction.insertAdjacentHTML('beforeend', `<form id="manual-capture">
            <small>از همان محل و رو به جهت انتخابی سه عکس بگیرید. برای نمای روبه‌رو می‌توانید عکس ${names[heading]} را دوباره انتخاب کنید.</small>
            ${selected.views.map((v,i) => file(v.role, angles[i])).join('')}
            <label>نام عکاس یا منبع<input name="attribution" maxlength="500" required></label>
            <label>مجوز استفاده<input name="license_note" placeholder="نوع مجوز یا شرح اجازهٔ استفاده" maxlength="2000" required></label>
            <details><summary>تاریخ و مختصات دوربین (اختیاری)</summary>
              <label>تاریخ میلادی عکس<input type="date" name="captured_at"></label>
              <p>در صورت خالی بودن، محل نقطه به‌عنوان موقعیت تقریبی دوربین ثبت می‌شود.</p>
              <div class="pair"><label>عرض جغرافیایی<input type="number" step="any" dir="ltr" name="image_latitude" min="-90" max="90"></label>
              <label>طول جغرافیایی<input type="number" step="any" dir="ltr" name="image_longitude" min="-180" max="180"></label></div>
            </details>
            <button class="primary" type="submit">بارگذاری سه نما برای بازبینی</button>
          </form>`);
          submit($('#manual-capture'), 'در حال کنترل کیفیت و تکراری نبودن عکس‌ها…', async form => {
            form.set('preview_id', data.preview_id);
            form.set('heading', String(heading));
            for (const key of ['image_latitude','image_longitude','captured_at']) {
              if (!form.get(key)) form.delete(key);
            }
            review(await api(url + '/capture-upload','POST',form));
          });
        }
        if (matchMedia('(max-width:900px)').matches) direction.scrollIntoView({block:'nearest'});
      };
    });
  }

  function gallery(state, interactive) {
    photos.innerHTML = `<div class="between"><h2>سه نمای رو به ${names[state.heading]}</h2>
      <span class="badge">${state.images[0].source === 'FIELD_PHOTO' ? 'برداشت میدانی' : 'Google Street View'}</span></div>
      <p>${interactive ? 'برای دیدن شاخص‌ها، نام نمای زیر عکس را انتخاب کنید.' : 'برای بررسی جزئیات، هر تصویر را بزرگ کنید.'}</p>
      <div class="gallery trio">${state.images.map(im => {
        const role = im.directed_capture.role;
        const label = roles[role] + ' · ' + deg(im.azimuth_heading);
        const caption = interactive
          ? `<button type="button" data-view="${role}" aria-pressed="false">${label}</button>`
          : `<figcaption style="text-align:center;padding:8px 0">${label}</figcaption>`;
        return `<figure class="shot">${image(im.file_url, label)}${caption}</figure>`;
      }).join('')}</div><p style="overflow-wrap:anywhere">منبع تصویر · ${esc(state.images[0].attribution)}</p>`;
    focusImages();
  }

  function review(state) {
    step(4);
    gallery(state, false);
    const ids = state.images.map(im => im.image_id);
    const warnings = [...new Set(state.images.flatMap(im => im.quality_warnings || []))];
    side('بازبینی سه نما', 'بعد از تأیید، هر سه تصویر و موقعیت نقطه ثابت می‌مانند.',
      `${warnings.length ? '<p class="tip">' + esc(warnings.join(' ')) + '</p>' : ''}
      <form id="capture-review">
        <fieldset class="stack" style="padding:0;border:0">
          <legend>وضعیت پیاده‌رو</legend>
          <label class="check"><input type="radio" name="sidewalk" value="visible" required>پیاده‌رو دیده می‌شود.</label>
          <label class="check"><input type="radio" name="sidewalk" value="absent" required>محل کاملاً پیداست و پیاده‌رو وجود ندارد.</label>
        </fieldset>
        <label class="check"><input type="checkbox" name="location_verified" required>موقعیت و جهت هر سه تصویر را بررسی کردم.</label>
        <label class="check"><input type="checkbox" name="privacy_checked" required>حریم خصوصی افراد را بررسی کردم.</label>
        <label class="check"><input type="checkbox" name="rights_confirmed" required>مجوز استفاده از تصاویر را دارم.</label>
        <label>گروه داده<select name="dataset_split">${Object.entries(groups).map(([key,label]) =>
            `<option value="${key}">${label}</option>`).join('')}</select></label>
        <small>برای ارزیابی مستقل شهروندان و متخصصان، «اعتبارسنجی» را انتخاب کنید.</small>
        <button id="approve-capture" class="primary" type="submit" disabled>تأیید و ورود به ارزیابی</button>
      </form><button id="discard-capture" class="danger">حذف برداشت و تکرار</button>`);
    const pictures = [...photos.querySelectorAll('img')];
    const button = $('#approve-capture');
    function ready() {
      if (!button.isConnected) return;
      button.disabled = !pictures.every(img => img.complete && img.naturalWidth > 0);
      if (pictures.some(img => img.complete && !img.naturalWidth)) notice('یکی از عکس‌ها نمایش داده نشد. صفحه را تازه کنید.', true);
    }
    pictures.forEach(img => { img.onload = img.onerror = ready; });
    ready();
    submit($('#capture-review'), 'در حال ثبت تأیید سه تصویر…', async form => {
      const body = {image_ids:ids, dataset_split:form.get('dataset_split'),
        sidewalk_visible:form.get('sidewalk') === 'visible', sidewalk_absent:form.get('sidewalk') === 'absent',
        location_verified:form.has('location_verified'), privacy_checked:form.has('privacy_checked'),
        rights_confirmed:form.has('rights_confirmed')};
      if (point.field_route) body.reviewed_segment_id = point.segment_id;
      await evaluate(await api(url + '/approve', 'POST', body));
    });
    $('#discard-capture').onclick = () => run(async () => {
      if (!await ask('هر سه عکس بازبینی‌نشده حذف شوند؟','نقطه روی نقشه می‌ماند و می‌توانید جهت را دوباره انتخاب کنید.')) return;
      await api(url + '/draft', 'DELETE', {image_ids:ids});
      start();
    }, 'بازبینی برداشت…');
  }

  function report(result, record) {
    const score = n => n == null ? 'غیرقابل قضاوت' : n.toLocaleString('fa-IR',{maximumFractionDigits:2}) + ' از ۵';
    const scores = record?.scores;
    return `<div class="report">${['physical','visual'].map(key => {
      const rubric = result.rubric[key], group = scores?.[key];
      return `<section data-category="${key}"><h2>${esc(rubric.name_fa)}</h2>
        ${group ? `<p>میانگین توصیفی · <strong>${score(group.mean)}</strong> · ${fa(group.judgeable_count)} شاخص قابل قضاوت</p>` : ''}
        ${rubric.indicators.map(index => {
          const value = group?.indicators.find(item => item.key === index.key);
          return `<details><summary>${esc(index.name_fa)}${value ? ' · ' + score(value.score) : ''}</summary>
            ${value ? '<p><strong>دلیل</strong> · ' + esc(value.reason) + '</p>' : ''}
            ${Object.entries(index.rubric).map(([n, guide]) => `<p><strong>${fa(Number(n))}</strong> · ${esc(guide)}</p>`).join('')}
          </details>`;
        }).join('')}</section>`;
    }).join('')}</div>${scores ? `<p>امتیاز کلی مستقل · <strong>${score(scores.overall_quality)}</strong></p>
      <p>${esc(scores.visual_evidence_summary)}</p>` : ''}
      <small>راهنمای امتیازدهی بخش ۹٫۳ پروپوزال · موارد غیرقابل قضاوت وارد میانگین نمی‌شوند.</small>`;
  }

  async function evaluate(state, active = 'center') {
    step(5);
    gallery(state, true);
    side('ارزیابی نقطه', 'هر سه تصویر تأیید شده‌اند.','<p>در حال دریافت شاخص‌ها…</p>');
    photos.insertAdjacentHTML('beforeend', '<div id="field-report"></div>');
    const result = await api(base + '/field-results');
    const split = state.images[0].dataset_split;
    const blind = split === 'validation';
    function select(role) {
      for (const btn of photos.querySelectorAll('[data-view]')) {
        const current = btn.dataset.view === role;
        btn.setAttribute('aria-pressed', String(current));
        btn.closest('.shot').classList.toggle('selected', current);
      }
      const im = state.images.find(v => v.directed_capture.role === role);
      const records = result.records.filter(r => r.image_id === im.image_id);
      const noted = !blind && records.some(r => r.evaluator_type === 'FIELD_NOTE');
      const query = new URLSearchParams({station:sid, point:pid, image:im.image_id, mode:blind ? 'validation' : 'note'});
      const model = ['ollama','gemini'].includes(backend);
      side('ارزیابی نقطه', 'سه نمای تأییدشده · ' + groups[split],
        `<div class="info"><strong>نمای ${roles[role]} · ${deg(im.azimuth_heading)}</strong>
          <p>${blind ? 'ارزیابی مستقل شهروند یا متخصص شهری' : 'هر تصویر یک یادداشت پژوهشگر دارد. این یادداشت وارد پنل اعتبارسنجی نمی‌شود.'}</p>
          ${noted ? '<span class="badge">یادداشت این نما ثبت شده است</span>' :
            `<a class="btn primary" id="evaluate-view" href="/survey?${esc(query.toString())}">${blind ? 'ورود به فرم ارزیابی مستقل' : 'ثبت امتیاز و شواهد این نما'}</a>`}
        </div>
        ${model ? `<form id="model-form"><label class="check"><input type="checkbox" required>
          ارسال این تصویر به ${backend === 'gemini' ? 'Gemini' : 'Ollama'} برای سه ارزیابی مدل مجاز است.</label>
          <button type="submit">اجرای مدل روی همین نما</button></form>` :
          '<small>مدل بینایی غیرفعال است. امکان ارزیابی انسانی فراهم است.</small>'}
        <button id="refresh-results">به‌روزرسانی نتایج</button>
        <div id="record-picker"></div>`);
      const picker = $('#record-picker');
      const panel = $('#field-report');
      panel.innerHTML = report(result);
      function reveal() {
        picker.innerHTML = `<label>نتیجهٔ همین نما<select id="capture-result">${records.map((r,i) =>
          `<option value="${i}">${esc(labels[r.evaluator_type] || r.evaluator_type)} · ${esc(new Date(r.created_at).toLocaleString('fa-IR'))}</option>`
        ).join('')}</select></label>`;
        const selector = $('#capture-result');
        selector.selectedIndex = records.length - 1;
        selector.onchange = () => { panel.innerHTML = report(result, records[selector.selectedIndex]); };
        selector.onchange();
      }
      if (!records.length) picker.innerHTML = '<p>هنوز امتیازی برای این نما ثبت نشده است.</p>';
      else if (blind) {
        picker.innerHTML = '<button id="show-results" class="wide">نمایش نتایج برای پژوهشگر</button>';
        $('#show-results').onclick = reveal;
      } else reveal();
      $('#refresh-results').onclick = () => run(() => evaluate(state,role), 'در حال به‌روزرسانی نتایج…');
      if (model) submit($('#model-form'), 'در حال ارزیابی تصویر با سه دستور مدل…', async () => {
        await api('/api/images/' + encodeURIComponent(im.image_id) + '/evaluate-prompts', 'POST');
        await evaluate(state, role);
      });
    }
    photos.querySelectorAll('[data-view]').forEach(btn => { btn.onclick = () => select(btn.dataset.view); });
    select(active);
  }

  side('تصاویر نقطه', 'در حال بررسی وضعیت برداشت…', '');
  try {
    const state = await api(url);
    if (state.stage === 'approved') await evaluate(state);
    else if (state.stage === 'review') review(state);
    else start();
  } catch (error) {
    side('تصاویر نقطه', 'نمای این نقطه در دسترس نیست.', '<a class="btn" href="/research">بررسی سوابق در داشبورد پژوهش</a>');
    placeholder('بازگشت به نقشه یا بررسی سوابق را انتخاب کنید.');
    throw error;
  }
};
