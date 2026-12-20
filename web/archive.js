'use strict';
// Inspect archive records without ever passing absolute object paths to the renderer.
const archiveViews=(()=>{
 const typeNames={added:'新增',removed:'删除',modified:'修改',moved:'疑似移动',unchanged:'未变'};
 const roles={script:'脚本',input:'输入',config:'配置',output:'输出'};
 const count=n=>Number(n).toLocaleString();
 const tag=(type,text)=>`<span class="avTag av-${type}">${esc(text)}</span>`;
 const warn=message=>`<p class="avWarning">${esc(message)}</p>`;
 function dialog(title,body,back){
  modal(title,`<div class="avBody">${body}</div>`);
  sheet.classList.add('archiveView');
  if(back){
   const btn=document.createElement('button');
   btn.className='secondary avBack';
   btn.innerHTML=icon('left')+'返回';
   btn.onclick=back;
   sheet.querySelector('header').prepend(btn)
  }
  sheet.scrollTop=0;
 }
 function pager(result,step,load){
  const nav=$('#avPages');
  if(!nav)return;
  const first=result.total?result.offset+1:0;
  const end=Math.min(result.total,result.offset+step);
  nav.innerHTML=`<span>${count(first)}–${count(end)} / ${count(result.total)}</span>
   <button class="secondary" ${result.offset?'':'disabled'}>上一页</button>
   <button class="secondary" ${result.next_offset==null?'disabled':''}>下一页</button>`;
  const [prev,next]=nav.querySelectorAll('button');
  prev.onclick=()=>load(Math.max(0,result.offset-step));
  next.onclick=()=>load(result.next_offset);
 }
 // A late reply must not reopen an inspector the user already closed.
 async function read(title,work,draw,back){
  dialog(title,'<p id="avPending">正在读取归档记录…</p>',back);
  const marker=$('#avPending');
  try{
   const result=await work();
   if(sheet.open&&marker.isConnected)draw(result)
  }catch(e){if(sheet.open&&marker.isConnected)marker.textContent=errorMsg(e)}
 }
 async function task(op,kind,title,args,draw){
  if(mutating)return;
  const repo=state.db?.repo;
  if(!repo){notify('请先打开归档库');return}
  const done=t=>{
   if(t.cancelled||!t.result){notify('已取消'+title);return}
   if(state.db?.repo===repo)draw(t.result);
  };
  try{
   mutating=true;
   await call(op,args);
   const t=await runTask(kind,title,result=>{
    if(state.db?.repo===repo)notify(title+(result.cancelled?'已取消':'已结束，请重新打开查看'))
   });
   if(t)done(t);
  }catch(e){mutating=false;showError(e)}
 }
 function actions(ref){
  return `<div class="avActions"><button class="secondary avVersion">${icon('expand')}预览</button>
    <button class="secondary avFlow">${icon('run')}血缘</button>
    <button class="secondary avRecover" ${ref.archived?'':'disabled'}>${icon('restore')}恢复…</button></div>`
 }
 function bindActions(el,ref,back){
  el.querySelector('.avVersion').onclick=()=>details([ref],back);
  el.querySelector('.avFlow').onclick=()=>flow(ref,back);
  el.querySelector('.avRecover').onclick=()=>restoreDialog({item:ref})
 }
 function history(anchor,offset=0){
  const args={label:anchor.label,path:anchor.path,offset};
  return read('文件历史',()=>call('fileHistory',args),data=>{
   const back=()=>history(anchor,offset);
   dialog('文件历史',`<div class="avPath">${esc(anchor.path)}</div>
    <p>同一目录与环境中的相对路径 · 共 ${count(data.total)} 条记录，按采集时间倒序</p>
    <div class="avList">${data.rows.map((r,i)=>`<div class="avRow avTime">
    <div class="avMain"><strong class="truncate">${esc(r.label)}</strong>
     ${r.label===anchor.label?tag('current','所选版本'):''}
     <small>${fmtDate(r.created,true)} · ${fmtSize(r.size)} · ${esc(crop(r.sha256))}${!r.archived?' · 仅摘要':''}</small></div>
    <div class="avActions"><button class="secondary avCompare" ${r.sha256===anchor.sha256?'disabled':''}>与所选对比</button>
    <button class="secondary avOpen">查看${icon('right')}</button></div></div>`).join('')||'<p>此路径暂无记录</p>'}</div>
    <div id="avPages"></div>`);
   pager(data,30,n=>history(anchor,n));
   $$('.avTime').forEach((el,i)=>{
    const row=data.rows[i];
    el.querySelector('.avOpen').onclick=()=>details([row],back);
    el.querySelector('.avCompare').onclick=()=>details([row,anchor],back)
   })
  })
 }
 function lineCompare(a,b){
  // Keep the UI bounded even on generated logs or very long one-line data.
  const left=a.split('\n'),right=b.split('\n');
  if(left.length>800||right.length>800)return '';
  const dp=Array.from({length:left.length+1},()=>new Uint16Array(right.length+1));
  for(let i=left.length-1;i>=0;i--)for(let j=right.length-1;j>=0;j--){
   dp[i][j]=left[i]===right[j]?1+dp[i+1][j+1]:Math.max(dp[i+1][j],dp[i][j+1])
  }
  let i=0,j=0,rows=[];
  while(i<left.length||j<right.length){
   if(i<left.length&&j<right.length&&left[i]===right[j]){
    rows.push(['',i+1,j+1,left[i]]);i++;j++
   }else if(j===right.length||(i<left.length&&dp[i+1][j]>=dp[i][j+1])){
    rows.push(['del',i+1,'',left[i++]])
   }else rows.push(['add','',j+1,right[j++]])
  }
  return `<div class="avDiff">${rows.map(([k,x,y,s])=>`<div class="${k}"><span>${x}</span><span>${y}</span><code>${k==='add'?'+':k==='del'?'−':' '} ${esc(s)}</code></div>`).join('')}</div>`
 }
 function contentOf(v){
  if(v.preview?.image)return `<img alt="${esc(v.item.path)}" src="${v.preview.image}">`;
  if(v.preview?.text!==undefined)return `<pre>${esc(v.preview.text)}</pre>`;
  return `<p>${v.archive==='verified'?'此格式或大小暂不支持预览':v.archive==='deferred'?'文件超过预览上限，恢复时将预检原始字节。':esc(statusNames[v.archive])}</p>`
 }
 function details(refs,back){
  const title=refs.length===1?'历史版本':'版本对比';
  return read(title,()=>Promise.all(refs.map(({label,path,sha256})=>call('versionDetail',{label,path,sha256}))),versions=>{
   const [a,b]=versions;
   const lines=b&&a.preview?.text!==undefined&&b.preview?.text!==undefined?
     lineCompare(a.preview.text,b.preview.text):'';
   const cut=versions.some(x=>x.preview?.cut);
   dialog(title,`<div class="avSides ${b?'pair':''}">${versions.map(v=>`<section>
    <div class="avPath">${esc(v.item.label)} · ${esc(v.item.path)}</div>
    <p>${esc(v.archive==='deferred'?'尚未校验':statusNames[v.archive])} · ${fmtSize(v.item.size)} · ${esc(crop(v.item.sha256))}</p>
    ${lines?'':`<div class="avPreview">${contentOf(v)}</div>`}
    ${actions({...v.item,archived:['verified','deferred'].includes(v.archive)})}
    </section>`).join('')}</div>${cut?warn('文本较长，仅预览开头部分。'):''}
    ${lines?'<p class="avLegend">逐行对比 · 左列为原行号，右列为新行号。红色为移除，绿色为新增。</p>'+lines:''}`,back);
   $$('.avSides section').forEach((el,i)=>{
    const ref=versions[i].item;
    bindActions(el,ref,()=>details(refs,back));
    el.querySelector('.avVersion').remove()
   })
  },back)
 }
 function choose(after){
  const snaps=state.db?.snaps||[];
  if(snaps.length<2){closeMenu();notify('至少需要两份快照才能比较');return}
  const selected=snaps.find(s=>s.label===(after||state.label))||snaps[0];
  const older=snaps.slice(snaps.indexOf(selected)+1);
  const previous=older.find(s=>s.environment===selected.environment&&s.root===selected.root)
    ||snaps.find(s=>s!==selected);
  const options=s=>snaps.map((r,i)=>`<option value="${i}" ${s===r?'selected':''}>${esc(r.label)} · ${fmtDate(r.created,true)} · ${esc(r.environment)}</option>`).join('');
  dialog('对比快照',`<p>依据相对路径与 SHA-256 比较文件，内容完全相同且一一对应时才推断移动。</p>
   <div class="avPick"><label>之前<select id="avBefore">${options(previous)}</select></label>
   <button class="secondary" id="avSwap" title="交换前后顺序">⇄</button>
   <label>之后<select id="avAfter">${options(selected)}</select></label></div>
   <div class="buttons"><button id="avGo" class="primary">开始对比</button></div>`);
  const a=$('#avBefore'),b=$('#avAfter');
  const update=()=>{$('#avGo').disabled=a.value===b.value};
  a.onchange=b.onchange=update;
  $('#avSwap').onclick=()=>{[a.value,b.value]=[b.value,a.value];update()};
  $('#avGo').onclick=()=>compare(snaps[+a.value].label,snaps[+b.value].label)
 }
 function compare(before,after,kind='',offset=0){
  return task('compareAsync','compare','对比快照',{before,after,kind,offset},data=>{
   const draw=()=>{
    const s=data.summary, total=s.added+s.modified+s.moved+s.removed;
    const filters=[['','全部变化',total],...['added','modified','moved','removed'].map(k=>[k,typeNames[k],s[k]])];
    dialog('快照差异',`<div class="avPath">${esc(before)}　→　${esc(after)}</div>
     <p>${count(s.unchanged)} 个文件内容未变 · 点击文件可查看归档版本</p>
     ${data.warnings.map(warn).join('')}
     <div class="avTabs">${filters.map(([k,t,n])=>`<button data-diff="${k}" aria-pressed="${kind===k}">${t} ${count(n)}</button>`).join('')}</div>
     <div class="avList">${data.rows.map(r=>`<button class="avRow avChange">
      ${tag(r.kind,typeNames[r.kind])}<span class="avMain">${esc(r.path)}
      <small>${r.kind==='moved'?'原路径 '+esc(r.old_path):[r.before_sha256,r.after_sha256].filter(Boolean).map(crop).map(esc).join(' → ')}</small></span>
      ${icon('right')}</button>`).join('')||'<p class="avEmpty">没有符合条件的变化</p>'}</div>
     <div id="avPages"></div>`,()=>choose(after));
    pager(data,50,n=>compare(before,after,kind,n));
    $$('[data-diff]').forEach(el=>el.onclick=()=>compare(before,after,el.dataset.diff));
    $$('.avChange').forEach((el,i)=>el.onclick=()=>{
     const r=data.rows[i],refs=[];
     if(r.before_sha256)refs.push({label:before,path:r.old_path,sha256:r.before_sha256});
     if(r.after_sha256)refs.push({label:after,path:r.path,sha256:r.after_sha256});
     details(refs,draw)
    })
   };
   draw()
  })
 }
 function flow(ref,back=null,up=0,down=0){
  const get=(direction,offset)=>call('relations',{sha256:ref.sha256,direction,offset});
  return read('文件血缘',()=>Promise.all([get('upstream',up),get('downstream',down)]),([left,right])=>{
   const again=()=>flow(ref,back,up,down);
   const side=(data,prev)=>{
    const name=prev?'上游':'下游';
    return `<section class="avBranch"><h3>${name} · ${count(data.total)} 条关联</h3>
     ${data.items.map((e,i)=>`<button data-edge="${i}" data-side="${prev?'up':'down'}">
      <strong>${esc(prev?e.source_path:e.target_path)}</strong>
      <small>${esc(prev?roles[e.source_role]:'输出')} · ${esc(e.run)} · ${e.evidence==='observed'?'自动记录':'人工补录'}</small>
      <small>${esc(e.label)} · ${esc(crop(prev?e.source:e.target))}</small></button>`).join('')||`<p>未登记${name}关系</p>`}
     ${data.total>8?`<div class="avActions"><button data-step="-8" ${!data.offset?'disabled':''}>上一页</button>
     <button data-step="8" ${data.next_offset==null?'disabled':''}>下一页</button></div>`:''}</section>`
   };
   dialog('文件血缘',`<p>按内容关联已登记的成功运行。选择上下游文件可继续追溯。</p>
    <div class="avGraph">${side(left,true)}<div class="avPivot">${icon('right')}
     <button id="avFocus"><strong>${esc(ref.path)}</strong><small>${esc(ref.label)}</small>
     <small>${esc(crop(ref.sha256))} · 查看版本</small></button>${icon('right')}</div>
     ${side(right,false)}</div>`,back);
   $('#avFocus').onclick=()=>details([ref],again);
   $$('[data-edge]').forEach(el=>el.onclick=()=>{
    const prev=el.dataset.side==='up',edge=(prev?left:right).items[+el.dataset.edge];
    flow({path:prev?edge.source_path:edge.target_path,label:edge.label,sha256:prev?edge.source:edge.target},again)
   });
   $$('.avBranch').forEach((node,i)=>node.querySelectorAll('[data-step]').forEach(el=>{
    el.onclick=()=>flow(ref,back,i?up:up+Number(el.dataset.step),i?down+Number(el.dataset.step):down)
   }))
  },back)
 }
 function checkRun(run){
  return task('checkRunAsync','checkRun','核对实验材料',{label:run.label,run:run.run},data=>{
   dialog('实验材料检查',`<div class="avPath">${esc(data.run)} · ${esc(data.label)}</div>
    <p>${data.inputs_ready?'已核验登记的脚本、输入和配置。':'部分材料无法从归档恢复。'}仅核对归档文件，未执行脚本或验证运行环境。</p>
    ${data.warnings.map(warn).join('')}
    <div class="avList">${data.files.map(r=>`<button class="avRow avMaterial">${tag('neutral',roles[r.role])}
     <span class="avMain">${esc(r.path)}</span>${tag(r.state==='verified'?'added':'neutral',statusNames[r.state]||'未核验输出')}${icon('right')}</button>`).join('')}</div>`,()=>evidence(run));
   reproduceUI.attach(data,()=>checkRun(run));
   $$('.avMaterial').forEach((b,i)=>b.onclick=()=>details([{...data.files[i],label:data.label}],()=>checkRun(run)))
  })
 }
 function health(){
  return task('healthAsync','health','归档库体检',{},data=>{
   const metrics=[['快照',count(data.snapshots)],['文件版本',count(data.versions)],['去重后归档',fmtSize(data.archived_bytes)],
    ['已校验',count(data.verified)],['仅摘要',count(data.index_only)],['异常',count(data.issue_count)]];
   dialog('归档库体检',`<div class="avResult ${data.healthy?'ok':'bad'}">${icon(data.healthy?'verified':'warning')}
     ${data.healthy?'数据库与已归档对象通过校验':data.complete?'发现异常归档对象':'未能完成全部检查'}</div>
    ${data.sqlite_error?warn(data.sqlite_error):''}
    <div class="avMetrics">${metrics.map(([name,value])=>`<div>${name}<strong>${value}</strong></div>`).join('')}</div>
    <p>每份内容只检查一次。仅摘要的文件没有归档字节，不能从摘要恢复。未删除或修复任何文件。</p>
    ${data.issue_count?`<p>缺失 ${data.missing} · 损坏 ${data.corrupt} · 无法访问 ${data.unavailable}。点击摘要查看关联版本。</p>`:''}
    <div class="avList">${data.issues.map(r=>`<button class="avRow avIssue" ${r.sha256?'':'disabled'}>
    ${tag('removed',statusNames[r.state])}<code>${esc(r.sha256||'无效摘要')}</code></button>`).join('')}</div>
    ${data.truncated?warn('仅列出前 '+data.issues.length+' 项异常。'):''}`);
   $$('.avIssue').forEach((b,i)=>b.onclick=()=>{
    sheet.close();resetFilter();nav();$('#query').value=data.issues[i].sha256;find()
   })
  })
 }
 function documents(label,query='',pdf=false,ocr=false){
  const snaps=state.db?.snaps||[];
  if(!snaps.length){closeMenu();notify('请先打开含快照的归档库');return}
  dialog('搜索快照正文',`<p>仅搜索已归档、校验通过且支持提取正文的文件。按字面匹配，不区分大小写。单文件上限 4 MiB。</p>
   <label for="avDocSnap">快照</label><select id="avDocSnap">${snaps.map((s,i)=>`<option value="${i}" ${s.label===label?'selected':''}>${esc(s.label)} · ${esc(s.environment)}</option>`).join('')}</select>
   ${inputRow('avQuery','查找内容',query,'','输入变量名、参数或文档中的原句')}
   ${readerOptions(pdf,ocr)}
   <div class="buttons"><button id="avSearch" class="primary">查找正文</button></div>`);
  const box=$('#avQuery');
  box.maxLength=200;box.focus();
  box.onkeydown=e=>{if(!e.isComposing&&e.key==='Enter')$('#avSearch').click()};
  $('#avSearch').onclick=()=>{
   const name=snaps[+$('#avDocSnap').value].label, text=box.value.trim();
   if(!text){showError('请填写查找内容');return}
   pdf=$('#readPdf').checked;ocr=!!$('#readOcr')?.checked;
   task('documentsAsync','documents','搜索快照正文',{label:name,query:text,pdf,ocr},data=>{
    const draw=()=>{
     dialog('正文匹配',`<div class="avPath">${esc(name)} · “${esc(text)}”</div>
      <p>匹配 ${count(data.total)} 个文件 · 已检索 ${count(data.scanned)} 个 · 跳过 ${count(data.skipped)} 个</p>
      <p>仅显示每份文件的首个匹配。${esc(readerSummary(data))}</p>
      ${data.truncated?warn('仅显示前 '+data.rows.length+' 项，请尝试更精确的关键词。'):''}
      <div class="avList">${data.rows.map(r=>`<button class="avRow avMatch">
       <span class="avMain"><strong>${esc(r.path)}</strong> ${esc(r.part||'')} ${r.line?esc('第 '+r.line+' 行'):''}
        <small>${esc(r.snippet)}</small></span>${icon('right')}</button>`).join('')||'<p class="avEmpty">未找到匹配内容</p>'}</div>`,()=>documents(name,text,pdf,ocr));
     $$('.avMatch').forEach((el,i)=>el.onclick=()=>details([data.rows[i]],draw))
    };
    draw()
   })
  }
 }
 let lastCycle=0,protectionTick=0,protectionEpoch=0;
 function resetMonitor(){
  clearTimeout(protectionTick);
  protectionEpoch++;lastCycle=0;$('#protectFlag').hidden=true
 }
 function monitorProtection(status){
  clearTimeout(protectionTick);
  const flag=$('#protectFlag');
  flag.hidden=!(status.active||status.error);
  flag.textContent=status.error?'保护已停止':status.background?'后台保护中':status.busy?'正在保护…':'自动保护中';
  flag.title=status.error||status.message;
  flag.onclick=protect;
  if(status.cycles>lastCycle&&status.changed&&status.repo===state.db?.repo){
   notify('已建立保护快照 '+status.label+'，刷新归档库可查看');
  }
  lastCycle=status.cycles||0;
  const text=$('#avProtectStatus');
  if(text)text.textContent=[status.message,status.label,status.error].filter(Boolean).join(' · ');
  const epoch=protectionEpoch;
  if(status.active){
   protectionTick=setTimeout(async()=>{
    try{
     const next=await call('protect');
     if(epoch===protectionEpoch)monitorProtection(next)
    }catch(e){showError(e)}
   },status.busy?900:4500)
  }else if(sheet.open&&$('#avStop')){
   $('#avStop').remove();
   if(text)text.textContent=status.error||'已停止自动保护'
  }
 }
 async function protect(){
  dialog('自动保护','<p id="avPending">正在读取保护状态…</p>');
  const marker=$('#avPending');
  const s=await call('protect');
  if(!sheet.open||!marker.isConnected)return;
  if(s.active){
   dialog('自动保护',`<p id="avProtectStatus"></p><div class="pathList">受保护目录　${esc(s.source)}<br>归档库　${esc(s.repo)}<br>
    间隔 ${s.minutes} 分钟 · 单文件上限 ${s.max_mib} MiB</div>
    <p>${s.background?'关闭桌面后继续运行，注销或重启后停止。':'关闭桌面后停止。'}${s.keep?'保留最近 '+s.keep+' 份加入策略的自动快照，本次已清理 '+s.pruned+' 份。':'保留全部快照。'}</p>
    <p>停止后，已完成的快照和清理不会撤销。</p>
    <div class="buttons"><button class="secondary" id="avStop">停止保护</button></div>`);
   $('#avStop').onclick=async()=>{
    $('#avStop').disabled=true;
    try{monitorProtection(await call('protect',{action:'stop',worker:s.worker}))}catch(e){showError(e);if($('#avStop'))$('#avStop').disabled=false}
   };
   monitorProtection(s);return
  }
  if(!state.db?.repo){marker.textContent='请先创建或打开归档库';return}
  dialog('自动保护',`<p>开启时立即检查，此后按间隔检查。只有路径或内容发生变化才会建立快照。</p>
   ${s.error?warn(s.error):''}
   <div class="pathList">保存至　${esc(state.db.repo)}</div>
   ${inputRow('avSource','受保护的本地目录','','选择与归档库互不包含的目录','选择…')}
   <label>每隔 <input class="avLimit" id="avMinutes" type="number" min="1" max="1440" value="30"> 分钟检查一次</label>
   <label>单文件上限 <input class="avLimit" id="avLimit" type="number" min="0" value="64"> MiB</label>
   <label class="avOption"><input type="checkbox" id="avBackground">关闭桌面后继续保护，注销或重启后停止</label>
   <label class="avOption"><input type="checkbox" id="avPrune">仅保留最近 <input class="avLimit" type="number" id="avKeep" value="30" min="1" max="10000" disabled> 份受策略管理的自动快照</label>
   <div id="avPruneWarning" hidden><p class="avWarning">下次产生完整的新快照时，永久删除同一来源超出数量的受管旧快照。手动、重命名和关联运行的快照会保留。</p>
   <label class="avOption"><input type="checkbox" id="avConfirmKeep">我确认可自动清理上述旧版本</label></div>
   <p>每轮完整读取目录。超出单文件上限只存摘要，遇到链接或不可读文件会停止。可在本面板停止后台任务。</p>
   <div class="buttons"><button class="primary" id="avStart">开启保护</button></div>`);
  bindPickers();
  $('#avPrune').onchange=()=>{
   $('#avPruneWarning').hidden=$('#avKeep').disabled=!$('#avPrune').checked;
   $('#avConfirmKeep').checked=false
  };
  for(const id of ['avKeep','avSource','avLimit','avMinutes','avBackground'])
   $('#'+id).oninput=()=>{$('#avConfirmKeep').checked=false};
  $('#avStart').onclick=async()=>{
   const source=val('avSource');
   if(!source){showError('请先选择需要保护的目录');return}
   const btn=$('#avStart'),epoch=++protectionEpoch;
   btn.disabled=true;
   try{
    const keep=$('#avPrune').checked?$('#avKeep').valueAsNumber:0;
    if($('#avPrune').checked&&(!$('#avConfirmKeep').checked||!Number.isInteger(keep)||keep<1||keep>10000)){
     showError('请核对保留数量并确认清理范围');return
    }
    const result=await call('protect',{action:'start',source,minutes:$('#avMinutes').valueAsNumber,maxMiB:$('#avLimit').valueAsNumber,keep,background:$('#avBackground').checked});
    if(epoch!==protectionEpoch)return;
    lastCycle=0;monitorProtection(result);
    if(sheet.open&&btn.isConnected)await protect()
   }catch(e){showError(e)}finally{btn.disabled=false}
  }
 }
 async function resumeMonitor(){
  const epoch=protectionEpoch;
  try{
   const status=await call('protect');
   if(epoch===protectionEpoch&&(status.active||status.error)){
    lastCycle=status.cycles||0;monitorProtection(status)
   }
  }catch(e){notify(errorMsg(e))}
 }
 return {history,flow,choose,health,checkRun,documents,protect,resetMonitor,resumeMonitor,details};
})();
