const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let config = {}, photo = '', current, busy = false, submissionKey, poll, activeTab;
async function api(path, body, headers={}) {
  const res = await fetch('/browser-api/'+path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Inspection-Request':'1',...headers},body:JSON.stringify(body)});
  if (res.status===401) { location.replace('/'); throw Error('登录已过期。'); }
  const data = await res.json();
  if (!res.ok) throw Error(data.error || '请求失败');
  return data;
}
async function task(fn, progress='') {
  if (busy) return;
  busy=true; document.querySelector('main').inert=true; $('message').textContent=progress;
  try {await fn(); $('message').textContent='';}
  catch (err) {$('message').textContent=err.message;}
  finally {busy=false;document.querySelector('main').inert=false;}
}
function tab(id) {
  activeTab=id;clearTimeout(poll);
  for(const name of ['inspect','orders','qa']) $(name).hidden=name!==id;
  document.querySelectorAll('[data-tab]').forEach(b=>b.classList.toggle('active',b.dataset.tab===id));
}
function refs(rows) {
  return rows?.length ? '<details><summary>依据条款 · '+rows.length+'</summary>'+rows.map(r=>'<p><b>'+esc(r.file)+' '+esc(r.ref)+'</b><br>'+esc(r.text)+'</p>').join('')+'</details>' : '';
}
function preview(src) {
  const img=new Image();img.alt='巡查现场照片';img.src=src;$('preview').replaceChildren(img);
}
function watchOrder(id, delay=4000) {
  const watching=()=>activeTab==='inspect' && current?.id===id && !photo;
  poll=setTimeout(async()=>{
    if(!watching()) return;
    try {
      const state=await api('orders/'+id+'/status');
      if(!watching()) return;
      if(state.state==='done' && !busy) {await task(()=>openOrder(id));return;}
      $('result').textContent='记录 '+id+' · '+stateName(state.state);
      if(state.state!=='failed') watchOrder(id);
    } catch(error) {
      if(watching()) {$('message').textContent=error.message;watchOrder(id,Math.min(30000,delay*2));}
    }
  },delay+Math.random()*500);
}
async function openOrder(id) {
  current=await api('orders/'+id); photo='';$('run').disabled=true;tab('inspect');const photoUrl='/browser-api/orders/'+id+'/photo';
  if($('preview').firstElementChild?.getAttribute('src')!==photoUrl) preview(photoUrl);
  if(current.state!=='done'){
    $('result').textContent='记录 '+id+' · '+stateName(current.state);
    if(current.state!=='failed') watchOrder(id);
    return;
  }
  const o=current, editable=config.officer && o.status==='待确认';
  if(!config.officer && o.status==='待确认'){
    $('result').innerHTML='<b>等待安全员复核</b><p>记录 '+esc(o.id)+'</p><p>复核后可在我的上报中查看正式结论。</p>';
    return;
  }
  const cards=(o.items||[]).map((i,n)=>'<fieldset><legend>'+esc(i.code)+' · '+esc(i.name)+'</legend><b>'+esc(i.position)+'</b><p>'+esc(i.evidence)+'</p><p>'+esc(i.level)+'隐患 · '+esc(i.hours)+' 小时 · '+esc(i.scenes.join('、')||'一般场景')+'</p><p>'+esc(i.action)+'</p>'+refs(i.sources)+(editable?
    '<label>'+ (i.uncertain?'<strong class="tag">待人工确认</strong> ':'现场确认 ')+'<select id="decision'+n+'"><option value="">请选择</option><option>保留</option><option>排除</option></select></label><details><summary>核定场景</summary>'+config.scenes.map(s=>'<label class="scene"><input type="checkbox" name="scene'+n+'" value="'+esc(s)+'" '+(i.scenes.includes(s)?'checked':'')+'>'+esc(s)+'</label>').join('')+'</details>':'')+'</fieldset>').join('');
  $('result').innerHTML='<b>'+esc(o.status)+'</b><p>记录 '+esc(o.id)+'</p>'+
    (o.owner?'<p>'+esc(o.owner)+' · '+esc(o.deadline?'截止 '+new Date(o.deadline).toLocaleString():'下发后 '+o.hours+' 小时内整改')+'</p>':'')+cards+
    (config.officer?'<details><summary>审核过程 · '+esc(o.calls)+' 次模型调用 · '+esc(o.seconds)+' 秒</summary>'+o.history.map(h=>'<p><b>'+esc(h.stage)+'</b> '+esc(h.reason||'')+'</p>'+(h.items||[]).map(i=>'<p>'+esc([i.code,i.position,i.evidence,...i.scenes].join(' · '))+'</p>').join('')).join('')+'</details>':'')+
    (editable?((o.items.length?'':'<p>AI 未发现隐患，请对照照片复核。</p>')+'<section id="additions"></section><button id="add-finding">补录漏检隐患</button> <button class="primary" id="confirm">确认复核结果并处理</button>'):'');
  if(editable) $('add-finding').onclick=()=>{
    const box=document.createElement('fieldset');
    box.className='addition';
    box.innerHTML='<legend>人工补录</legend><label>隐患类型<select class="code">'+Object.entries(config.types).map(([k,v])=>'<option value="'+esc(k)+'">'+esc(k+' '+v)+'</option>').join('')+'</select></label> <label>照片中的位置<input class="position" maxlength="512"></label><label>可见证据<textarea class="evidence" maxlength="512"></textarea></label><details><summary>核定场景</summary>'+config.scenes.map(x=>'<label><input type="checkbox" value="'+esc(x)+'">'+esc(x)+'</label>').join('')+'</details><button type="button">移除此条</button>';
    box.querySelector('button').onclick=()=>box.remove();$('additions').append(box);
  };
  if(o.audit?.length){
    const log=document.createElement('details'), title=document.createElement('summary');
    title.textContent='人工处理记录';log.append(title);
    for(const a of o.audit){const row=document.createElement('p');row.textContent=[new Date(a.at*1000).toLocaleString(),a.actor,({confirmed:'确认',rectified:'提交整改',verified:'复核通过',returned:'退回'})[a.event],a.details?.note].filter(Boolean).join(' · ');log.append(row);}
    $('result').append(log);
  }
  if(o.revision){
    const link=document.createElement('a');link.href='/browser-api/orders/'+id+'/proof/'+o.revision;
    link.textContent='查看第 '+o.revision+' 次整改照片';link.target='_blank';link.rel='noopener';$('result').append(link);
    for(const note of [o.rectification_note,o.verification_note].filter(Boolean)){const p=document.createElement('p');p.textContent=note;$('result').append(p);}
  }
  if(o.status==='待整改' || (o.status==='待复核' && config.officer)) addFollowup(o);
  if(editable) $('confirm').onclick=()=>task(async()=>{
    const decisions=o.items.map((i,n)=>({result:$('decision'+n).value,scenes:Array.from(document.querySelectorAll('[name="scene'+n+'"]:checked'),el=>el.value)}));
    if(decisions.some(d=>!d.result)) throw Error('请逐项选择保留或排除。');
    const additions=Array.from(document.querySelectorAll('#additions .addition'),box=>({
      code:box.querySelector('.code').value,position:box.querySelector('.position').value.trim(),
      evidence:box.querySelector('.evidence').value.trim(),scenes:Array.from(box.querySelectorAll('input:checked'),x=>x.value)
    }));
    if(additions.some(i=>!i.position || !i.evidence))throw Error('请补全补录隐患的位置和可见证据。');
    await api('confirm/'+id,{decisions,additions});await openOrder(id);
  });
}
function readPhoto(file){
  if(!file || file.size>11_000_000)throw Error('请选择小于 11 MB 的照片。');
  return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=()=>reject(Error('无法读取照片'));reader.readAsDataURL(file);});
}
function addFollowup(o){
  const box=document.createElement('fieldset'), note=document.createElement('textarea');
  note.maxLength=1000;note.placeholder=o.status==='待整改'?'记录已采取的整改措施':'记录复核依据';box.append(note);
  function button(label,fn){const b=document.createElement('button');b.textContent=label;b.onclick=()=>task(async()=>{if(!note.value.trim())throw Error('请填写处理说明。');await fn();await openOrder(o.id);});box.append(b);}
  if(o.status==='待整改'){
    const label=document.createElement('label'), file=document.createElement('input');
    label.className='upload';label.textContent='选择整改照片';file.type='file';file.accept='image/jpeg,image/png,image/webp';
    label.append(file);box.append(label);button('提交整改',async()=>api('rectify/'+o.id,{note:note.value,revision:o.revision||0,photo:await readPhoto(file.files[0])}));
  }else{
    for(const [label,approved] of [['通过并闭环',true],['退回整改',false]])button(label,()=>api('verify/'+o.id,{note:note.value,revision:o.revision,approved}));
  }
  $('result').append(box);
}
for(const id of ['file','camera']) $(id).onchange=()=>task(async()=>{
  const file=$(id).files[0]; if(!file)return;
  if(file.size>11_000_000) throw Error('请选择小于 11 MB 的照片。');
  clearTimeout(poll); submissionKey=crypto.randomUUID();
  photo=await readPhoto(file);
  preview(photo);$('result').textContent='照片已就绪。';$('run').disabled=false;$(id).value='';
});
$('run').onclick=()=>task(async()=>{const o=await api('analyze',{photo},{'Idempotency-Key':submissionKey});await openOrder(o.id);},'正在提交照片…');
function stateName(state){return ({queued:'排队中',running:'识别审核中',failed:'识别失败，请联系管理员检查模型服务'})[state] || state;}
async function page(before){
  const data=await api('orders'+(before?'?before='+before:''));
  if(!before)$('list').replaceChildren();
  if(!data.rows.length && !before)$('list').textContent='暂无巡查记录。';
  data.rows.forEach(o=>{const btn=document.createElement('button');btn.textContent=[o.id,o.status||stateName(o.state),new Date(o.created*1000).toLocaleString()].join(' · ');btn.onclick=()=>task(()=>openOrder(o.id));$('list').append(btn);});
  if(data.next){const more=document.createElement('button');more.textContent='加载更多';more.onclick=()=>task(async()=>{await page(data.next);more.remove();});$('list').append(more);}
}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>task(async()=>{
  tab(b.dataset.tab);
  if(b.dataset.tab==='orders')await page();
}));
document.querySelector('form').onsubmit=e=>{e.preventDefault();task(async()=>{const a=await api('question',{question:$('question').value,mode:$('query-mode').value});$('answer').innerHTML='<p>'+esc(a.answer)+'</p>'+refs(a.sources);});};
task(async()=>{config=await api('config');$('model').textContent=config.site+' · '+config.user+' · '+(config.officer?'专职安全员':'巡查员');
  const title=config.officer?'项目工单':'我的上报';
  document.querySelector('[data-tab="orders"]').textContent=title;
  document.querySelector('#orders h1').textContent=title;
  $('result').textContent=config.officer?'打开项目工单，对照原图复核 AI 建议。':'上传后可随时在我的上报查看受理进度和复核结论。';
  tab('inspect');});

$('logout').onclick = async () => {
  const button = $('logout');
  button.disabled = true;
  try {
    const response = await fetch('/session/logout', {method:'POST',headers:{'X-Inspection-Request':'1'}});
    if (!response.ok) throw Error('退出未完成，请重试。');
    clearTimeout(poll);
    accountChanged();
  } catch (error) {
    $('message').textContent = error.message;
    button.disabled = false;
  }
};
