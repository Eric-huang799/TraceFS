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
const pause=ms=>new Promise(r=>setTimeout(r,ms));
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
 $('#navigation').innerHTML='<h3>本机</h3><button id="unifiedNav" title="统一搜索 · Ctrl + K">'+icon('search')+'<span>统一搜索</span><small>Ctrl K</small></button><button id="diskNav">'+icon('folder')+'<span>全磁盘</span><small id="driveCount"></small></button><h3>归档库</h3>'+Object.entries(kinds).map(([key,[name,k]])=>{
  const count=key==='all'?db.total:key==='latest'?'':(db.counts[key]||0);
  return `<button data-kind="${key}" class="${!state.label&&state.kind===key?'selected':''}">${icon(k)}<span>${name}</span><small>${count===''?'':count.toLocaleString()}</small></button>`
 }).join('')+'<h3>快照<span class="hint">右键管理</span></h3>'+db.snaps.map((s,i)=>`<button class="snap ${state.label===s.label?'selected':''}" title="${esc(s.label+' · '+s.environment+' · '+fmtDate(s.created,true))}" data-snap="${i}">${icon('history')}<span>${esc(s.label)}</span><small>${esc(s.environment.replace(/^wsl:/,'').replace(/^local-/,'本地 '))}</small></button>`).join('');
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
 if(state.db?.repo!==db.repo){archiveViews.resetMonitor();archiveViews.resumeMonitor()}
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
 <div id="avChecks"><button id="fileHistory">${icon('history')}文件历史</button><button id="relations">${icon('run')}文件血缘</button></div>
 <div class="sectionHead">关联运行${info.runs.length?`<span class="dim">${info.runs.length} 条</span>`:''}</div>
 ${runs||'<p class="dim">没有匹配的成功运行记录</p>'}
 ${info.runs.length>1?'<p class="dim">多次运行的输出相同，无法唯一归因。</p>':''}`;
 $('#restoreBar').hidden=false;
 $('#copy').onclick=()=>copy(r.sha256,'已复制完整 SHA-256');
 $('#copyPath').onclick=()=>copy(loc,'已复制原始路径');
 $('#same')?.addEventListener('click',same);
 $('#live')?.addEventListener('click',()=>chooseRow(state.index,true));
 $('#preview').onclick=$('#zoom').onclick=zoom;
 $('#fileHistory').onclick=()=>archiveViews.history(r);
 $('#relations').onclick=()=>archiveViews.flow(r);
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
 const check=document.createElement('button');
 check.className='secondary';check.id='checkRun';check.textContent='检查实验材料';
 check.onclick=()=>archiveViews.checkRun(run);
 sheet.querySelector('.error').before(check);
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
function create(preset={}){
 const db=state.db;
 modal(preset.title||'新建快照',`<div class="segment"><button class="on" id="local">本地目录</button><button id="linux">WSL</button></div>
 <div id="distroWrap" hidden>${inputRow('distro','发行版','Ubuntu-24.04')}</div>
 ${inputRow('source','源目录',preset.source||'','选择要归档的项目目录','选择需要保存的项目文件夹')}
 ${inputRow('repo','归档库',preset.repo||db?.default||'','选择与源目录分开的归档库')}
 ${inputRow('label','快照名称',preset.label||'S'+timestamp())}
 <label><input id="only" type="checkbox">仅保存摘要索引</label>
 <label id="sizeChoice">单文件归档上限 <input class="avLimit" type="number" min="0" step="1" id="maxMiB" value="64"> MiB</label>
 <label><input id="bestEffort" type="checkbox">跳过链接、无法读取或正在变化的项目（整盘快照建议勾选）</label>
 <p class="dim" id="limit">超过上限的文件仅记录摘要。提高上限会增加磁盘占用。</p>`,'<button class="primary" id="submit">创建快照</button>');
 const mode=linux=>{
  $('#linux').classList.toggle('on',linux);$('#local').classList.toggle('on',!linux);
  $('#distroWrap').hidden=!linux;$('[data-dir="source"]').hidden=linux;
  $('#source').value='';$('#source').placeholder=linux?'/home/用户名/项目':'选择需要保存的项目文件夹';
  $('#bestEffort').disabled=linux;if(linux)$('#bestEffort').checked=false
 };
 $('#linux').onclick=()=>mode(true);$('#local').onclick=()=>mode(false);
 $('#only').onchange=()=>{$('#sizeChoice').hidden=$('#only').checked;$('#limit').textContent=$('#only').checked?'仅保存内容摘要，无法从摘要还原原始文件。':'超过上限的文件仅记录摘要。提高上限会增加磁盘占用。'};
 $('#source').oninput=()=>{if($('#distroWrap').hidden&&/^[A-Za-z]:[\\/]?$/.test(val('source')))$('#bestEffort').checked=true};
 bindPickers();
 if(/^[A-Za-z]:[\\/]?$/.test(val('source')))$('#bestEffort').checked=true;
 $('#submit').onclick=()=>{
  if(mutating)return;
  const distro=$('#distroWrap').hidden?'':val('distro');
  if(!$('#distroWrap').hidden&&!distro){showError(new Error('请填写发行版名称'));return}
  const label=val('label');
  const maxMiB=$('#only').checked?64:$('#maxMiB').valueAsNumber;
  if(!Number.isSafeInteger(maxMiB)||maxMiB<0){showError('单文件归档上限必须是非负整数');return}
  const params={maxMiB,source:val('source'),repo:val('repo'),label,distro,only:$('#only').checked,bestEffort:$('#bestEffort').checked};
  (async()=>{
   try{
    mutating=true;
    await call('createAsync',params);
    await watchTask('create',{repo:params.repo,label});
   }catch(e){mutating=false;showError(e)}
  })()
 };
}
async function runTask(kind,title,onDone){
 mutating=true;
 modal(title||'正在处理',`<p id="taskMessage">正在准备…</p><div id="taskDetail" class="pathList"></div><div class="buttons"><button class="secondary" id="taskCancel">取消</button><button class="secondary" id="taskClose" hidden>关闭</button></div>`);
 if($('#dismiss'))$('#dismiss').hidden=true;
 const show=t=>{
  $('#taskMessage').textContent=t.message||'正在处理…';
  const detail=t.total>0?`${t.done} / ${t.total}`:'';
  $('#taskDetail').textContent=detail;
 };
 let cancelAt=0;
 $('#taskCancel').onclick=async()=>{
  $('#taskCancel').disabled=true;
  cancelAt=Date.now();
  try{await call('cancelTask')}catch(e){}
  $('#taskMessage').textContent='正在取消…';
 };
 let finished=null;
 while(true){
  let t;
  try{t=await call('taskStatus')}catch(e){mutating=false;sheet.close();showError(e);return null}
  if(t&&t.kind===kind){
   show(t);
   if(!t.busy){finished=t;break}
  }
  if(cancelAt&&Date.now()-cancelAt>10000){
   $('#taskCancel').hidden=true;
   $('#taskClose').hidden=false;
   $('#taskClose').textContent='转到后台';
   $('#taskMessage').textContent='取消长时间没有响应；任务仍在后台运行。可以转到后台，稍后重新打开归档库查看结果；完成前不能开始新的整理任务。';
   $('#taskClose').onclick=()=>{
    mutating=false;sheet.close();
    notify('任务仍在后台运行；完成后会在本窗口提示');
    if(onDone)watchBackground(kind,onDone);
   };
   return null;
  }
  await pause(250);
 }
 if(!finished){mutating=false;sheet.close();showError(new Error('任务状态丢失'));return null}
 if(finished.error){
  mutating=false;
  $('#taskCancel').hidden=true;
  $('#taskClose').hidden=false;
  $('#taskMessage').textContent='操作失败：'+finished.error;
  $('#taskClose').onclick=()=>sheet.close();
  return null;
 }
 mutating=false;
 sheet.close();
 return finished;
}
async function watchBackground(kind,onDone){
 const deadline=Date.now()+15*60*1000;
 while(Date.now()<deadline){
  let t;
  try{t=await call('taskStatus')}catch(e){notify('后台任务状态不可用：'+errorMsg(e));return}
  if(t&&t.kind===kind&&!t.busy){
   if(t.error){notify('后台任务失败：'+t.error);return}
   try{await onDone(t)}catch(e){notify('后台任务完成，但界面刷新失败：'+errorMsg(e))}
   return;
  }
  await pause(1500);
 }
 notify('后台任务仍未结束，请稍后重试');
}
async function watchTask(kind,ctx){
 const titles={create:'创建快照',delete:'删除快照',gc:'清理归档库'};
 const finished=await runTask(kind,titles[kind]||'正在处理',t=>finishTask(kind,ctx,t));
 if(!finished)return;
 await finishTask(kind,ctx,finished);
}
async function finishTask(kind,ctx,t){
 const result=t.result||{};
 try{
  if(kind==='create'){
   if(t.cancelled||!t.result){notify('已取消创建快照；本次快照未提交，残留对象可用归档库清理回收');return}
   const db=await call('open',{path:ctx.repo});
   await activate(db,ctx.label);
   const skipped=result.skipped||0;
   notify('已创建快照 '+ctx.label+(result.index_only?`，${result.index_only} 项仅摘要`:'')+(skipped?`，跳过 ${skipped} 项，可在快照详情中查看`:''));
  }else if(kind==='delete'){
   if(t.cancelled&&!result.snapshot_removed){notify('已取消删除快照');return}
   await refreshIndex(ctx.keepLabel);
   notify(`已删除快照 ${ctx.label}`+(result.freed?`，释放 ${fmtSize(result.freed)}`:'')+(result.failed?.length?`，${result.failed.length} 个对象未能删除`:'')+(result.cancelled?'；对象清理已取消，可稍后用清理功能回收':'')+(result.vacuum_error?`；SQLite 压缩失败：${result.vacuum_error}`:''));
  }else if(kind==='gc'){
   if(t.cancelled&&!t.result){notify('已取消清理');return}
   await refreshIndex(ctx.keepLabel);
   notify(`已清理 ${result.removed||0} 个对象，释放 ${fmtSize(result.removed_bytes||0)}`+(result.cancelled?'；已取消，剩余对象可再次清理':'')+(result.failed?.length?`，${result.failed.length} 个未能删除`:''));
  }
 }catch(e){showError(e)}
}
async function refreshIndex(keep=null){
 if(!state.db?.repo)return;
 const query=$('#query').value,kind=state.kind,file=state.file;
 const db=await call('open',{path:state.db.repo});
 const label=keep&&db.snaps.some(s=>s.label===keep)?keep:null;
 await activate(db,label);
 if(query)$('#query').value=query;
 state.kind=kind;state.file=file;
 word();
 await find();
}
function openSnapshot(label){
 forgetResults();resetFilter();document.body.classList.remove('reveal');
 state.label=label;nav();find()
}
async function snapshotDetails(label){
 let info;try{info=await call('snapshotInfo',{label})}catch(e){showError(e);return}
 const rows=[['环境',info.environment],['根目录',info.root],['采集时间',fmtDate(info.created,true)],
  ['文件版本',diskCount(info.files)],['不同内容',diskCount(info.unique)],
  ['已归档 / 仅摘要',info.archived+' / '+info.index_only],
  ['归档占用',fmtSize(info.bytes)],['删除可释放',fmtSize(info.reclaimable)],
  ['与其它快照共享',fmtSize(info.shared)],['关联运行',info.runs+' 条'],['采集时跳过',info.skipped+' 项']];
 const skipped=info.skipped_sample?.length?`<p class="dim">部分跳过项目：</p><div class="pathList">${info.skipped_sample.map(x=>`<div>${esc(x.path)}　·　${esc(x.reason)}</div>`).join('')}</div>`:'';
 modal('快照详情',`<p><b>${esc(info.label)}</b></p><div class="pathList">${rows.map(([k,v])=>`<div><span class="dim">${esc(k)}</span>　${esc(String(v))}</div>`).join('')}</div>${skipped}`);
}
function snapshotRename(label){
 modal('重命名快照',`<p class="truncate">${esc(label)}</p>${inputRow('newLabel','新名称',label)}`,'<button class="primary" id="submit">重命名</button>');
 $('#newLabel').focus();$('#newLabel').select();
 $('#submit').onclick=()=>locked(async()=>{
  const name=val('newLabel');
  await call('renameSnapshot',{label,name});
  sheet.close();
  await refreshIndex(state.label===label?name:state.label);
  notify('已重命名为 '+name)
 });
}
async function snapshotDelete(label){
 let info;try{info=await call('snapshotInfo',{label,forDelete:true})}catch(e){showError(e);return}
 modal('删除快照',`<p><b>${esc(label)}</b>　·　${diskCount(info.files)} 个文件　·　占用 ${fmtSize(info.bytes)}</p>
 <p>删除后可释放约 <b>${fmtSize(info.reclaimable)}</b>；与其它快照共享的 ${fmtSize(info.shared)} 会保留。</p>
 <label><input id="keepObjects" type="checkbox">保留归档对象（只删除快照记录，不立即释放空间，可用「统计与清理」回收）</label>
 <p class="dim">此操作不可撤销。该快照的版本、运行记录和跳过记录会一并移除。</p>`,'<button class="primary danger" id="submit">确认删除</button>');
 $('#submit').onclick=()=>{
  if(mutating)return;
  (async()=>{
   try{
    mutating=true;
    await call('deleteSnapshotAsync',{label,confirmation:info.confirmation,keepObjects:$('#keepObjects').checked});
    await watchTask('delete',{label,keepLabel:state.label===label?null:state.label});
   }catch(e){mutating=false;showError(e)}
  })()
 };
}
function restoreDialog({item=null,label=null,whole=false,wholeOnly=false,target='',plan=null}={}){
 const title=wholeOnly?'恢复整份快照':'恢复文件';
 const head=item?`<p class="truncate">${esc(item.label)}　·　${esc(item.path)}</p><br>`:
  `<p class="truncate">${esc(label)}</p><br>`;
 const toggle=wholeOnly?'':`<div class="segment"><button class="${whole?'':'on'}" id="one">单个文件</button><button class="${whole?'on':''}" id="whole">整份快照</button></div>`;
 modal(title,`${head}${toggle}
 ${inputRow('target','恢复到新目录',target||'','选择父目录，将自动填写新目录名','选择父目录或填写一个新目录')}
 <p class="dim">不会覆盖已有目录。确认恢复前会再次核对归档。</p>
 <section id="plan"></section>`,'<button class="primary" id="submit">预览并校验</button>');
 const showPlan=p=>{
  if(!p){$('#plan').replaceChildren();$('#submit').textContent='预览并校验';return}
  const token=p.token;
  const list=token?p.paths:p.issues.map(i=>i.path+' · '+statusNames[i.problem]);
  $('#plan').innerHTML=`<div class="pathList"><div class="planPath">${esc(val('target'))}</div><b class="${token?'state':'warn'}">${token?'预检通过，待恢复 '+p.count+' 项':p.issueCount+' 项无法恢复，未写入目标目录'}</b>${list.map(v=>`<div>${esc(v)}</div>`).join('')}${(token?p.count:p.issueCount)>100?'<div>仅显示前 100 项</div>':''}</div>`;
  $('#submit').textContent=token?'确认恢复':'预览并校验';
 };
 showPlan(plan);
 let currentPlan=plan;
 const reset=()=>{
  currentPlan=null;showPlan(null);$('#sheet .error').textContent='';
  if($('#whole'))$('#whole').classList.toggle('on',whole);
  if($('#one'))$('#one').classList.toggle('on',!whole);
 };
 $('#target').oninput=reset;
 if($('#whole'))$('#whole').onclick=()=>{whole=true;reset()};
 if($('#one'))$('#one').onclick=()=>{whole=false;reset()};
 bindPickers();
 const finishApply=(done,targetPath)=>{
  if(done.cancelled||!done.result){
   notify('已取消恢复，目标目录未写入');
   restoreDialog({item,label,whole,wholeOnly,target:targetPath});
   return;
  }
  const result=done.result;
  modal('恢复完成',`<p class="state">${icon('verified')} ${result.verified} 个文件已通过 SHA-256 校验</p><div class="pathList">${esc(result.target)}</div><div class="buttons"><button id="done" class="primary">完成</button></div>`);
  $('#done').onclick=()=>sheet.close();
 };
 const finishPlan=(finished,targetPath)=>{
  if(finished.cancelled||!finished.result){
   notify('已取消恢复预检');
   restoreDialog({item,label,whole,wholeOnly,target:targetPath});
   return;
  }
  restoreDialog({item,label,whole,wholeOnly,target:targetPath,plan:finished.result});
 };
 $('#submit').onclick=async()=>{
  if(mutating)return;
  const targetPath=val('target');
  try{
   mutating=true;
   if(currentPlan?.token){
    await call('restoreApplyAsync',{token:currentPlan.token});
    const done=await runTask('restore','正在恢复文件',t=>finishApply(t,targetPath));
    if(!done)return;
    finishApply(done,targetPath);
    return;
   }
   await call('restorePlanAsync',{item,target:targetPath,whole,label});
   const finished=await runTask('restorePlan','正在核对归档',t=>finishPlan(t,targetPath));
   if(!finished)return;
   finishPlan(finished,targetPath);
  }catch(e){mutating=false;showError(e)}
 };
}
function snapshotRestore(label){
 restoreDialog({label,whole:true,wholeOnly:true});
}
function snapshotAgain(snap){
 if(snap.environment!=='local'){notify('只能为本地快照再次创建');return}
 create({title:'新建快照',source:snap.root,repo:state.db.repo})
}
function snapshotMenu(index,x,y){
 const snap=state.db?.snaps?.[index];if(!snap)return;
 closeMenu();
 if(!menu('snapMenu',`<p>${esc(snap.label)}　·　${esc(snap.environment)}</p>
  <button id="snapOpen">${icon('search')}仅在此快照中搜索</button>
  <button id="snapDetails">${icon('info')}快照详情…</button>
  <button id="snapCompare">${icon('history')}对比快照…</button>
  <button id="snapDocs">${icon('docs')}搜索快照正文…</button>
  <button id="snapRestore">${icon('restore')}恢复整份快照…</button>
  <button id="snapRename">${icon('edit')}重命名…</button>
  <button id="snapCopy">${icon('copy')}复制标签</button>
  <button id="snapAgain">${icon('plus')}对同一目录再建快照…</button>
  <hr><button id="snapDelete" class="danger">${icon('trash')}删除快照…</button>`))return;
 const el=$('#menu');
 el.style.left=Math.max(8,Math.min(x,innerWidth-244))+'px';
 el.style.top=Math.max(8,Math.min(y,innerHeight-el.offsetHeight-8))+'px';
 $('#snapOpen').onclick=()=>{closeMenu();openSnapshot(snap.label)};
 $('#snapDetails').onclick=()=>{closeMenu();snapshotDetails(snap.label)};
 $('#snapCompare').onclick=()=>archiveViews.choose(snap.label);
 $('#snapDocs').onclick=()=>archiveViews.documents(snap.label);
 $('#snapRestore').onclick=()=>{closeMenu();snapshotRestore(snap.label)};
 $('#snapRename').onclick=()=>{closeMenu();snapshotRename(snap.label)};
 $('#snapCopy').onclick=()=>{copy(snap.label,'已复制快照标签');closeMenu()};
 $('#snapAgain').onclick=()=>{closeMenu();snapshotAgain(snap)};
 $('#snapDelete').onclick=()=>{closeMenu();snapshotDelete(snap.label)};
}
async function libraryCleanup(){
 if(!state.db?.repo)return;
 const repo=state.db.repo;
 const finishPreview=finished=>{
  if(state.db?.repo!==repo||sheet.open){notify('请重新打开归档库统计');return}
  if(finished.cancelled||!finished.result){notify('已取消统计');return}
  cleanupDialog(repo,finished.result);
 };
 try{
  mutating=true;
  await call('gcPreviewAsync');
  const finished=await runTask('gcPreview','正在统计归档库',finishPreview);
  if(!finished)return;
  finishPreview(finished);
 }catch(e){mutating=false;showError(e)}
}
function cleanupDialog(repo,preview){
 modal('归档库统计与清理',`<p class="truncate">${esc(repo)}</p>
 <div class="pathList">
  <div>快照 ${state.db.snaps.length} 个</div>
  <div>文件版本 ${diskCount(state.db.total||0)} 个</div>
  <div>无引用内容记录 ${diskCount(preview.contents)} 条</div>
  <div>可清理对象 ${diskCount(preview.objects)} 个，共 ${fmtSize(preview.bytes)}</div>
  <div>缺失对象 ${diskCount(preview.missing)} 个</div>
 </div>
 ${preview.missing?`<p class="warn">有 ${preview.missing} 个已归档对象缺失；记录不会被自动删除，请检查归档库。</p>`:''}
 <p class="dim">清理只删除没有被任何快照引用的对象，不改动其它内容。</p>`,'<button class="primary" id="submit">清理未引用对象</button>');
 $('#submit').disabled=!preview.objects&&!preview.contents;
 $('#submit').onclick=()=>{
  if(mutating)return;
  if(state.db?.repo!==repo){showError('归档库已变化，请重新统计');return}
  (async()=>{
   try{
    mutating=true;
    await call('gcAsync');
    await watchTask('gc',{keepLabel:state.label});
   }catch(e){mutating=false;showError(e)}
  })()
 };
}
function restore(){
 if(!state.info)return;
 const item=selected();
 restoreDialog({item});
}
function menu(cls,html){
 const el=$('#menu');
 if(!el.hidden&&el.className===cls){closeMenu();return false}
 el.className=cls;el.innerHTML=html;
 el.style.left=el.style.top=el.style.bottom=el.style.right='';
 el.hidden=false;return true
}
function libraryMenu(){
 if(!menu('libraryMenu',`<p>${esc(state.db?.repo||'尚未选择归档库')}</p><hr><button id="openLib">${icon('folder')}打开归档库…</button>
  <button id="libCompare">${icon('history')}对比快照…</button>
  <button id="libDocs">${icon('docs')}搜索快照正文…</button>
  <button id="libHealth">${icon('verified')}归档库体检…</button>
  <button id="libProtect">${icon('clock')}自动保护…</button>
  <button id="verifyBundle">${icon('verified')}校验实验材料包…</button>
  <button id="libClean">${icon('info')}归档库统计与清理…</button><hr><button id="help">${icon('help')}使用说明</button>`))return;
 $('#openLib').onclick=async()=>{closeMenu();const path=await call('pickDir',{title:'打开归档库，选择包含 catalog.sqlite3 的目录'});if(path)await changeLibrary('open',{path})};
 $('#libCompare').onclick=()=>archiveViews.choose();
 $('#libDocs').onclick=()=>archiveViews.documents(state.label);
 $('#libHealth').onclick=()=>{closeMenu();archiveViews.health()};
 $('#libProtect').onclick=()=>{closeMenu();archiveViews.protect()};
 $('#verifyBundle').onclick=()=>{closeMenu();reproduceUI.verify()};
 $('#libClean').onclick=()=>{closeMenu();libraryCleanup()};
 $('#help').onclick=()=>{
  closeMenu();
  modal('TraceFS　'+state.db.version,`<p>按文件名、路径或后缀搜索。${state.edition.visual?'只记得画面时，选择「视觉搜图」。':''}</p>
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
 if(!menu('options','<p>显示方式</p>'+[['normal','标准三栏'],['compact','紧凑列表'],['wide','大图预览']].map(([value,title])=>`<button data-mode="${value}">${title}<span class="spacer"></span>${value===selectedMode?icon('check'):''}</button>`).join('')+'<hr><button id="pickMore">'+icon('folder')+'打开归档库…</button><button id="mcpOpen">'+icon('code')+'Agent 接入（MCP）…</button>'))return;
 $('#menu').insertAdjacentHTML('beforeend','<button id="permissionsOpen">'+icon('verified')+'Agent 权限管理…</button>');
 $('#permissionsOpen').onclick=()=>{closeMenu();openPermissions()};
 $('#menu').insertAdjacentHTML('beforeend','<hr><button id="aboutEdition">'+icon('info')+'版本与硬件…</button>');
 $('#aboutEdition').onclick=showEdition;
 $$('[data-mode]').forEach(b=>b.onclick=()=>density(b.dataset.mode));
 $('#pickMore').onclick=()=>{libraryMenu();$('#openLib').click()};
 $('#mcpOpen').onclick=()=>{closeMenu();openMcp()};
}
function showEdition(){
 const d=state.edition,h=d.hardware||{},gib=n=>n?(n/1024).toFixed(1)+' GiB':'未检测到';
 const rows=[['安装档位',d.edition],['实际运行',d.tier],['本机推荐',d.recommended],
   ['处理器',h.cpu_count?h.cpu_count+' 个逻辑处理器':'未检测到'],['系统内存',gib(h.ram_mib)],
   ['显示设备',h.name||'未检测到'],['独立显存',gib(h.vram_mib)],
   ['视觉检索',!d.visual?'关闭':d.tier==='Dorian'?'按需使用本机模型':'可使用本机模型'],
   ['Qwen 下载',d.qwen_download?'手动启用':'关闭']];
 modal('TraceFS · '+state.db.version,`<dl id="editionRows">${rows.map(([a,b])=>`<dt>${esc(a)}</dt><dd>${esc(b)}</dd>`).join('')}</dl>
  <p>${esc(d.reason||'程序根据本机可用资源调整运行参数。')}</p>`)
}
async function openMcp(){
 try{mcpDialog(await call('mcp',{action:'status'}))}catch(e){showError(e)}
}
function mcpDialog(s){
 const row=(id,title,hint,value)=>{
  const path=esc(value||'');
  return `<label class="mcpCheck"><input id="${id}On" type="checkbox" ${value?'checked':''}>${title}<span class="hint">${hint}</span></label><div class="formInput"><input id="${id}" spellcheck="false" autocomplete="off" value="${path}" placeholder="选择或填写绝对路径"><button data-dir="${id}" title="选择授权目录">选择…</button></div>`
 };
 const states=s.states||[];
 const statePicker=states.length>1?`<label class="mcpCheck">Skill 授权位置</label><div class="formInput"><select id="mcpState">${states.map(x=>`<option value="${esc(x.path)}" ${x.path===s.skill_state?'selected':''}>${esc(x.label)}${x.exists?'（已配置）':'（未配置）'}</option>`).join('')}</select></div><p class="dim">发现 ${states.length} 个 TraceFS Skill 授权位置；本次只修改选中的这一份。</p>`:'';
 const prompt=s.prompt?`<p class="dim">把下面的提示词粘贴给你自己的 Agent，由它按自己的客户端格式完成接入；TraceFS 不会写入任何客户端配置，也不会监听端口。</p><textarea id="mcpPrompt" readonly>${esc(s.prompt)}</textarea><div class="buttons" style="margin-top:8px"><button class="secondary" id="mcpCopy">${icon('copy')}复制提示词</button><button class="secondary" id="mcpCopyConfig">复制配置 JSON</button></div>`:'<p class="dim">当前关闭：不会在本机生成 MCP 提示词或配置片段。勾选开关、选择范围并保存后才会生成。</p>';
 const until=s.expires_at&&!s.expired?new Date(s.expires_at).toLocaleString():'';
 modal('Agent 接入（MCP）',`<p class="dim">启用并保存后会生成新的受管配置。请将新配置复制到客户端并重新连接，旧的受管配置随即失效。</p>
 <p class="dim">关闭受管 MCP 会保留 Skill 授权。旧版或手动指定目录的服务需在客户端中单独停用。</p>
 <label class="mcpCheck"><input id="mcpEnabled" type="checkbox" ${s.enabled?'checked':''}>允许受管 MCP 访问并生成配置</label>
 ${statePicker}
 <div class="pathList"><div>Agent：${esc(s.agent_exe)}</div><div>共享 Skill 授权：${esc(s.scopes_file)}</div><div class="dim">授权范围会同时写入 Skill 的 scopes.json；MCP 与 Skill 共用这些范围。</div></div>
 ${row('mcpFolder','文件夹','查找文件名',s.scopes.folder)}
 ${state.edition.visual||s.scopes.gallery?row('mcpGallery','图库',state.edition.visual?'在已建索引的图库中搜图':'此档不提供视觉工具，可移除原授权',s.scopes.gallery):''}
 ${row('mcpRepo','归档库','归档查询、反查、快照对比、文件历史、血缘',s.scopes.repo)}
 <label for="mcpDuration">受管 MCP 和 Skill 共享有效期</label>
 <select id="mcpDuration" class="tfPermSelect">
 ${until?`<option value="-1">沿用至 ${esc(until)}</option>`:''}
 ${s.expired?'<option value="-1">已过期，重新授权请选择有效期</option>':''}
 <option value="0">长期，直到手动撤销</option><option value="60">1 小时</option><option value="480">8 小时</option><option value="1440">24 小时</option><option value="10080">7 天</option>
 </select>
 <label class="mcpCheck"><input id="mcpSnapshot" type="checkbox" ${s.scopes.snapshot&&!s.expired?'checked':''}>允许 Agent 建立快照<span class="hint">需要文件夹和归档库，不能删除或恢复</span></label>
 <p class="dim">仅授权必要的目录。可在「Agent 权限管理」中单独撤销快照许可或清除共享授权。</p>
 ${prompt}`,'<button class="primary" id="submit">保存</button>');
 bindPickers();
 if($('#mcpState'))$('#mcpState').onchange=()=>locked(async()=>{
  mcpDialog(await call('mcp',{action:'status',skill_state:$('#mcpState').value}));
 });
 ['mcpFolder','mcpGallery','mcpRepo'].forEach(id=>{
  const field=$('#'+id);
  if(!field)return;
  field.oninput=()=>{if(field.value.trim())$('#'+id+'On').checked=true};
 });
 if($('#mcpCopy'))$('#mcpCopy').onclick=()=>copy(s.prompt,'接入提示词已复制');
 if($('#mcpCopyConfig'))$('#mcpCopyConfig').onclick=()=>copy(s.config,'MCP 配置已复制');
 $('#submit').onclick=()=>locked(async()=>{
  const folder=$('#mcpFolderOn').checked?val('mcpFolder'):'';
  const gallery=$('#mcpGalleryOn')?.checked?val('mcpGallery'):'';
  const repo=$('#mcpRepoOn').checked?val('mcpRepo'):'';
  const next=await call('mcp',{action:'save',enabled:$('#mcpEnabled').checked,folder,gallery,repo,snapshot:$('#mcpSnapshot')?.checked||false,duration_minutes:Number($('#mcpDuration').value),skill_state:$('#mcpState')?.value||s.skill_state||''});
  mcpDialog(next);
 });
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
 if(e.ctrlKey&&e.key.toLowerCase()==='k'){e.preventDefault();openUnified();return}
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
  if(b.id==='unifiedNav')return openUnified();
  forgetResults();
  if(b.id==='diskNav')return enterDisk();
  resetFilter();document.body.classList.remove('reveal');
  if(b.dataset.kind)state.kind=b.dataset.kind;
  if(b.dataset.snap)state.label=state.db.snaps[+b.dataset.snap].label;
  nav();find()
 };
 $('#navigation').oncontextmenu=e=>{
  const b=e.target.closest('.snap');if(!b)return;
  e.preventDefault();snapshotMenu(+b.dataset.snap,e.clientX,e.clientY)
 };
 $('#navigation').onkeydown=e=>{
  const b=e.target.closest?.('.snap');if(!b)return;
  if(e.key==='ContextMenu'||(e.shiftKey&&e.key==='F10')){
   e.preventDefault();const r=b.getBoundingClientRect();
   snapshotMenu(+b.dataset.snap,r.left+24,r.bottom-6)
  }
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
 $('#recover').onclick=restore;$('#create').onclick=()=>create();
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
  assert(!!state.edition.edition&&$('#visualSearch').hidden===!state.edition.visual,'edition and visual scope');
  showEdition();assert($('#editionRows').textContent.includes(state.edition.tier),'edition details');
  sheet.close();
  assert(!$('#demo')&&state.db.version,'version and menu');
  assert(state.info.preview?.image&&state.info.runs.length===2,'image and attribution');
  await delay(350);await call('capture');
  await chooseRow(3);assert(state.info.preview?.text,'code preview');await delay(110);await call('capture');
  await chooseRow(6);assert($('.spread td'),'csv preview');
  await find();await delay(70);
  $('.run').click();assert($$('.evidence').length===3,'run roles');
  $('#checkRun').click();await until('.avMaterial');
  assert($$('.avMaterial').length===3,'run material verification');
  $('#rpExport').click();await until('#rpTarget');
  $('#rpTarget').value=state.db.repo.slice(0,-9)+'\\复现检查-'+Date.now();
  $('#rpSubmit').click();await until('#rpCopy');
  assert($('.rpDigest').textContent.length===64,'experiment export');
  $('#rpVerify').click();$('#rpSubmit').click();await until('.rpDigest');
  assert($('#sheet h2').textContent==='材料校验通过','bundle verification');
  sheet.close();
  $('#unifiedNav').click();$('#uText').value='loss';await $('#uSearch').onclick();
  assert(['disk','archive','documents'].every(k=>document.querySelector('[data-source="'+k+'"]')),'unified results '+$('#uRows').textContent.slice(0,100));
  await delay(260);await call('capture');
  $('[data-source="documents"]').click();await until('.avPreview');
  $('.avBack').click();await until('[data-source="archive"]');
  sheet.close();
  $('#fileHistory').click();await until('.avTime');
  assert($$('.avTime').length>=1,'version timeline');
  sheet.close();
  $('#relations').click();await until('[data-edge]');
  await delay(240);await call('capture');
  $('[data-edge]').click();await until('#avFocus');
  sheet.close();
  archiveViews.choose('V2');$('#avGo').click();await until('.avChange');
  assert($$('.avChange').length===2,'compare V1 and V2');
  await delay(240);await call('capture');
  $$('.avChange').find(el=>el.textContent.includes('plot.py')).click();await until('.avDiff');
  assert($('.avDiff .del')&&$('.avDiff .add'),'file diff');
  await delay(240);await call('capture');
  $('.avBack').click();$$('.avChange').find(el=>el.textContent.includes('loss.png')).click();
  await until('.avPreview img');assert($$('.avPreview img').length===2,'image pair');
  await delay(240);await call('capture');
  sheet.close();
  archiveViews.documents('V1');$('#avQuery').value='color';$('#avSearch').click();
  await until('.avMatch');assert($('.avMatch').textContent.includes('plot.py'),'snapshot content');
  sheet.close();await archiveViews.health();await until('.avResult.ok');
  await delay(240);await call('capture');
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
  for(let i=0;i<300&&(mutating||state.label!=='Test'||state.rows.length!==3);i++)await delay(35);
  await until('#preview');assert(state.label==='Test'&&state.rows.length===3,'snapshot '+state.label+' '+state.rows.length);
  await archiveViews.protect();
  $('#avSource').value=dest;
  await $('#avStart').onclick();
  await until('#avStop');
  let timer;
  for(let n=0;n<100;n++){
   timer=await call('protect');
   if(!timer.busy)break;
   await delay(50)
  }
  assert(timer.active&&!timer.changed&&timer.cycles===1&&timer.label==='Test','unchanged protection pass');
  await $('#avStop').onclick();sheet.close();
  for(let n=0;n<100&&(await call('protect')).active;n++)await delay(30);
  assert(!(await call('protect')).active,'stop protection');
  await archiveViews.protect();$('#avBackground').click();$('#avSource').value=dest;
  await $('#avStart').onclick();await until('#avStop');
  try{
   for(let n=0;n<140;n++){
    timer=await call('protect');
    if(!timer.busy&&timer.cycles)break;
    await delay(65)
   }
   assert(timer.background&&timer.active&&timer.cycles===1&&!timer.error,'independent background timer')
  }finally{if($('#avStop'))await $('#avStop').onclick();sheet.close()}
  for(let n=0;n<120&&(await call('protect')).active;n++)await delay(50);
  assert(!(await call('protect')).active,'stop background timer');
  const snapBtn=$$('.snap').find(b=>b.textContent.includes('Test'));assert(snapBtn,'snapshot row');
  snapBtn.dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,clientX:120,clientY:120}));
  assert(!$('#menu').hidden&&$('#snapDetails')&&$('#snapDelete'),'snapshot context menu');closeMenu();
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
  if(state.edition.visual){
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
  }else{
   assert($('#describe').hidden,'disabled visual tools');
   let rejected=false;
   try{await call('visual',{action:'setup'})}catch(e){rejected=true}
   assert(rejected,'visual installation must be blocked')
  }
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
  const mcp0=await call('mcp',{action:'status'});
  assert(mcp0.enabled===false,'MCP default off');
  const mcpOn=await call('mcp',{action:'save',enabled:true,repo:state.db.repo});
  assert(mcpOn.enabled&&mcpOn.config.includes('TraceFS-Agent.exe')&&mcpOn.config.includes('--managed')&&!mcpOn.config.includes('--folder')&&!mcpOn.config.includes('--repo')&&mcpOn.scopes.repo,'MCP prompt and scope');
  await openPermissions();await until('#tfPermScope');
  $('[data-perm="managed"]').click();await $('#tfPermSubmit').onclick();
  assert(!(await call('mcp',{action:'status'})).enabled,'revoke managed access');
  sheet.close();
  const mcpOff=await call('mcp',{action:'save',enabled:false,repo:state.db.repo});
  assert(!mcpOff.enabled&&mcpOff.prompt==='','MCP disable');
  const visualRoot=await call('visual',{action:'testRoot'});
  const visual=visualRoot?await checkVisual(visualRoot,assert,delay):null;
  if(visual){
   openUnified();$('#uText').value='蓝色曲线 ext:webp';
   $('[data-u="visual"]').checked=true;
   await $('#uSearch').onclick();
   assert($('[data-source="visual"] img'),'unified visual results '+$('#uRows').textContent.slice(-150));
   sheet.close();await vl('release')
  }
  await call('finished',{ok:true,version:state.db.version,returnToResults:true,versions:state.total,width:innerWidth,height:innerHeight,restored:3,matched:2,disk:true,
   edition:state.edition.edition,tier:state.edition.tier,qwenDownload:state.edition.qwen_download,
   webp:state.edition.visual,formatMenu:state.edition.visual,emptyFormat:state.edition.visual,webpModel:testOptions.get('ai')==='1',visual,mcp:true,
   history:true,compare:true,relations:true,health:true,documents:true,checkRun:true,protection:true,
   managedRevoke:true,unified:true,background:true,bundle:true})
 }catch(e){await call('finished',{ok:false,reason:errorMsg(e),stack:e.stack,detail:$('#sheet .error')?.textContent||$('#toast').textContent})}
}
async function start(){
 setup();
 state.edition=await call('edition');
 $('#editionName').textContent=state.edition.edition;
 $('#editionName').title='实际运行档位 · '+state.edition.tier;
 $('#visualSearch').hidden=$('#describe').hidden=!state.edition.visual;
 if(checkMode){
  await changeLibrary('start');
  if(!state.db||state.db.repo||state.db.total||$('#demo'))throw Error('Expected a clean start');
  await enterDisk();
  for(let n=0;n<50&&!(await disk('status')).ready;n++)await new Promise(r=>setTimeout(r,40));
  diskStatus(await disk('status'));
  await new Promise(r=>setTimeout(r,250));await call('capture')
 }
 await changeLibrary(checkMode?'demo':'start');
 await archiveViews.resumeMonitor();
 if(checkMode)await diagnostics()
}
