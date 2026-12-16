'use strict';
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const esc=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
const testOptions=new URLSearchParams(location.search);
const checkMode=testOptions.get('check')==='1';
const host=window.chrome.webview, pending=new Map();
let msgId=0, toastId=0, delayed=0, seq=0, previewSeq=0, mutating=false;
const state={db:null,kind:'all',label:null,rows:[],total:0,page:0,index:-1,info:null,order:'name',desc:false,file:false};
const kinds={all:['全部文件','files'],latest:['最新版本','clock'],images:['图像','picture'],code:['代码','code'],data:['数据','data'],docs:['文档','docs']};
const statusNames={verified:'已校验',index_only:'仅摘要',missing:'归档缺失',corrupt:'归档损坏',unavailable:'无法访问',current:'当前版本',absent:'源文件已移除',changed:'源文件已变更',history:'历史版本',last_seen:'上次采集',unknown:'未知'};
const types={images:'png jpg jpeg webp gif bmp heic tif tiff avif svg',code:'py pyw js jsx ts tsx m c cpp cs rs java go sh r ipynb html css h hpp',data:'csv tsv txt json jsonl xml toml yml yaml ini db sqlite3 xls xlsx npz npy dat mat',docs:'md tex doc docx pdf ppt pptx rtf'};
const typeFor=f=>Object.keys(types).find(key=>types[key].split(' ').includes(f.split('.').at(-1).toLowerCase()))||'file';
const basename=f=>f.split(/[\\/]/).at(-1);
const crop=hash=>hash.slice(0,8)+'…'+hash.slice(-6);
const selected=()=>state.rows[state.index];
const closeMenu=()=>$('#menu').hidden=true;
const errorMsg=e=>String(e?.message||e).slice(0,460);
function call(op,args={},extra){
 return new Promise((resolve,reject)=>{
  const id=++msgId;
  pending.set(id,{resolve,reject});
  try{
   if(extra)host.postMessageWithAdditionalObjects({op,id,args},[extra]);
   else host.postMessage({op,id,args});
  }catch(e){pending.delete(id);reject(e)}
 })
}
host.addEventListener('message',({data})=>{
 if(data.event==='busy'){notify('正在写入文件，完成后即可关闭');return}
 const item=pending.get(data.id);
 if(!item)return;
 pending.delete(data.id);
 if(data.error)item.reject(new Error(data.error));else item.resolve(data.data);
});
function notify(message){
 const t=$('#toast');
 t.textContent=message;t.hidden=false;
 clearTimeout(toastId);
 toastId=setTimeout(()=>t.hidden=true,3200);
}
function showError(e){
 if($('#sheet').open && $('#sheet .error'))$('#sheet .error').textContent=errorMsg(e);
 else notify(errorMsg(e))
}
window.addEventListener('unhandledrejection',e=>showError(e.reason));
function fmtSize(n){let i=0;while(n>=1024&&i<4){n/=1024;i++}return (i?n.toFixed(1):n)+' '+['B','KB','MB','GB','TB'][i]}
function fmtDate(val,long=false){
 const d=new Date(val),t=new Date(),pad=x=>String(x).padStart(2,'0');
 const time=`${pad(d.getHours())}:${pad(d.getMinutes())}`;
 if(long)return `${d.getFullYear()}/${pad(d.getMonth()+1)}/${pad(d.getDate())}  ${time}:${pad(d.getSeconds())}`;
 if(d.toDateString()===t.toDateString())return `今天 ${time}`;
 t.setDate(t.getDate()-1);
 if(d.toDateString()===t.toDateString())return `昨天 ${time}`;
 return `${d.getFullYear()}/${pad(d.getMonth()+1)}/${pad(d.getDate())}`
}
function timestamp(){
 const t=new Date();
 return new Date(t-t.getTimezoneOffset()*60000).toISOString().slice(0,19).replaceAll('-','').replaceAll(':','').replace('T','-')
}
function empty(title,sub='',symbol='search'){
 return `<div class="empty">${icon(symbol)}<b>${esc(title)}</b>${sub?`<span>${esc(sub)}</span>`:''}</div>`
}
function nav(){
 const db=state.db, libName=!db.repo?'未打开归档库':basename(db.repo.endsWith('\\.tracefs')?db.repo.slice(0,-9):db.repo);
 $('#libraryName').textContent=libName||'本地归档库';
 $('#library').title=db.repo;
 $('#librarySub').textContent=!db.repo?'选择归档库':`本地 · ${db.snaps.length} 个快照`;
 $('#scopeTitle').textContent=state.label?`快照 ${state.label}`:kinds[state.kind][0];
 $('#navigation').innerHTML='<h3>本机</h3><button id="diskNav">'+icon('search')+'<span>全磁盘</span><small id="driveCount"></small></button><h3>归档库</h3>'+Object.entries(kinds).map(([key,[name,k]])=>{
  const count=key==='all'?db.total:key==='latest'?'':(db.counts[key]||0);
  return `<button data-kind="${key}" class="${!state.label&&state.kind===key?'selected':''}">${icon(k)}<span>${name}</span><small>${count===''?'':count.toLocaleString()}</small></button>`
 }).join('')+'<h3>快照</h3>'+db.snaps.map((s,i)=>`<button class="snap ${state.label===s.label?'selected':''}" title="${esc(s.label+' · '+s.environment+' · '+fmtDate(s.created,true))}" data-snap="${i}">${icon('history')}<span>${esc(s.label)}</span><small>${esc(s.environment.replace(/^wsl:/,'').replace(/^local-/,'本地 '))}</small></button>`).join('');
}
function resetFilter(){
 if(state.disk)leaveDisk();
 state.kind='all';state.label=null;state.file=false;$('#query').value='';
}
function word(){
 const has=!!$('#query').value;
 $('#clearQuery').hidden=!has;$('#key').hidden=has;
}
async function activate(db,label=null){
 forgetResults();state.db=db;resetFilter();state.label=label;
 document.body.classList.remove('reveal');
 nav();await find();
}
async function changeLibrary(op, args={}){
 closeMenu();
 try{
  const db=await call(op,args);
  if(op==='start'&&!db.explicit&&!checkMode){state.db=db;await enterDisk()}
  else await activate(db)
 }
 catch(e){
  if(!state.db){
   $('#list').innerHTML=empty('无法打开归档库',errorMsg(e),'warning');
   $('#detail').innerHTML=empty('选择其他归档库','点击左下角切换，或新建快照。','folder')
  }else showError(e)
 }
}
function drawHeaders(){
 $('#columns').innerHTML=Object.entries({name:'名称',snap:'快照',time:'采集时间',size:'大小'}).map(([column,name])=>`<button data-sort="${column}" title="按${name}排序">${name}${state.order===column?icon(state.desc?'down':'up'):''}</button>`).join('')
}
function drawList(){
 const {rows,total,page}=state;
 drawHeaders();
 const list=$('#list');
 list.innerHTML=rows.length?rows.map((r,i)=>{
  const title=r.path.split('/').at(-1),dir=r.path.slice(0,-title.length).replace(/\/$/,'');
  const path=dir||r.environment.replace(/^local-/,'本地 ').replace(/^wsl:/,'WSL · ');
  return `<div class="row line" role="option" data-idx="${i}" id="row${i}" title="${esc(r.path)}">
   <div class="fileName">${fileArt(typeFor(title))}<div><span>${esc(title)}</span><small>${esc(path)}</small></div></div>
   <div class="snapshot">${esc(r.label)}</div>
   <time title="${esc(fmtDate(r.created,true))}">${esc(fmtDate(r.created))}</time>
   <span class="size">${fmtSize(r.size)}</span></div>`
 }).join(''):empty('没有匹配的文件',$('#query').value?'请尝试其他关键词或切换到全部文件':'这个范围内暂时没有文件');
 $('#total').textContent=`${total.toLocaleString()} 个文件版本`;
 $('#pages').hidden=total<=50;
 $('#page').textContent=`${page+1} / ${Math.ceil(total/50)}`;
 $('#prev').disabled=!page;
 $('#next').disabled=(page+1)*50>=total;
 list.scrollTop=0
}
async function find(page=0){
 if(state.disk)return diskFind(page);
 if(!state.db)return;
 clearTimeout(delayed);word();
 const current=++seq;previewSeq++;
 const {kind,label,order,desc,file}=state;
 const text=$('#query').value;
 state.index=-1;state.info=null;state.rows=[];
 $('#detail').replaceChildren();
 $('#restoreBar').hidden=true;
 if(!state.db.repo){
  drawList();
  $('#list').innerHTML=empty('还没有快照','新建快照或打开已有归档库','archive');
  $('#detail').innerHTML=empty('未选择文件','','docs');
  $('#list').ariaBusy='false';return
 }
 $('#list').ariaBusy='true';
 $('#total').textContent='正在查询…';
 const busy=setTimeout(()=>{if(seq===current){$('#list').innerHTML=empty('正在查询…');$('#detail').replaceChildren()}},160);
 try{
  const result=await call('find',{text,kind,label,order,desc,file,page});
  if(seq!==current)return;
  clearTimeout(busy);Object.assign(state,result);
  drawList();
  if(state.rows.length)await chooseRow(0);
  else $('#detail').innerHTML=empty('未选中文件','','docs')
 }catch(e){
  if(seq!==current)return;
  $('#list').innerHTML=empty('查询未完成',errorMsg(e),'warning');
  $('#detail').replaceChildren();$('#total').textContent='';$('#pages').hidden=true
 }finally{
  clearTimeout(busy);
  if(seq===current)$('#list').ariaBusy='false'
 }
}
async function chooseRow(i,live=false){
 if(state.disk)return diskSelect(i);
 if(!state.rows[i])return;
 const current=++previewSeq;
 state.index=i;state.info=null;
 const file=selected();
 $$('.row').forEach((r,n)=>{r.classList.toggle('selected',i===n);r.setAttribute('aria-selected',i===n)});
 $('#list').setAttribute('aria-activedescendant','row'+i);
 $('#row'+i)?.scrollIntoView({block:'nearest'});
 $('#restoreBar').hidden=true;
 const wait=setTimeout(()=>{if(current===previewSeq)$('#detail').innerHTML=empty(live?'正在核对 WSL…':'正在校验归档…','','clock')},95);
 try{
  const info=await call('inspect',{item:file,live});
  if(current!==previewSeq)return;
  state.info=info;
  drawDetail();
  if(live)notify('WSL · '+(statusNames[info.state]||info.state))
 }catch(e){
  if(current===previewSeq)$('#detail').innerHTML=empty('无法读取文件',errorMsg(e),'warning')
 }finally{clearTimeout(wait)}
}
function displayPath(loc){
 if(loc.length<=30)return loc;
 const sep=loc.includes('\\')?'\\':'/';
 const tail=loc.split(sep);
 while(tail.length>1&&tail.join(sep).length>29)tail.shift();
 return '…'+sep+tail.join(sep)
}
function syntax(text){
 const tokens=/("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|#[^\n]*|\b(?:if|import|from|as|for|in|def|class|elif|else|try|with|raise|while|return|True|False|None|break|and|or|not|pass|const|function|async|await)\b|\b\d+(?:\.\d+)?\b)/g;
 return text.split(tokens).map((s,i)=>{
  if(i%2===0)return esc(s);
  const tag=s[0]==='#'?'comment':s[0]==='"'||s[0]==="'"?'literal':/^\d/.test(s)?'number':'keyword';
  return `<span class="${tag}">${esc(s)}</span>`
 }).join('')
}
function content(full=false){
 const preview=state.info.preview;
 if(preview?.image)return `<img alt="归档图像" draggable="false" src="${preview.image}">`;
 if(preview?.table?.length&&!full)return '<div class="spread"><table>'+preview.table.slice(0,9).map((cells,i)=>`<tr><td>${i+1}</td>${cells.map(v=>`<td>${esc(v)}</td>`).join('')}</tr>`).join('')+'</table></div>';
 if(preview?.text!==undefined){
  const text=full?preview.text:preview.text.slice(0,900);
  return `<pre>${typeFor(selected().path)==='code'?syntax(text):esc(text)}${preview.cut?'\n…':''}</pre>`
 }
 return fileArt(typeFor(selected().path))
}
function same(){
 const hash=selected().sha256;
 resetFilter();nav();$('#query').value=hash;find()
}
function drawDetail(){
 const r=selected(), info=state.info, p=info.preview, ok=info.archive==='verified';
 const title=r.path.split('/').at(-1), ext=title.includes('.')?title.split('.').at(-1).toUpperCase():'';
 const meta=[ext?ext+' '+(kinds[typeFor(title)]?.[0]||'文件'):'文件',fmtSize(r.size)];
 if(p?.image)meta.push(`${p.w} × ${p.h}`);
 const live=r.environment.startsWith('wsl:')&&info.state!=='history';
 const matches=info.matches>1?'<button id="same" title="查看相同内容的全部记录">相同内容 · '+info.matches+' 个版本</button>':'';
 const loc=r.root+(r.environment.startsWith('wsl:')?'/':'\\')+r.path;
 const runs=info.runs.map((run,i)=>`<button class="run" data-run="${i}">${icon('run')}<b class="truncate">${esc(run.run)}</b><span class="dim truncate">${esc(run.label)} · ${esc(run.environment.replace(/^local-/,'本地 '))}</span><span class="spacer"></span>${icon('right')}</button>`).join('');
 const detail=$('#detail');detail.scrollTop=0;
 detail.innerHTML=`<div class="subhead">文件预览<button class="square" id="zoom" title="快速查看 · 空格">${icon('expand')}</button></div>
 <div class="preview" id="preview" title="快速查看">${content()}</div>
 <div class="fileTitle"><h2 class="truncate" title="${esc(title)}">${esc(title)}</h2><span class="state ${ok?'':'warn'}">${icon(ok?'verified':'warning')}${statusNames[info.archive]}</span></div>
 <p class="dim">${esc(meta.join('   ·   '))}</p>
 <div class="sectionHead">文件信息${live?'<button id="live">在线核对</button>':matches}</div>
 <div class="meta">
  <span>快照</span><div><b class="truncate">${esc(r.label)} · ${statusNames[info.state]}</b></div>
  <span>采集时间</span><div>${fmtDate(r.created,true)}</div>
  <span>原始路径</span><div><b dir="auto" class="truncate" title="${esc(loc)}">${esc(displayPath(loc))}</b><button class="square" id="copyPath" title="复制路径">${icon('copy')}</button></div>
  <span>SHA-256</span><div><b class="hash" title="${esc(r.sha256)}">${crop(r.sha256)}</b><button class="square" id="copy" title="复制完整 SHA-256">${icon('copy')}</button></div>
 </div>
 <div class="sectionHead">关联运行${info.runs.length?`<span class="dim">${info.runs.length} 条</span>`:''}</div>
 ${runs||'<p class="dim">没有匹配的成功运行记录</p>'}
 ${info.runs.length>1?'<p class="dim">多次运行的输出相同，无法唯一归因。</p>':''}`;
 $('#restoreBar').hidden=false;
 $('#copy').onclick=()=>copy(r.sha256,'已复制完整 SHA-256');
 $('#copyPath').onclick=()=>copy(loc,'已复制原始路径');
 $('#same')?.addEventListener('click',same);
 $('#live')?.addEventListener('click',()=>chooseRow(state.index,true));
 $('#preview').onclick=$('#zoom').onclick=zoom;
 $$('.run').forEach(b=>b.onclick=()=>evidence(info.runs[+b.dataset.run]));
}
async function copy(text,msg){
 await call('copy',{text});
 if($('#sheet').open){const msgBox=$('#sheet .copyMsg');if(msgBox)msgBox.textContent=msg}
 else notify(msg)
}
const sheet=$('#sheet');
function modal(title,body,actions='',large=false){
 closeMenu();$('#toast').hidden=true;
 sheet.className=large?'large':'';
 sheet.innerHTML=`<header><h2 class="truncate">${esc(title)}</h2><button class="square" id="dismiss" title="关闭">${icon('close')}</button></header>${body}<p class="error" role="alert"></p>${actions?`<div class="buttons"><button class="secondary" id="cancel">取消</button>${actions}</div>`:''}`;
 if(!sheet.open)sheet.showModal();
 if(large){
  const back=document.createElement('button');
  back.id='viewerBack';back.className='secondary';
  back.innerHTML=icon('left')+'返回结果';back.onclick=()=>sheet.close();
  sheet.querySelector('header').prepend(back)
 }
 $('#dismiss').onclick=()=>sheet.close();
 if($('#cancel'))$('#cancel').onclick=()=>sheet.close()
}
sheet.addEventListener('cancel',e=>{if(mutating)e.preventDefault()});
function zoom(){
 if(state.disk)return diskZoom();
 if(!state.info)return;
 const file=selected();
 modal(file.path.split('/').at(-1),`<div class="viewer">${content(true)}</div><div class="pathList">${esc(file.path)} · ${fmtSize(file.size)}<div class="hash">${esc(file.sha256)}</div>${state.info.preview?'':'<div>此文件暂不支持内容预览</div>'}</div>`,'',true)
}
function evidence(run){
 const reason={created:'新生成',changed:'内容改变',replaced:'文件已替换'};
 const roles={script:'脚本',input:'输入',output:'输出',config:'配置'};
 modal('运行 '+run.run,`<p>${esc(run.environment)}　·　${esc(run.label)}　·　${run.evidence==='observed'?'自动记录':'人工补录'}</p><br>`+
 run.files.map((f,i)=>`<div class="evidence"><span>${roles[f.role]||'文件'}</span><span>${esc(f.path)}${f.role==='output'&&run.changes?.[f.path]?`<small class="basis">${esc(reason[run.changes[f.path]])}</small>`:''}</span><button data-file="${i}" title="复制完整摘要">${esc(crop(f.sha256))}${icon('copy')}</button></div>`).join('')+'<p class="copyMsg dim">单击摘要即可复制</p>');
 $$('[data-file]').forEach(b=>b.onclick=()=>copy(run.files[+b.dataset.file].sha256,'已复制完整 SHA-256'))
}
function inputRow(id,title,initial='',pick='',placeholder=''){
 return `<label for="${id}">${title}</label><div class="formInput"><input id="${id}" spellcheck="false" autocomplete="off" value="${esc(initial)}" placeholder="${esc(placeholder)}">${pick?`<button data-dir="${id}" title="${pick}">选择…</button>`:''}</div>`
}
function bindPickers(){
 $$('[data-dir]').forEach(b=>b.onclick=async()=>{
  const path=await call('pickDir',{title:b.title});
  if(!path||!sheet.open)return;
  const field=$('#'+b.dataset.dir);
  field.value=path+(field.id==='target'?'\\TraceFS-'+timestamp():'');
  field.dispatchEvent(new Event('input',{bubbles:true}));field.focus();field.setSelectionRange(field.value.length,field.value.length)
 })
}
function val(id){return $('#'+id).value.trim()}
async function locked(work){
 if(mutating)return;
 mutating=true;
 const controls=$$('#sheet button,#sheet input').filter(b=>!b.disabled);
 controls.forEach(b=>b.disabled=true);
 $('#sheet .error').textContent='';
 try{await work()}catch(e){showError(e)}
 finally{mutating=false;controls.forEach(b=>b.disabled=false)}
}
function create(){
 const db=state.db;
 modal('新建快照',`<div class="segment"><button class="on" id="local">本地目录</button><button id="linux">WSL</button></div>
 <div id="distroWrap" hidden>${inputRow('distro','发行版','Ubuntu-24.04')}</div>
 ${inputRow('source','源目录','','选择要归档的项目目录','选择需要保存的项目文件夹')}
 ${inputRow('repo','归档库',db?.default||'','选择与源目录分开的归档库')}
 ${inputRow('label','快照名称','S'+timestamp())}
 <label><input id="only" type="checkbox">仅保存摘要索引</label>
 <p class="dim" id="limit">默认归档不超过 64 MiB 的单个文件，超出部分只记录摘要。</p>`,'<button class="primary" id="submit">创建快照</button>');
 const mode=linux=>{
  $('#linux').classList.toggle('on',linux);$('#local').classList.toggle('on',!linux);
  $('#distroWrap').hidden=!linux;$('[data-dir="source"]').hidden=linux;
  $('#source').value='';$('#source').placeholder=linux?'/home/用户名/项目':'选择需要保存的项目文件夹'
 };
 $('#linux').onclick=()=>mode(true);$('#local').onclick=()=>mode(false);
 $('#only').onchange=()=>$('#limit').textContent=$('#only').checked?'仅保存内容摘要，无法从摘要还原原始文件。':'默认归档不超过 64 MiB 的单个文件，超出部分只记录摘要。';
 bindPickers();
 $('#submit').onclick=()=>locked(async()=>{
  const distro=$('#distroWrap').hidden?'':val('distro'),label=val('label');
  if(!$('#distroWrap').hidden&&!distro)throw new Error('请填写发行版名称');
  const btn=$('#submit');btn.textContent='正在归档…';
  try{
   const next=await call('create',{source:val('source'),repo:val('repo'),label,distro,only:$('#only').checked});
   sheet.close();await activate(next,label);notify('已创建快照 '+label)
  }finally{btn.textContent='创建快照'}
 });
}
function restore(){
 if(!state.info)return;
 const item=selected();
 let whole=false,token=null;
 modal('恢复文件',`<p class="truncate">${esc(item.label)}　·　${esc(item.path)}</p><br>
 <div class="segment"><button class="on" id="one">单个文件</button><button id="whole">整份快照</button></div>
 ${inputRow('target','恢复到新目录','','选择父目录，将自动填写新目录名','选择父目录或填写一个新目录')}
 <p class="dim" >不会覆盖已有目录。确认恢复前会再次核对归档。</p>
 <section id="plan"></section>`,'<button class="primary" id="submit">预览并校验</button>');
 const reset=()=>{
  token=null;$('#submit').textContent='预览并校验';$('#plan').replaceChildren();$('#sheet .error').textContent='';
  $('#whole').classList.toggle('on',whole);$('#one').classList.toggle('on',!whole)
 };
 $('#target').oninput=reset;
 $('#whole').onclick=()=>{whole=true;reset()};$('#one').onclick=()=>{whole=false;reset()};
 bindPickers();
 $('#submit').onclick=()=>locked(async()=>{
  const btn=$('#submit');
  if(token){
   btn.textContent='正在恢复…';
   try{
    const result=await call('apply',{token});
    modal('恢复完成',`<p class="state">${icon('verified')} ${result.verified} 个文件已通过 SHA-256 校验</p><div class="pathList">${esc(result.target)}</div><div class="buttons"><button id="done" class="primary">完成</button></div>`);
    $('#done').onclick=()=>sheet.close()
   }catch(e){reset();throw e}
  }else{
   btn.textContent='正在核对…';
   try{
    const plan=await call('plan',{item,target:val('target'),whole});
    token=plan.token;
    const list=token?plan.paths:plan.issues.map(i=>i.path+' · '+statusNames[i.problem]);
    $('#plan').innerHTML=`<div class="pathList"><div class="planPath">${esc(val('target'))}</div><b class="${token?'state':'warn'}">${token?'预检通过，待恢复 '+plan.count+' 项':plan.issueCount+' 项无法恢复，未写入目标目录'}</b>${list.map(v=>`<div>${esc(v)}</div>`).join('')}${(token?plan.count:plan.issueCount)>100?'<div>仅显示前 100 项</div>':''}</div>`
   }finally{btn.textContent=token?'确认恢复':'预览并校验'}
  }
 })
}
function menu(cls,html){
 const el=$('#menu');
 if(!el.hidden&&el.className===cls){closeMenu();return false}
 el.className=cls;el.innerHTML=html;el.hidden=false;return true
}
function libraryMenu(){
 if(!menu('libraryMenu',`<p>${esc(state.db?.repo||'尚未选择归档库')}</p><hr><button id="openLib">${icon('folder')}打开归档库…</button><hr><button id="help">${icon('help')}使用说明</button>`))return;
 $('#openLib').onclick=async()=>{closeMenu();const path=await call('pickDir',{title:'打开归档库，选择包含 catalog.sqlite3 的目录'});if(path)await changeLibrary('open',{path})};
 $('#help').onclick=()=>{
  closeMenu();
  modal('TraceFS　'+state.db.version,`<p>按文件名、路径或后缀搜索。只记得画面时，选择「视觉搜图」。</p>
  <div class="pathList">ext:webp　仅查 WebP<div>path:results　按路径查找</div></div><br>
  <p>先创建快照，再按文件内容反查和恢复历史版本。</p><br>
  <p class="dim">Ctrl F 搜索　·　Ctrl N 新建快照　·　空格 预览　·　Esc 返回</p>`)
 }
}
function density(mode){
 document.body.classList.remove('compact','wide');
 if(['compact','wide'].includes(mode))document.body.classList.add(mode);
 localStorage.setItem('density',mode);
 closeMenu()
}
function optionMenu(){
 const selectedMode=localStorage.getItem('density')||'normal';
 if(!menu('options','<p>显示方式</p>'+[['normal','标准三栏'],['compact','紧凑列表'],['wide','大图预览']].map(([value,title])=>`<button data-mode="${value}">${title}<span class="spacer"></span>${value===selectedMode?icon('check'):''}</button>`).join('')+'<hr><button id="pickMore">'+icon('folder')+'打开归档库…</button>'))return;
 $$('[data-mode]').forEach(b=>b.onclick=()=>density(b.dataset.mode));
 $('#pickMore').onclick=()=>{libraryMenu();$('#openLib').click()}
}
async function selectFile(path){
 if(!path||!state.db)return;
 if(!state.db.repo){notify('请先打开归档库或新建快照');return}
 resetFilter();nav();state.file=true;$('#query').value=path;await find()
}
async function inputKey(e){
 if(e.isComposing||mutating)return;
 if(sheet.open){if(e.key===' '&&sheet.classList.contains('large')){e.preventDefault();sheet.close()}return}
 if(e.key==='Escape'){closeMenu();document.body.classList.remove('reveal');return}
 if(e.ctrlKey&&['o','f','n'].includes(e.key.toLowerCase())){
  e.preventDefault();
  if(e.key.toLowerCase()==='f'){$('#query').focus();$('#query').select()}
  if(e.key.toLowerCase()==='o')$('#choose').click();
  if(e.key.toLowerCase()==='n')create();return
 }
 if(e.target.tagName==='INPUT'&&e.key!=='ArrowDown')return;
 if(e.key===' '&&e.target.tagName!=='BUTTON'){e.preventDefault();zoom()}
 if(['ArrowDown','ArrowUp'].includes(e.key)){
  e.preventDefault();$('#list').focus();
  const i=state.index+(e.key==='ArrowDown'?1:-1);
  await chooseRow(Math.max(0,Math.min(state.rows.length-1,i)))
 }
}
function setup(){
 $$('[data-i]').forEach(el=>{el.innerHTML=icon(el.dataset.i);if(el.title)el.setAttribute('aria-label',el.title)});
 $('#boxIcon').innerHTML=folderArt;
 density(localStorage.getItem('density')||'normal');
 $$('[data-native]').forEach(b=>b.onclick=()=>call(b.dataset.native));
 $('#navigation').onclick=e=>{
  const b=e.target.closest('button');if(!b)return;
  forgetResults();
  if(b.id==='diskNav')return enterDisk();
  resetFilter();document.body.classList.remove('reveal');
  if(b.dataset.kind)state.kind=b.dataset.kind;
  if(b.dataset.snap)state.label=state.db.snaps[+b.dataset.snap].label;
  nav();find()
 };
 $('#list').onclick=e=>{const r=e.target.closest('[data-idx]');if(r&&+r.dataset.idx!==state.index)chooseRow(+r.dataset.idx)};
 $('#list').ondblclick=e=>{if(e.target.closest('[data-idx]'))zoom()};
 $('#columns').onclick=e=>{
  const b=e.target.closest('[data-sort]');if(!b)return;
  state.desc=state.order===b.dataset.sort?!state.desc:b.dataset.sort!=='name';state.order=b.dataset.sort;find()
 };
 $('#library').onclick=libraryMenu;$('#options').onclick=optionMenu;
 $('#showNav').onclick=()=>{document.body.classList.remove('collapsed');document.body.classList.add('reveal')};
 $('#hideNav').onclick=()=>{document.body.classList.add('collapsed');document.body.classList.remove('reveal')};
 $('#scrim').onclick=()=>document.body.classList.remove('reveal');
 $('#recover').onclick=restore;$('#create').onclick=create;
 $('#choose').onclick=async()=>{
  if(!state.db?.repo){notify('请先打开归档库或新建快照');return}
  await selectFile(await call('pickFile'))
 };
 $('#refresh').onclick=async()=>{
  if(state.disk)return diskRefresh();
  if(state.db?.repo){state.db=await call('open',{path:state.db.repo});nav();await find()}else await changeLibrary('start')
 };
 $('#prev').onclick=()=>find(state.page-1);$('#next').onclick=()=>find(state.page+1);
 $('#clearQuery').onclick=()=>{forgetResults();$('#query').value='';state.file=false;$('#query').focus();find()};
 $('#query').oninput=e=>{
  forgetResults();word();state.file=false;clearTimeout(delayed);
  if(!e.isComposing)delayed=setTimeout(()=>find(),190)
 };
 $('#query').onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)find()};
 document.addEventListener('keydown',inputKey);
 document.addEventListener('pointerdown',e=>{if(!e.target.closest('#menu,#library,#options'))closeMenu()});
 window.onblur=closeMenu;
 document.addEventListener('keydown',()=>document.body.classList.add('keyboard'),true);
 document.addEventListener('pointerdown',()=>document.body.classList.remove('keyboard'),true);
 document.ondragover=e=>{e.preventDefault();if(!sheet.open&&e.dataTransfer.types.includes('Files'))$('#drop').hidden=false};
 document.ondragleave=e=>{if(!e.relatedTarget)$('#drop').hidden=true};
 document.ondrop=async e=>{
  e.preventDefault();$('#drop').hidden=true;
  if(sheet.open)return;
  if(e.dataTransfer.files.length!==1){notify('请选择一个文件');return}
  const path=await call('dropFile',{},e.dataTransfer.files[0]);
  if(path)await selectFile(path);else notify('请拖入单个普通文件')
 };
}
async function diagnostics(){
 const delay=n=>new Promise(r=>setTimeout(r,n));
 const assert=(ok,what)=>{if(!ok)throw new Error(what)};
 const until=async name=>{
  for(let i=0;i<200;i++){if($(name))return;await delay(30)}
  throw new Error('Missing '+name+' '+($('#sheet .error')?.textContent||$('#toast').textContent))
 };
 try{
  assert(state.db?.demo && state.rows.length===9,'sample library '+($('#list').textContent||'').slice(0,100));
  assert(!$('#demo')&&state.db.version,'version and menu');
  assert(state.info.preview?.image&&state.info.runs.length===2,'image and attribution');
  await delay(350);await call('capture');
  await chooseRow(3);assert(state.info.preview?.text,'code preview');await delay(110);await call('capture');
  await chooseRow(6);assert($('.spread td'),'csv preview');
  await find();await delay(70);
  $('.run').click();assert($$('.evidence').length===3,'run roles');
  sheet.close();
  $('#recover').click();$('#whole').click();
  const dest=state.db.repo.slice(0,-9)+'\\验收-'+Date.now();
  $('#target').value=dest;
  $('#submit').click();await until('#plan .state');
  await delay(220);await call('capture');
  $('#one').click();assert(!$('#plan .state'),'old preview invalidated');
  $('#whole').click();$('#submit').click();await until('#plan .state');
  $('#submit').click();await until('#done');$('#done').click();
  await selectFile(dest+'\\loss.png');
  assert(state.rows.length===2&&state.info.runs.length===2,'file query');
  $('#clearQuery').click();
  await until('#row8');await until('#preview');
  $('#create').click();await delay(260);await call('capture');
  $('#source').value=dest;
  $('#repo').value=dest+'-库';$('#label').value='Test';
  $('#submit').click();
  for(let i=0;i<200&&(mutating||state.label!=='Test'||!state.info);i++)await delay(35);
  await until('#preview');assert(state.label==='Test'&&state.rows.length===3,'snapshot '+state.label+' '+state.rows.length);
  await changeLibrary('demo');
  if(testOptions.get('ai')==='1'){
   const ready=async selector=>{
    for(let n=0;n<3600;n++){
     if($(selector))return;
     const message=$('#sheet .error')?.textContent;
     if(message)throw new Error(message);
     await delay(50)
    }
    throw new Error('等待本机模型超时 '+selector)
   };
   $('#describe').click();await ready('#aiBuild:enabled');
   $('#aiBuild').click();await ready('#aiGo:enabled');
   $('#thought').value='青色的折线图，总体下降，中间有波动';
   $('#aiGo').click();await ready('article:nth-of-type(2) .mini img');
   assert($$('.pickVersion').length===3,'semantic result grouping');
   await delay(220);await call('capture');
   $$('.pickVersion').find(el=>el.querySelector('b').textContent==='W1').click();
   await ready('#same');
   assert(state.label==='W1'&&state.info.runs.length===2&&state.info.archive==='verified','exact semantic selection');
   assert(!$('#resultBack').hidden,'archive return button');
   $('#resultBack').click();await ready('.pickVersion');
   assert($('#thought').value.includes('青色')&&$$('.pickVersion').length===3,'archive return');
   sheet.close();await delay(60);await changeLibrary('demo')
  }
  await enterDisk();
  for(let n=0;n<80&&!(await disk('status')).ready;n++)await delay(40);
  $('#query').value='蓝色折线 ext:webp';
  $('#describe').click();
  assert(val('thought')==='蓝色折线 ext:webp','transfer format from disk query');
  await $('#aiGo').onclick();
  await until('#aiResults .mini img');
  const image=$('#aiResults .mini img');
  await image.decode();
  assert(image.naturalWidth===440&&image.src.startsWith('data:image/webp;'),'WebP thumbnail');
  assert($('#aiFormat').selectedOptions[0].textContent.includes('WebP'),'visible automatic filter');
  assert($$('#aiResults article').length===1&&$('#aiResults .lead b').textContent==='curve.WEBP','WebP only');
  if(testOptions.get('ai')==='1'){
   await $('#diskRank').onclick();
   assert($('#aiResults .caption')?.textContent&&$('#coverage').textContent.includes('已分析 1 张'),'WebP model '+$('#coverage').textContent)
  }
  await delay(260);await call('capture');
  const prevImage=$('#aiResults .mini img');
  $('#aiResults .mini').click();
  assert(picture.open&&sheet.open,'nested preview');
  $('#vlBack').click();await delay(80);
  assert(!picture.open&&sheet.open&&prevImage===$('#aiResults .mini img'),'exact disk result preserved');
  $('#aiResults .pickVersion').click();await until('#diskCopy');
  assert(!$('#resultBack').hidden,'disk return button');
  $('#resultBack').click();await delay(80);
  assert(prevImage===$('#aiResults .mini img')&&$('#thought').value==='蓝色折线 ext:webp','same disk search after details');
  $('#thought').value='蓝色折线';
  $('#aiFormat').value='gif';
  await $('#aiGo').onclick();
  assert(!$('#aiResults article')&&$('#coverage').textContent.includes('0 个候选'),'no GIF fallback');
  $('#aiFormat').value='webp';
  await $('#aiGo').onclick();
  assert($$('#aiResults article').length===1&&$('#aiResults .lead b').textContent==='curve.WEBP','format menu');
  sheet.close();
  $('#query').value='loss ext:png';await find();
  assert(state.total===2,'disk name query '+state.total);
  const v1=state.rows.findIndex(r=>basename(r.parent)==='V1');
  assert(v1>=0,'missing V1 sample');
  await chooseRow(v1);assert($('#preview img')&&$('#restoreBar').hidden,'disk preview');
  zoom();$('#viewerBack').click();await delay(50);
  assert(!sheet.open&&state.index===v1,'main preview return');
  $('#diskArchive').click();await until('#same');
  assert(!state.disk&&state.total===2,'back to archive by content');
  await changeLibrary('demo');
  const visualRoot=await call('visual',{action:'testRoot'});
  const visual=visualRoot?await checkVisual(visualRoot,assert,delay):null;
  await call('finished',{ok:true,version:state.db.version,returnToResults:true,versions:state.total,width:innerWidth,height:innerHeight,restored:3,matched:2,disk:true,
   webp:true,formatMenu:true,emptyFormat:true,webpModel:testOptions.get('ai')==='1',visual})
 }catch(e){await call('finished',{ok:false,reason:errorMsg(e),stack:e.stack,detail:$('#sheet .error')?.textContent||$('#toast').textContent})}
}
async function start(){
 setup();
 if(checkMode){
  await changeLibrary('start');
  if(!state.db||state.db.repo||state.db.total||$('#demo'))throw Error('Expected a clean start');
  await enterDisk();
  for(let n=0;n<50&&!(await disk('status')).ready;n++)await new Promise(r=>setTimeout(r,40));
  diskStatus(await disk('status'));
  await new Promise(r=>setTimeout(r,250));await call('capture')
 }
 await changeLibrary(checkMode?'demo':'start');
 if(checkMode)await diagnostics()
}
