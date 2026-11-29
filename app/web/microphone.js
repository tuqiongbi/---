// Collect one short, mono recording and send only on stop. Changing views discards it.
function installMicrophone(button, status, target, onBusy) {
  let session;
  const supported = window.isSecureContext && navigator.mediaDevices?.getUserMedia && window.AudioWorkletNode;
  if (!supported) {
    button.disabled = true;
    status.textContent = '此浏览器无法使用麦克风，可直接输入文字。';
  }
  function cleanup(s) {
    clearTimeout(s.timer);
    s.stream?.getTracks().forEach(track => track.stop());
    s.node?.disconnect();
    if (s.audio && s.audio.state !== 'closed') s.audio.close().catch(() => {});
  }
  function end(s, message) {
    cleanup(s);
    if (session !== s) return;
    session = null;
    button.disabled = !supported;
    button.textContent = '语音输入';
    button.setAttribute('aria-pressed','false');
    status.textContent = message;
    onBusy(false);
  }
  function cancel() {
    if (!session) return;
    session.controller.abort();
    end(session, '');
  }
  function pcm16(chunks, rate) {
    const raw = new Float32Array(chunks.reduce((n,chunk) => n + chunk.length,0));
    let offset = 0;
    for (const chunk of chunks) { raw.set(chunk,offset); offset += chunk.length; }
    const ratio = rate / 16000;
    const buffer = new ArrayBuffer(2 * Math.min(480000, Math.floor(raw.length / ratio)));
    const view = new DataView(buffer);
    for (let i=0; i<buffer.byteLength/2; i++) {
      const start=Math.floor(i*ratio), stop=Math.min(raw.length,Math.max(start+1,Math.floor((i+1)*ratio)));
      let total=0;
      for (let j=start;j<stop;j++) total+=raw[j];
      view.setInt16(i*2, Math.round(Math.max(-1,Math.min(1,total/(stop-start)))*32767), true);
    }
    return buffer;
  }
  async function stop(s) {
    if (session !== s || !s.node || s.sending) return;
    s.sending = true;
    clearTimeout(s.timer);
    button.disabled = true;
    status.textContent = '正在转写…';
    try {
      const flushed = new Promise(resolve => { s.flushed = resolve; });
      s.node.port.postMessage('flush');
      await Promise.race([flushed, new Promise(resolve=>setTimeout(resolve,180))]);
      const rate = s.audio.sampleRate;
      cleanup(s);
      if (session !== s) return;
      const pcm = pcm16(s.chunks,rate);
      if (pcm.byteLength < 3200) throw Error('录音太短，请重试。');
      const response = await fetch('/browser-api/transcribe', {method:'POST',headers:{
        'Content-Type':'application/octet-stream','X-Inspection-Request':'1'},body:pcm,signal:s.controller.signal});
      if (response.status === 401) { location.replace('/'); return; }
      const data = await response.json();
      if (session !== s) return;
      if (!response.ok) throw Error(data.error || '转写失败，请重试或输入文字。');
      const next=target.value.trimEnd() + (target.value.trim() ? ' ' : '') + data.text;
      if (next.length > target.maxLength) throw Error('文字超过 1000 字，请缩短说明后重录。');
      target.value=next;
      target.dispatchEvent(new Event('input',{bubbles:true}));
      end(s,'转写完成，可修改后提交。');
    } catch (e) { end(s,e.message || '语音转写失败。'); }
  }
  button.onclick = async () => {
    if (session) { await stop(session); return; }
    const s={chunks:[],frames:0,controller:new AbortController()};
    session=s;
    onBusy(true);
    button.disabled=true;
    status.textContent='请允许使用麦克风。';
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      s.audio=new Audio();
      await s.audio.resume();
      if (session!==s) return;
      const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1},video:false});
      if (session!==s) { stream.getTracks().forEach(t=>t.stop()); return; }
      s.stream=stream;
      await s.audio.audioWorklet.addModule('/capture.js');
      if (session!==s) return;
      s.source=s.audio.createMediaStreamSource(stream);
      s.node=new AudioWorkletNode(s.audio,'inspection-pcm');
      s.node.port.onmessage=({data})=>{
        if (data===null) { s.flushed?.(); return; }
        if (s.frames<30*s.audio.sampleRate) { s.chunks.push(data); s.frames+=data.length; }
      };
      s.source.connect(s.node);
      s.node.connect(s.audio.destination); // The worklet outputs silence.
      button.disabled=false;
      button.textContent='结束并转写';
      button.setAttribute('aria-pressed','true');
      status.textContent='正在录音，最长 30 秒。';
      s.timer=setTimeout(()=>stop(s),30000);
    } catch (e) {
      end(s,e.name==='NotAllowedError'?'麦克风权限未开启，可在浏览器中允许或输入文字。':'麦克风不可用，可重试或输入文字。');
    }
  };
  return cancel;
}
