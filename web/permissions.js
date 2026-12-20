'use strict';

async function openPermissions(skill_state=''){
 try {
  showPermissions(await call('mcp',{action:'status',skill_state}));
 }catch(e){showError(e)}
}

function showPermissions(s,notice=''){
 const live=s.enabled&&!s.expired;
 const until=s.expired?'已过期':s.expires_at?new Date(s.expires_at).toLocaleString():'长期';
 const selected=s.states.find(x=>x.path===s.skill_state);
 const options=s.states.map(x=>`<option value="${esc(x.path)}" ${x.path===s.skill_state?'selected':''}>${esc(x.label)}${x.managed?' · MCP 配置':''}</option>`).join('');
 const row=(glyph,label,value)=>`<div class="tfPermRow"><dt>${icon(glyph)}${label}</dt><dd>${esc(value||'未授权')}</dd></div>`;
 const allowed=s.has_scopes&&!s.expired;
 const mcp=s.legacy?'旧版配置':live?'已启用':s.configured?'已失效':'未启用';
 const chip=(label,value,active)=>`<span class="tfPermState${active?' on':''}">${esc(label)} · ${esc(value)}</span>`;
 const controls=[
  ['snapshot','撤销快照许可',s.scopes.snapshot,'撤销后，所选位置的受管 MCP 和 Skill 都不能再建立快照。保留已有的读取范围。'],
  ['managed',s.legacy?'移除本机旧配置':'停用受管 MCP',s.configured,s.legacy?'只移除本机生成的配置。旧版客户端仍有访问权限，请另行停止服务并移除配置。':'当前受管配置在下次调用时失效。此位置的 Skill 仍可在有效期内访问。'],
  ['all','清除共享授权',s.has_scopes||s.configured,'清除此位置的所有目录和快照许可，并停用对应的受管 MCP。原文件和历史快照将保留。']
 ];
 modal('Agent 权限管理',`<div class="tfPerm">
 <div class="tfPermStatus">
 ${chip('受管 MCP',mcp,live)}
 ${chip('共享范围',s.expired?'已过期':allowed?(s.scopes.snapshot?'可建快照':'只读'):'未授权',allowed)}
 <button type="button" id="tfPermRefresh">${icon('refresh')}刷新</button></div>
 <label for="tfPermScope">授权位置</label>
 <select id="tfPermScope" class="tfPermSelect">${options}</select>
 <p class="tfPermLocation">${esc(s.scopes_file)}</p>
 ${!selected?.managed&&s.states.some(x=>x.managed)?'<p class="dim">受管 MCP 正使用另一份授权。以下操作只影响所选位置。</p>':''}
 <dl>
 ${row('folder','文件夹',s.scopes.folder)}
 ${row('picture','图库',s.scopes.gallery)}
 ${row('archive','归档库',s.scopes.repo)}
 ${row('clock','有效期',s.has_scopes?until:'未授权')}
 </dl>
 <div class="tfPermActions">${controls.map(([id,title,enabled])=>`<button type="button" class="secondary" data-perm="${id}" ${enabled?'':'disabled'}>${title}</button>`).join('')}</div>
 <div id="tfPermConfirm" hidden></div>
 <p role="status" class="tfPermNotice">${esc(notice)}</p>
 <p class="tfPermCaution">仅管理所选位置的受管 MCP 和新版 Skill。旧版或手动指定目录的服务需在各客户端停用。撤销将阻止后续调用，已开始的快照可能继续完成。</p>
 <div class="buttons"><button id="tfPermEdit" class="primary">${icon('edit')}编辑授权和有效期</button></div>
 </div>`);
 sheet.classList.add('permissionsSheet');
 const reload=path=>locked(async()=>showPermissions(await call('mcp',{action:'status',skill_state:path})));
 $('#tfPermRefresh').onclick=()=>reload(s.skill_state);
 $('#tfPermScope').onchange=e=>{
  const path=e.target.value;
  e.target.value=s.skill_state;
  reload(path)
 };
 $('#tfPermEdit').onclick=()=>locked(async()=>mcpDialog(await call('mcp',{action:'status',skill_state:s.skill_state})));
 const ask=$('#tfPermConfirm');
 for(const [id,title,enabled,detail] of controls){
  if(!enabled)continue;
  const button=$(`[data-perm="${id}"]`);
  button.onclick=()=>{
   ask.innerHTML=`<p>${esc(detail)}</p><div class="buttons"><button class="secondary" id="tfPermBack">取消</button><button class="danger" id="tfPermSubmit">确认${esc(title)}</button></div>`;
   ask.hidden=false;
   $('#tfPermBack').onclick=()=>{ask.hidden=true;button.focus()};
   $('#tfPermSubmit').onclick=()=>locked(async()=>{
    const fresh=await call('mcp',{action:'revoke',target:id,skill_state:s.skill_state});
    showPermissions(fresh,`已${title}`);
   });
   $('#tfPermBack').focus();
  }
 }
}
