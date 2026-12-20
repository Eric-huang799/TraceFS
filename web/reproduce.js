'use strict';
// Inert, explicit export and offline checks. Never open or invoke project files.
const reproduceUI=(()=>{
 const runtimeNames={python_version:'Python 版本',implementation:'解释器',os:'操作系统',
  os_version:'系统版本',architecture:'架构'};
 const issueNames={invalid:'清单无效或不可用',mismatch:'摘要不一致',missing:'缺失',
  corrupt:'大小或内容不符',unexpected:'未登记的文件',unavailable:'不可访问或路径不安全'};
 const number=value=>Number(value).toLocaleString();
 const notes=messages=>messages.map(w=>`<p class="rpNote">${esc(w)}</p>`).join('');
 const enabled=valid=>valid?'':'disabled';
 const ref=data=>({label:data.label,run:data.run,expected:data.export_key});
 const paths=data=>`<p class="rpPath">${esc(data.run)} · ${esc(data.label)}</p>`;
 const envHelp=`<details class="rpHelp"><summary>如何采集环境清单？</summary>
  <p>请在已安装 TraceFS 的目标 Python 环境中运行以下命令。输出文件必须尚不存在。</p>
  <code>python -m tracefs environment --out tracefs-environment.json</code>
  <p>登记运行时，把项目内的这份文件作为配置传给 <code>--config</code>。对比另一台电脑时，在那台电脑单独采集，再选择生成的 JSON。桌面内置的 Python 环境不代表实验环境。</p></details>`;

 function page(title,body,back,action=''){
  modal(title,`<div class="rpBody">${body}</div>`,action);
  sheet.classList.add('rpDialog');
  if(back){
   const btn=document.createElement('button');
   btn.className='secondary rpBack';btn.innerHTML=icon('left')+'返回';btn.onclick=()=>back();
   sheet.querySelector('header').prepend(btn)
  }
  sheet.scrollTop=0;
 }
 function picker(id,{file=false,folderName=false,title}){
  const field=$('#'+id),button=sheet.querySelector('[data-dir="'+id+'"]');
  button.onclick=async()=>{
   if(mutating||button.disabled)return;
   button.disabled=true;
   try{
    const path=await call(file?'pickFile':'pickDir',{title});
    if(!sheet.open||!field.isConnected||!path)return;
    field.value=folderName?path.replace(/[\\/]+$/,'')+'\\TraceFS-Experiment-'+timestamp():path;
    field.focus();field.setSelectionRange(field.value.length,field.value.length)
   }catch(e){if(sheet.open&&field.isConnected)showError(e)}
   finally{button.disabled=false}
  }
 }
 async function task(kind,title,args,draw){
  if(mutating)return;
  const repo=state.db?.repo;
  const marker=sheet.querySelector('#rpSubmit');
  try{
   mutating=true;
   marker.disabled=true;
   $('#dismiss').disabled=true;
   $('#cancel').disabled=true;
   const back=sheet.querySelector('.rpBack');
   if(back)back.disabled=true;
   await call(kind+'Async',args);
   const t=await runTask(kind,title,result=>notify(title+(result.cancelled?'已取消':'已结束')));
   if(!t)return;
   if(t.cancelled||!t.result){notify('已取消'+title);return}
   if(kind==='verifyBundle'||state.db?.repo===repo)draw(t.result)
  }catch(e){
   mutating=false;
   if(marker.isConnected){
    marker.disabled=false;$('#dismiss').disabled=false;$('#cancel').disabled=false;
    const back=sheet.querySelector('.rpBack');
    if(back)back.disabled=false
   }
   showError(e)
  }
 }

 function attach(data,back){
  const list=sheet.querySelector('.avBody .avList');
  if(!sheet.open||!list)return;
  const available=data.environment_status==='available';
  const panel=document.createElement('section');
  panel.className='rpPanel';
  panel.innerHTML=`<div class="rpPath">${available
    ?'已关联 '+esc(data.environment_file)+' · '+number(data.packages)+' 项包版本'
    :'没有唯一可用的环境清单'}</div>
   <div class="rpActions">
    <button id="rpExport" class="primary" ${enabled(data.inputs_ready)}>导出实验材料…</button>
    <button id="rpCompare" class="secondary" ${enabled(available)}>比对环境…</button>
    <button id="rpVerify" class="secondary">校验材料包…</button>
   </div>${available?'':envHelp}`;
  list.before(panel);
  $('#rpExport').onclick=()=>exportForm(data,back);
  $('#rpCompare').onclick=()=>compareForm(data,back);
  $('#rpVerify').onclick=()=>verifyForm('','',back)
 }

 function exportForm(data,back){
  const includesEnv=data.environment_status==='available';
  page('导出实验材料',paths(data)+`
   <p>将脚本、输入和配置按原相对路径复制到新目录，另附复现指引和输出摘要。仅登记为输出的文件不会复制。</p>
   <p class="rpNote">${includesEnv?'包含环境清单和依赖版本。':'没有可用环境清单，本次导出不附依赖版本。'}
    请确认脚本、配置和输入中没有不宜分享的数据或凭据。不会执行代码或安装依赖。</p>
   ${inputRow('rpTarget','新目录','','选择父目录','选择父目录后自动填入新目录名')}
   <p class="dim">请选择原项目和归档库之外的位置。不会覆盖已有目录。</p>`,back,
   '<button class="primary" id="rpSubmit">导出并校验</button>');
  picker('rpTarget',{title:'选择存放实验材料的父目录',folderName:true});
  $('#rpSubmit').onclick=()=>{
   const target=val('rpTarget');
   if(!target){showError('请先选择导出目录');return}
   task('exportRun','导出并校验实验材料',{...ref(data),target},result=>exportResult(result,back))
  }
 }
 function exportResult(result,back){
  page('材料已导出并校验',`<div class="rpPath">${esc(result.target)}</div>
   <p>共 ${number(result.files)} 份材料 · ${esc(fmtSize(result.bytes))} · ${result.environment_saved?
    number(result.packages)+' 项包版本':'无环境清单'}</p>
   <p>请先阅读 REPRODUCE.txt。请单独保存或通过可信渠道传递下方清单摘要。</p>
   <code class="rpDigest">${esc(result.manifest_sha256)}</code>
   <div class="rpActions"><button class="secondary" id="rpCopy">复制 SHA-256</button>
   <button class="primary" id="rpVerify">再次校验…</button><span class="copyMsg"></span></div>
   ${notes(result.warnings)}`,back);
  $('#rpCopy').onclick=()=>copy(result.manifest_sha256,'已复制');
  $('#rpVerify').onclick=()=>verifyForm(result.target,result.manifest_sha256,()=>exportResult(result,back))
 }

 function compareForm(data,back){
  page('比对实验环境',paths(data)+`
   <p>将归档中的 ${esc(data.environment_file)} 与目标 Python 环境生成的清单比对。仅核对平台和已记录的包版本。</p>
   ${inputRow('rpCandidate','目标环境清单','','选择 JSON','请选择本地 JSON 文件')}
   ${envHelp}`,back,'<button class="primary" id="rpSubmit">比对</button>');
  picker('rpCandidate',{title:'选择外部 Python 生成的环境清单 JSON',file:true});
  $('#rpSubmit').onclick=()=>{
   const candidate=val('rpCandidate');
   if(!candidate){showError('请选择目标 Python 生成的 JSON 清单');return}
   task('compareEnvironment','比对实验环境',{...ref(data),candidate},result=>differences(result,candidate,back))
  }
 }
 function differences(data,candidate,back){
  const groups=[['runtime','运行平台'],['changed','版本变化'],['missing','目标缺少'],['extra','目标新增']];
  page(data.matching?'已记录的平台和包版本一致':'发现环境差异',paths(data)+`
   <p>归档 ${number(data.expected_packages)} 项包版本 · 目标 ${number(data.actual_packages)} 项包版本</p>
   <p class="rpPath">${esc(candidate)}</p>
   <div class="rpActions" id="rpTabs">${groups.map(([key,title])=>`<button class="secondary" data-rp="${key}"
    ${enabled(data[key].length)}>${title} ${number(data[key].length)}</button>`).join('')}</div>
   <div id="rpDiff"></div>${notes(data.warnings)}`,back);
  function show(key,start=0){
   const rows=data[key],end=Math.min(start+50,rows.length);
   $$('[data-rp]').forEach(b=>b.setAttribute('aria-pressed',String(key===b.dataset.rp)));
   $('#rpDiff').innerHTML=`<div class="rpScroll"><table><thead><tr><th>项目</th><th>归档</th><th>目标</th></tr></thead>
    <tbody>${rows.slice(start,end).map(r=>`<tr><td>${esc(key==='runtime'?(runtimeNames[r.name]||r.name):r.name)}</td>
    <td>${esc(key==='missing'?r.version:(r.expected??'—'))}</td>
    <td>${esc(key==='extra'?r.version:(r.actual??'—'))}</td></tr>`).join('')}</tbody></table></div>
    <div class="rpActions">${start+1}–${end} / ${number(rows.length)}
    <button class="secondary" id="rpPrev" ${enabled(start)}>上一页</button>
    <button class="secondary" id="rpNext" ${enabled(end<rows.length)}>下一页</button></div>`;
   $('#rpPrev').onclick=()=>show(key,start-50);
   $('#rpNext').onclick=()=>show(key,end)
  }
  $$('[data-rp]').forEach(b=>b.onclick=()=>show(b.dataset.rp));
  const first=groups.find(([key])=>data[key].length);
  if(first)show(first[0])
 }

 function verifyForm(directory='',digest='',back){
  page('校验实验材料包',`<p>可在另一台电脑离线核对材料，无需打开原归档库。只读检查，不运行脚本。</p>
   ${inputRow('rpBundle','材料目录',directory,'选择材料目录','包含 manifest.json 的目录')}
   ${inputRow('rpDigest','可信的清单 SHA-256（可选）',digest,'','从提供方单独获取的 64 位摘要')}
   <p class="rpNote">留空只检查包内文件和摘要是否一致，无法验证材料来源。</p>`,
   back,'<button class="primary" id="rpSubmit">开始校验</button>');
  picker('rpBundle',{title:'选择包含 manifest.json 的实验材料目录'});
  $('#rpSubmit').onclick=()=>{
   const target=val('rpBundle'),expected=val('rpDigest')||null;
   if(!target){showError('请选择材料目录');return}
   if(expected&&!/^[a-f0-9]{64}$/i.test(expected)){showError('请填写完整的 64 位 SHA-256');return}
   task('verifyBundle','校验实验材料包',{target,expected},data=>{
    page(data.valid?'材料校验通过':'材料校验未通过',`<p class="rpPath">${esc(data.target)}</p>
     <p>通过 ${number(data.verified)} / ${number(data.files)} 份材料 · ${number(data.issue_count)} 项异常</p>
     <p>${data.pinned?'本次校验指定了外部清单摘要。':'仅检查包内一致性，未提供外部可信摘要。'}未执行实验。</p>
     ${data.manifest_sha256?`<code class="rpDigest">${esc(data.manifest_sha256)}</code>`:''}
     ${data.issues.length?`<div class="rpScroll">${data.issues.map(r=>`<p class="rpNote">${esc(r.path)} · ${esc(issueNames[r.state]||r.state)}</p>`).join('')}</div>`:''}
     ${data.issue_count>data.issues.length?'<p>最多列出前 100 项异常。</p>':''}`,
     ()=>verifyForm(target,expected||'',back))
   })
  }
 }
 return {attach,verify:()=>verifyForm()}
})();
