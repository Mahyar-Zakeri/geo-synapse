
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

'use strict';
const $ = s => document.querySelector(s);
const params = new URLSearchParams(location.search);
const pinned = params.has('cohort_id');
const requested = params.get('station');
const cohort = params.get('cohort_id');
const cohortQuery = pinned ? '?cohort_id='+encodeURIComponent(cohort) : '';
let images=[];
let submitting=false;
let loadSequence=0;
function notice(message,error=false){const el=$('#notice');el.textContent=message;el.hidden=false;el.classList.toggle('error',error);}
async function api(path,options={}){const r=await fetch(path,options);const d=await r.json();if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'ورودی فرم معتبر نیست.');return d;}
function showImage(){
  const image=images.find(i=>i.image_id===$('#survey-image').value);
  $('#scene').hidden=!image;
  $('#scene-empty').hidden=!!image;
  $('#submit-survey').disabled=!image || submitting;
  if(image) $('#scene').src=image.file_url;
  else $('#scene').removeAttribute('src');
}
function clearRatings(){
  $('#survey-form').querySelectorAll('[data-index] input, [data-index] select, [name=overall_quality], textarea')
    .forEach(el=>el.value='');
}
async function loadImages(){
  const id=++loadSequence;
  const station=$('#station').value;
  const select=$('#survey-image');
  images=[];
  select.replaceChildren();
  showImage();
  clearRatings();
  if(pinned && (!station || station!==requested || !cohort ||
      params.getAll('cohort_id').length!==1 || params.getAll('station').length!==1)) {
    throw new Error('پیوند مجموعهٔ ثابت معتبر نیست یا ایستگاه در دسترس نیست. پیوند را با پژوهشگر بررسی کنید.');
  }
  if(!station) return;
  const data=await api('/api/stations/'+encodeURIComponent(station)+'/survey-images'+cohortQuery);
  if(id!==loadSequence) return;
  images=data.images;
  for(const image of images) select.add(new Option(`${image.point_id} · جهت ${image.azimuth_heading} درجه`,image.image_id));
  showImage();
}
$('#station').addEventListener('change',()=>loadImages().catch(e=>notice(e.message,true)));
$('#survey-image').addEventListener('change',()=>{clearRatings();showImage();});
$('#survey-form').addEventListener('submit',async e=>{
  e.preventDefault();
  if(submitting || !$('#survey-image').value) return;
  const form=e.target;
  submitting=true;
  $('#station').disabled=true;
  $('#survey-image').disabled=true;
  showImage();
  try{
    const values=Object.fromEntries(new FormData(form));
    const data={image_id:$('#survey-image').value,evaluator_type:values.evaluator_type,evaluator_id:values.evaluator_id,consent:form.elements.consent.checked,overall_quality:values.overall_quality==='null'?null:Number(values.overall_quality),visual_evidence_summary:values.visual_evidence_summary};
    document.querySelectorAll('[data-index]').forEach(el=>{const key=el.dataset.index;const score=values[key+'_score'];data[key]={score:score==='null'?null:Number(score),is_judgeable:score!=='null',reason:values[key+'_reason']};});
    await api('/api/evaluations/submit'+cohortQuery,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
    notice('ارزیابی شما ثبت شد. برای تصویر بعدی از همان کد ناشناس استفاده کنید.');
    // Retain the rater's anonymous code, group and consent; clear image-specific answers.
    clearRatings();
    const index=$('#survey-image').selectedIndex;
    if(index+1<images.length){$('#survey-image').selectedIndex=index+1;showImage();}
    window.scrollTo({top:0,behavior:'smooth'});
  }catch(error){notice(error.message,true);}finally{
    submitting=false;
    $('#station').disabled=pinned;
    $('#survey-image').disabled=false;
    showImage();
  }
});
(async()=>{
  initTheme();
  $('#station').disabled=pinned;
  showImage();
  try {
    const data=await api('/api/stations');
    for(const station of data.stations.filter(s=>!s.archived && (!pinned || s.station_id===requested))) {
      $('#station').add(new Option(station.station_name_fa,station.station_id));
    }
    if(requested && [...$('#station').options].some(option=>option.value===requested)) $('#station').value=requested;
    await loadImages();
  } catch(error) {notice(error.message,true);}
})();
