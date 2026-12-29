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
entries.unshift({title:'Quickstart',heading:'Run Blood in your browser',hash:'#playground',text:'Blood code compiler SQL editor SQLite WebAssembly playground WASM demo projects'});
// Keep the guide plain text and mark identifiers without inserting guide HTML.
for(const p of all('article:not(.reference) p')){
 const tokens=p.textContent.split(/(\b(?:make [a-z][\w-]*|[a-z][\w-]*\/[\w./-]*[\w]|[A-Za-z_]\w*(?:\.\w+)+|bf_\w+)\b|--[a-z][\w-]*)/g);
 p.replaceChildren(...tokens.map((text,i)=>{
  if(i%2===0)return text;
  const code=document.createElement('code');code.textContent=text;return code
 }))
}
first.querySelector('p').after($('#demo').content.cloneNode(true));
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
 if(['benchmarks','toolkit','start','workloads','method'].includes(hash)){location.replace('overview.html#'+hash);return}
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
 const element=b.closest('.sample')?.querySelector('code')||$('#source');
 try{await navigator.clipboard.writeText(element.value??element.textContent);b.textContent='Copied'}
 catch{if(element.select)element.select();else{const r=document.createRange();r.selectNodeContents(element);getSelection().removeAllRanges();getSelection().addRange(r)}b.textContent='Selected'}
 setTimeout(()=>b.textContent='Copy',1500)
};
const queries=['SELECT name, stars\nFROM projects\nWHERE stars > 80\nORDER BY stars DESC;','SELECT * FROM projects\nORDER BY id;','SELECT COUNT(*) AS total\nFROM projects;','SELECT SUM(stars) AS total\nFROM projects;'];
const editor=$('#source'),mirror=$('#mirror'),lines=$('#lines');
function paint(){
 const n=Math.max(4,editor.value.split('\n').length);
 lines.textContent=Array.from({length:n},(_,i)=>i+1).join('\n');
 lines.style.height=Math.min(n,12)*parseFloat(getComputedStyle(editor).lineHeight)+'px';
 mirror.innerHTML=highlight(editor.value,blood?'Blood':'SQL')+'\n';editor.onscroll()
}
editor.onscroll=()=>{mirror.scrollLeft=editor.scrollLeft;mirror.scrollTop=lines.scrollTop=editor.scrollTop};

if(!/Mac|iPhone|iPad/.test(navigator.platform)){ $('#find kbd').textContent='Ctrl K';$('#run kbd').textContent='Ctrl ↵' }
let last,worker,timer,blood=true;
function display(schema=false){
 $('#resultTab').setAttribute('aria-pressed',!schema);$('#schemaTab').setAttribute('aria-pressed',schema);
 const data=schema?{columns:['projects','Type'],rows:[['id','INTEGER PRIMARY KEY'],['name','TEXT'],['stars','INTEGER']]}:last;
 const out=$('#output');out.replaceChildren();$('#count').textContent='';
 if(!data)return;
 if(data.error){const p=document.createElement('p');p.setAttribute('role','alert');p.textContent=data.error;out.append(p);return}
 const table=document.createElement('table');
 for(const [i,row] of [data.columns,...data.rows].entries()){
 const tr=table.insertRow();for(const v of row){const cell=document.createElement(i?'td':'th');if(!i)cell.scope='col';cell.textContent=v??'NULL';tr.append(cell)}
 }
 out.append(table);$('#count').textContent=schema?'4 sample rows':data.rows.length+(data.rows.length===1?' row':' rows')
}
$('#schemaTab').onclick=()=>display(true);$('#resultTab').onclick=()=>display(false);
function finish(data){
 clearTimeout(timer);worker?.terminate();$('#run').disabled=false;
 $('#engine').textContent=data.error?'Run failed':data.bytes?('Wasm · '+data.bytes+' bytes'):'SQLite · WebAssembly';
 last=data;display()
}
function run(){
 worker?.terminate();clearTimeout(timer);last=null;display();$('#run').disabled=true;$('#engine').textContent='Running…';
 try{
 worker=new Worker('assets/query.js');
 worker.onmessage=e=>finish(e.data);
 worker.onerror=()=>finish({system:true,error:'Could not load the local engine. Reload the page to retry.'});
 worker.postMessage({source:editor.value,blood});
 timer=setTimeout(()=>finish({error:'Run timed out. Check the loop condition or reduce the query size.'}),12000)
 }catch{finish({system:true,error:'This demo needs Web Workers and WebAssembly enabled.'})}
}
$('#run').onclick=run;editor.onkeydown=e=>{if((e.metaKey||e.ctrlKey)&&e.key==='Enter'){e.preventDefault();run()}};
const presets=$('#presets');
const modes=[
 {labels:['Top projects','All projects','Count projects','Total stars'],examples:queries,drafts:[],selected:0},
 {labels:['Score','Featured','Helpers','Sum'],examples:bloodExamples,drafts:[],selected:0}
];
function loadExample(reset=false){
 const m=modes[Number(blood)], i=presets.selectedIndex;
 m.selected=i;
 if(reset)delete m.drafts[i];
 editor.value=m.drafts[i]??m.examples[i];
 editor.scrollTop=editor.scrollLeft=0;
 paint();run()
}
function language(isBlood){
 blood=isBlood;
 const m=modes[Number(blood)];
 $('#bloodMode').setAttribute('aria-pressed',blood);
 $('#sqlMode').setAttribute('aria-pressed',!blood);
 $('#action').textContent=blood?'Run Blood':'Run SQL';
 editor.setAttribute('aria-label',blood?'Blood editor':'SQL editor');
 presets.replaceChildren(...m.labels.map(label=>new Option(label)));
 presets.selectedIndex=m.selected;
 loadExample()
}
$('#bloodMode').onclick=()=>language(true);
$('#sqlMode').onclick=()=>language(false);
presets.onchange=()=>loadExample();
$('#reset').onclick=()=>loadExample(true);
editor.oninput=()=>{
 modes[Number(blood)].drafts[presets.selectedIndex]=editor.value;
 paint();$('#engine').textContent='Edited · run to update'
};
function startDemo(){if(!first.hidden&&!presets.options.length)language(true)}
window.addEventListener('hashchange',startDemo);
startDemo();
