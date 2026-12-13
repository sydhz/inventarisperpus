// Pencarian instan (debounce) + scan kode (pemindai USB = keyboard, atau kamera via BarcodeDetector)
function debounce(fn, ms){let t;return (...a)=>{clearTimeout(t);t=setTimeout(()=>fn(...a),ms)}}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}

// Pemindai USB mengetik kode lalu menekan Enter: cegah Enter mengirim form kecuali kolom lain terisi.
document.querySelectorAll('input[data-scan]').forEach(inp=>{
  const wrap=document.createElement('div');wrap.className='scanwrap';
  inp.parentNode.insertBefore(wrap,inp);wrap.appendChild(inp);
  if('BarcodeDetector' in window && navigator.mediaDevices){
    const b=document.createElement('button');b.type='button';b.className='btn sm sec';b.textContent='Kamera';
    wrap.appendChild(b);
    let stream=null,stop=false;
    b.onclick=async()=>{
      let cam=document.getElementById('cam');
      if(!cam){cam=document.createElement('div');cam.id='cam';cam.innerHTML='<video playsinline muted></video>';wrap.parentNode.appendChild(cam)}
      if(stream){stop=true;stream.getTracks().forEach(t=>t.stop());stream=null;cam.style.display='none';return}
      try{
        stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:'environment'}});
        const v=cam.querySelector('video');v.srcObject=stream;await v.play();cam.style.display='block';stop=false;
        const det=new BarcodeDetector();
        (async function loop(){
          if(stop||!stream)return;
          try{const r=await det.detect(v);if(r.length){inp.value=r[0].rawValue;inp.dispatchEvent(new Event('input',{bubbles:true}));
            stop=true;stream.getTracks().forEach(t=>t.stop());stream=null;cam.style.display='none';return}}catch(e){}
          requestAnimationFrame(loop)})();
      }catch(e){alert('Kamera tidak dapat diakses.')}
    };
  }
});
document.querySelectorAll('form[data-noenter] input[data-scan]').forEach(i=>i.addEventListener('keydown',e=>{
  if(e.key==='Enter'){e.preventDefault();const f=i.form;const next=[...f.elements].find((el,k)=>k>[...f.elements].indexOf(i)&&el.tagName==='INPUT'&&el.type!=='hidden'&&!el.value);next?next.focus():f.requestSubmit()}}));

// Angka statistik di dashboard menghitung naik dari 0 (dilewati bila perangkat meminta gerak dikurangi)
if(!matchMedia('(prefers-reduced-motion: reduce)').matches){
  document.querySelectorAll('.stat b,.kpi b').forEach(el=>{
    const n=parseInt(el.textContent.replace(/\D/g,''),10);
    if(!Number.isFinite(n)||n<=0||String(n)!==el.textContent.trim())return;
    const t0=performance.now()+250,dur=900;el.textContent='0';
    (function tick(now){const k=Math.min(Math.max((now-t0)/dur,0),1);el.textContent=Math.round(n*(1-Math.pow(1-k,3)));if(k<1)requestAnimationFrame(tick)})(performance.now());
  });
}