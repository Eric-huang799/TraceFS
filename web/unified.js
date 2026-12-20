'use strict';
// Share the normal disk, archive and vision sessions. No second corpus or persistent query log.
function readerOptions(pdf=false,ocr=false){
 return `<div class="readOptions">
   <label><input type="checkbox" id="readPdf" ${pdf?'checked':''}>PDF 正文</label>
   ${state.edition.visual?`<label><input type="checkbox" id="readOcr" ${ocr?'checked':''}>图片 OCR</label>`:''}
   <small>${state.edition.visual?'同时勾选可识别扫描页。':''}仅本机处理，单文件上限 4 MiB，每次最多处理 128 份 PDF 或图片。</small>
  </div>`
}
function readerSummary(d){
 const names={oversize:'超出大小',unsupported:'格式未启用',unavailable:'文件不可用',index_only:'仅存摘要',
  unreadable:'读取失败',pdf_unavailable:'PDF 组件不可用',ocr_unavailable:'OCR 不可用',no_text:'无可识别文字',
  reader_timeout:'处理超时',reader_limit:'超出处理上限'};
 return Object.entries(d.skip_reasons||{}).map(([k,v])=>(names[k]||k)+' '+v).join(' · ')
}
function openUnified(){
 if(mutating){notify('请等待当前任务结束');return}
 const snapshots=state.db?.snaps||[],repo=state.db?.repo;
 const scopes=[['disk','全磁盘','folder'],['archive','归档版本','history'],['documents','快照正文','docs'],['visual','视觉搜图','picture']];
 if(!state.edition.visual)scopes.pop();
 const available=k=>!['archive','documents'].includes(k)||snapshots.length;
 let options={disk:true,archive:!!snapshots.length,documents:!!snapshots.length,visual:false,
              pdf:false,ocr:false,label:Math.max(0,snapshots.findIndex(s=>s.label===state.label))};
 let text=state.file?'':$('#query').value.trim(),results={},pendingSearch=false,scroll=0;
 function draw(){
  if(repo!==state.db?.repo)return;
  modal('统一搜索',`<div id="unified">
   <div class="uInput"><div class="search">${icon('search')}<input id="uText" aria-label="统一搜索关键词" value="${esc(text)}" placeholder="输入文件名、正文关键词或画面描述" maxlength="200"></div>
   <button class="primary" id="uSearch">搜索</button></div>
   <div class="uSwitch">${scopes.map(([k,label])=>`<label><input type="checkbox" data-u="${k}" ${options[k]?'checked':''} ${available(k)?'':'disabled'}>${label}</label>`).join('')}</div>
   <div id="uExtra" ${options.documents?'':'hidden'}>
    <div class="uRow"><span>正文范围</span><select aria-label="正文搜索范围" id="uSnap">${snapshots.map((s,i)=>`<option value="${i}" ${i===options.label?'selected':''}>${esc(s.label)} · ${esc(s.environment)}</option>`).join('')}</select></div>
    ${readerOptions(options.pdf,options.ocr)}
   </div>
   <div id="uSummary" role="status"></div>
   <div id="uRows"></div></div>`);
  sheet.classList.add('unifiedView');
  const marker=$('#unified'),input=$('#uText'),go=$('#uSearch'),list=$('#uRows');
  const active=()=>sheet.open&&marker.isConnected&&repo===state.db?.repo;
  $('input[data-u="documents"]').onchange=e=>$('#uExtra').hidden=!e.target.checked;
  input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing&&!go.disabled)go.click()};
  if(!text||!Object.keys(results).length){input.focus();input.select()}
  function paint(){
   if(!active())return;
   const parts=scopes.filter(([k])=>results[k]);
   $('#uSummary').textContent=!parts.length?(snapshots.length?
    '文件名和归档沿用原有搜索语法。正文按原文匹配。'+(state.edition.visual?'视觉使用已建好的图库。':''):'打开归档库后可同时搜索历史版本和正文。'):
    pendingSearch?'正在搜索，已完成的结果会先显示。':'各来源独立计算，按来源分组。选择结果可查看文件。';
   list.innerHTML=parts.map(([k,title,ico])=>{
    const d=results[k],rows=d.rows||[];
    return `<section data-scope="${k}"><h3>${icon(ico)}${title}
     <small>${d.error?'未完成':d.pending?'搜索中':diskCount(d.total||0)+' 项'}</small></h3>
     ${d.note||d.error?`<p>${esc(d.note||d.error)}</p>`:''}
     ${rows.map((r,i)=>`<button class="uHit" data-source="${k}" data-row="${i}" title="${esc(r.path)}">
      ${r.thumb?`<img src="${esc(r.thumb)}" alt="">`:icon(r.folder?'folder':({images:'picture',file:'files'}[typeFor(r.path)]||typeFor(r.path)))}
      <span><b class="truncate">${esc(r.name||basename(r.path))}</b>
      <small class="truncate">${esc([r.label,r.part,r.snippet||(checkMode&&r.parent?'示例目录 / '+basename(r.parent):r.parent)||r.path].filter(Boolean).join('  ·  '))}</small></span>
      ${icon('right')}</button>`).join('')}
      ${d.total>rows.length?`<p>显示前 ${rows.length} 项，可缩小条件或打开相应搜索查看更多。</p>`:''}
      </section>`
   }).join('');
   list.querySelectorAll('.uHit').forEach(button=>button.onclick=async()=>{
    const k=button.dataset.source,r=results[k].rows[+button.dataset.row];
    scroll=list.scrollTop;
    try{
     if(k==='disk'||k==='visual'){
      if(r.thumb){openPicture(r.path,r.thumb);return}
      if(!r.folder){
       const v=await disk('preview',{path:r.path});
       if(!active())return;
       if(v.image){openPicture(r.path,v.image);return}
      }
      await disk('reveal',{path:r.path});
     }else{
      if(pendingSearch){notify('请等待搜索完成，或点停止');return}
      await archiveViews.details([r],draw)
     }
    }catch(e){if(active())showError(e)}
   })
  }
  paint();list.scrollTop=scroll;
  let cancelling=false,documentBusy=false;
  const stopSearch=()=>{
   cancelling=true;
   if(documentBusy)call('cancelTask').catch(()=>{});
  };
  function closed(){if(!active())stopSearch()}
  async function query(k){
   if(k==='disk'){
    const data=await disk('query',{text,limit:25});
    return {...data,note:!data.ready?'磁盘索引正在更新，结果可能不完整。':''}
   }
   if(k==='archive'){
    const data=await call('find',{text});
    return {...data,rows:data.rows.slice(0,25)}
   }
   if(k==='visual'){
    let s=await vl('status');
    if(!s.root||!s.info?.total)throw Error('请先在「视觉搜图」中选择图库并建立索引。');
    if(!s.available||s.searching)throw Error(s.verifying?'视觉环境正在验证，请稍后重试。':'视觉环境暂不可用或有其他查询正在执行。');
    if(!active()||cancelling)return;
    await vl('search',{text});
    const start=Date.now();
    while(active()&&!cancelling){
     s=await vl('status');
     if(s.error)throw Error(s.error);
     if(!s.searching){
      const d=await vl('result');
      if(!d)throw Error('没有取得视觉查询结果');
      return {rows:d.rows.slice(0,20),total:d.count,note:s.root+' · 按画面相似度排列'}
     }
     if(Date.now()-start>180000)throw Error('视觉搜索超时，请稍后重试');
     await pause(140)
    }
    return
   }
   const label=snapshots[options.label].label;
   await call('documentsAsync',{label,query:text,pdf:options.pdf,ocr:options.ocr});
   documentBusy=true;
   try{
    if(cancelling||!active())await call('cancelTask');
    while(true){
     const status=await call('taskStatus');
     if(status.kind!=='documents')throw Error('正文任务已切换');
     if(!status.busy){
      if(status.cancelled)throw Error('已停止');
      if(status.error||!status.result)throw Error(status.error||'未取得正文结果');
      const d=status.result;
      return {...d,rows:d.rows.slice(0,25),note:[label,'检索 '+d.scanned+' 个文件',readerSummary(d)].filter(Boolean).join(' · ')}
     }
     await pause(130)
    }
   }finally{documentBusy=false}
  }
  go.onclick=async()=>{
   if(pendingSearch){stopSearch();go.disabled=true;return}
   text=input.value.trim();
   if(!text){input.focus();return}
   for(const box of marker.querySelectorAll('[data-u]'))options[box.dataset.u]=box.checked;
   Object.assign(options,{pdf:$('#readPdf').checked,ocr:!!$('#readOcr')?.checked,label:+$('#uSnap').value});
   const keys=scopes.map(([key])=>key).filter(k=>options[k]);
   if(!keys.length){showError('请至少选择一个搜索范围');return}
   if(mutating){showError('当前任务正在执行，请稍后重试');return}
   $('#sheet .error').textContent='';
   results=Object.fromEntries(keys.map(k=>[k,{pending:true}]));
   pendingSearch=true;cancelling=false;mutating=true;go.textContent='停止';
   sheet.addEventListener('close',closed);
   const controls=marker.querySelectorAll('input,select');
   controls.forEach(c=>c.disabled=true);paint();list.scrollTop=0;
   try{
    await Promise.all(keys.map(async k=>{
     try{results[k]=(await query(k))||{error:'已停止'}}
     catch(e){results[k]={error:errorMsg(e)}}
     if(cancelling&&results[k].pending)results[k]={error:'已停止'};
     paint()
    }))
   }finally{
    pendingSearch=false;mutating=false;
    sheet.removeEventListener('close',closed);
    if(active()){
     controls.forEach(c=>c.disabled=!!c.dataset.u&&!available(c.dataset.u));
     go.disabled=false;go.textContent='搜索';paint()
    }
   }
  }
 }
 draw()
}
