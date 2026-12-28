// Draw short sections back to front so the illuminated threads weave through
// the knot. Each section shares its end points with the next one.
function animateKnot(canvas) {
  const ctx = canvas.getContext('2d');
  const button = document.querySelector('#motion');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const {sin,cos,hypot,PI} = Math;
  const tau = 2*PI;
  let paused=reduce.matches, visible=true, frame, previous=0, time=0;
  let aimX=0, aimY=0, tiltX=0, tiltY=0;
  let count, threads, rings, order;

  function resize() {
    const width = canvas.clientWidth;
    const pixels = Math.round(Math.min(1440,width*Math.min(devicePixelRatio,2)));
    canvas.width=pixels;
    canvas.height=Math.round(pixels/1.2);
    ctx.setTransform(pixels/720,0,0,pixels/720,0,0);
    ctx.lineCap='round';
    count=width<440?132:192;
    threads=width<440?15:23;
    rings=Array.from({length:count},(_,i)=>({i,points:new Float32Array(2*threads)}));
    order=rings.slice();
    draw();
  }

  function draw() {
    ctx.clearRect(0,0,720,600);
    const yaw=.18*sin(time*.51)+tiltX, pitch=.09+.14*sin(time*.73)+tiltY;
    const roll=-.34+.48*sin(time*.39);
    const ca=cos(yaw),sa=sin(yaw),cb=cos(pitch),sb=sin(pitch),cr=cos(roll),sr=sin(roll);
    let left=Infinity,right=-Infinity,top=Infinity,bottom=-Infinity;
    for(const ring of rings){
      const t=tau*ring.i/count;
      const x=sin(t)+2*sin(2*t), y=cos(t)-2*cos(2*t), z=-1.28*sin(3*t);
      const u=x*ca+z*sa, w=z*ca-x*sa, v=y*cb-w*sb;
      ring.x=u*cr-v*sr; ring.y=u*sr+v*cr; ring.z=w*cb+y*sb;
      left=Math.min(left,ring.x); right=Math.max(right,ring.x);
      top=Math.min(top,ring.y); bottom=Math.max(bottom,ring.y);
    }
    const scale=Math.min(640/(right-left+1.4),540/(bottom-top+1.4));
    for(const r of rings){
      const prev=rings[(r.i+count-1)%count], next=rings[(r.i+1)%count];
      const dx=next.x-prev.x, dy=next.y-prev.y, dz=next.z-prev.z;
      const len=hypot(dx,dy)||1, nx=dy/len, ny=-dx/len;
      const depth=dz/hypot(dx,dy,dz), t=tau*r.i/count;
      const radius=scale*(.62+.05*sin(4*t-time*1.5));
      const x=360+(r.x-(left+right)/2)*scale, y=300+(r.y-(top+bottom)/2)*scale;
      r.depth=(r.z+next.z)/2;
      r.light=(1+cos(3*t-time*2.1))**8/256;
      for(let j=0;j<threads;j++){
        const a=PI*j/(threads-1);
        const side=cos(a)*radius, forward=sin(a)*radius*depth;
        r.points[2*j]=x+side*nx-forward*ny;
        r.points[2*j+1]=y+side*ny+forward*nx;
      }
    }
    order.sort((a,b)=>a.depth-b.depth);
    for(const r of order){
      const a=r.points,b=rings[(r.i+1)%count].points;
      const light=.68+.17*r.depth;
      ctx.beginPath();
      for(let j=0;j<a.length;j+=2)ctx.lineTo(a[j],a[j+1]);
      for(let j=b.length-2;j>=0;j-=2)ctx.lineTo(b[j],b[j+1]);
      ctx.closePath();
      ctx.fillStyle=ctx.strokeStyle='rgb('+Math.round(116*light+48*r.light)+',7,15)';
      ctx.lineWidth=1.6;ctx.fill();ctx.stroke();
      for(let j=0;j<threads;j++){
        const f=j/(threads-1);
        const sheen=.5+.5*cos(6*f+time*.9-r.i*tau*2/count);
        const power=light*(.48+.8*sheen+.45*(2*f-1)**6)+r.light*(.36+.5*sheen);
        ctx.strokeStyle='rgb('+Math.round(310*power)+','+Math.round(14+68*power**2)+','+Math.round(22+46*power**2)+')';
        ctx.lineWidth=j%4===0?2.35:1.45;
        ctx.beginPath();ctx.moveTo(a[2*j],a[2*j+1]);ctx.lineTo(b[2*j],b[2*j+1]);ctx.stroke();
      }
    }
  }
  function tick(now){
    frame=requestAnimationFrame(tick);
    if(now-previous<32)return;
    time+=Math.min(.05,(now-previous)/1000);previous=now;
    tiltX+=(aimX-tiltX)*.09;tiltY+=(aimY-tiltY)*.09;
    draw();
  }
  function update(){
    cancelAnimationFrame(frame);
    button.setAttribute('aria-label',paused?'Play animation':'Pause animation');
    button.textContent=paused?'▶':'Ⅱ';
    canvas.closest('.hero').classList.toggle('paused',paused);
    if(!paused && visible && !document.hidden)frame=requestAnimationFrame(tick);
  }
  button.onclick=()=>{paused=!paused;update()};
  reduce.addEventListener('change',()=>{paused=reduce.matches;update()});
  document.addEventListener('visibilitychange',update);
  canvas.onpointermove=e=>{
    if(e.pointerType!=='mouse')return;
    aimX=(e.offsetX/canvas.clientWidth-.5)*.24;
    aimY=(e.offsetY/canvas.clientHeight-.5)*.22;
  };
  canvas.onpointerleave=()=>{aimX=aimY=0};
  resize();update();
  new ResizeObserver(resize).observe(canvas);
  new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;update()}).observe(canvas);
}
const editor=document.querySelector('textarea'), mirror=document.querySelector('pre');
const numbers=document.querySelector('#numbers'), rows=document.querySelector('#rows');
const statusLabel=document.querySelector('#status'),run=document.querySelector('#run');
function sync() {
  mirror.scrollTop=numbers.scrollTop=editor.scrollTop;
  mirror.scrollLeft=editor.scrollLeft;
}
function paint() {
  mirror.innerHTML=highlight(editor.value+'\n','SQL');
  numbers.textContent=editor.value.split('\n').map((_,i)=>i+1).join('\n');
  sync();
}
function execute() {
  run.disabled=true;
  document.querySelector('#reset').disabled=true;
  statusLabel.textContent='Running…';
  let worker, timer;
  function finish(data) {
    clearTimeout(timer);
    worker?.terminate();
    run.disabled=false;
    document.querySelector('#reset').disabled=false;
    rows.replaceChildren();
    if(data.error) {
      statusLabel.textContent='Query failed';
      rows.textContent=data.error;
      return;
    }
    const table=document.createElement('table');
    for(const [i,values] of [data.columns,...data.rows].entries()) {
      const tr=table.insertRow();
      for(const value of values) {
        const cell=document.createElement(i?'td':'th');
        cell.textContent=value??'NULL';
        tr.append(cell);
      }
    }
    rows.append(table);
    statusLabel.textContent=data.rows.length+(data.rows.length===1?' row':' rows');
  }
  const fail=()=>finish({error:'Could not load SQLite. Check your connection and run the query again.'});
  try {
    worker=new Worker('query.js');
    worker.onmessage=event=>finish(event.data);
    worker.onerror=fail;
    timer=setTimeout(fail,12000);
    worker.postMessage({source:editor.value,blood:false});
  } catch {fail()}
}
editor.oninput=paint;
editor.onscroll=sync;
editor.onkeydown=e=>{
  if(e.key==='Enter' && (e.ctrlKey||e.metaKey)) {e.preventDefault();run.click()}
};
run.onclick=execute;
document.querySelector('#reset').onclick=()=>{editor.value=editor.defaultValue;paint();run.click()};
paint();
execute();
animateKnot(document.querySelector('canvas'));
