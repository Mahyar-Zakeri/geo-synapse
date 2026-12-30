// SPDX-License-Identifier: MIT
'use strict';
(() => {
  const $ = q => document.querySelector(q);
  const pane = $('#pane');
  const fa = n => n == null ? '—' : Number(n).toLocaleString('fa-IR', {maximumFractionDigits: 1});
  const esc = text => String(text ?? '').replace(/[&<>"']/g, c => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
  })[c]);
  const icon = name => `<svg class="icon" aria-hidden="true"><use href="#${name}-icon"/></svg>`;
  const coords = p => [p.latitude, p.longitude];
  const center = s => [s.center_lat, s.center_lon];
  const identity = s => ({station_name_fa:s.station_name_fa, center_lat:s.center_lat, center_lon:s.center_lon});
  const key = text => text.toLowerCase().replace(/ي/g,'ی').replace(/ك/g,'ک')
    .replace(/[۰-۹]/g, c => '۰۱۲۳۴۵۶۷۸۹'.indexOf(c)).replace(/[\s‌-]/g,'');
  const titles = ['ایستگاه','مسیرها','نقاط','تصاویر','ارزیابی'];
  let current = 1, workspace, station, selected, backend, saved = [], stops = [], busy = false;
  let draft, drawing, timer, moveMode = false, routeFile;
  const apiBase = () => '/api/stations/' + encodeURIComponent(station.station_id);
  const field = (endpoint, method, data) => api(apiBase() + endpoint, method, data);
  const matches = (a,b) => Math.abs(a[0]-b[0]) < 0.000001 && Math.abs(a[1]-b[1]) < 0.000001;
  const active = type => $('#toggle-'+type+'-layer').getAttribute('aria-pressed') === 'true';
  const map = L.map('map', {zoomSnap:0.5, preferCanvas:true, attributionControl:true})
    .setView([35.704,51.404],13);
  const layers = {metro:L.layerGroup(), brt:L.layerGroup()};
  const sketch = L.layerGroup().addTo(map), selection = L.layerGroup().addTo(map);
  const pins = L.layerGroup().addTo(map);
  const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom:20, maxNativeZoom:19, attribution:'© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
  }).addTo(map);
  const labels=L.layerGroup().addTo(map);
  function stationLabels() {
    labels.clearLayers();
    if (current!==1 || $('#offline').hidden) return;
    const size=map.getSize();
    const visible=stops.filter(s=>active(s.type) && map.getBounds().contains([s.lat,s.lon]))
      .map(s=>({s,pt:map.latLngToContainerPoint([s.lat,s.lon])}));
    const placed=[];
    for (const {s,pt} of visible) {
      const name=s.name_fa.replace(/^(مترو|BRT)\s+/,'').split(' (')[0];
      if (name.length>22 || pt.y<100 || pt.y>size.y-65 || pt.x<68 || pt.x>size.x-68) continue;
      if (placed.some(p=>Math.abs(pt.x-p.x)<123 && Math.abs(pt.y-p.y)<46)) continue;
      if (visible.some(other=>Math.abs(pt.x-other.pt.x)<55 && Math.abs(pt.y-22-other.pt.y)<17)) continue;
      if (station && map.distance(center(station),[s.lat,s.lon])<12) continue;
      placed.push(pt);
      L.marker([s.lat,s.lon], {interactive:false,keyboard:false,zIndexOffset:-100,
        icon:L.divIcon({className:'offline-name',html:esc(name),iconSize:[124,22],iconAnchor:[62,33]})
      }).addTo(labels);
    }
  }
  map.on('moveend resize',stationLabels);
  tiles.on('load',()=>{
    $('#offline').hidden=!!$('#map .leaflet-tile-loaded');
    stationLabels();
  });
  L.control.scale({imperial:false,position:'bottomleft'}).addTo(map);

  function notice(text, error=false, persist=false) {
    clearTimeout(timer);
    const bar = $('#notice');
    bar.hidden = !text;
    bar.textContent = text;
    bar.classList.toggle('error', error);
    if (!persist) timer = setTimeout(() => {bar.hidden=true;}, error ? 8500 : 4400);
  }
  async function api(url, method='GET', body) {
    const data = {method, cache:'no-store'};
    if (body instanceof FormData) data.body = body;
    else if (body !== undefined) {
      data.headers = {'Content-Type':'application/json'};
      data.body = JSON.stringify(body);
    }
    const res = await fetch(url, data);
    const result = await res.json().catch(() => ({}));
    if (!res.ok) {
      const error = typeof result.detail === 'string' ? result.detail : result.detail?.[0]?.msg;
      throw new Error(error?.replace(/^Value error, /,'') || 'درخواست کامل نشد. ورودی و اتصال را بررسی کنید.');
    }
    return result;
  }
  async function run(fn, message='در حال دریافت اطلاعات…') {
    if (busy) return;
    busy = true;
    const delay = setTimeout(() => notice(message,false,true),350);
    document.body.classList.add('wait');
    $('main').inert = $('#steps').inert = true;
    notice('');
    try { await fn(); }
    catch (e) {
      notice(e.message === 'Failed to fetch' ? 'ارتباط با سرویس برقرار نشد. دوباره تلاش کنید.' : e.message, true);
    } finally {
      clearTimeout(delay);
      if ($('#notice').textContent === message) notice('');
      $('main').inert = $('#steps').inert = false;
      document.body.classList.remove('wait');
      busy = false;
    }
  }
  function ask(title, detail) {
    const dialog = $('#confirm');
    $('#confirm-text').textContent = title;
    $('#confirm-detail').textContent = detail;
    dialog.returnValue='no';
    dialog.showModal();
    return new Promise(resolve => {dialog.onclose = () => resolve(dialog.returnValue === 'yes');});
  }
  document.addEventListener('click', e => {
    const image = e.target.closest('.zoom')?.querySelector('img');
    if (image) {
      $('#lightbox img').src=image.src;
      $('#lightbox').showModal();
    }
  });
  $('#lightbox').onclick = () => $('#lightbox').close();

  function step(n) {
    current = n;
    stationLabels();
    const visible = n < 4;
    $('#map-panel').hidden = !visible;
    $('#photos').hidden = visible;
    if (visible) {
      $('#photos').replaceChildren();
      map.invalidateSize();
    }
    const permitted = [true,!!workspace?.confirmed && !draft,!!workspace?.plan && !draft,
      !!selected && !draft, (n===5 || !!selected?.accepted_images_count) && !draft];
    $('#steps').innerHTML = titles.map((name,index) => {
      const x = index + 1;
      return `<button data-to="${x}" ${x===n ? 'aria-current="step"' : ''}
        class="${x<n?'done':''}" ${permitted[index] ? '' : 'disabled'}><b>${x<n?'✓':fa(x)}</b>${name}</button>`;
    }).join('<i></i>');
    $('.side').scrollTop=0;
    $('#research').href='/research'+(station?.station_id?'?station='+encodeURIComponent(station.station_id):'');
    const params = new URLSearchParams();
    if (station?.station_id) params.set('station', station.station_id);
    if (n>=4 && selected) params.set('point', selected.point_id);
    history.replaceState(null, '', params.size ? '/?'+params : '/');
  }
  $('#steps').onclick = e => {
    const n = Number(e.target.closest('button')?.dataset.to);
    if (!n || n === current) return;
    run(async () => {
      if (n===1) { stationPane(); return fit(); }
      if (n===2) return routePane();
      if (n===3) return backToPoints();
      if (selected) return capture();
    });
  };
  function heading(title, description, sub='') {
    return `<div class="intro">${sub?`<span class="sub">${esc(sub)}</span>`:''}<h1>${title}</h1><p>${description}</p></div>`;
  }
  function hint(text='') {
    $('#map-hint').textContent=text;
    $('#map-hint').hidden=!text;
    $('#map').style.cursor=text?'crosshair':'';
  }
  function legend(entries) {
    $('#legend').innerHTML=entries.map(([name,color,line]) =>
      `<span><i class="${line?'line':''}" style="background:${color}"></i>${name}</span>`).join('');
  }
  function stationPin(location, type, draggable=false) {
    selection.clearLayers();
    const glyph = type==='brt' ? 'bus':'station';
    const pin=L.marker(location,{draggable, zIndexOffset:600, title:'مرکز ایستگاه',
      icon:L.divIcon({className:'',html:`<div class="pin">${icon(glyph)}</div>`,iconSize:[38,38],iconAnchor:[19,40]})
    }).addTo(selection);
    if (draggable) pin.on('dragend', () => setOrigin(pin.getLatLng()));
    return pin;
  }
  function fit() {
    if (current===1 && !draft) return map.setView([35.704,51.404],13,{animate:false});
    if (current===3 && workspace?.plan) {
      const bounds=L.geoJSON(workspace.plan.network).getBounds();
      if (bounds.isValid()) return map.fitBounds(bounds.extend(center(station)),{padding:[48,68],maxZoom:19});
    }
    if (draft || station) map.setView(center(draft || station),17.5);
  }
  $('#recenter').onclick=fit;
  function transitLayers() {
    for (const type of ['metro','brt']) {
      const button=$('#toggle-'+type+'-layer');
      const layer=layers[type];
      const rows=stops.filter(s=>s.type===type);
      button.querySelector('span').textContent=fa(rows.length);
      for (const stop of rows) {
        const marker=L.circleMarker([stop.lat,stop.lon], {
          radius:7,weight:2,color:'#fff',fillColor:type==='metro'?'#116c9a':'#c65412',
          fillOpacity:1,bubblingMouseEvents:false
        }).bindTooltip(`${esc(stop.name_fa)}<br>${esc(stop.line)}`,{direction:'top'});
        marker.on('click', () => {
          if (current===1) run(()=>chooseStop(stop));
          else marker.openTooltip();
        });
        layer.addLayer(marker);
      }
      layer.addTo(map);
      button.onclick=()=>{
        const on=!active(type);
        button.setAttribute('aria-pressed',String(on));
        if (on) layer.addTo(map); else layer.removeFrom(map);
        stationLabels();
        if ($('#search')) searchResults();
      };
    }
  }
  function setOrigin(latlng) {
    if (!draft || current!==1) return;
    draft.center_lat=+latlng.lat.toFixed(7);
    draft.center_lon=+latlng.lng.toFixed(7);
    $('#lat').value=draft.center_lat;
    $('#lon').value=draft.center_lon;
    stationPin(center(draft),draft.transit,true);
  }
  async function loadStation(s) {
    station=s;
    workspace=await field('/field-workspace');
    station=workspace.station;
    draft=null;
    selected=null;
    routeFile=workspace.plan?.input_network;
  }
  async function chooseStop(stop) {
    const already=saved.find(s=>matches(center(s),[stop.lat,stop.lon]) &&
      (s.station_name_fa===stop.name_fa || (s.primary_study && stop.type==='metro')));
    if (already) {
      await loadStation(already);
      return stationPane(true);
    }
    newStation({station_name_fa:stop.name_fa,center_lat:stop.lat,center_lon:stop.lon,
      transit:stop.type,line:stop.line});
  }
  function newStation(data) {
    const origin=map.getCenter();
    draft=data || {station_name_fa:'',center_lat:+origin.lat.toFixed(7),center_lon:+origin.lng.toFixed(7),
      transit:active('brt')&&!active('metro')?'brt':'metro',line:''};
    stationPane(!!data);
    if (!data) hint('محل ایستگاه را روی نقشه بزنید.');
  }
  function searchResults() {
    const term=key($('#search').value);
    const results=$('#matches');
    results.replaceChildren();
    if (!term) return;
    const filtered=stops.filter(s=>active(s.type) && key(s.name_fa+' '+s.name_en+' '+s.line).includes(term)).slice(0,30);
    for (const stop of filtered) {
      const b=document.createElement('button');
      b.innerHTML=`<span>${esc(stop.name_fa)}</span><small>${esc(stop.line)}</small>`;
      b.onclick=()=>run(()=>chooseStop(stop));
      results.append(b);
    }
    if (!filtered.length) results.innerHTML='<p>در لایه‌های فعال ایستگاهی پیدا نشد.</p>';
  }
  function stationPane(zoom=false) {
    drawing=null;
    moveMode=false;
    selected=null;
    sketch.clearLayers(); pins.clearLayers(); selection.clearLayers();
    step(1);
    hint(draft?'برای تغییر مرکز روی نقشه بزنید یا نشانگر را بکشید.':'');
    legend([['مترو','#116c9a'],['اتوبوس تندرو','#c65412'],['ایستگاه انتخابی','#12343d']]);
    const chosen=draft || station;
    const stop=chosen && stops.find(s=>matches(center(chosen),[s.lat,s.lon]));
    const info=draft || workspace?.confirmed || {transit:stop?.type || 'metro',line:stop?.line || ''};
    const read=draft?'':'readonly';
    const locked=!draft && workspace?.points.some(p=>p.field_route);
    const picker=`<div class="search">${icon('search')}<input type="search" id="search" placeholder="جست‌وجوی نام ایستگاه یا خط" autocomplete="off" aria-label="جست‌وجوی ایستگاه"><div id="matches"></div></div>
      <div class="between"><label for="saved">ایستگاه‌های ثبت‌شده</label>
      <button id="new" class="link">${icon('plus')}ساخت ایستگاه</button></div>
      <select id="saved" style="margin-top:-10px" aria-label="ایستگاه‌های ثبت‌شده">${saved.map(s=>
        `<option value="${esc(s.station_id)}" ${s.station_id===station?.station_id?'selected':''}>${esc(s.station_name_fa)}</option>`).join('')}</select>`;
    pane.innerHTML=heading(draft?'ساخت ایستگاه':'انتخاب ایستگاه',draft?'نام، خط و محل ورودی را بررسی و ثبت کنید.':'روی نشان مترو یا BRT بزنید یا نام ایستگاه را جست‌وجو کنید.','تهران  /  برداشت میدانی')+
      (draft?'':picker)+
      `<form id="station-form">
        ${draft?`<label>نام ایستگاه<input id="name" maxlength="160" required value="${esc(chosen.station_name_fa)}"></label>`:
        `<div class="between"><h2>مشخصات ایستگاه</h2><button id="locate" type="button" class="link">${icon('location')}نمایش روی نقشه</button></div>`}
        <div class="pair">
          <label>نوع ایستگاه<select id="transit" ${locked?'disabled':''}><option value="metro">مترو</option><option value="brt" ${info.transit==='brt'?'selected':''}>BRT</option></select></label>
          <label>خط<input id="line" maxlength="100" value="${esc(info.line)}" placeholder="نام یا شماره" ${locked?'readonly':''}></label>
        </div>
        <div class="pair">
          <label>عرض جغرافیایی<input required type="number" dir="ltr" min="-90" max="90" step="any" id="lat" value="${chosen.center_lat}" ${read}></label>
          <label>طول جغرافیایی<input required type="number" dir="ltr" min="-180" max="180" step="any" id="lon" value="${chosen.center_lon}" ${read}></label>
        </div>
        <button type="submit" class="primary" id="confirm-station">${draft?'ثبت و تأیید ایستگاه':'تأیید و انتخاب مسیر'} ${icon('arrow')}</button>
      </form>
      ${draft && saved.length?'<button id="cancel">بازگشت به فهرست</button>':''}
      ${!draft && workspace?.plan?`<button id="resume">ادامهٔ برداشت قبلی · ${fa(workspace.points.length)} نقطه</button>`:''}`;
    stationPin(center(chosen),info.transit,!!draft);
    if (zoom) map.setView(center(chosen),17);
    if (!draft) {
      $('#new').onclick=()=>newStation();
      $('#locate').onclick=()=>map.setView(center(station),17);
      $('#saved').onchange=e=>run(async()=>{
        await loadStation(saved.find(s=>s.station_id===e.target.value)); stationPane(true);
      });
      $('#search').oninput=searchResults;
      $('#search').onkeydown=e=>{
        if (e.key==='Escape') $('#matches').replaceChildren();
        if (e.key==='Enter') $('#matches button')?.click();
      };
      if ($('#resume')) $('#resume').onclick=()=>pointsPane(true);
    } else {
      if ($('#cancel')) $('#cancel').onclick=()=>{draft=null;stationPane();fit();};
      for (const id of ['#lat','#lon']) $(id).onchange=()=>{
        if ($('#lat').checkValidity() && $('#lon').checkValidity()) {
          const p=L.latLng(+$('#lat').value,+$('#lon').value);
          setOrigin(p);map.panTo(p);
        }
      };
    }
    $('#transit').onchange=e=>{
      if (draft) draft.transit=e.target.value;
      stationPin(center(chosen),e.target.value,!!draft);
    };
    $('#station-form').onsubmit=e=>{
      e.preventDefault();
      run(async()=>{
        const transit=$('#transit').value, line=$('#line').value.trim();
        if (draft) {
          const name=$('#name').value.trim();
          if (!name) throw new Error('نام ایستگاه را بنویسید.');
          const existing=saved.find(s=>s.station_name_fa===name && matches(center(s),center(draft)));
          if (existing) await loadStation(existing);
          else {
            const result=await api('/api/stations','POST',{station_id:'GS_'+crypto.getRandomValues(new Uint32Array(2)).join('_'),
              station_name_fa:name,center_lat:draft.center_lat,center_lon:draft.center_lon});
            saved.push(result.station);
            await loadStation(result.station);
          }
          draft=null;
        }
        await field('/field-confirm','POST',{...identity(station),transit,line});
        await loadStation(station);
        routePane();
      });
    };
  }

  function renderDrawing() {
    sketch.clearLayers();
    const parts=drawing?.filter(part=>part.length>1) || [];
    for (const part of parts) {
      L.polyline(part,{interactive:false,color:'#006d62',weight:4}).addTo(sketch);
      for (const p of part.slice(1)) {
        L.circleMarker(p,{radius:4,weight:2,color:'#006d62',fillColor:'white',fillOpacity:1,interactive:false}).addTo(sketch);
      }
    }
    $('#draw-count').textContent=fa(parts.length)+' مسیر · '+fa(parts.reduce((n,p)=>n+p.length-1,0))+' رأس';
    $('#more-line').disabled=drawing.at(-1).length<2;
    $('#undo').disabled=drawing.length===1 && drawing[0].length<2;
  }
  function routePane() {
    selected=null;
    step(2);
    sketch.clearLayers(); pins.clearLayers();
    hint();
    const {plan,confirmed}=workspace;
    const local=station.corridors?.length || (confirmed.transit==='metro' &&
      map.distance(center(station),[35.7012551,51.4052694])<=15);
    const source=plan?.source || (local?'local':'osm');
    stationPin(center(station),confirmed.transit);
    fit();
    legend([['ورودی انتخابی','#12343d'],['حریم خط مستقیم','#66aba3',true]]);
    pane.innerHTML=heading('مسیرهای پیاده','مسافت بافر روی شبکهٔ پیاده از ورودی ایستگاه محاسبه می‌شود. دایرهٔ روی نقشه فقط راهنمای فاصلهٔ مستقیم است.',station.station_name_fa)+
      `<form id="route-form">
        <div class="stack"><h2>بافر دسترسی</h2>
          <fieldset class="radios" aria-label="بافر دسترسی">${[100,200,300].map(r=>
            `<label><input type="radio" name="radius" value="${r}" ${r===(plan?.radius_m||100)?'checked':''}><span>${fa(r)} متر</span></label>`).join('')}</fieldset>
        </div>
        <label>فاصلهٔ پیشنهادی بین نقاط (متر)<input id="interval" type="number" min="5" max="100" step="1" value="${plan?.step_m||25}" required></label>
        <label>منبع مسیر<select id="source">
          ${local?'<option value="local">شبکهٔ محلی ایستگاه</option>':''}
          <option value="osm">دریافت آنلاین از OpenStreetMap</option>
          <option value="draw">رسم دستی از محل ایستگاه</option>
          <option value="geojson">ورود فایل GeoJSON</option>
        </select></label>
        <div id="drawing" class="info" hidden>
          <p>از محل ایستگاه شروع می‌کنید. روی پیچ‌های مسیر به‌ترتیب بزنید.</p>
          <strong id="draw-count"></strong>
          <div class="actions"><button id="undo" type="button">برگشت یک گام</button><button id="more-line" type="button">مسیر دیگر</button></div>
        </div>
        <div id="network-file" class="info" hidden>
          <label>فایل مسیرها<input type="file" accept=".geojson,.json" id="geojson"></label>
          <p>${routeFile?'با خالی گذاشتن این فیلد، شبکهٔ قبلی دوباره استفاده می‌شود. ':''}فایل باید شامل LineString با رأس‌های مشترک باشد. ورودی ایستگاه را با Point روی یک رأس تعیین کنید.</p>
        </div>
        <p class="tip" id="online" hidden>فقط پیاده‌راه‌های ثبت‌شده دریافت می‌شوند. اگر مسیر متصل پیدا نشد، رسم دستی یا ورود فایل را انتخاب کنید.</p>
        <button type="submit" class="primary" id="build">ترسیم مسیر و پیشنهاد نقاط ${icon('arrow')}</button>
      </form>
      ${plan?'<button id="open-plan">نمایش مسیرهای ثبت‌شده</button>':''}
      <button id="stations" class="link">بازگشت به انتخاب ایستگاه</button>`;
    $('#source').value=source;
    const drawRadius=()=>{
      selection.eachLayer(l=>{if(l instanceof L.Circle) selection.removeLayer(l);});
      const radius=+$('#route-form').elements.radius.value;
      const circle=L.circle(center(station),{radius,color:'#318f86',fillOpacity:.055,weight:2,dashArray:'6 5',interactive:false}).addTo(selection);
      map.fitBounds(circle.getBounds(),{padding:[28,50],maxZoom:18});
    };
    for (const r of document.querySelectorAll('[name=radius]')) r.onchange=drawRadius;
    drawRadius();
    $('#source').onchange=()=>{
      const mode=$('#source').value;
      $('#drawing').hidden=mode!=='draw';
      $('#online').hidden=mode!=='osm';
      $('#network-file').hidden=mode!=='geojson';
      $('#geojson').required=mode==='geojson' && !routeFile;
      hint(mode==='draw'?'رسم مسیر فعال است. رأس بعدی را روی نقشه بزنید.':'');
      sketch.clearLayers();
      if (mode==='draw') {
        drawing ||= [[center(station)]];
        renderDrawing();
      }
    };
    $('#source').onchange();
    $('#undo').onclick=()=>{
      if (drawing.at(-1).length>1) drawing.at(-1).pop();
      else if (drawing.length>1) drawing.pop();
      renderDrawing();
    };
    $('#more-line').onclick=()=>{drawing.push([center(station)]);renderDrawing();};
    $('#stations').onclick=()=>{stationPane();fit();};
    if (plan) $('#open-plan').onclick=()=>pointsPane(true);
    $('#route-form').onsubmit=e=>{
      e.preventDefault();
      run(async()=>{
        const mode=$('#source').value;
        const body={version:workspace.version,radius_m:+e.target.elements.radius.value,
          step_m:+$('#interval').value,source:mode==='draw'?'geojson':mode};
        if (mode==='geojson') {
          const file=$('#geojson').files[0];
          if (file && file.size>8*1024*1024) throw new Error('حجم فایل باید حداکثر ۸ مگابایت باشد.');
          try { body.network=file ? JSON.parse(await file.text()) : routeFile; }
          catch {throw new Error('فایل GeoJSON معتبر نیست.');}
        } else if (mode==='draw') {
          const paths=drawing.filter(p=>p.length>1);
          if (!paths.length) throw new Error('حداقل یک رأس دیگر روی نقشه مشخص کنید.');
          body.network={type:'FeatureCollection',features:[
            {type:'Feature',properties:{},geometry:{type:'Point',coordinates:center(station).reverse()}},
            ...paths.map((p,i)=>({type:'Feature',properties:{segment_id:'HAND_'+(i+1),street_name:'مسیر '+fa(i+1)},
              geometry:{type:'LineString',coordinates:p.map(([lat,lon])=>[lon,lat])}}))]};
        }
        const result=await field('/field-routes','POST',body);
        await loadStation(station);
        if (result.version!==workspace.version) notice('آخرین طرح ذخیره‌شده نمایش داده شد.');
        pointsPane(true);
      },'در حال بررسی اتصال مسیرها به ورودی ایستگاه…');
    };
  }

  function updateDensity() {
    const step=workspace?.plan?.step_m || 25;
    const width=map.distance(map.containerPointToLatLng([0,0]),map.containerPointToLatLng([32,0]));
    $('#map').classList.toggle('dense',current===3 && width>step);
  }
  map.on('zoomend',updateDensity);
  function locationName(p) {
    if (p.street_name!==p.segment_id) return p.street_name;
    const d=p.field_route?.sample_distance_m;
    return d!=null ? fa(d)+' متر روی مسیر' : 'مسیر پیاده';
  }
  function decoratePoint(p,i) {
    const selectedHere=selected?.point_id===p.point_id;
    const style=p.accepted_images_count?'accepted':p.images_collected_count?'pending':'';
    const marker=L.marker(coords(p),{draggable:p.editable,autoPan:true,
      icon:L.divIcon({className:'',html:`<div class="sample ${style} ${selectedHere?'selected':''}">${fa(i+1)}</div>`,
      iconSize:[29,29]}), title:p.point_id,zIndexOffset:selectedHere?800:300}).addTo(pins);
    marker.bindTooltip(esc(locationName(p))+' · '+esc(p.point_id),{direction:'top'});
    marker.on('click',()=>selectPoint(p));
    marker.on('dragend',()=>run(async()=>{
      const next=marker.getLatLng();
      marker.setLatLng(coords(p));
      await movePoint(p,next.lat,next.lng,p.street_name);
    }));
  }
  function selectPoint(p,zoom=false) {
    selected=p;
    moveMode=false;
    pointsPane();
    if (zoom) map.setView(coords(p),Math.max(18,map.getZoom()));
    if (matchMedia('(max-width:900px)').matches) pane.scrollIntoView({block:'nearest'});
  }
  async function backToPoints(pid=selected?.point_id) {
    await loadStation(station);
    selected=workspace.points.find(p=>p.point_id===pid);
    pointsPane();
  }
  async function place(lat,lon) {
    const p=await field('/field-points','POST',{version:workspace.version,latitude:lat,longitude:lon});
    await backToPoints(p.point_id);
    notice('نقطه روی مسیر ثبت شد.');
  }
  async function movePoint(p,lat,lon,name) {
    const updated=await field('/field-points/'+encodeURIComponent(p.point_id),'PUT',
      {version:workspace.version,revision:p.revision,latitude:lat,longitude:lon,street_name:name});
    await backToPoints(updated.point_id);
    map.panInside(coords(updated),{padding:[50,65],animate:false});
    notice('ویرایش نقطه ذخیره شد.');
  }
  async function capture() {
    if (!selected) return;
    const point=selected;
    step(4);
    $('#photos').replaceChildren();
    pane.replaceChildren();
    try {
      await window.showCapture({point,station,backend,api,run,step,esc,fa,ask,notice,goBack:()=>backToPoints(point.point_id)});
      window.scrollTo(0,0);
    } catch(e) {
      if (!pane.childElementCount) pointsPane();
      throw e;
    }
  }
  function pointsPane(zoom=false) {
    drawing=null;moveMode=false;
    step(3);
    const {plan,points,confirmed}=workspace;
    const summary=plan.summary;
    const provider={osm_map:'API نقشهٔ OpenStreetMap',overpass:'Overpass',teatr_snapshot:'برداشت محلی تئاتر شهر',
      geojson:'مسیرهای واردشده',local:'شبکهٔ محلی'}[summary.provider] || 'شبکهٔ ایستگاه';
    const p=selected;
    updateDensity();
    const available=plan.samples;
    sketch.clearLayers(); pins.clearLayers(); selection.clearLayers();
    const paths=L.geoJSON(plan.network,{style:{color:'#00796c',weight:5,opacity:.88},interactive:false}).addTo(sketch);
    const entrances=summary.entrance_lonlat || [];
    for (const [lon,lat] of entrances) {
      L.circleMarker([lat,lon],{radius:6,weight:2,color:'white',fillColor:'#122d36',fillOpacity:1,interactive:false}).addTo(sketch);
    }
    if (!entrances.length) stationPin(center(station),confirmed.transit);
    for (const sample of available) {
      const marker=L.circleMarker(coords(sample),{radius:6,weight:2,color:'#ad500b',fillColor:'#ffdf97',
        fillOpacity:1,bubblingMouseEvents:false}).addTo(sketch);
      marker.bindTooltip('پیشنهاد در فاصلهٔ '+fa(sample.distance_m)+' متر');
      marker.on('click',()=>run(()=>handleClick(L.latLng(coords(sample)))));
    }
    points.forEach(decoratePoint);
    if (zoom && paths.getBounds().isValid()) fit();
    hint('برای ثبت نقطه روی خط سبز یا نشان زرد بزنید.');
    legend([['مسیر متصل','#00796c',true],['ورودی','#122d36'],['پیشنهاد','#e99b2a'],['ثبت‌شده','#006d62'],['تأییدشده','#165c97']]);
    const status=p=>p.accepted_images_count?'تأییدشده':p.images_collected_count?'در انتظار بازبینی':'بدون تصویر';
    const info=p?`<div class="info" id="editor">
      <div class="between"><strong>نقطهٔ ${fa(points.indexOf(p)+1)}</strong><bdi>${esc(p.point_id)}</bdi></div>
      <p>${esc(locationName(p))} · ${status(p)}${p.street_name!==p.segment_id && p.field_route?.sample_distance_m!=null?' · '+fa(p.field_route.sample_distance_m)+' متر روی مسیر':''}</p>
      ${p.field_route?.radius_m && p.field_route.plan_id!==workspace.version?
        `<small>در طرح قبلی با بافر ${fa(p.field_route.radius_m)} متر ثبت شده است.</small>`:''}
      <button class="primary" id="capture">${icon('camera')}${p.accepted_images_count?'مشاهدهٔ ارزیابی':p.images_collected_count?'ادامهٔ بازبینی':'دریافت تصاویر چهار جهت'}</button>
      ${p.editable?`<div class="actions"><button id="move">جابه‌جایی</button><button id="remove" class="danger">حذف نقطه</button></div>
      <details><summary>ویرایش نام و مختصات</summary>
      <form id="edit"><label>نام مسیر یا نقطه<input id="street" required maxlength="120" value="${esc(p.street_name)}"></label>
      <div class="pair"><label>عرض<input dir="ltr" type="number" step="any" required id="edit-lat" value="${p.latitude}"></label>
      <label>طول<input dir="ltr" type="number" step="any" required id="edit-lon" value="${p.longitude}"></label></div>
      <button type="submit">ذخیرهٔ ویرایش</button></form></details>`:
      '<small>موقعیت نقطهٔ دارای مشاهده یا متعلق به مسیر ثابت، قفل است.</small>'}
    </div>`:'';
    pane.innerHTML=heading('نقاط برداشت',`بافر ${fa(plan.radius_m)} متر · ${fa(summary.reachable_m)} متر مسیر متصل · گام ${fa(plan.step_m)} متر`,station.station_name_fa)+info+
      `<div class="between"><h2>${fa(points.length)} نقطهٔ ثبت‌شده</h2><button class="link" id="change-route">تغییر بافر و مسیر</button></div>
      ${available.length?`<button id="bulk" class="${p?'':'primary'}">${icon('plus')}ثبت ${fa(available.length)} نقطهٔ پیشنهادی</button>`:''}
      ${points.length?`<div id="points">${points.map((item,i)=>`<button data-index="${i}" class="${p===item?'active':''}"><span>${fa(i+1)} · ${esc(locationName(item))}</span><small>${status(item)}</small></button>`).join('')}</div>`:''}
      ${!available.length && !points.length?'<p class="tip">مسیر متصل از گام نمونه‌گیری کوتاه‌تر است یا جای تازه‌ای برای نمونه ندارد. روی خط بزنید یا با گام کوتاه‌تر دوباره تلاش کنید.</p>':''}
      <p>با کشیدن نشانگر، نقطه را روی مسیر جابه‌جا کنید. حداقل فاصلهٔ دو نقطه ۵ متر است.</p>
      ${summary.approximate_entrance?`<p class="tip">ورودی تقریبی است و ${fa(summary.snap_m)} متر با مرکز فاصله دارد. اتصال را در محل بررسی کنید.</p>`:''}
      <details><summary>جزئیات شبکه و خروجی</summary>
        <p>این مدل برای بازبینی میدانی است. ${fa(summary.entrances)} ورودی و ${fa(summary.disconnected)} قطعهٔ جدا از شبکه شناسایی شد.</p>
        <p>منبع · ${esc(provider)}</p><p dir="auto">${esc(summary.attribution)}</p>
        <div class="actions"><button class="link" id="download">فایل مسیرها</button><a class="link" href="${apiBase()}/export?format=geojson">فایل نقاط</a></div>
      </details>`;
    $('#change-route').onclick=routePane;
    $('#download').onclick=()=>{
      const a=document.createElement('a');
      a.href=URL.createObjectURL(new Blob([JSON.stringify(plan.network)],{type:'application/geo+json'}));
      a.download=station.station_id+'-'+plan.radius_m+'m.geojson';
      a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),1000);
    };
    if ($('#points')) $('#points').onclick=e=>{
      const button=e.target.closest('button');
      if (button) selectPoint(points[+button.dataset.index],true);
    };
    if ($('#bulk')) $('#bulk').onclick=()=>run(async()=>{
      const result=await field('/field-samples','POST',{version:workspace.version});
      await backToPoints(p?.point_id || result.added[0]);
      notice(fa(result.added.length)+' نقطهٔ جدید ثبت شد.');
    });
    if (!p) return;
    $('#capture').onclick=()=>run(capture);
    if (!p.editable) return;
    $('#move').onclick=()=>{
      moveMode=!moveMode;
      $('#move').textContent=moveMode?'لغو جابه‌جایی':'جابه‌جایی';
      hint(moveMode?'موقعیت تازه را روی مسیر انتخاب کنید.':'برای ثبت نقطه روی خط سبز یا نشان زرد بزنید.');
      if (moveMode) $('#map-panel').scrollIntoView({block:'nearest'});
    };
    $('#remove').onclick=async()=>{
      if (!await ask('حذف نقطهٔ '+fa(points.indexOf(p)+1)+'؟','ثبت گروهی این نقطه را برنمی‌گرداند. برای افزودن دوباره، روی مسیر بزنید.')) return;
      run(async()=>{
        await field('/field-points/'+encodeURIComponent(p.point_id)+'?revision='+p.revision,'DELETE');
        await backToPoints(null);
        notice('نقطه حذف شد.');
      });
    };
    $('#edit').onsubmit=e=>{
      e.preventDefault();
      run(()=>movePoint(p,+$('#edit-lat').value,+$('#edit-lon').value,$('#street').value.trim()));
    };
  }

  async function handleClick(location) {
    const {lat,lng}=location;
    if (current===1 && draft) setOrigin(location);
    else if (current===2 && $('#source').value==='draw') {
      if (map.distance(drawing.at(-1).at(-1),location)<.5) return;
      drawing.at(-1).push([+lat.toFixed(7),+lng.toFixed(7)]);
      renderDrawing();
    } else if (current===3) {
      if (moveMode && selected) await movePoint(selected,lat,lng,selected.street_name);
      else await place(lat,lng);
    }
  }
  map.on('click', e=>run(()=>handleClick(e.latlng)));
  run(async()=>{
    const params=new URLSearchParams(location.search);
    const [list,transit,settings]=await Promise.all([api('/api/stations'),api('/api/transit/stations'),api('/api/settings/status')]);
    stops=transit;
    backend=settings.ai_backend;
    saved=list.stations;
    transitLayers();
    if (!saved.length) return newStation();
    await loadStation(saved.find(s=>s.station_id===params.get('station'))||saved[0]);
    if (station.station_id===params.get('station') && params.has('point') && workspace.plan) {
      selected=workspace.points.find(p=>p.point_id===params.get('point'));
      if (selected) {
        pointsPane(true);
        return capture();
      }
    }
    stationPane();
  });
})();
