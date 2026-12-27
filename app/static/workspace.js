// Shared station workspace. Run analyses on the selected files only.
let networkMap, networkDraft, issueRows = [];
const normalizeQuery = s => s.trim().toLowerCase().replace(/[يى]/g,'ی').replace(/ك/g,'ک')
  .replace(/[۰-۹]/g,c=>'۰۱۲۳۴۵۶۷۸۹'.indexOf(c)).replace(/[٠-٩]/g,c=>'٠١٢٣٤٥٦٧٨٩'.indexOf(c));
const decimal = value => value == null ? '—' : value.toLocaleString('fa-IR',{maximumFractionDigits:3});
const pendingImages = () => state.images.filter(i=>i.review_status==='PENDING_REVIEW');
const analyses = new Map();
function clearNetwork() {
  networkMap?.remove();
  networkMap = null;
  $('#network-output').hidden = true;
}
function resetResearch(){
  networkDraft=null;
  analyses.clear();
  clearNetwork();
  for (const el of document.querySelectorAll('#lab input,#photo-query,#photo-split')) el.value='';
  $('#network-form').reset();
  for (const id of ['network-error','repeat-output','green-output','issues-output','human-progress']) $('#'+id).replaceChildren();
  issueRows=[];
  $('#issues-download').disabled=true;
}

function refreshResearch(){
  $('#backend-status').textContent = state.settings.ai_backend==='disabled' ? 'در Colab' : state.settings.ai_backend;
  const n=pendingImages().length;
  $('#review-next').textContent=`شروع بازبینی (${fa(n)})`;
  $('#review-next').disabled=!n;
  $('#review-log').disabled=!state.images.length;
  $('#main-bundle').disabled=!state.images.some(i=>i.review_status==='ACCEPTED' && i.dataset_split==='main');
  $('#review-log').title='دریافت فایل GeoJSON برای همهٔ عکس‌ها';
  $('#review-log').textContent='گزارش بازبینی · '+fa(state.images.filter(i=>i.sidewalk_absence_confirmed).length)+' مورد نبود پیاده‌رو';
  clearNetwork();
  analyses.clear();
  $('#repeat-output').replaceChildren();
  $('#green-output').replaceChildren();
  renderIssues();
}

function renderInspectorStart(){
  const empty=!state.points.length;
  const n=pendingImages().length;
  $('#point-inspector').innerHTML=`<div class="start-guide">
    <h2>${empty?'ثبت اولین نمونه':'ادامهٔ برداشت'}</h2>
    <p>${empty?'قبل از شروع، مرکز ایستگاه و محدودهٔ مطالعه را بررسی کنید.':'یک نقطه را از نقشه یا جدول انتخاب کنید تا عکس‌ها و جهت‌ها را ببینید.'}</p>
    <ol>
      <li><b>جانمایی روی نقشه</b><p>محل مشاهده را روی مسیر عابر مشخص کنید.</p></li>
      <li><b>انتخاب جهت پیاده‌رو</b><p>از بین چهار پیش‌نمایش، بهترین دید را برای سه نمای پیوسته انتخاب کنید.</p></li>
      <li><b>بازبینی و امتیازدهی</b><p>هر عکس را بررسی و برای همهٔ نماهای نقطه یک گروه انتخاب کنید.</p></li>
    </ol>
    <button class="primary" id="guide-action">${n?'بازبینی '+fa(n)+' عکس':'افزودن نقطه روی نقشه'}</button>
    <button class="quiet" data-tab="network">بررسی شبکهٔ پیاده</button>
  </div>`;
  $('#guide-action').onclick=()=>{
    if(n) return reviewNext();
    switchTab('collection');
    if(!state.addPointMode) $('#toggle-add-point').click();
    $('#map').scrollIntoView({block:'center'});
  };
}

function reviewNext(skip){
  const index=state.images.findIndex(i=>i.image_id===skip);
  const img=[...state.images.slice(index+1),...state.images.slice(0,Math.max(0,index))]
    .find(i=>i.review_status==='PENDING_REVIEW');
  if(img) openReview(img.image_id);
}
$('#photo-query').oninput=renderImages;
$('#photo-split').onchange=renderImages;
$('#review-next').onclick=()=>reviewNext();
$('#metrics').onclick=e=>{
  const action=e.target.closest('[data-stat]')?.dataset.stat;
  if (!action) return;
  if (action==='accepted') return switchTab('images');
  if (action==='pending' && pendingImages().length) return reviewNext();
  if (!state.points.length) {
    $('#map').scrollIntoView({block:'center'});
    return;
  }
  $('#search').value='';
  $('#status-filter').value=({ready:'READY',pending:'PENDING_REVIEW'})[action] || '';
  state.pointPage=1;
  renderPoints();
  $('.table-panel').scrollIntoView({block:'start'});
};
$('#review-log').onclick=()=>{
  const points=new Map(state.points.map(p=>[p.point_id,p]));
  const features=state.images.map(image=>{
    const p=points.get(image.point_id);
    const {image_id,point_id,station_id,review_status,dataset_split,azimuth_heading,panorama_id}=image;
    return {type:'Feature',geometry:p?{type:'Point',coordinates:[p.longitude,p.latitude]}:null,
      properties:{image_id,point_id,station_id,review_status,dataset_split,azimuth_heading,panorama_id,
        location:'sample_point',absence_confirmed:!!image.sidewalk_absence_confirmed,
        rejection_reason:image.review?.rejection_reason,notes:image.review?.notes}};
  });
  downloadJson(state.stationId+'-review.geojson',{type:'FeatureCollection',features});
};

const issuePatterns = [
  ['خرابی سطح',/ناهموار|شکستگ|ترک[ ‌خ]|چاله|خراب|فرسود/],
  ['مانع عبور',/سد معبر|انسداد|مسدود|مانع|موانع|اشغال/],
  ['پارک وسیلهٔ نقلیه',/پارک|توقف (?:خودرو|موتور)/],
  ['محدودیت عرض',/باریک|کم[ ‌]?عرض|کاهش عرض|عرض.{0,20}(کم|محدود|کاهش)/],
  ['کمبود پوشش گیاهی',/(سبزینگی|گیاه|درخت).{0,25}(اندک|ندارد|محدود|کم|نیست)|کمبود (درخت|پوشش)|فاقد پوشش/],
  ['گسست مسیر',/گسست|ناپیوست|قطع مسیر|اختلاف سطح/],
  ['گذرگاه و رمپ',/گذرگاه|گذر عابر|خط[ ‌]?کشی|رمپ|عبور عرضی/]
];
function renderIssues(){
  issueRows=[];
  for(const [size,report] of Object.entries(state.pointTextReports)){
    for(const [point_id,p] of Object.entries({...report.partial_points,...report.points})){
      for(const [level,entry] of Object.entries(p.texts)){
        if(!Object.hasOwn(promptNames,level) || !entry) continue;
        const text=entry.description_fa || [entry.physical_fa,entry.visual_fa].join(' ');
        for(const sentence of text.split(/[.؟!\n؛]+/)){
          for(const [label,pattern] of issuePatterns){
            if(!pattern.test(normalizeQuery(sentence))) continue;
            const coords=[p.longitude,p.latitude];
            const valid=coords.every(Number.isFinite) && Math.abs(coords[0])<=180 && Math.abs(coords[1])<=90;
            issueRows.push({type:'Feature',geometry:valid?{type:'Point',coordinates:coords}:null,
              properties:{station_id:state.stationId,point_id,model:size,level,label,sentence:sentence.trim(),
                evidence:entry.evidence_image_ids,manifest:report.run?.manifest_sha256,needs_review:true}});
          }
        }
      }
    }
  }
  $('#issues-download').disabled=!issueRows.length;
  const target=$('#issues-output');
  target.replaceChildren();
  if(!Object.keys(state.pointTextReports).length) return;
  const header=document.createElement('p');
  header.textContent=fa(issueRows.length)+' اشارهٔ نیازمند بررسی · '+fa(issueRows.filter(i=>!i.geometry).length)+' مورد بدون مختصات در فایل';
  target.append(header);
  if(issueRows.length) appendTable(target,['نقطه','مدل','پرامپت','موضوع','عبارت'],issueRows.map(({properties:p})=>
    [p.point_id,p.model,promptNames[p.level],p.label,p.sentence]));
}
$('#issues-download').onclick=()=>downloadJson(state.stationId+'-mentions.geojson',{type:'FeatureCollection',features:issueRows});

function appendTable(target,heads,rows){
  const div=document.createElement('div');
  div.className='table-wrap research-table';
  div.innerHTML=`<table><thead><tr>${heads.map(h=>'<th>'+esc(h)+'</th>').join('')}</tr></thead>
    <tbody>${rows.map(row=>'<tr>'+row.map(item=>'<td>'+esc(item)+'</td>').join('')+'</tr>').join('')}</tbody></table>`;
  target.append(div);
}
async function readJson(file){
  if(!file) throw Error('ابتدا فایل را انتخاب کنید.');
  try {return JSON.parse((await file.text()).replace(/^\uFEFF/,''));}
  catch {throw Error('خواندن JSON ممکن نیست. ساختار فایل را کنترل کنید.');}
}
async function analyze(endpoint,target,build,render){
  const token=Symbol();
  analyses.set(endpoint,token);
  target.textContent='در حال بررسی…';
  const url=`/api/stations/${encodeURIComponent(state.stationId)}/${endpoint}`;
  try {
    const data=await build();
    if(analyses.get(endpoint)!==token) return;
    const report=await post(url,data);
    if(analyses.get(endpoint)!==token) return;
    target.replaceChildren();
    render(report);
  }catch(e){
    if(analyses.get(endpoint)===token) target.textContent=e.message;
  }
}
function addDownload(target,report,suffix){
  const btn=document.createElement('button');
  btn.className='secondary';
  btn.textContent='دریافت گزارش کامل (JSON)';
  btn.onclick=()=>downloadJson(state.stationId+'-'+suffix+'.json',report);
  target.append(btn);
}
$('#repeat-input').onchange=e=>{
  const files=[...e.target.files], output=$('#repeat-output');
  e.target.value='';
  analyze('repeatability',output,async()=>{
    if(files.length<2 || files.length>3) throw Error('دو یا سه فایل را با هم انتخاب کنید.');
    return {runs:await Promise.all(files.map(readJson))};
  },report=>{
    const selector=$('#gis-indicator').cloneNode(true);
    selector.removeAttribute('id');
    selector.setAttribute('aria-label','شاخص تکرارپذیری');
    output.append(selector);
    const table=document.createElement('div');
    output.append(table);
    selector.onchange=()=>{
      table.replaceChildren();
      const rows=report.results.filter(r=>r.indicator===selector.value);
      appendTable(table,['مدل','سطح','مشترک از کل','توافق کامل','میانگین MAE جفت‌ها'],rows.map(r=>[
        modelSize(r.model),promptNames[r.level],fa(r.common)+' از '+fa(report.images),r.common?decimal(100*r.exact/r.common)+'٪':'—',
        r.common?decimal(r.pairs.reduce((sum,p)=>sum+p.mae,0)/r.pairs.length):'—']));
    };
    selector.onchange();
    addDownload(output,report,'repeatability');
  });
};
$('#green-form').oninput=()=>{
  analyses.delete('greenery');
  $('#green-output').replaceChildren();
};
$('#green-form').onsubmit=e=>{
  e.preventDefault();
  const target=$('#green-output');
  analyze('greenery',target,async()=>{
    const [pilot,segmentation]=await Promise.all([$('#green-pilot'),$('#green-file')].map(el=>readJson(el.files[0])));
    return {pilot,segmentation};
  },report=>{
    target.textContent=fa(report.common_image_ids.length)+' عکس مشترک در شش حالت. برای همبستگی حداقل پنج عکس و تغییر در هر دو متغیر لازم است.';
    appendTable(target,['مدل','پرامپت','اسپیرمن'],report.results.map(r=>[modelSize(r.model),promptNames[r.level],decimal(r.rho)]));
    addDownload(target,report,'greenery');
  });
};

$('#main-bundle').onclick=e=>busy(e.currentTarget,()=>downloadScoringBundle('main'));
$('#network-template').onclick=()=>downloadJson(state.stationId+'-network.geojson',
  {type:'FeatureCollection',station_id:state.stationId,features:[]});
$('#network-form').oninput=e=>{
  if(e.target.id==='network-input') networkDraft=null;
  analyses.delete('network-preview');
  clearNetwork();
  $('#network-error').replaceChildren();
};
$('#network-form').onsubmit=e=>{
  e.preventDefault();
  calculateNetwork();
};
function calculateNetwork(edited){
  clearNetwork();
  analyze('network-preview',$('#network-error'),async()=>{
    const scoreFile=$('#network-scores').files[0];
    return {network:edited || networkDraft || await readJson($('#network-input').files[0]),step:Number($('#network-step').value),
      model:$('#network-model').value,level:$('#network-level').value,split:$('#network-split').value,scores:scoreFile?await readJson(scoreFile):null};
  },result=>{
    const {network,samples,summary:s}=result;
    networkDraft=network;
    $('#network-output').hidden=false;
    $('#network-download').disabled=false;
    $('#network-download').onclick=()=>downloadJson(state.stationId+'-network.geojson',network);
    $('#samples-download').onclick=()=>downloadJson(state.stationId+'-samples.geojson',samples);
    $('#network-summary').innerHTML=`<p>${fa(s.entrances)} ورودی · ${fa(s.segments)} قطعه · ${fa(s.disconnected)} جداافتاده · ${fa(samples.features.length)} نمونهٔ پیشنهادی</p>
      <p>طول متصل ${decimal(s.connected_m)} از ${decimal(s.length_m)} متر</p>`;
    appendTable($('#network-summary'),['فاصله تا ورودی','طول قابل دسترس'],Object.entries(s.accessible_length_m).map(([d,l])=>[fa(d)+' متر',decimal(l)+' متر']));
    if(network.scoring) $('#network-summary').insertAdjacentHTML('beforeend',`<p>کیفیت وزنی ${network.scoring.dataset_split==='main'?'مطالعهٔ اصلی':'پایلوت'} ${decimal(s.weighted_quality)} · پوشش امتیاز در شبکهٔ متصل ${decimal(100*s.coverage)}٪</p>`);
    networkMap=L.map('network-map',{preferCanvas:true});
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'© OpenStreetMap contributors'}).addTo(networkMap);
    const layer=L.geoJSON(network,{
      style:f=>segmentStyle(f.properties),
      pointToLayer:(_,p)=>L.circleMarker(p,{radius:8,color:'#fff',fillColor:'#f59e0b',fillOpacity:1}),
      onEachFeature:({properties:p},l)=>l.bindPopup(p.entrance_id?esc(p.entrance_id):
        `${esc(p.segment_id)} · ${decimal(p.length_m)} متر<br>نزدیک‌ترین ورودی ${esc(p.entrance || '—')} · ${decimal(p.distance_m)} متر<br>کیفیت ${decimal(p.quality)}`)
    }).addTo(networkMap);
    L.geoJSON(samples,{pointToLayer:({properties:p},pt)=>L.circleMarker(pt,{radius:4,color:'#fff',weight:1,fillColor:'#2563eb',fillOpacity:1})
      .bindPopup(`${esc(p.segment_id)} · ${decimal(p.distance_m)} متر تا ورودی ${esc(p.entrance)}`)}).addTo(networkMap);
    networkMap.fitBounds(layer.getBounds(),{padding:[20,20],maxZoom:19});
    $('#network-legend').textContent=network.scoring
      ? 'سبز کیفیت بالا، نارنجی متوسط و قرمز پایین است. خاکستری امتیاز ندارد. مسیر جداافتاده خط‌چین است. نقاط آبی پیشنهاد نمونه‌برداری‌اند.'
      : 'سبز مسیر متصل و قرمز خط‌چین مسیر جداافتاده است. نقاط آبی پیشنهاد نمونه‌برداری‌اند. روی عارضه بزنید تا شناسه و فاصله را ببینید.';
    setupAssignments(network,layer,!!edited);
    $('#network-output').scrollIntoView({block:'nearest'});
  });
};

function segmentStyle(p){
  const palette={LOW_QUALITY:'#f43f5e',MODERATE_QUALITY:'#f59e0b',HIGH_QUALITY:'#059669'};
  const color=networkDraft?.scoring ? (palette[p.quality_class]||'#94a3b8') : (p.connected?'#059669':'#f43f5e');
  return {color,weight:5,dashArray:p.connected?null:'5 6'};
}
function setupAssignments(network,layer,edited){
  const photos=state.images.filter(i=>i.review_status==='ACCEPTED');
  const box=$('#assignments');
  box.hidden=!photos.length;
  box.open=edited;
  if (!photos.length) return;
  const segments=network.features.filter(f=>f.geometry.type==='LineString').map(f=>f.properties);
  const assignments=new Map(segments.flatMap(s=>s.image_ids.map(id=>[id,s.segment_id])));
  const picker=$('#assign-photo'), segment=$('#assign-segment'), info=$('#assignment-info');
  const previous=picker.value;
  picker.replaceChildren(...photos.map(i=>new Option(`${i.point_id} · ${fa(i.azimuth_heading)}° · ${i.dataset_split}`,i.image_id)));
  if(edited && previous) picker.value=previous;
  segment.replaceChildren(new Option('نامشخص',''),...segments.map(s=>new Option(s.segment_id+' '+(s.street_name||''),s.segment_id)));
  let dirty=false;
  function highlight(){
    layer.eachLayer(l=>{
      const p=l.feature.properties;
      if(p.segment_id) l.setStyle(p.segment_id===segment.value ? {color:'#f59e0b',weight:8}
        : segmentStyle(p));
    });
    info.textContent=fa(assignments.size)+' از '+fa(photos.length)+' عکس تعیین قطعه شده است.'+
      (dirty?' برای به‌روزرسانی امتیازها و دریافت فایل شبکه، محاسبهٔ دوباره را بزنید.':' برای حفظ انتساب‌ها فایل شبکه را دریافت کنید.');
  }
  function preview(){
    const photo=photos[picker.selectedIndex];
    if(!photo) return;
    $('#assign-preview').src=photo.file_url;
    segment.value=assignments.get(photo.image_id)||'';
    highlight();
  }
  picker.onchange=preview;
  segment.onchange=()=>{
    dirty=true;
    const old=segments.find(s=>s.segment_id===assignments.get(picker.value));
    if(old) old.image_ids=old.image_ids.filter(id=>id!==picker.value);
    if(segment.value) {
      assignments.set(picker.value,segment.value);
      segments.find(s=>s.segment_id===segment.value).image_ids.push(picker.value);
    } else assignments.delete(picker.value);
    $('#network-download').disabled=true;
    highlight();
  };
  $('#assign-next').onclick=()=>{
    picker.selectedIndex=(picker.selectedIndex+1)%photos.length;
    preview();
  };
  $('#assign-apply').onclick=()=>{
    calculateNetwork(network);
  };
  box.ontoggle=()=>{if(box.open) preview();};
  if(edited) preview();
}
