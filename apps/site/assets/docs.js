'use strict';
const $=s=>document.querySelector(s), all=s=>Array.from(document.querySelectorAll(s));
applyTheme();
$('#theme').onclick=()=>{
 themeChoice=document.documentElement.dataset.theme==='dark'?'light':'dark';
 try { localStorage.setItem(themeKey,themeChoice); } catch {}
 applyTheme();
};
window.addEventListener('storage',e=>{
 if(e.key===themeKey||e.key===null){themeChoice=e.newValue;applyTheme()}
});
const pages=all('article'), guides=all('nav a[href^="#docs-"]'), first=pages[0];
const iconPaths=[
'M13 2 4 14h7l-1 8 10-13h-8z',
'M3 5h18v14H3z M6 9l3 3-3 3m6 0h5',
'M3 4h18v16H3z M3 10h18M9 10v10',
'M10 5H6v14h4m4-14h4v14h-4',
'M10 15l5-5 M7 10l-3 3a5 5 0 007 7l3-3m3-3 3-3a5 5 0 00-7-7l-3 3',
'M8 6l-6 6 6 6m8-12 6 6-6 6M14 3l-4 18',
'M4 5a8 3 0 1016 0 8 3 0 10-16 0v14a8 3 0 0016 0V5M4 12a8 3 0 0016 0',
'M4 4h16v6H4zM4 14h16v6H4zM7 7h1m-1 10h1',
'M6 18a5 5 0 010-10 7 7 0 0113 2 4 4 0 010 8z',
'M5 4h14v16H5zM9 8h6M9 12h6m-6 4h4',
'M3 7h17l-4-4m5 14H4l4 4',
'M5 6h14M5 12h14M5 18h14M9 3v6m6 0v6m-5 0v6',
'M4 12l5 5L20 6'];
function link(href,name){const a=document.createElement('a');a.href=href;a.textContent=name;return a}
const performanceGuide=document.getElementById('docs-performance');
const chartHeading=document.createElement('h2');
chartHeading.textContent='Benchmark charts';
chartHeading.id='docs-performance--benchmark-charts';
const chartSection=document.createElement('div');
performanceGuide.querySelector('h1').after(chartHeading,chartSection);

// Keep the reports readable as tables and use their published values for charts.
const benchmarkControls=new Map();
function benchmarkChart(id, title, filters, series, metric) {
 const article=document.getElementById('docs-'+id);
 const table=article.querySelector('table');
 const rows=Array.from(table.tBodies[0].rows,row=>Array.from(row.cells,cell=>cell.textContent));
 const figure=document.createElement('figure');
 figure.className='benchmark-chart';
 const caption=document.createElement('figcaption');
 caption.textContent=title;
 const controls=document.createElement('div');
 const chart=document.createElement('div');
 chart.setAttribute('aria-live','polite');
 const shared=benchmarkControls.get(id);
 const selects=shared?.selects ?? filters.map(([name,index])=>{
  const label=document.createElement('label');
  label.textContent=name+' ';
  const select=document.createElement('select');
  for(const value of new Set(rows.map(row=>row[index]))) select.add(new Option(value));
  label.append(select);
  controls.append(label);
  return select;
 });
 function render(){
  filters.forEach(([,index],i)=>{
   const select=selects[i], previous=select.value;
   const eligible=rows.filter(row=>filters.slice(0,i).every(([,prior],j)=>row[prior]===selects[j].value));
   const values=[...new Set(eligible.map(row=>row[index]))];
   select.replaceChildren(...values.map(value=>new Option(value)));
   if(values.includes(previous)) select.value=previous;
  });
  const visible=rows.filter(row=>filters.every(([,index],i)=>row[index]===selects[i].value));
  const bars=visible.flatMap(series);
  const highest=Math.max(...bars.map(([,value])=>Number(value.replaceAll(',',''))),1);
  const magnitude=10**Math.floor(Math.log10(highest));
  const max=Math.ceil(highest/magnitude)*magnitude;
  chart.replaceChildren(...bars.map(([name,value],index)=>{
   const line=document.createElement('div');
   line.className='benchmark-bar';
   line.dataset.series=index%3;
   if(name==='Borm'||(id==='mixed-results'&&selects[0].value==='bf_postgres')) line.classList.add('benchmark-borm');
   const label=document.createElement('span');
   label.textContent=name;
   const track=document.createElement('span');
   track.className='benchmark-track';
   const fill=document.createElement('span');
   fill.style.width=100*Number(value.replaceAll(',',''))/max+'%';
   track.append(fill);
   const result=document.createElement('span');
   result.textContent=value+' '+metric;
   line.append(label,track,result);
   return line;
  }));
  const axis=document.createElement('div');
  axis.className='benchmark-axis';
  axis.append(...[0,max/2,max].map(value=>{
   const tick=document.createElement('span');
   tick.textContent=value.toLocaleString('en');
   return tick;
  }));
  chart.append(axis);
 }
 selects.forEach(select=>select.addEventListener('change',render));
 figure.append(caption,chart);
 if(shared){
  shared.group.append(figure);
 }else{
  const group=document.createElement('div');
  group.className='benchmark-group';
  controls.className='benchmark-filters';
  group.append(controls,figure);
  chartSection.append(group);
  benchmarkControls.set(id,{selects,group});
 }
 render();
}
benchmarkChart('client-comparison','Prepared read p95 · lower is faster',
 [['PostgreSQL',0],['Query',1]],row=>[[row[2],row[4]]],'µs');
benchmarkChart('workload-results','Workload p95 · lower is faster',
 [['PostgreSQL',0],['Workload',1]],row=>[['Typed raw pg',row[2]],['Borm',row[3]]],'µs');
benchmarkChart('paired-reads','Paired prepared read p95 · lower is faster',
 [['PostgreSQL',0],['Query',1]],row=>[['Raw Blood pg',row[2]],['Borm',row[3]]],'µs');
benchmarkChart('mixed-results','Mixed workload p95 including queue time · lower is faster',
 [['Adapter',0],['Version',1]],row=>[['80% reads',row[4]],['50% reads',row[6]]],'ms');
benchmarkChart('mixed-results','Mixed workload throughput · higher is faster',
 [['Adapter',0],['Version',1]],row=>[['80% reads',row[3]],['50% reads',row[5]]],'req/s');

const flow=document.createElement('ol');
flow.className='benchmark-flow';
for(const [title,detail] of [
 ['Same input','Both paths read the same key.'],
 ['Shared connection','Alternate which path runs first.'],
 ['Paired blocks','Compare p95 within each block.'],
 ['Confidence interval','Resample blocks and check the +1% budget.']
]){
 const step=document.createElement('li');
 const label=document.createElement('strong');
 label.textContent=title;
 step.append(label,document.createTextNode(detail));
 flow.append(step);
}
performanceGuide.querySelector('#docs-performance--prepared-postgresql-performance').after(flow);

const entries=[];
pages.forEach((p,i)=>{
 guides[i].insertAdjacentHTML('afterbegin','<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+(iconPaths[['quickstart','cli','schema','select','relations','codegen','postgres','sqlite','d1','codecs','transactions','migrations','verification'].indexOf(p.id.slice(5))]||iconPaths[5])+'"/></svg>');
 const title=p.querySelector('h1').textContent;
 let entry={title,heading:'',hash:'#'+p.id,text:''};
 entries.push(entry);
 for(const el of p.children){
  if(el.tagName==='H2'){
   el.id ||= p.id+'--'+el.textContent.toLowerCase().replace(/[^a-z0-9]+/g,'-');
   entry={title,heading:el.textContent,hash:'#'+el.id,text:''};entries.push(entry);
   const anchor=link(entry.hash,'#');anchor.setAttribute('aria-label','Link to '+entry.heading);el.append(anchor)
  }else entry.text+=' '+el.textContent;
 }
});
// Keep the guide plain text and mark identifiers without inserting guide HTML.
for(const p of all('article:not(.reference) p')){
 const tokens=p.textContent.split(/(\b(?:make [a-z][\w-]*|[a-z][\w-]*\/[\w./-]*[\w]|[A-Za-z_]\w*(?:\.\w+)+|bf_\w+)\b|--[a-z][\w-]*)/g);
 p.replaceChildren(...tokens.map((text,i)=>{
  if(i%2===0)return text;
  const code=document.createElement('code');code.textContent=text;return code
 }))
}
function menu(open){$('#sidebar').classList.toggle('open',open);$('#menu').setAttribute('aria-expanded',open);if(open)$('#sidebar [aria-current]').focus()}
$('#menu').onclick=()=>menu(!$('#sidebar').classList.contains('open'));
let active;
function currentHeading(){
 const items=all('#toc a');let selected=items[0];
 for(const a of items)if(document.getElementById(a.hash.slice(1))?.getBoundingClientRect().top<140)selected=a;
 items.forEach(a=>a.classList.toggle('active',a===selected))
}
function show(){
 const hash=location.hash.slice(1);
 if(['benchmarks','mixed','workloads','method'].includes(hash)){location.replace('guides.html#docs-performance');return}
 if(['toolkit','start'].includes(hash)){location.replace('overview.html#'+hash);return}
 if(hash==='content'&&active){window.scrollTo(0,0);$('#content').focus();return}
 const p=pages.find(p=>p.id===hash.split('--')[0])||first,i=pages.indexOf(p);
 if(!p.dataset.highlighted){
  for(const el of p.querySelectorAll('.sample code')){
   el.innerHTML=highlight(el.textContent,el.closest('.sample').querySelector('.cap').firstChild.textContent);
  }
  p.dataset.highlighted='true';
 }
 active=p;pages.forEach(a=>a.hidden=a!==p);
 document.documentElement.classList.add('js');
 guides.forEach((a,j)=>{if(i===j)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')});
 document.title=guides[i].textContent+' · Borm Docs';
 let h=guides[i];while(h&&h.tagName!=='H3')h=h.previousElementSibling;
 $('#category').textContent=h?.textContent||'Guides';
 $('#toc').replaceChildren(...Array.from(p.querySelectorAll('h2'),h=>link('#'+h.id,h.textContent.replace(/#$/, ''))));
 const pager=$('.pager');pager.replaceChildren();
 if(i)pager.append(link(guides[i-1].hash,'← '+guides[i-1].textContent));
 if(i+1<pages.length)pager.append(link(guides[i+1].hash,guides[i+1].textContent+' →'));
 menu(false);
 const rail=$('#sidebar'), item=guides[i];
 if(item.offsetTop<rail.scrollTop || item.offsetTop+item.offsetHeight>rail.scrollTop+rail.clientHeight)
  rail.scrollTop=item.offsetTop-rail.clientHeight/2;
 const target=document.getElementById(hash);
 if(target&&target!==p&&p.contains(target))target.scrollIntoView();else window.scrollTo(0,0);
 currentHeading()
}
window.addEventListener('hashchange',show);window.addEventListener('scroll',currentHeading,{passive:true});show();
if(!/Mac|iPhone|iPad/.test(navigator.platform)) $('#find kbd').textContent='Ctrl K';
const search=$('#search'),results=$('#matches'),modal=$('dialog');
function matches(){
 const q=search.value.trim(),list=q?rankDocs(q,entries):entries.filter(e=>!e.heading);
 results.replaceChildren(...(q ? list.slice(0,18) : list).map(e=>link(e.hash,e.title+(e.heading?'  /  '+e.heading:''))));
 $('#found').textContent=results.childElementCount+' matches';
 if(!results.childElementCount)results.textContent='No matching guides'
}
search.oninput=matches;
$('#find').onclick=()=>{menu(false);search.value='';matches();modal.showModal();search.focus()};
$('#close').onclick=()=>modal.close();
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'&&$('#sidebar').classList.contains('open')){menu(false);$('#menu').focus()}
 if((e.key==='/'&&!e.target.matches('textarea,input'))||((e.ctrlKey||e.metaKey)&&e.key==='k')){e.preventDefault();$('#find').click()}
 if(!modal.open)return;
 if(e.target===search&&e.key==='Enter')results.querySelector('a')?.click();
 if(['ArrowDown','ArrowUp'].includes(e.key)){
  e.preventDefault();const focus=[search,...all('#matches a')];focus[(focus.indexOf(e.target)+(e.key==='ArrowDown'?1:-1)+focus.length)%focus.length].focus()
 }
});
document.addEventListener('click',e=>{
 const a=e.target.closest('a');
 if(!e.target.closest('#sidebar,#menu'))menu(false);
 if(a?.classList.contains('back')){e.preventDefault();window.scrollTo(0,0);$('#content').focus();return}
 if(a){if(modal.open)modal.close();if(a.closest('nav,dialog,.pager'))$('#content').focus({preventScroll:true});menu(false);if(a.hash&&a.hash===location.hash&&a.pathname===location.pathname){e.preventDefault();show()}}
});
for(const b of all('.copy'))b.onclick=async()=>{
 const element=b.closest('.sample').querySelector('code');
 try{await navigator.clipboard.writeText(element.textContent);b.textContent='Copied'}
 catch{const r=document.createRange();r.selectNodeContents(element);getSelection().removeAllRanges();getSelection().addRange(r);b.textContent='Selected'}
 setTimeout(()=>b.textContent='Copy',1500)
};
