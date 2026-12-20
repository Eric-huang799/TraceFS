'use strict';
const vl=(action,args={})=>call('visual',{action,...args});
$('#visualSearch').onclick=()=>openVisual();

async function openVisual(initial=''){
 if(!state.edition?.visual){notify('当前档位未启用视觉搜图');return}
 const downloads=state.edition.qwen_download===true;
 forgetResults();
 modal('视觉搜图',`
 <div class="vlInputs">
  <div class="search">${icon('search')}<input id="vlText" maxlength="512" aria-label="画面描述" placeholder="描述画面，或在右侧选择参考图" autocomplete="off"></div>
  <button class="secondary" id="vlRef">${icon('picture')}参考图</button>
  <button class="primary" id="vlGo">搜索</button>
 </div>
 <div id="vlExample" hidden><span class="truncate"></span><button class="square" title="移除参考图">${icon('close')}</button></div>
 <div id="dates">${formatControl}<span>修改日期</span><input type="date" id="since" aria-label="开始日期">至<input type="date" id="until" aria-label="结束日期">
   <button id="vlReset">清除条件</button></div>
 ${downloads?`<div id="vlSetup" class="vlSetup" hidden>
  <div id="vlSetupInfo">视觉搜图需要本地视觉模型（约 4.27 GB）。会先检测本机已有的 Miniconda/Anaconda 环境并优先复用；没有可用环境时再下载约 148 MB 的便携运行时。</div>
  <div class="vlSetupRow"><button id="vlInstall" class="primary">下载并配置</button><button id="vlVerify" class="secondary">重新验证</button><button id="vlCancelInstall" class="secondary" hidden>取消</button><span id="vlSetupProgress" role="status"></span></div>
 </div>`:`<p id="vlLocal" class="vlSetup">仅使用已有的本地视觉环境。CPU 单张处理，任务完成后释放模型。</p>`}
 <div class="vlSource">
  <div class="vlLine">${icon('folder')}<select id="vlRoot" aria-label="视觉库目录"></select>
   <button id="vlPick">选择文件夹</button><button id="vlBuild" class="secondary">建立索引</button>
   <button id="vlStop" class="secondary" hidden>暂停</button></div>
  <div id="vlProgress" role="status"></div>
 </div>
 <div id="vlSummary" role="status"></div>
 <div id="vlGrid"></div>
 <div id="vlPages" hidden><button id="vlPrev">上一页</button><span></span><button id="vlNext">下一页</button></div>
 <div class="vlFoot"><span class="truncate" id="vlModel"></span>${downloads?
  '<button id="vlEnv" title="重新检测已有的 Miniconda/Anaconda 与视觉运行环境">环境配置…</button>':
  '<button id="vlVerify">重新验证本机环境</button>'}<button id="vlRelease">释放模型</button><button id="vlForget">移除索引</button></div>
`);
 sheet.classList.add('vl','semantic');
 const box=$('#vlGrid'),input=$('#vlText'),summary=$('#vlSummary'),roots=$('#vlRoot'),go=$('#vlGo');
 const active=()=>sheet.open&&box.isConnected&&!closed;
 let timer,closed=false,ref='',updatePicture=null,queued=null,last=null,waiting='',page=null,confirmTimer,reading=false,revision=0,envPanel=false;
 input.value=initial;
 const fail=e=>{if(active())$('#sheet .error').textContent=errorMsg(e)};
 const reset=()=>{
  page=null;box.replaceChildren();$('#vlPages').hidden=true;summary.textContent='';
  $('#sheet .error').textContent='';autoFormat();
 };
 const inputs=on=>{
  for(const el of [input,go,$('#vlRef'),$('#vlReset'),$('#aiFormat'),$('#since'),$('#until'),$('#vlExample button')])el.disabled=on
 };
 function display(s){
  last=s;
  const p=s.progress||{},stats=s.info||{},pending=s.searching||!!waiting,setup=s.setup||{},setting=!!setup.busy,verifying=!!s.verifying;
  if(setup.stage==='done'&&s.available)envPanel=false;
  const showSetup=setting||setup.stage==='error'||setup.stage==='cancelled'||envPanel||(!s.available&&!verifying);
  if(downloads){
   $('#vlSetup').hidden=!showSetup;
   $('#vlEnv').hidden=setting;
  }else{
   $('#vlVerify').disabled=verifying||s.busy||pending;
   $('#vlLocal').textContent=s.reason+(s.available||verifying?'':' 请检查本地 Python 环境与已有的 Qwen 模型。')+(s.verify_error?' '+s.verify_error:'')
  }
  if(downloads&&showSetup){
   $('#vlSetupInfo').hidden=setting;
   $('#vlInstall').hidden=setting;
   $('#vlInstall').textContent=setup.stage==='error'?'重试':setup.stage==='cancelled'?'继续下载':
     s.available?'重新检测并配置':'下载并配置';
   $('#vlVerify').hidden=setting||verifying;
   $('#vlCancelInstall').hidden=!setting;
   const sourceNames={env:'环境变量指定',saved:'已保存配置',conda:'Miniconda/Anaconda',portable:'便携运行时'};
   let line;
   if(setting)line=setup.message||'正在配置视觉环境…';
   else if(setup.stage==='error')line='配置失败：'+(setup.error||'未知错误');
   else if(setup.stage==='cancelled')line=setup.message||'已取消';
   else if(s.available)line=`当前环境：${sourceNames[s.runtime?.source]||'已检测'}。重新检测会优先复用可用环境，缺少模型时才下载。`;
   else if(s.missing==='python'||s.missing==='env'){
     line='缺少可用的视觉运行环境。'+(s.verify_error?' '+s.verify_error:'');
   }else line=s.missing==='both'?'缺少视觉模型与运行环境。':'缺少视觉模型。';
   if(setting&&setup.total>0)line+=`  ${Math.floor(setup.done*100/setup.total)}%`;
   $('#vlSetupProgress').textContent=line;
   $('#vlSetupProgress').classList.toggle('error',setup.stage==='error');
  }
  if(roots.dataset.list!==JSON.stringify(s.roots)){
   roots.dataset.list=JSON.stringify(s.roots);
   roots.innerHTML=s.roots.map(r=>`<option value="${esc(r)}">${esc(r.length>68?r.slice(0,18)+'…'+r.slice(-47):r)}</option>`).join('')||'<option value="">暂未选择视觉库</option>'
  }
  roots.value=s.root;roots.title=s.root;
  roots.disabled=s.busy||pending||setting||!s.root;$('#vlPick').disabled=s.busy||pending||setting;
  $('#vlBuild').hidden=s.busy;$('#vlStop').hidden=!s.busy;
  $('#vlBuild').disabled=!s.available||!s.root||pending||setting;
  $('#vlBuild').textContent=stats.total?(stats.completed?'更新索引':'继续更新'):'建立索引';
  $('#vlRelease').disabled=!(s.loaded||s.loading)||s.busy||pending;
  $('#vlForget').disabled=!s.root||s.busy||pending||setting;
  inputs(pending||setting);go.disabled=pending||setting||!s.available||!s.root||!(stats.total||p.encoded||p.reused)||
   (s.busy&&(s.tier==='Dorian'||s.device==='CPU'));
  $('#vlModel').textContent=s.busy?'正在更新':(s.stage==='loading'||s.loading)?'正在准备搜索…':
    s.loaded&&s.stage!=='index'?'模型已就绪':'';
  $('#vlModel').title=s.device||'';
  $('#vlRelease').hidden=!s.loading&&(!s.loaded||s.stage==='index');
  let msg=s.verifying?'正在验证视觉运行环境…':!s.available?(downloads?'需要先配置视觉模型与运行环境':'本地视觉环境尚未就绪'):!s.root?'选择图片文件夹':
    s.busy?s.phase:(stats.total?`${diskCount(stats.total)} 个文件 · ${diskCount(stats.unique)} 张不同图片`:
    s.phase||'点击「建立索引」，首次处理需要一些时间');
  const prof=s.profile||{};
  if(prof.batch)msg+=` · ${prof.mode==='auto'?'自动':s.tier} ${prof.device==='cuda'?'GPU':'CPU'} · batch ${prof.batch}`+(prof.precision?` · ${prof.precision}`:'');
  if(prof.oom_fallback)msg+=' · 已自动降低 batch';
  if(s.busy&&p.scanned)msg+=` · 已检查 ${diskCount(p.scanned)} · 新增 ${p.encoded} · 复用 ${p.reused}`;
  if(s.busy&&p.encoded&&p.elapsed)msg+=` · ${(p.encoded/(p.elapsed/1000)).toFixed(1)} 张/秒`;
  if(!s.busy&&stats.total&&!stats.completed)msg+=' · 尚未完成，可继续更新';
  else if(!s.busy&&stats.completed)msg+=' · '+fmtDate(stats.completed*1000,true)+' 更新';
  if(p.skipped||p.inaccessible)msg+=` · 跳过 ${p.skipped} 张，${p.inaccessible} 处不可访问`;
  $('#vlProgress').textContent=msg;
  $('#vlProgress').classList.toggle('working',s.busy||s.searching);
  if(!page&&!waiting&&!s.searching){
   box.innerHTML=empty(s.busy?'正在建立索引':stats.total?'输入描述或选择参考图':'暂无已索引的图片',
   '','picture')
  }
 }
 function draw(d){
  page=d;autoFormat(d);
  summary.textContent=formatHint(d)+(d.count?`${diskCount(d.count)} 张图片`:'没有符合范围的已索引图片')+
      (last.busy||!last.info.completed?' · 当前为部分结果':'');
  box.innerHTML=d.rows.map((r,i)=>`<button class="vlTile" data-v="${i}" title="${esc(r.path)}" ${r.thumb?'':'disabled'}>
    <div>${r.thumb?`<img alt="" src="${r.thumb}">`:'文件有变化，请更新'}${r.copies>1?`<em>${r.copies} 份</em>`:''}</div>
    <span class="truncate">${esc(r.name)}</span></button>`).join('');
  box.scrollTop=0;
  for(const tile of box.querySelectorAll('[data-v]'))tile.onclick=()=>{
   const item=d.rows[+tile.dataset.v];
   if(waiting==='result')return;
   const show=openPicture(item.path,item.thumb);
   const load=()=>{updatePicture=show;request('zoom',{path:item.path})};
   if(waiting)queued=load;else load()
  };
  $('#vlPages').hidden=d.count<=d.limit;
  $('#vlPages span').textContent=`${1+d.offset/d.limit} / ${Math.ceil(d.count/d.limit)}`;
  $('#vlPrev').disabled=!d.offset;
  $('#vlNext').disabled=d.offset+d.limit>=d.count
 }
 async function poll(){
  if(!active()||reading)return;
  reading=true;
  const token=revision;
  try{
   const s=await vl('status');
   if(!active()||token!==revision)return;
   if(s.error){
    if(waiting==='full')updatePicture?.(null,s.error);
    else if(!page||waiting){fail(s.error);summary.textContent=''}
    waiting=''
   }
   if(waiting&&!s.searching){
    const type=waiting;
    const result=await vl(type);
    if(!active()||token!==revision)return;
    waiting='';last=s;
    if(result&&type==='result')draw(result);
    else if(type==='full')updatePicture?.(result)
   }
   display(s)
  }catch(e){fail(e)}
  finally{
   reading=false;
   if(active()&&!waiting&&queued){
    const next=queued;queued=null;
    if(picture.open){next();return}
   }
   if(active())timer=setTimeout(poll,waiting?70:(last?.busy||last?.loading||last?.stage==='loading')?350:last?.setup?.busy?300:1800)
  }
 }
 async function request(action,args={}){
  if(!active()||waiting)return;
  const token=++revision;
  clearTimeout(timer);
  $('#sheet .error').textContent='';
  if(['search','page','zoom'].includes(action)){
   waiting=action==='zoom'?'full':'result';
   inputs(true);
   if(action!=='zoom')summary.textContent='正在搜索…'
  }
  try{
   const d=await vl(action,args);
   if(active()&&token===revision)display(d)
  }catch(e){if(active()){
   if(waiting==='full')updatePicture?.(null,errorMsg(e));
   else{summary.textContent='';fail(e)}
   waiting='';if(last)display(last)
  }}
  finally{if(active()&&!reading)timer=setTimeout(poll,55)}
 }
 function select(path){reset();return request('select',{path})}
 $('#vlPick').onclick=async()=>{
  const path=await call('pickDir',{title:'选择视觉库，包含全部子文件夹'});
  if(path&&active())await select(path)
 };
 roots.onchange=()=>select(roots.value);
 $('#vlBuild').onclick=()=>{reset();request('build')};
 $('#vlStop').onclick=()=>request('pause');
 if(downloads){
  $('#vlInstall').onclick=()=>request('setup');
  $('#vlCancelInstall').onclick=()=>request('cancelSetup');
  $('#vlEnv').onclick=()=>{envPanel=!envPanel;if(last)display(last)};
 }
 $('#vlVerify').onclick=()=>request('verify');
 $('#vlForget').onclick=()=>{
  const btn=$('#vlForget');
  if(btn.dataset.target===last.root&&btn.dataset.target){
   btn.dataset.target='';btn.textContent='移除索引';clearTimeout(confirmTimer);
   reset();request('forget',{path:last.root})
  }else{
   btn.dataset.target=last.root;btn.textContent='确认移除？保留原图';
   clearTimeout(confirmTimer);confirmTimer=setTimeout(()=>{btn.dataset.target='';btn.textContent='移除索引'},4500)
  }
 };
 function reference(path){
  ref=path;$('#vlExample').hidden=!path;$('#vlExample span').textContent='参考图  '+basename(path);
  $('#vlExample span').title=path;reset()
 }
 $('#vlRef').onclick=async()=>{
  const path=await call('pickFile');if(path&&active())reference(path)
 };
 $('#vlExample button').onclick=()=>reference('');
 $('#vlReset').onclick=()=>{
  input.value=$('#since').value=$('#until').value=$('#aiFormat').value='';reference('');input.focus()
 };
 for(const el of [input,$('#since'),$('#until'),$('#aiFormat')])el.oninput=reset;
 let primed=0;
 function warmText(){
  if(!active()||!last?.preload||!last.available||!last.info.total||last.busy||waiting||!input.value.trim())return;
  if(Date.now()-primed<4000)return;
  primed=Date.now();
  vl('preload').catch(fail)
 }
 input.addEventListener('input',warmText);
 $('#vlRelease').onclick=()=>{primed=0;request('release')};
 go.onclick=()=>{
  if(go.disabled)return;
  try{diskDates(input)}catch(e){fail(e);return}
  if(!input.value.trim()&&!ref){input.focus();fail('请输入画面描述或选择一张参考图');return}
  reset();return request('search',{text:input.value,reference:ref,extension:val('aiFormat'),start:val('since'),end:val('until')})
 };
 input.onkeydown=e=>{if(!e.isComposing&&e.key==='Enter')go.click()};
 $('#vlPrev').onclick=()=>request('page',{offset:page.offset-page.limit});
 $('#vlNext').onclick=()=>request('page',{offset:page.offset+page.limit});
 sheet.addEventListener('close',()=>{
  closed=true;clearTimeout(timer);clearTimeout(confirmTimer);
  vl('dismiss').catch(()=>{});
  if(last?.setup?.busy)notify('视觉环境将在后台继续下载，退出软件后停止，下次可续传')
  else if(last?.busy)notify('视觉索引将在后台继续，退出软件后停止')
 },{once:true});
 input.focus();await vl('foreground');await poll();
 if(active()&&last?.preload&&last.available&&last.info.total&&!last.loaded&&!last.loading&&!last.error)await request('warm');
 if(initial.trim())warmText();
 return {select,reference}
}

async function checkVisual(root,assert,delay){
 const popup=await openVisual();
 assert(!!$('#vlInstall')===(await vl('status')).qwen_download,'download control follows hardware limits');
 await popup.select(root);
 for(let i=0;i<1500;i++){
  if(!$('#vlBuild').disabled)break;
  const msg=$('#sheet .error')?.textContent;if(msg)throw Error(msg);
  const progress=$('#vlProgress').textContent||'';
  const setupText=$('#vlSetupProgress')?.textContent||'';
  if(/缺少|验证失败|失败/.test(setupText))throw Error(setupText);
  if(/缺少|验证失败/.test(progress))throw Error(progress);
  await delay(100);
 }
 if($('#vlBuild').disabled)throw Error($('#vlProgress').textContent||'视觉环境未通过验证');
 $('#vlBuild').click();
 const waitFor=async test=>{
  for(let i=0;i<2700;i++){
   const msg=$('#sheet .error')?.textContent;if(msg)throw Error(msg);
   if(test())return;
   await delay(100)
  }
  throw Error('视觉搜索等待超时 '+$('#vlProgress').textContent)
 };
 await waitFor(()=>!$('#vlBuild').hidden&&$('#vlProgress').textContent.includes('更新')&&!$('#vlGo').disabled);
 $('#vlText').value='蓝色的折线图';$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===4);
 await delay(300);await call('capture');
 const first=$('.vlTile span').textContent;
 $('#vlText').value='蓝色的折线图 ext:webp';$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===1);
 assert($('.vlTile span').textContent==='curve.WEBP','visual WebP constraint');
 const before=$('.vlTile');
 before.focus();before.click();await waitFor(()=>picture.open&&$('#vlFrame img')&&!$('#vlGo').disabled);
 $('#vlBack').click();await delay(100);
 assert(sheet.open&&!picture.open&&before===$('.vlTile')&&$('#vlText').value.includes('ext:webp'),'visual return');
 $('#vlText').value='';popup.reference(root+'\\formats\\curve.jpg');$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===4);
 assert($('.vlTile span').textContent==='curve.jpg','reference image');
 $('#vlText').value='蓝色曲线 ext:webp';$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===1);
 assert($('.vlTile span').textContent==='curve.WEBP','reference plus description');
 const state=await vl('status');
 if(state.tier==='Dorian'){
  assert(!state.preload&&!state.qwen_download&&state.stage==='index','CPU weights released after query')
 }
 if(!state.device?.includes('NVIDIA')||state.tier==='Ionian'||state.profile?.precision==='fp16'){
  sheet.close();await vl('release');
  return {first,filtered:'curve.WEBP',reference:'curve.jpg',mixed:'curve.WEBP',device:state.device,released:true}
 }
 async function textReady(){
  for(let i=0;i<100;i++){
   const s=await vl('status');
   if(s.stage==='text')return s;
   if(s.error||!s.loaded)break;
   await delay(100)
  }
  throw Error('语言层未保留')
 }
 await vl('dismiss');await textReady();await vl('foreground');
 await vl('release');
 $('#vlText').value='';popup.reference(root+'\\formats\\curve.jpg');$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===4);
 const cached=await vl('status');
 assert(cached.stage==='index'&&$('.vlTile span').textContent==='curve.jpg','cached search without weights');
 popup.reference('');$('#vlText').value='蓝色的折线图';$('#vlText').dispatchEvent(new Event('input'));$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===4);
 const language=await vl('status');
 assert(language.stage==='text'&&$('.vlTile span').textContent===first,'staged text match');
 popup.reference(root+'\\formats\\curve.jpg');$('#vlText').value='蓝色曲线 ext:webp';$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===1);
 const vision=await vl('status');
 assert(vision.stage==='vision'&&$('.vlTile span').textContent==='curve.WEBP','staged image match');
 sheet.close();await delay(350);
 const kept=await textReady();
 assert(kept.allocation_mib<vision.allocation_mib,'vision memory released');
 const closed=await vl('release');
 assert(!closed.loaded&&!closed.loading,'manual release');
 return {first,filtered:'curve.WEBP',reference:'curve.jpg',mixed:'curve.WEBP',info:state.info,device:state.device,load_ms:state.load_ms,reference_stage:cached.stage,text_ms:language.load_ms,additional_vision_ms:vision.load_ms,after_close:kept.stage,active_mib:vision.allocation_mib,kept_mib:kept.allocation_mib,released:!closed.loaded}
}
