const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let config = {}, photo = '', current, busy = false, submissionKey, poll, activeTab, originTab='orders', lastPending, pendingRequest;
async function api(path, body, headers={}) {
  const res = await fetch('/browser-api/'+path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Inspection-Request':'1',...headers},body:JSON.stringify(body)});
  if (res.status===401) { location.replace('/'); throw Error('登录已过期。'); }
  if(res.status===429)throw Error('操作较频繁，请稍后重试。');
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
let listVersion=0;
function tab(id) {
  listVersion++;
  if (activeTab==='inspect' && id!=='inspect') cancelVoice();
  activeTab=id;clearTimeout(poll);
  for(const name of ['inspect','orders','rectifications','detail','qa']) $(name).hidden=name!==id;
  document.querySelectorAll('[data-tab]').forEach(b=>b.classList.toggle('active',b.dataset.tab===(id==='detail'?originTab:id)));
}
function refs(rows) {
  return rows?.length ? '<details><summary>依据条款 · '+rows.length+'</summary>'+rows.map(r=>'<p><b>'+esc(r.file)+' '+esc(r.ref)+'</b><br>'+esc(r.text)+'</p>').join('')+'</details>' : '';
}
let markedRegions=[], recording=false;
const cancelVoice=installMicrophone($('speak'),$('voice-status'),$('field-note'),active=>{
  recording=active;$('run').disabled=active || !photo;
});
function draftChanged(){if(photo)submissionKey=crypto.randomUUID();}
$('field-note').addEventListener('input',draftChanged);
function clearDraft(){
  cancelVoice();photo='';markedRegions=[];submissionKey=undefined;
  $('field-note').value='';if(!$('speak').disabled)$('voice-status').textContent='';
  $('upload-notes').hidden=true;$('run').disabled=true;
  $('preview').textContent='选择一张现场照片';
}
function originalPhoto(id,context={}){
  const regions=context.regions||[], note=context.note||'';
  const {frame,svg}=photoOverlay('/browser-api/orders/'+id+'/photo','上报原图');
  drawRegions(svg,regions);
  $('original').replaceChildren(frame);
  const toggle=$('show-regions');
  toggle.hidden=!regions.length;
  const show=visible=>{
    svg.classList.toggle('no-marks',!visible);
    toggle.setAttribute('aria-pressed',String(visible));
    toggle.textContent=(visible?'隐藏':'显示')+'圈定区域（'+regions.length+'）';
  };
  show(true);toggle.onclick=()=>show(toggle.getAttribute('aria-pressed')!=='true');
  $('original-note').hidden=!note;
  $('original-note').textContent='巡查员现场说明：'+note;
}
function watchOrder(id, delay=4000) {
  const watching=()=>activeTab==='detail' && current?.id===id;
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
function deadlineText(value,status){
  if(!value) return '';
  const time=new Date(value), hours=Math.ceil((time-Date.now())/3600000);
  const left=status==='待整改'?(time<=Date.now()?' · 已逾期':' · 剩余 '+hours+' 小时'):'';
  return '截止 '+time.toLocaleString('zh-CN',{hour12:false})+left;
}
async function openOrder(id, source=originTab) {
  current=await api('orders/'+id);
  originTab=source;
  tab('detail');
  $('detail-title').textContent=source==='rectifications'&&!config.officer?'整改工单详情':(config.officer?'安全员复核':'上报详情');
  $('back').textContent='返回'+(source==='rectifications'?$('inbox-title').textContent:config.officer?'项目工单':'已上传');
  originalPhoto(id,current.upload_context);
  if(current.state!=='done'){
    $('result').textContent='记录 '+id+' · '+stateName(current.state);
    if(current.state!=='failed') watchOrder(id);
    return;
  }
  const o=current, editable=config.officer && o.status==='待确认';
  if(!config.officer && o.status==='待确认'){
    $('result').innerHTML='<b>等待安全员复核</b><p>记录 '+esc(o.id)+'</p><p>复核结论可在已上传页面查看。收到整改要求时，整改工单会有提醒。</p>';
    return;
  }
  const cards=(o.items||[]).map((i,n)=>'<fieldset><legend>'+esc(i.code)+' · '+esc(i.name)+'</legend><b>'+esc(i.position)+'</b><p>'+esc(i.evidence)+'</p><p>'+esc(i.level)+'隐患 · '+esc(i.hours)+' 小时 · '+esc(i.scenes.join('、')||'一般场景')+'</p><p>'+esc(i.action)+'</p>'+refs(i.sources)+(editable?
    '<label>'+ (i.uncertain?'<strong class="tag">待人工确认</strong> ':'现场确认 ')+'<select id="decision'+n+'"><option value="">请选择</option><option>保留</option><option>排除</option></select></label><details><summary>核定场景</summary>'+config.scenes.map(s=>'<label class="scene"><input type="checkbox" name="scene'+n+'" value="'+esc(s)+'" '+(i.scenes.includes(s)?'checked':'')+'>'+esc(s)+'</label>').join('')+'</details>':'')+'</fieldset>').join('');
  const advice=o.instruction || [...new Set((o.items||[]).map(i=>i.action).filter(Boolean))].join('；');
  $('result').innerHTML='<div class="order-head"><strong>'+esc(editable?(o.ai_outcome||o.status):o.status)+'</strong><p class="serial">记录 '+esc(o.id)+'</p></div>'+
    (o.status==='待整改' && o.revision && o.verification_note?'<h2>第 '+esc(o.revision)+' 轮退回意见</h2><p class="issued-note returned-note">'+esc(o.verification_note)+'</p>':'')+
    (o.issued?'<h2>下发整改意见</h2><p class="issued-note">'+esc(advice)+'</p><p>签发人 '+esc(o.confirmed_by)+'</p>':'')+
    (o.owner?'<p>'+esc(o.owner)+' · '+esc(o.deadline?deadlineText(o.deadline,o.status):'下发后 '+o.hours+' 小时内整改')+'</p>':'')+cards+
    (config.officer?'<details><summary>审核过程 · '+esc(o.calls)+' 次模型调用 · '+esc(o.seconds)+' 秒</summary>'+o.history.map(h=>'<p><b>'+esc(h.stage)+'</b> '+esc(h.reason||'')+'</p>'+(h.items||[]).map(i=>'<p>'+esc([i.code,i.position,i.evidence,...i.scenes].join(' · '))+'</p>').join('')).join('')+'</details>':'')+
    (editable?((o.items.length?'':(o.ai_outcome==='需要人工介入'?'<p>模型未给出可确认的条目，请对照原图标注。</p>':'<p>AI 未发现隐患，请对照照片复核。</p>'))+'<section id="additions"></section><button id="add-finding">补录漏检隐患</button><label class="review-note" for="instruction">下发整改意见</label><textarea id="instruction" maxlength="1000" placeholder="写明现场需采取的措施和复核要求"></textarea><button class="primary" id="confirm">完成复核</button>'):'');
  function updateDecision(){
    const issue=document.querySelector('.addition') || [...document.querySelectorAll('select[id^="decision"]')].some(d=>d.value==='保留');
    $('confirm').textContent=issue?'确认并下发整改工单':'完成复核';
  }
  if(editable){
    document.querySelectorAll('select[id^="decision"]').forEach(d=>d.onchange=updateDecision);
  }
  if(o.issued && !config.officer && source==='orders'){
    const link=document.createElement('button');link.textContent='查看整改工单';link.onclick=()=>task(()=>openOrder(id,'rectifications'));$('result').append(link);
  }
  if(editable) $('add-finding').onclick=()=>{
    const box=document.createElement('fieldset');
    box.className='addition';
    box.innerHTML='<legend>人工补录</legend><label>隐患类型<select class="code">'+Object.entries(config.types).map(([k,v])=>'<option value="'+esc(k)+'">'+esc(k+' '+v)+'</option>').join('')+'</select></label> <label>照片中的位置<input class="position" maxlength="512"></label><label>可见证据<textarea class="evidence" maxlength="512"></textarea></label><details><summary>核定场景</summary>'+config.scenes.map(x=>'<label><input type="checkbox" value="'+esc(x)+'">'+esc(x)+'</label>').join('')+'</details><button type="button">移除此条</button>';
    box.querySelector('button').onclick=()=>{box.remove();updateDecision();};$('additions').append(box);updateDecision();
  };
  if(config.officer && o.feedback_types?.length){
    const tag=document.createElement('p');tag.textContent='已记录人工纠错样本：'+o.feedback_types.join('、');$('result').append(tag);
  }
  if(config.officer && o.audit?.some(a=>a.event==='confirmed')){
    const log=document.createElement('details'), title=document.createElement('summary');
    title.textContent='签发记录';log.append(title);
    for(const a of o.audit.filter(a=>a.event==='confirmed')){const row=document.createElement('p');row.textContent=[new Date(a.at*1000).toLocaleString(),a.actor,({confirmed:'确认',rectified:'提交整改',verified:'复核通过',returned:'退回'})[a.event],a.details?.note].filter(Boolean).join(' · ');log.append(row);}
    $('result').append(log);
  }
  if(o.revision){
    const history=document.createElement('div');
    const heading=document.createElement('h2');heading.textContent='整改与复核记录';history.append(heading);
    const rounds=o.rounds?.length?o.rounds:[{revision:o.revision,submitted:{note:o.rectification_note},
      reviewed:o.verification_note?{note:o.verification_note,event:o.status==='已闭环'?'verified':'returned'}:null}];
    for(const round of [...rounds].reverse()){
      const section=document.createElement('details'), title=document.createElement('summary');
      const verdict=round.reviewed?(round.reviewed.event==='returned'?'退回整改':'复核通过'):'待安全员复核';
      title.textContent='第 '+round.revision+' 轮 · '+verdict;section.open=round.revision===o.revision;section.append(title);
      for(const [label,entry] of [['整改说明',round.submitted],['复核意见',round.reviewed]]){
        if(!entry)continue;
        const line=document.createElement('p');
        line.textContent=label+'：'+entry.note+' '+[entry.actor,entry.at?new Date(entry.at*1000).toLocaleString():''].filter(Boolean).join(' · ');
        section.append(line);
      }
      const link=document.createElement('a');link.href='/browser-api/orders/'+id+'/proof/'+round.revision;
      link.textContent='查看第 '+round.revision+' 轮整改照片';link.target='_blank';link.rel='noopener';section.append(link);
      history.append(section);
    }
    $('result').append(history);
  }
  if((o.status==='待整改' && (source==='rectifications' || config.officer)) || (o.status==='待复核' && config.officer)) addFollowup(o);
  if(editable) $('confirm').onclick=()=>task(async()=>{
    const decisions=o.items.map((i,n)=>({result:$('decision'+n).value,scenes:Array.from(document.querySelectorAll('[name="scene'+n+'"]:checked'),el=>el.value)}));
    if(decisions.some(d=>!d.result)) throw Error('请逐项选择保留或排除。');
    const additions=Array.from(document.querySelectorAll('#additions .addition'),box=>({
      code:box.querySelector('.code').value,position:box.querySelector('.position').value.trim(),
      evidence:box.querySelector('.evidence').value.trim(),scenes:Array.from(box.querySelectorAll('input:checked'),x=>x.value)
    }));
    if(additions.some(i=>!i.position || !i.evidence))throw Error('请补全补录隐患的位置和可见证据。');
    const instruction=$('instruction').value.trim();
    if((additions.length || decisions.some(d=>d.result==='保留')) && !instruction) throw Error('请填写下发的整改意见。');
    await api('confirm/'+id,{decisions,additions,instruction});await openOrder(id);await refreshPending();
  });
}
function readPhoto(file){
  if(!file || file.size>11_000_000)throw Error('请选择小于 11 MB 的照片。');
  return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=()=>reject(Error('无法读取照片'));reader.readAsDataURL(file);});
}
function addFollowup(o){
  const box=document.createElement('fieldset'), note=document.createElement('textarea');
  note.maxLength=1000;note.placeholder=o.status==='待整改'?'记录已采取的整改措施':'记录复核依据';box.append(note);
  function button(label,fn){const b=document.createElement('button');b.textContent=label;b.onclick=()=>task(async()=>{if(!note.value.trim())throw Error('请填写处理说明。');await fn();await openOrder(o.id);await refreshPending();});box.append(b);}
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
  const value=await readPhoto(file);
  clearTimeout(poll);clearDraft();photo=value;submissionKey=crypto.randomUUID();
  makeRegionEditor($('preview'),photo,regions=>{markedRegions=regions;draftChanged();});
  $('upload-notes').hidden=false;$('receipt').textContent='照片已就绪。';$('run').disabled=false;$(id).value='';
});
$('run').onclick=()=>task(async()=>{
  if(recording)return;
  const context={note:$('field-note').value,regions:markedRegions};
  const o=await api('analyze',{photo,context},{'Idempotency-Key':submissionKey});
  clearDraft();
  const link=document.createElement('button');link.textContent='查看本次上报';link.onclick=()=>task(()=>openOrder(o.id,'orders'));
  $('receipt').replaceChildren('上报成功 · '+o.id+' ',link);
},'正在提交照片…');
function stateName(state){return ({queued:'排队中',running:'识别审核中',failed:'识别失败，请联系管理员检查模型服务'})[state] || state;}
async function page(view,before){
  const rect=view==='rectifications', list=$(rect?'rect-list':'list');
  const generation=++listVersion, params=new URLSearchParams();
  if(before)params.set('before',before);
  if(rect && !config.officer && $('rect-filter').value==='pending')params.set('pending','1');
  const route=rect?(config.officer?'review-tasks':'rectifications'):'orders';
  const data=await api(route+'?'+params);
  if(generation!==listVersion || activeTab!==view)return;
  if(!before)list.replaceChildren();
  if(!data.rows.length && !before)list.textContent=rect?(config.officer?'暂无需要处理的复核待办。':$('rect-filter').value==='pending'?'暂无待提交的整改。':'暂无已下发的整改工单。'):'暂无巡查记录。';
  for(const o of data.rows){
    const btn=document.createElement('button'), title=document.createElement('span'), meta=document.createElement('small');
    title.className='row-title';title.textContent=o.status||stateName(o.state);
    if(rect && config.officer)title.textContent=o.reason==='整改待复核'?'第 '+o.revision+' 轮整改待复核':o.reason;
    if(rect && !config.officer && o.instruction){
      const returned=o.status==='待整改' && o.revision && o.verification_note;
      title.textContent+=returned?' · 第 '+o.revision+' 轮退回：'+o.verification_note:' · '+o.instruction;
    }
    meta.textContent=(rect&&!config.officer?deadlineText(o.deadline,o.status):new Date(o.created*1000).toLocaleString('zh-CN'))+' · '+o.id;
    if(rect && o.status==='待整改' && new Date(o.deadline)<=Date.now())meta.className='due-late';
    btn.append(title,meta);btn.onclick=()=>task(()=>openOrder(o.id,view));list.append(btn);
  }
  if(data.next){const more=document.createElement('button');more.textContent='加载更多';more.onclick=()=>task(async()=>{await page(view,data.next);more.remove();});list.append(more);}
}
async function refreshPending(){
  if(typeof config.officer!=='boolean' || document.hidden)return;
  if(pendingRequest)return pendingRequest;
  pendingRequest=(async()=>{
    const data=await api((config.officer?'review-tasks':'rectifications')+'/pending');
    $('badge').textContent=data.pending;$('badge').hidden=!data.pending;
    $('notice-text').textContent='你有 '+data.pending+(config.officer?' 条复核待办。':' 张工单待提交整改。');
    if(data.pending && (!lastPending || data.arrivals>lastPending.arrivals || data.pending>lastPending.pending)){
      $('notice').hidden=false;
    }else if(!data.pending)$('notice').hidden=true;
    const changed=lastPending && lastPending.version!==data.version;
    lastPending=data;
    if(changed && activeTab==='rectifications')await page('rectifications');
  })().finally(()=>pendingRequest=null);
  return pendingRequest;
}
async function navigate(id){
  tab(id);if(id==='rectifications')$('notice').hidden=true;
  if(id==='orders'||id==='rectifications')await page(id);
  await refreshPending();
}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>task(()=>navigate(b.dataset.tab)));
$('back').onclick=()=>task(()=>navigate(originTab));
$('see-rect').onclick=()=>task(async()=>{$('rect-filter').value='pending';await navigate('rectifications');});
$('rect-filter').onchange=()=>task(()=>page('rectifications'));
$('dismiss').onclick=()=>$('notice').hidden=true;
function pollPending(){refreshPending().catch(e=>{$('message').textContent=e.message;});}
document.addEventListener('visibilitychange',pollPending);
document.querySelector('form').onsubmit=e=>{e.preventDefault();task(async()=>{const a=await api('question',{question:$('question').value,mode:$('query-mode').value});$('answer').innerHTML='<p>'+esc(a.answer)+'</p>'+refs(a.sources);});};
task(async()=>{config=await api('config');$('model').textContent=config.site+' · '+config.user+' · '+(config.officer?'专职安全员':'巡查员');
  const title=config.officer?'项目工单':'已上传';
  document.querySelector('[data-tab="orders"]').textContent=title;
  document.querySelector('#orders h1').textContent=title;
  const inbox=config.officer?'复核待办':'整改工单';
  $('inbox-title').textContent=inbox;$('inbox-label').textContent=inbox;$('see-rect').textContent='查看'+inbox;
  $('notice-title').textContent=config.officer?'复核提醒':'整改提醒';$('notice').setAttribute('aria-label',$('notice-title').textContent);
  $('inbox-filter').hidden=config.officer;document.querySelector('[data-tab="rectifications"]').hidden=false;
  await navigate(config.officer?'orders':'inspect');
  setInterval(pollPending,20000);
});

window.addEventListener('pagehide',cancelVoice);
$('logout').onclick = async () => {
  cancelVoice();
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
