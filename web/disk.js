'use strict';
const disk=(action,args={})=>call('disk',{action,...args});
const diskState={timer:0,last:null,filter:null,request:null};
const diskCount=n=>Number(n).toLocaleString('zh-CN');
function leaveDisk(){
 clearTimeout(diskState.timer);
 state.disk=false;
 $('#columns').hidden=false;
 $('#describe').lastChild.textContent='按描述找图';
 document.body.classList.remove('diskMode');
 $('#query').placeholder='搜索文件名或 SHA-256';
 $('#refresh').title='刷新归档库';
 Object.assign(state,diskState.filter||{order:'name',desc:false});
 diskState.last=null;
}
async function enterDisk(){
 resetFilter();
 diskState.filter={order:state.order,desc:state.desc};
 Object.assign(state,{disk:true,order:'time',desc:true,index:-1});
 document.body.classList.remove('reveal');
 document.body.classList.add('diskMode');
 $('#describe').lastChild.textContent='按线索找图';
 nav();
 $('#navigation .selected')?.classList.remove('selected');
 $('#diskNav').classList.add('selected');
 $('#scopeTitle').textContent='全磁盘';
 $('#query').placeholder='搜索名称、路径或条件，如 ext:png';
 $('#refresh').title='重新扫描本地固定磁盘';
 $('#query').focus();
 await diskFind()
}
async function diskRefresh(){
 clearTimeout(diskState.timer);
 const current=++seq;
 try{
  await disk('refresh');
  if(current===seq&&state.disk)await diskFind()
 }catch(e){showError(e)}
}
function diskStatus(s){
 diskState.last=s;
 const roots=s.roots.join('  ');
 const count=diskCount(s.count);
 const badge=$('#driveCount');
 badge.textContent=[...new Set(s.roots.map(p=>p.slice(0,2)))].join(' ');
 const scan=s.cached?'校准中':'索引中';
 const status=s.ready?(s.lost?'有变更未同步，请刷新':s.watching?'实时更新':'手动更新'):`${scan} · ${diskCount(s.progress)} 项`;
 badge.title=roots+' · '+status;
 $('#total').textContent=($('#query').value.trim()?`${diskCount(state.total)} 个结果  ·  `:'')+
    (s.ready||s.cached?`${count} 项  ·  `:'')+status;
 $('#total').title=`${roots}  ·  跳过 ${diskCount(s.skipped)} 项或目录，含权限受限、链接和不可读位置`;
 if($('#scanLabel'))$('#scanLabel').textContent=status;
 if($('#diskAmount'))$('#diskAmount').textContent=count;
 if($('#driveRoots')){$('#driveRoots').textContent=badge.textContent;$('#driveRoots').title=roots}
 if($('#diskSkipped'))$('#diskSkipped').textContent=s.skipped?`跳过 ${diskCount(s.skipped)} 项`:'';
 if($('#scanDot'))$('#scanDot').className=s.lost?'warnDot':s.ready?'readyDot':'scanDot';
}
function diskPoll(){
 clearTimeout(diskState.timer);
 const id=seq;
 diskState.timer=setTimeout(async()=>{
  if(id!==seq||!state.disk)return;
  if(sheet.open||document.hidden){diskPoll();return}
  try{
   const s=await disk('status');
   if(id!==seq||!state.disk)return;
   const old=diskState.last;
   if($('#query').value.trim()&&state.index<0&&old&&
     (old.generation!==s.generation||old.count!==s.count||old.ready!==s.ready))return diskFind(state.page);
   diskStatus(s);
   diskPoll()
  }catch(e){if(state.disk&&id===seq)$('#total').textContent=errorMsg(e)}
 },diskState.last?.ready?4500:1400)
}
function diskOverview(){
 const shortcuts=[
  ['picture','最近修改的图片','file: ext:png;jpg;jpeg;gif;webp'],
  ['code','MATLAB 脚本','file: ext:m'],
  ['data','大于 1 GB 的文件','file: size:>1gb'],
  ['docs','PDF 文档','file: ext:pdf']
 ];
 $('#list').innerHTML=`<div class="diskStart"><h2>快速搜索</h2>${shortcuts.map(([symbol,title,value])=>`<button data-search="${value}">${icon(symbol)}<span>${title}</span><code>${esc(value)}</code>${icon('right')}</button>`).join('')}
</div>`;
 $$('[data-search]').forEach(b=>b.onclick=()=>{$('#query').value=b.dataset.search;find()});
 $('#detail').innerHTML=`<div class="subhead">索引状态</div><div class="diskPanel"><span><i id="scanDot"></i><span id="scanLabel">正在连接</span></span><strong id="diskAmount">—</strong><p>文件与文件夹</p><div id="driveRoots"></div></div>
 <div class="sectionHead">搜索范围</div><p class="dim diskHelp">本机固定磁盘<br><span id="diskSkipped"></span></p>`;
}
async function diskFind(page=0){
 clearTimeout(delayed);clearTimeout(diskState.timer);word();
 const id=++seq;previewSeq++;
 const text=$('#query').value.trim();
 Object.assign(state,{page,index:-1,info:null,rows:[],total:0});
 $('#restoreBar').hidden=true;
 $('#pages').hidden=true;
 $('#total').textContent='正在查询…';
 $('#columns').hidden=!text;
 $('#columns').innerHTML=Object.entries({name:'名称',path:'路径',time:'修改日期',size:'大小'}).map(([key,label])=>`<button data-sort="${key}">${label}${state.order===key?icon(state.desc?'down':'up'):''}</button>`).join('');
 if(!text)diskOverview();
 else{
  $('#detail').innerHTML=empty('选择文件以预览','按空格快速查看','docs');
  $('#list').innerHTML='';
 }
 try{
  const s=text?await disk('query',{text,offset:page*50,order:state.order,desc:state.desc}):await disk('status');
  if(id!==seq||!state.disk)return;
  state.rows=s.rows;state.total=s.total;
  diskStatus(s);
  if(text){
   if(page&&!s.rows.length)return diskFind();
   $('#list').innerHTML=s.rows.map((r,i)=>`<div class="row line" role="option" data-idx="${i}" id="row${i}" title="${esc(r.path)}">
   <div class="fileName">${r.folder?folderArt:fileArt(typeFor(r.name))}<div><span>${esc(r.name)}</span><small>${esc(r.parent)}</small></div></div>
   <div class="snapshot">${esc(basename(r.parent)||r.parent)}</div>
   <time title="${fmtDate(r.mtime*1000,true)}">${fmtDate(r.mtime*1000)}</time><span class="size">${r.folder?'—':fmtSize(r.size)}</span></div>`).join('')||
    empty(s.ready?'没有匹配的文件':'尚未找到匹配项',s.ready?(state.edition.visual?'试试缩短关键词，或使用「视觉搜图」':'试试缩短关键词'):'正在扫描，结果会自动更新');
   if(state.edition.visual&&!s.rows.length&&canDescribe(text)){
    const action=document.createElement('button');
    action.textContent='用这段描述搜视觉库';action.id='diskFromText';
    action.onclick=()=>openVisual(text);
    $('#list .empty').append(action)
   }
   $('#list').scrollTop=0;
   $('#pages').hidden=s.total<=50;
   $('#page').textContent=`${page+1} / ${Math.ceil(s.total/50)}`;
   $('#prev').disabled=!page;
   $('#next').disabled=(page+1)*50>=s.total||page>=1000;
   $('#next').title=page>=1000?'请增加筛选条件':'下一页';
  }
  diskPoll()
 }catch(e){
  if(id===seq){$('#list').innerHTML=empty('搜索未完成',errorMsg(e),'warning');$('#total').textContent='调整条件或点刷新重试'}
 }
}
async function diskSelect(i){
 const r=state.rows[i];if(!r)return;
 const id=++previewSeq;
 state.index=i;state.info=null;
 $$('#list .row').forEach((e,n)=>{e.classList.toggle('selected',i===n);e.setAttribute('aria-selected',i===n)});
 $('#list').setAttribute('aria-activedescendant','row'+i);
 $('#row'+i)?.scrollIntoView({block:'nearest'});
 $('#detail').innerHTML=empty('读取预览…','','clock');
 try{
  const p=r.folder?{}:await disk('preview',{path:r.path});
  if(id!==previewSeq||!state.disk)return;
  state.info={preview:p};
  $('#detail').innerHTML=`<div class="subhead">本机预览<button class="square" id="zoom" title="快速查看 · 空格">${icon('expand')}</button></div>
  <div class="preview" id="preview">${r.folder?folderArt:content()}</div>
  <div class="fileTitle"><h2 class="truncate" title="${esc(r.name)}">${esc(r.name)}</h2></div>
  <p class="dim">${r.folder?'文件夹':fmtSize(r.size)}${p.image?`  ·  ${p.w} × ${p.h}`:''}</p>
  <div class="sectionHead">文件信息</div><div class="meta"><span>修改时间</span><div>${fmtDate(r.mtime*1000,true)}</div>
  <span>位置</span><div class="diskPath">${esc(r.parent)}</div></div>
  <div class="diskActions"><button class="secondary" id="diskReveal">${icon('folder')}显示位置</button><button class="secondary" id="diskCopy">复制路径</button>
  ${r.folder||!state.db?.repo?'':'<button id="diskArchive" title="按 SHA-256 查找当前归档库中的相同内容">在归档库反查</button>'}</div>`;
  $('#preview').onclick=$('#zoom').onclick=zoom;
  $('#diskCopy').onclick=()=>copy(r.path,'路径已复制');
  $('#diskReveal').onclick=()=>disk('reveal',{path:r.path}).catch(showError);
  if($('#diskArchive'))$('#diskArchive').onclick=()=>selectFile(r.path)
 }catch(e){if(id===previewSeq)$('#detail').innerHTML=empty('无法预览',errorMsg(e),'warning')}
}
function diskZoom(){
 if(!state.info)return;
 const r=selected();
 modal(r.name,`<div class="viewer">${r.folder?folderArt:content(true)}</div><div class="pathList">${esc(r.path)}</div>`,'',true)
}
function diskDates(input){
 const m=input.value.match(/(\d{2}|\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日?\s*(?:到|至|[-~—])\s*(?:(\d{2}|\d{4})年)?\s*(\d{1,2})月\s*(\d{1,2})日?/);
 if(!m||val('since')||val('until'))return;
 const iso=(y,x,d)=>[y.length===2?'20'+y:y,x.padStart(2,'0'),d.padStart(2,'0')].join('-');
 $('#since').value=iso(m[1],m[2],m[3]);$('#until').value=iso(m[4]||m[1],m[5],m[6]);
 if(!val('since')||!val('until')){
  $('#since').value=$('#until').value='';
  throw new Error('日期无效，请检查开始和结束日期')
 }
 input.value=input.value.replace(m[0],'').replace(/[，, ]*(时间范围是|时间范围|修改日期为|日期为|时间为)?[，,。 ]*$/,'').trim()
}
function canDescribe(text){
 return !text.replace(/\bext\s*:/gi,'').includes(':')
}
function diskPictures(){
 forgetResults();
 modal('按线索找图',`
 <div class="ask"><div class="search">${icon('search')}<input id="thought" aria-label="图片描述" placeholder="文件名、目录或脚本线索" maxlength="512" autocomplete="off"></div>
 <button class="primary" id="aiGo">查找</button></div>
 <div id="dates">${formatControl} 修改日期<input type="date" id="since" aria-label="开始日期">至<input type="date" id="until" aria-label="结束日期">含首尾两天</div>
 <div id="aiResults"></div>
 <div class="indexBar"><div><strong id="coverage" role="status"></strong><small id="aiModel"></small></div><button id="diskRank" class="secondary" hidden>本机模型细排</button><button id="diskStop" class="secondary" hidden>本张完成后停止</button></div>
`);
 sheet.classList.add('semantic');
 const input=$('#thought'),go=$('#aiGo'),box=$('#aiResults'),label=$('#coverage'),rank=$('#diskRank'),stop=$('#diskStop');
 const original=$('#query').value.trim();
 if(original&&canDescribe(original))input.value=original;
 input.focus();
 let rows=[],query,closed=false,cancel=false,generation=0,page=0,summary='';
 const busy=on=>{for(const el of [input,go,$('#since'),$('#until'),$('#aiFormat'),rank])el.disabled=on};
 const onOpen=()=>{
  closed=false;cancel=false;
  sheet.addEventListener('close',()=>{closed=true;cancel=true;call('ai',{action:'release'}).catch(()=>{})},{once:true})
 };
 onOpen();
 const show=async()=>{
  const ticket=++generation;
  const visible=rows.slice(page*6,page*6+6);
  box.innerHTML=visible.map((r,i)=>`<article>
  <button class="mini" data-open="${i}" title="查看图片">${icon('picture')}</button>
  <div><div class="lead"><b class="truncate">${esc(r.name)}</b><span>${fmtDate(r.mtime*1000)}</span></div>
  ${r.clue?`<p class="clue">${esc(r.clue)}</p>`:''}
  ${r.caption?`<p class="caption">${esc(r.caption)}</p>`:''}
  ${[r,...r.copies].map((item,j)=>`<button data-open="${i}" data-copy="${j}" class="pickVersion" title="${esc(item.path)}"><span class="truncate">${esc(item.parent)}</span>${icon('right')}</button>`).join('')}</div></article>`).join('')+
  (rows.length>6?`<div class="pager"><button id="diskBack" ${page?'':'disabled'}>上一页</button>${page+1} / ${Math.ceil(rows.length/6)}<button id="diskNext" ${(page+1)*6>=rows.length?'disabled':''}>下一页</button></div>`:'');
  box.scrollTop=0;
  if($('#diskBack')){
   $('#diskBack').onclick=()=>{page--;show()};
   $('#diskNext').onclick=()=>{page++;show()}
  }
  for(const b of box.querySelectorAll('[data-open]'))b.onclick=async()=>{
   const row=visible[+b.dataset.open],file=[row,...row.copies][+b.dataset.copy||0];
   if(b.classList.contains('mini')){
    const url=b.querySelector('img')?.src;
    const update=openPicture(file.path,url);
    if(!url){
     try{
      const preview=await disk('preview',{path:file.path});
      update(preview.image,preview.image?'':'无法预览')
     }catch(e){update(null,errorMsg(e))}
    }
    return
   }
   if(!stop.hidden)return;
   rememberResults(onOpen);
   $('#query').value=file.path;
   await diskFind();
   const i=state.rows.findIndex(x=>x.path===file.path);
   if(i>=0)await diskSelect(i)
  };
  for(const [i,r] of visible.entries()){
   if(ticket!==generation||!box.childElementCount)return;
   const thumb=box.querySelector(`.mini[data-open="${i}"]`);
   try{
    const p=await disk('preview',{path:r.path});
    if(p.image)thumb.innerHTML=`<img alt="图片预览" src="${p.image}">`
   }catch{}
  }
 };
 const clear=()=>{generation++;rows=[];autoFormat();rank.hidden=true;box.replaceChildren();label.textContent=''};
 clear();
 for(const el of [input,$('#since'),$('#until')])el.oninput=clear;
 $('#aiFormat').onchange=clear;
 go.onclick=async()=>{
  clear();
  try{diskDates(input)}catch(e){label.textContent=errorMsg(e);return}
  query=val('thought');if(!query&&!val('aiFormat')){input.focus();return}
  busy(true);label.textContent='正在查找本机图片…';
  try{
   const d=await disk('pictures',{text:query,extension:val('aiFormat'),start:val('since'),end:val('until')});
   if(closed)return;
   rows=d.rows;page=0;autoFormat(d);
   summary=formatHint(d)+`${d.ready?'':'扫描中，请稍后重查 · '}${diskCount(d.total)} 个候选 · ${rows.length} 条结果`+(d.matlab?` · 检查 ${d.scripts} 个脚本`:'');
   label.textContent=summary+(!rows.length?' · 没有符合筛选条件的图片':!rows[0].score?' · 按时间排序':'');
   $('#aiModel').textContent=d.total>rows.length?'显示前 '+rows.length+' 条合并结果':'';
   rank.hidden=!rows.length;
   show()
  }catch(e){label.textContent=errorMsg(e)}
  finally{busy(false)}
 };
 input.onkeydown=e=>{if(!e.isComposing&&e.key==='Enter')go.click()};
 stop.onclick=()=>cancel=true;
 rank.onclick=async()=>{
  busy(true);cancel=false;rank.hidden=true;stop.hidden=false;
  const top=rows.slice(0,8);
  let analyzed=0;
  try{
   for(const [i,r] of top.entries()){
    if(cancel||closed)break;
    label.textContent=`正在本机分析 ${i+1} / ${top.length} …`;
    const extra=await disk('analyze',{path:r.path,text:query||'图片'});
    if(extra.caption){Object.assign(r,extra);analyzed++}
   }
   if(closed)return;
   const score=r=>r.score+(r.cosine||0);
   top.sort((a,b)=>score(b)-score(a));
   rows.splice(0,top.length,...top);page=0;show();
   label.textContent=summary+` · 已分析 ${analyzed} 张`
  }catch(e){label.textContent=errorMsg(e)}
  finally{busy(false);rank.hidden=false;stop.hidden=true}
 }
}
start();
