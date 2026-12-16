'use strict';
const formatControl=`<select id="aiFormat" aria-label="图片文件后缀" title="只返回指定后缀的图片">
 <option value="">自动识别</option><option value="webp">WebP</option><option value="png">PNG</option>
 <option value="jpg">JPG</option><option value="jpeg">JPEG</option><option value="gif">GIF</option></select>`;
const formatHint=d=>d.formats?.length?d.formats.map(x=>'.'+x).join(' / ')+' · ':'';
function autoFormat(d){
 const select=$('#aiFormat');
 if(!select)return;
 const inferred=!select.value&&d?.formats?.length===1&&d.formats[0];
 const name=inferred&&[...select.options].find(o=>o.value===inferred)?.textContent;
 select.options[0].textContent=name?'自动 · '+name:'自动识别'
}
$('#describe').onclick=async()=>{
 if(state.disk)return diskPictures();
 if(!state.db){notify('请先打开归档库');return}
 const options=(items,selected)=>items.map(x=>`<option value="${esc(x)}" ${x===selected?'selected':''}>${esc(x)}</option>`).join('');
 const snaps=state.db.snaps;
 const scope=state.db.demo?'当前仅搜索演示库，未包含你的文件':`当前仅搜索 ${$('#libraryName').textContent} 的已索引图片`;
 modal('按描述找图',`
 <div class="aiScope"><span class="truncate" title="${esc(state.db.repo)}">${esc(scope)}</span><button id="aiOpen">打开库…</button><button id="aiFolder">添加文件夹…</button></div>
 <div class="ask">
   <div class="search">${icon('search')}<input id="thought" aria-label="画面描述" placeholder="例如，绿色折线一路下降，中间有波动" autocomplete="off" maxlength="1000"></div>
   <button id="aiGo" class="primary">查找</button>
 </div>
 <div class="scopes">
   <select id="aiSnap" aria-label="索引及查找的快照"><option value="">全部快照</option>${options(snaps.map(s=>s.label),state.label)}</select>
   <select id="aiEnv" aria-label="查找的环境"><option value="">全部环境</option>${options([...new Set(snaps.map(s=>s.environment))])}</select>
   ${formatControl}
   <button id="aiFilter" aria-expanded="false">${icon('clock')}时间范围${icon('down')}</button>
 </div>
 <div id="dates" hidden>
   <select id="when" aria-label="时间依据"><option value="modified_on">文件修改日期</option><option value="taken_on">拍摄日期</option><option value="run_on">运行日期</option><option value="snapshot_on">采集日期</option></select>
   <input type="date" aria-label="开始日期" id="since"> 至 <input type="date" aria-label="结束日期" id="until">
   <label><input type="checkbox" id="strict" checked> 严格匹配</label>
   <small>含起止两天。严格匹配会排除时间未知的版本，旧快照需重新采集才有文件修改日期。</small>
 </div>
 <div id="aiResults"></div>
 <div class="indexBar">
   <div><strong id="coverage" role="status">正在检查本地模型…</strong><small id="aiModel"></small></div>
   <button id="aiClear" title="清空本库的所有描述和向量，保留归档文件">清空索引</button>
   <button id="aiBuild" class="secondary">建立索引</button>
   <button id="aiStop" class="secondary" hidden>本张完成后停止</button>
 </div>
 <p class="privacy">可在描述中写 .webp 或 ext:png。格式只筛选查询结果。每批本机索引最多 32 张 PNG、JPEG、GIF 或 WebP，单张不超过 4 MiB、长边不超过 4096 像素。索引保存在当前库，关闭窗口即释放模型。</p>`);
 sheet.classList.add('semantic');
 sheet.addEventListener('close',()=>call('ai',{action:'release'}).catch(()=>{}),{once:true});
 const input=$('#thought'),results=$('#aiResults'),coverage=$('#coverage'),model=$('#aiModel'),build=$('#aiBuild'),stop=$('#aiStop'),clear=$('#aiClear');
 let cancel=false,resetTimer,canBuild=false,canSearch=false;
 const label=()=>val('aiSnap')||null;
 const op=async(action,args={})=>{
  const response=await call('ai',{action,...args});
  if(response?.error)throw new Error(response.error);
  return response
 };
 const reset=()=>{
  autoFormat();
  results.replaceChildren();
  clear.textContent='清空索引';clearTimeout(resetTimer)
 };
 const draw=d=>{
  coverage.textContent=`已索引 ${d.ready} / ${d.unique} 张不同图片 · 共 ${d.versions} 个版本`+(d.skipped?` · 跳过 ${d.skipped} 张`:'');
  model.textContent=d.model.replace('+','  ·  ');
  build.textContent=d.ready?'更新索引':'建立索引';
  canSearch=d.ready>0;canBuild=d.remaining>0||d.failed>0;
  if(!d.unique)model.textContent='当前范围内没有支持的图片';
  else if(!d.ready&&d.skipped===d.unique)model.textContent='只有摘要或图片过大，无法建立索引'
 };
 const busy=async(work,building=false)=>{
  if(mutating)return;
  mutating=true;cancel=false;stop.hidden=!building;build.hidden=building;
  const controls=$$('#sheet button,#sheet input,#sheet select').filter(el=>el!==stop);
  controls.forEach(el=>el.disabled=true);
  $('#sheet .error').textContent='';
  try{await work()}
  catch(e){showError(e)}
  finally{
   controls.forEach(el=>el.disabled=false);
   mutating=false;stop.hidden=true;stop.disabled=false;build.hidden=false;
   $('#aiGo').disabled=!canSearch;build.disabled=!canBuild;
   if(!results.childElementCount)input.focus()
  }
 };
 const refresh=async()=>{
  reset();canSearch=canBuild=false;
  coverage.textContent='未找到可用模型';model.textContent='普通检索与恢复可继续使用';
  draw(await op('status',{label:label()}))
 };
 $('#aiSnap').onchange=()=>busy(refresh);
 $('#aiFolder').onclick=()=>{sheet.close();create()};
 $('#aiOpen').onclick=async()=>{
  const path=await call('pickDir',{title:'选择包含 catalog.sqlite3 的归档库'});
  if(!path||!sheet.open)return;
  const next=await call('open',{path});
  sheet.close();await activate(next);$('#describe').click()
 };
 $('#aiFilter').onclick=e=>{
  const dates=$('#dates');dates.hidden=!dates.hidden;
  e.currentTarget.setAttribute('aria-expanded',!dates.hidden);
  if(dates.hidden){
   $('#since').value=$('#until').value='';$('#strict').checked=true;reset()
  }
 };
 $$('#dates input,#dates select,#aiEnv,#aiFormat').forEach(el=>el.onchange=reset);
 input.oninput=reset;
 stop.onclick=()=>{cancel=true;stop.disabled=true};
 build.onclick=()=>busy(async()=>{
  reset();
  const skip=[];
  let count=0;
  for(let ix=0;ix<32&&!cancel;ix++){
   coverage.textContent=`正在处理第 ${ix+1} 张 · 首次加载模型可能较慢`;
   const d=await op('build',{label:label(),limit:1,skip});
   draw(d);count+=d.encoded;
   d.errors.forEach(e=>skip.push(e.sha256));
   if(d.failed)$('#sheet .error').textContent=`有 ${skip.length} 张未完成，${d.errors[0].error}`;
   if(!d.remaining||(!d.encoded&&!d.failed))break
  }
  if(skip.length)canBuild=true;
  model.textContent=`${cancel?'已停止':'已处理'} · 新增 ${count} 张${skip.length?` · 失败 ${skip.length} 张`:''}${canBuild?' · 可继续更新':' · 本机推理'}`
 },true);
 clear.onclick=()=>{
  if(clear.textContent==='清空索引'){
   clear.textContent='确认清空整个库的索引？';
   resetTimer=setTimeout(()=>{clear.textContent='清空索引'},4500);return
  }
  busy(async()=>{await op('clear');notify('已清空语义索引，原始文件已保留');await refresh()})
 };
 async function openVersion(v){
  sheet.close();clearTimeout(delayed);seq++;resetFilter();state.label=v.label;nav();
  $('#query').value=v.sha256;word();
  Object.assign(state,{rows:[v],total:1,page:0});
  $('#detail').replaceChildren();
  $('#list').ariaBusy='false';drawList();
  $('#total').textContent='已选图片版本 · 按 SHA-256 核对';
  await chooseRow(0)
 }
 const search=(offset=0)=>busy(async()=>{
  const text=input.value.trim();
  if(!text&&!val('aiFormat'))throw new Error('请填写画面描述或选择图片格式');
  reset();results.innerHTML='<p>正在本机匹配图片…</p>';
  const limit=6;
  let data;
  try{
   data=await op('query',{text,extension:val('aiFormat'),label:label(),environment:val('aiEnv')||null,limit,offset,
    time_field:val('when'),start:val('since'),end:val('until'),strict:$('#strict').checked})
  }finally{results.replaceChildren()}
  autoFormat(data);
  if(!data.hits.length){
   results.textContent=formatHint(data)+(data.status==='index_not_ready'?'此范围内的图片尚未索引，请点建立或更新索引。':
    data.unknown_dates&&$('#strict').checked?`未找到匹配项，${data.unknown_dates} 个版本缺少所选日期。请切换时间依据或取消严格匹配。`:'没有符合条件的图片，请核对当前库和筛选条件。');
   return
  }
  const versions=[];
  const field=$('#when').selectedOptions[0].textContent;
  const stamp=v=>v.dates.length?v.dates.join('、'):'未知';
  const versionBtn=v=>{
   const n=versions.push(v)-1;
   return `<button class="pickVersion" data-pick="${n}" title="${esc(v.label+' · '+v.environment+' · '+v.path+' · '+field+' '+stamp(v)+(v.clue?' · '+v.clue:''))}"><b class="truncate">${esc(v.label)}</b><span class="truncate">${esc(v.environment+'　'+v.path)}</span><time class="truncate">${esc(stamp(v))}</time>${icon('right')}</button>`
  };
  results.innerHTML=`<p class="hint">${esc(formatHint(data))}${data.total} 个候选 · 显示${esc(field)}。名称及脚本仅供筛选，点选版本后按摘要核对。</p>`+
   data.hits.map((h,i)=>`<article>
    <div class="mini" data-image="${i}">${icon('picture')}</div>
    <div><div class="lead"><b class="truncate">${esc(h.versions[0].path.split('/').at(-1))}</b><span>${h.versions.length} 个版本</span></div>
    ${h.versions[0].clue?`<div class="clue truncate" title="${esc(h.versions[0].clue)}">${esc(h.versions[0].clue)}</div>`:''}
    <p class="caption" title="${esc(h.caption)}">${esc(h.caption)}</p>
    ${h.versions.slice(0,2).map(versionBtn).join('')}
    ${h.versions.length>2?`<details><summary>还有 ${h.versions.length-2} 个版本</summary>${h.versions.slice(2).map(versionBtn).join('')}</details>`:''}
    </div></article>`).join('')+
   (data.total>limit?`<div class="pager"><button id="earlier" ${offset?'':'disabled'}>上一页</button>${offset/limit+1} / ${Math.ceil(data.total/limit)}<button id="later" ${offset+limit>=data.total?'disabled':''}>下一页</button></div>`:'');
  results.scrollTop=0;
  $$('.pickVersion').forEach(btn=>btn.onclick=()=>openVersion(versions[+btn.dataset.pick]));
  $('#earlier')?.addEventListener('click',()=>search(offset-limit));
  $('#later')?.addEventListener('click',()=>search(offset+limit));
  const nodes=$$('[data-image]');
  (async()=>{
   for(const [i,node] of nodes.entries()){
    if(!node.isConnected||!sheet.open)return;
    const {snapshot,path,sha256}=data.hits[i].versions[0];
    const url=await op('thumbnail',{snapshot,path,sha256});
    if(url){
     const img=new Image();img.alt='候选图片';img.src=url;node.replaceChildren(img)
    }else node.title='当前归档没有可验证的预览'
   }
  })().catch(()=>{})
 });
 $('#aiGo').onclick=()=>search();
 input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing&&!$('#aiGo').disabled)search()};
 await busy(refresh)
};
