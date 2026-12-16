'use strict';
const vl=(action,args={})=>call('visual',{action,...args});
$('#visualSearch').onclick=()=>openVisual();

async function openVisual(initial=''){
 modal('视觉搜图',`
 <div class="vlInputs">
  <div class="search">${icon('search')}<input id="vlText" maxlength="512" aria-label="画面描述" placeholder="描述画面，或在右侧选择参考图" autocomplete="off"></div>
  <button class="secondary" id="vlRef">${icon('picture')}参考图</button>
  <button class="primary" id="vlGo">搜索</button>
 </div>
 <div id="vlExample" hidden><span class="truncate"></span><button class="square" title="移除参考图">${icon('close')}</button></div>
 <div id="dates">${formatControl}<span>修改日期</span><input type="date" id="since" aria-label="开始日期">至<input type="date" id="until" aria-label="结束日期">
   <button id="vlReset">清除条件</button></div>
 <div class="vlSource">
  <div class="vlLine">${icon('folder')}<select id="vlRoot" aria-label="视觉库目录"></select>
   <button id="vlPick">选择文件夹</button><button id="vlBuild" class="secondary">建立索引</button>
   <button id="vlStop" class="secondary" hidden>暂停</button></div>
  <div id="vlProgress" role="status"></div>
 </div>
 <div id="vlSummary" role="status"></div>
 <div id="vlGrid"></div>
 <div id="vlPages" hidden><button id="vlPrev">上一页</button><span></span><button id="vlNext">下一页</button></div>
 <div class="vlFoot"><span class="truncate" id="vlModel"></span><button id="vlRelease">释放模型</button><button id="vlForget">移除索引</button></div>
 <div id="vlZoom" hidden><div id="vlFrame"></div><div class="vlLine"><span class="truncate"></span><button id="vlReveal">显示位置</button><button id="vlCopy">复制路径</button><button id="vlBack" class="secondary">返回</button></div></div>`);
 sheet.classList.add('vl','semantic');
 const box=$('#vlGrid'),input=$('#vlText'),summary=$('#vlSummary'),roots=$('#vlRoot'),go=$('#vlGo');
 const active=()=>sheet.open&&box.isConnected&&!closed;
 let timer,closed=false,ref='',selection='',last=null,waiting='',page=null,confirmTimer,reading=false,revision=0;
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
  const p=s.progress||{},stats=s.info||{},pending=s.searching||!!waiting;
  if(roots.dataset.list!==JSON.stringify(s.roots)){
   roots.dataset.list=JSON.stringify(s.roots);
   roots.innerHTML=s.roots.map(r=>`<option value="${esc(r)}">${esc(r.length>68?r.slice(0,18)+'…'+r.slice(-47):r)}</option>`).join('')||'<option value="">暂未选择视觉库</option>'
  }
  roots.value=s.root;roots.title=s.root;
  roots.disabled=s.busy||pending||!s.root;$('#vlPick').disabled=s.busy||pending;
  $('#vlBuild').hidden=s.busy;$('#vlStop').hidden=!s.busy;
  $('#vlBuild').disabled=!s.available||!s.root||pending;
  $('#vlBuild').textContent=stats.total?(stats.completed?'更新索引':'继续更新'):'建立索引';
  $('#vlRelease').disabled=!(s.loaded||s.loading)||s.busy||pending;
  $('#vlForget').disabled=!s.root||s.busy||pending;
  inputs(pending);go.disabled=pending||!s.available||!s.root||!(stats.total||p.encoded||p.reused);
  $('#vlModel').textContent=s.model+(s.loaded?'  ·  '+s.device+(s.load_ms?'  ·  加载 '+(s.load_ms/1000).toFixed(1)+' 秒':''):s.loading?'  ·  '+s.phase:'  ·  本机运行');
  let msg=!s.available?'缺少视觉模型或 Python 环境，请查看本地推理说明':!s.root?'首次使用请选择本机图片目录。只处理该目录及其子目录。':
    s.busy?s.phase:(stats.total?`${diskCount(stats.total)} 个文件 · ${diskCount(stats.unique)} 张不同图片`:
    s.phase||'点击「建立索引」，首次处理需要一些时间');
  if(s.busy&&p.scanned)msg+=` · 已检查 ${diskCount(p.scanned)} · 新增 ${p.encoded} · 复用 ${p.reused}`;
  if(!s.busy&&stats.total&&!stats.completed)msg+=' · 尚未完成，可继续更新';
  else if(!s.busy&&stats.completed)msg+=' · '+fmtDate(stats.completed*1000,true)+' 更新';
  if(p.skipped||p.inaccessible)msg+=` · 跳过 ${p.skipped} 张，${p.inaccessible} 处不可访问`;
  $('#vlProgress').textContent=msg;
  $('#vlProgress').classList.toggle('working',s.busy||s.searching);
  if(!page&&!waiting&&!s.searching){
   box.innerHTML=empty(s.busy?'可在索引期间检索已完成的图片':stats.total?'用文字或参考图搜索整个视觉库':'先为图片建立视觉索引',
   stats.total?'按画面相似度排序，文件名和目录不参与评分':'原图留在本机。可暂停，更新时复用已处理的内容。','picture')
  }
 }
 function draw(d){
  page=d;autoFormat(d);
  summary.textContent=formatHint(d)+(d.count?`比较了 ${diskCount(d.count)} 张不同图片 · 检索 ${d.ms} 毫秒`:'没有符合范围的已索引图片')+
      (last.busy||!last.info.completed?' · 当前为部分结果':'');
  box.innerHTML=d.rows.map((r,i)=>`<button class="vlTile" data-v="${i}" title="${esc(r.path)}" ${r.thumb?'':'disabled'}>
    <div>${r.thumb?`<img alt="" src="${r.thumb}">`:'文件有变化，请更新'}${r.copies>1?`<em>${r.copies} 份</em>`:''}</div>
    <span class="truncate">${esc(r.name)}</span><small title="余弦相似度">${r.score.toFixed(3)}</small></button>`).join('');
  box.scrollTop=0;
  for(const tile of box.querySelectorAll('[data-v]'))tile.onclick=()=>{
   selection=d.rows[+tile.dataset.v].path;
   request('zoom',{path:selection})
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
   if(s.error){fail(s.error);waiting='';summary.textContent=''}
   if(waiting&&!s.searching){
    const type=waiting;
    const result=await vl(type);
    if(!active()||token!==revision)return;
    waiting='';last=s;
    if(result&&type==='result')draw(result);
    else if(result){
     $('#vlFrame').innerHTML=`<img alt="大图预览" src="${result}">`;
     $('#vlZoom span').textContent=selection;$('#vlZoom span').title=selection;
     $('#vlZoom').hidden=false;$('#vlBack').focus()
    }
   }
   display(s)
  }catch(e){fail(e)}
  finally{
   reading=false;
   if(active())timer=setTimeout(poll,waiting?70:last?.busy||last?.loading?400:2200)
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
   if(action!=='zoom')summary.textContent=last.loaded?'正在比较全部匹配的向量…':'正在加载本机模型并检索…'
  }
  try{
   const d=await vl(action,args);
   if(active()&&token===revision)display(d)
  }catch(e){if(active()){waiting='';summary.textContent='';fail(e);if(last)display(last)}}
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
 $('#vlRelease').onclick=()=>{reset();request('release')};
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
 go.onclick=()=>{
  if(go.disabled)return;
  try{diskDates(input)}catch(e){fail(e);return}
  if(!input.value.trim()&&!ref){input.focus();fail('请输入画面描述或选择一张参考图');return}
  reset();return request('search',{text:input.value,reference:ref,extension:val('aiFormat'),start:val('since'),end:val('until')})
 };
 input.onkeydown=e=>{if(!e.isComposing&&e.key==='Enter')go.click()};
 $('#vlPrev').onclick=()=>request('page',{offset:page.offset-page.limit});
 $('#vlNext').onclick=()=>request('page',{offset:page.offset+page.limit});
 $('#vlCopy').onclick=()=>copy(selection,'路径已复制');
 $('#vlReveal').onclick=()=>disk('reveal',{path:selection}).catch(fail);
 const back=()=>{$('#vlZoom').hidden=true;$('#vlFrame').replaceChildren();input.focus()};
 $('#vlBack').onclick=back;
 const cancel=e=>{if(active()&&!$('#vlZoom').hidden){e.preventDefault();back()}};
 sheet.addEventListener('cancel',cancel);
 sheet.addEventListener('close',()=>{
  closed=true;clearTimeout(timer);clearTimeout(confirmTimer);sheet.removeEventListener('cancel',cancel);
  if(last?.busy)notify('视觉索引将在后台继续，退出软件后停止')
 },{once:true});
 input.focus();await poll();
 if(active()&&last?.available&&last.info.total&&!last.loaded&&!last.loading&&!last.error)await request('warm');
 return {select,reference}
}

async function checkVisual(root,assert,delay){
 const popup=await openVisual();
 await popup.select(root);
 if($('#vlBuild').disabled)throw Error($('#vlProgress').textContent);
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
 $('.vlTile').click();await waitFor(()=>$('#vlFrame img'));$('#vlBack').click();
 $('#vlText').value='';popup.reference(root+'\\formats\\curve.jpg');$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===4);
 assert($('.vlTile span').textContent==='curve.jpg','reference image');
 $('#vlText').value='蓝色曲线 ext:webp';$('#vlGo').click();
 await waitFor(()=>$$('.vlTile img').length===1);
 assert($('.vlTile span').textContent==='curve.WEBP','reference plus description');
 const state=await vl('status');sheet.close();
 return {first,filtered:'curve.WEBP',reference:'curve.jpg',mixed:'curve.WEBP',info:state.info,device:state.device,load_ms:state.load_ms}
}
