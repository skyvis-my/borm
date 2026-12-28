// Project a trefoil as a bundle of fine, illuminated strands. Render once at
// high resolution so the illustration needs no animation loop or GPU context.
function drawKnot(canvas) {
  const ctx = canvas.getContext('2d');
  const {sin, cos, PI, hypot} = Math;
  const steps = 520, strands = 80;
  function point(t) {
    const x = sin(t) + 2*sin(2*t), y = cos(t) - 2*cos(2*t), z = -1.28*sin(3*t);
    const a = -.34, b = .27, v = y*cos(b) - z*sin(b);
    return [x*cos(a)-v*sin(a), x*sin(a)+v*cos(a), z*cos(b)+y*sin(b)];
  }
  const rings = Array.from({length:steps}, (_,i)=>{
    const t = 2*PI*i/steps, c = point(t);
    const tangent = point(t+.0001).map((n,j)=>n-c[j]);
    const [x,y,z] = tangent.map(n=>n/hypot(...tangent)), r=hypot(x,y);
    const u = [y/r,-x/r,0], v = [z*x/r,z*y/r,-r];
    return Array.from({length:strands},(_,k)=>{
      const a = 2*PI*k/strands+t*2;
      const normal = u.map((n,j)=>n*cos(a)+v[j]*sin(a));
      const [X,Y,Z] = c.map((n,j)=>n+.69*normal[j]);
      const light = Math.max(0,normal[0]*-.35-normal[1]*.68+normal[2]*.64);
      return {X,Y,Z,light,front:normal[2]};
    });
  });
  const vertices=rings.flat(), bounds=key=>{
    const values=vertices.map(p=>p[key]);
    return [Math.min(...values),Math.max(...values)];
  };
  const [l,r]=bounds('X'),[top,bottom]=bounds('Y');
  const scale=Math.min(1320/(r-l),1090/(bottom-top));
  for(const p of vertices) {
    p.x=720+(p.X-(l+r)/2)*scale;
    p.y=600+(p.Y-(top+bottom)/2)*scale;
  }
  const faces=[];
  rings.forEach((ring,i)=>ring.forEach((a,j)=>{
    const next=rings[(i+1)%steps], k=(j+1)%strands;
    const b=next[j],c=next[k],d=ring[k];
    if(a.front+d.front<-.12)return;
    faces.push({a,b,c,d,i,j,z:(a.Z+b.Z+c.Z+d.Z)/4});
  }));
  faces.sort((a,b)=>a.z-b.z);
  ctx.lineJoin='round';
  ctx.lineCap='round';
  for(const {a,b,c,d,z,i,j} of faces) {
    const f=.68+z*.16, edge=(1-Math.abs(a.front))**4;
    const h=(.23+.94*a.light**2)*f;
    ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.lineTo(c.x,c.y);ctx.lineTo(d.x,d.y);ctx.closePath();
    ctx.fillStyle=ctx.strokeStyle='rgb('+(22+h*134)+','+(3+h*10)+','+(6+h*12)+')';
    ctx.lineWidth=1.3;ctx.fill();ctx.stroke();
    const glow=(h*1.46+edge*.67+.16)*(.78+.22*cos(j*13));
    ctx.strokeStyle='rgb('+Math.min(255,glow*385)+','+(10+glow**2*76)+','+(17+glow**2*55)+')';
    ctx.lineWidth=j%5===0?3:2.15;
    ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();
    if(i%5===0) {
      ctx.lineWidth=1.45;ctx.strokeStyle='rgba(255,117,85,'+(.16+h*.52)+')';
      ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(d.x,d.y);ctx.stroke();
    }
  }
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
drawKnot(document.querySelector('canvas'));
