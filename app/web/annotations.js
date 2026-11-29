const SVG_NS='http://www.w3.org/2000/svg';
function photoOverlay(src, alt) {
  const frame=document.createElement('span');
  frame.className='photo-frame';
  const img=new Image();
  img.alt=alt;
  img.src=src;
  const svg=document.createElementNS(SVG_NS,'svg');
  svg.setAttribute('viewBox','0 0 1000 1000');
  svg.setAttribute('preserveAspectRatio','none');
  svg.setAttribute('aria-hidden','true');
  frame.append(img,svg);
  return {frame,svg};
}
function outline(svg,box) {
  const [x,y,right,bottom]=box;
  const rect=document.createElementNS(SVG_NS,'rect');
  for (const [key,value] of Object.entries({x,y,width:right-x,height:bottom-y})) rect.setAttribute(key,value);
  svg.append(rect);
}
function drawRegions(svg,regions) {
  svg.replaceChildren();
  for (const box of regions) outline(svg,box);
}
function makeRegionEditor(target,src,update) {
  const {frame,svg}=photoOverlay(src,'巡查现场照片');
  const toggle=document.getElementById('mark-region'), undo=document.getElementById('undo-region');
  const status=document.getElementById('region-count'), regions=[];
  let editing=false, start=null, pointer=null;
  function refresh() {
    drawRegions(svg,regions);
    undo.disabled=!regions.length;
    toggle.setAttribute('aria-pressed',String(editing));
    toggle.textContent=editing?'完成圈定':'圈定隐患';
    frame.classList.toggle('drawing',editing);
    status.textContent=(editing?'拖动框选，也可依次点选两个对角。 ':'')+'已圈定 '+regions.length+' / 8 处';
  }
  function point(e) {
    const b=svg.getBoundingClientRect();
    const clamp=n=>Math.round(Math.max(0,Math.min(1000,n)));
    return [clamp((e.clientX-b.left)*1000/b.width),clamp((e.clientY-b.top)*1000/b.height)];
  }
  function bounds(a,b) {return [Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])];}
  toggle.onclick=()=>{editing=!editing;start=null;pointer=null;refresh();};
  undo.onclick=()=>{regions.pop();start=null;refresh();update(regions.slice());};
  svg.onpointerdown=e=>{
    if (!editing || pointer!==null || !e.isPrimary || e.button!==0) return;
    if (regions.length>=8) {status.textContent='已圈定 8 处，可撤销后重画。';return;}
    pointer=e.pointerId;
    start ??= point(e);
    svg.setPointerCapture(pointer);
    e.preventDefault();
  };
  svg.onpointermove=e=>{
    if (!editing || !start || (pointer!==null && pointer!==e.pointerId)) return;
    drawRegions(svg,regions);
    outline(svg,bounds(start,point(e)));
  };
  svg.onpointercancel=()=>{start=null;pointer=null;refresh();};
  svg.onpointerup=e=>{
    if (pointer!==e.pointerId || !start) return;
    const box=bounds(start,point(e));
    pointer=null;
    if (box[2]-box[0]<10 || box[3]-box[1]<10) {
      status.textContent='请点选另一个对角，或拖动圈出大一点的范围。';return;
    }
    regions.push(box);start=null;
    refresh();update(regions.slice());
  };
  target.replaceChildren(frame);
  refresh();
}
