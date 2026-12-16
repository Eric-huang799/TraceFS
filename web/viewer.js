'use strict';
// Keep the result dialog mounted, so leaving a preview never releases its index.
const picture=$('#picture');
let pictureId=0, suspendedResults=null;
function openPicture(path,src,local=true){
 const token=++pictureId, target=document.activeElement;
 const list=$('#vlGrid')||$('#aiResults');
 const y=list?.scrollTop,top=sheet.scrollTop;
 $('#pictureName').textContent=basename(path);
 $('#picturePath').title=$('#picturePath').textContent=path;
 $('#vlReveal').hidden=!local;
 const status=$('#pictureStatus');
 status.textContent='';
 $('#vlCopy').onclick=async()=>{
  try{await call('copy',{text:path});if(token===pictureId)status.textContent='已复制'}
  catch(e){if(token===pictureId)status.textContent=errorMsg(e)}
 };
 $('#vlReveal').onclick=()=>disk('reveal',{path}).catch(e=>{
  if(token===pictureId)status.textContent=errorMsg(e)
 });
 const img=new Image();
 img.alt=basename(path);
 if(src)img.src=src;
 $('#vlFrame').replaceChildren(img);
 picture.showModal();$('#vlBack').focus({preventScroll:true});
 picture.addEventListener('close',()=>{
  if(token!==pictureId)return;
  $('#vlFrame').replaceChildren();
  $('#vlCopy').onclick=$('#vlReveal').onclick=null;
  if(target?.isConnected)target.focus({preventScroll:true});
  if(list?.isConnected)list.scrollTop=y;
  if(sheet.open)sheet.scrollTop=top
 },{once:true});
 return (url,message='')=>{
  if(!picture.open||token!==pictureId)return;
  if(url)img.src=url;
  status.textContent=message
 }
}
$('#vlBack').onclick=$('#closePicture').onclick=()=>picture.close();

// Details use the main window. Retain the live search controls and their
// closures for one return trip. A new search or library change invalidates them.
function forgetResults(){
 suspendedResults=null;$('#resultBack').hidden=true
}
function rememberResults(resume){
 const list=$('#aiResults'), focused=document.activeElement;
 const y=list.scrollTop, top=sheet.scrollTop, cls=sheet.className;
 const nodes=[...sheet.childNodes];
 sheet.close();sheet.replaceChildren();
 suspendedResults=()=>{
  sheet.className=cls;sheet.replaceChildren(...nodes);
  sheet.showModal();resume();
  focused?.focus({preventScroll:true});list.scrollTop=y;sheet.scrollTop=top
 };
 $('#resultBack').hidden=false
}
function goBack(){
 if(mutating)return false;
 if(picture.open){picture.close();return true}
 if(sheet.open){
  if(sheet.classList.contains('large')){sheet.close();return true}
  return false
 }
 if(!suspendedResults)return false;
 const resume=suspendedResults;
 forgetResults();closeMenu();resume();return true
}
$('#resultBack').onclick=goBack;
document.addEventListener('keydown',e=>{
 if(e.isComposing)return;
 if(picture.open){
  if(['Escape','BrowserBack'].includes(e.key)||(e.key==='ArrowLeft'&&e.altKey)||
     (e.key===' '&&e.target===$('#vlBack'))){e.preventDefault();goBack()}
  e.stopImmediatePropagation();return
 }
 if((e.key==='BrowserBack'||(e.altKey&&e.key==='ArrowLeft')||
   (e.key==='Escape'&&!sheet.open&&$('#menu').hidden))&&goBack()){
  e.preventDefault();e.stopImmediatePropagation()
 }
},true);
document.addEventListener('mouseup',e=>{if(e.button===3&&goBack())e.preventDefault()});
