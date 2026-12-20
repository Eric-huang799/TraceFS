//! Populate the user's ev-index Store without a service or elevated volume handles.
use std::collections::{HashMap, HashSet};
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write, BufReader, BufWriter};
use std::os::windows::fs::{MetadataExt,OpenOptionsExt};
use std::os::windows::io::AsRawHandle;
use std::path::{Path,PathBuf};
use std::sync::{Arc,RwLock,mpsc};
use std::sync::atomic::{AtomicBool,AtomicUsize,Ordering::Relaxed};
use std::thread;
use ev_core::{Volume,EntryId,ATTR_DIRECTORY,ATTR_REPARSE_POINT};
use ev_index::Store;

pub struct Disk {
    pub store:Store,
    pub kids:HashMap<(usize,EntryId),Vec<EntryId>>,
    pub projects:HashSet<(usize,EntryId)>,
    pub count:usize,
    pub skipped:usize,
    pub generation:usize,
}
struct Row { name:String,attrs:u32,size:u64,modified:i64,created:i64 }
impl Row {
    fn new(name:String,m:fs::Metadata)->Option<Self>{
        if m.file_attributes() & ATTR_REPARSE_POINT != 0 || name.contains(['\t','\r','\n']) { return None }
        Some(Self{name,attrs:m.file_attributes(),size:if m.is_dir(){0}else{m.file_size()},
            modified:ev_core::filetime_to_unix(m.last_write_time() as i64),
            created:ev_core::filetime_to_unix(m.creation_time() as i64)})
    }
}
impl Disk {
    pub fn new(roots:&[PathBuf])->Self{
        let mut store=Store::new();
        for (vi,path) in roots.iter().enumerate(){
            let root=path.to_string_lossy();
            store.add_volume(Volume::new(vi as u16,root.as_ref(),root.chars().next().unwrap_or('C')));
        }
        Self{store,kids:HashMap::new(),projects:HashSet::new(),count:0,skipped:0,generation:0}
    }
    fn add(&mut self,vi:usize,parent:u32,row:Row)->u32{
        if row.name.to_ascii_lowercase().ends_with(".m") && row.attrs&ATTR_DIRECTORY==0 {
            self.projects.insert((vi,parent));
        }
        let vol=&mut self.store.volumes[vi];
        let id=vol.push(parent,&row.name,row.attrs,row.size,row.modified,row.created);
        self.kids.entry((vi,parent)).or_default().push(id);
        self.count+=1;
        id
    }
    fn child(&self,vi:usize,parent:u32,name:&str)->Option<u32>{
        let vol=&self.store.volumes[vi];
        self.kids.get(&(vi,parent))?.iter().copied().find(|id|vol.entries[*id as usize].name.eq_ignore_ascii_case(name))
    }
    fn forget(&mut self,vi:usize,parent:u32,id:u32){
        let mut stack=vec![id];
        while let Some(e)=stack.pop(){
            if let Some(kids)=self.kids.remove(&(vi,e)){stack.extend(kids);}
            self.projects.remove(&(vi,e));
            self.store.volumes[vi].mark_deleted(e);
            self.count-=1;
        }
        if let Some(kids)=self.kids.get_mut(&(vi,parent)){
            kids.retain(|x|*x!=id);
            if self.projects.contains(&(vi,parent)) && !kids.iter().any(|i|
                self.store.volumes[vi].entries[*i as usize].name.to_ascii_lowercase().ends_with(".m")){
                self.projects.remove(&(vi,parent));
            }
        }
    }
    fn change(&mut self,vi:usize,rel:&str,root:&Path)->Option<(PathBuf,u32)>{
        let mut parent=0;
        let mut it=rel.split('\\').peekable();
        while let Some(name)=it.next(){
            if name.is_empty()||name=="."||name==".."||name.contains([':', '/']) {return None}
            let found=self.child(vi,parent,name);
            if it.peek().is_some(){parent=found?;continue}
            let path=root.join(rel);
            let update=match fs::symlink_metadata(&path){
                Ok(m)=>Row::new(name.to_owned(),m),
                Err(e) if e.kind()==io::ErrorKind::NotFound=>None,
                Err(_)=>return None,
            };
            if let Some(id)=found{
                let e=&mut self.store.volumes[vi].entries[id as usize];
                if let Some(ref r)=update{
                    if e.is_dir()==(r.attrs&ATTR_DIRECTORY!=0){
                        e.name=Box::from(name);
                        e.mtime=r.modified; e.ctime=r.created;e.attrs=r.attrs;e.size=r.size;
                        self.generation+=1;return None
                    }
                }
                self.forget(vi,parent,id);
            }
            self.generation+=1;
            if let Some(r)=update{
                let directory=r.attrs&ATTR_DIRECTORY!=0;
                let id=self.add(vi,parent,r);
                if directory{return Some((path,id))}
            }
        }
        None
    }
}

pub type Shared=Arc<RwLock<Disk>>;
#[derive(Default)]
pub struct State {
    pub ready:AtomicBool,pub watching:AtomicUsize,pub lost:AtomicBool,pub cached:AtomicBool,pub progress:AtomicUsize,
}
fn scan(db:&Shared,vi:usize,root:PathBuf,id:u32,status:&State) {
    let home=std::env::var_os("USERPROFILE").map(PathBuf::from).unwrap_or_default();
    let mut stack=vec![(root,id)];
    while let Some((path,parent))=stack.pop(){
        let files=match fs::read_dir(&path){Ok(x)=>x,Err(_)=>{db.write().unwrap().skipped+=1;continue}};
        let mut batch=Vec::new();
        let mut skips=0;
        for item in files{
            if let Ok(entry)=item {
                if let (Ok(name),Ok(meta))=(entry.file_name().into_string(),entry.metadata()){
                    if let Some(row)=Row::new(name,meta){ batch.push(row);continue; }
                }
            }
            skips+=1;
        }
        let mut db=db.write().unwrap();
        let mut priority=Vec::new();
        db.skipped+=skips;
        for row in batch {
            let dir=row.attrs&ATTR_DIRECTORY!=0;
            let child=if dir {Some(path.join(&row.name))}else{None};
            let id=db.add(vi,parent,row);
            if let Some(p)=child {
                if home.starts_with(&p)|| p==home.join("Documents")||p==home.join("Desktop"){
                    priority.push((p,id))
                }else{stack.push((p,id))}
            }
        }
        status.progress.store(db.count,Relaxed);
        stack.extend(priority);
    }
}

// Watch ordinary directory entries with the user's permissions. Never create or change a USN journal.
#[link(name="kernel32")]
extern "system" {
    fn ReadDirectoryChangesW(handle:*mut std::ffi::c_void,buffer:*mut u32,len:u32,tree:i32,
       flags:u32,returned:*mut u32,overlapped:*mut u8,completion:*mut u8)->i32;
}
fn watch(vi:usize,root:PathBuf,tx:mpsc::SyncSender<(usize,String)>,state:Arc<State>) {
    let handle=match OpenOptions::new().read(true).access_mode(1).share_mode(7).custom_flags(0x02000000).open(root){
        Ok(f)=>f,Err(_)=>{state.lost.store(true,Relaxed);return}
    };
    let mut buf=vec![0u32;16384];
    state.watching.fetch_add(1,Relaxed);
    loop{
        let mut count=0;
        let ok=unsafe{ReadDirectoryChangesW(handle.as_raw_handle(),buf.as_mut_ptr(),65536,1,
            1|2|8|16,&mut count,std::ptr::null_mut(),std::ptr::null_mut())};
        if ok==0 {state.lost.store(true,Relaxed);break}
        if count==0{state.lost.store(true,Relaxed);continue}
        let mut pos=0;
        while pos+12<=count as usize{
            let next=buf[pos/4] as usize;
            let size=buf[pos/4+2] as usize;
            if size%2!=0||pos+12+size>count as usize {state.lost.store(true,Relaxed);break}
            let raw=unsafe{std::slice::from_raw_parts(buf.as_ptr().cast::<u8>().add(pos+12).cast::<u16>(),size/2)};
            if let Ok(name)=String::from_utf16(raw){
                if tx.try_send((vi,name)).is_err(){ state.lost.store(true,Relaxed) }
            }
            if next==0 {break}
            pos+=next;
        }
    }
    state.watching.fetch_sub(1,Relaxed);
}

// Snapshot contains only file names, parent ids, attributes, size and times. Recheck on each launch.
fn save(path:&Path,db:&Disk)->io::Result<()> {
    // A killed child may leave a staging file behind and Windows can reuse PIDs.
    let stamp=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default().as_nanos();
    let tmp=path.with_extension(format!("{}.{}.tmp",std::process::id(),stamp));
    let file=OpenOptions::new().write(true).create_new(true).open(&tmp)?;
    // Only remove a file we created. Close it before renaming or cleaning up.
    let result=write_cache(file,db).and_then(|_|fs::rename(&tmp,path));
    if result.is_err(){let _=fs::remove_file(&tmp);}
    result
}
fn write_cache(file:fs::File,db:&Disk)->io::Result<()> {
    let mut f=BufWriter::with_capacity(1<<20,file);
    f.write_all(b"TFDI02")?;
    for vol in &db.store.volumes{
        f.write_all(&(vol.entries.len() as u32).to_le_bytes())?;
        for e in vol.entries.iter().skip(1){
            f.write_all(&e.parent.to_le_bytes())?;f.write_all(&e.attrs.to_le_bytes())?;
            f.write_all(&e.size.to_le_bytes())?;f.write_all(&e.mtime.to_le_bytes())?;f.write_all(&e.ctime.to_le_bytes())?;
            f.write_all(&(e.name.len() as u32).to_le_bytes())?;
            f.write_all(e.name.as_bytes())?;
        }
    }
    f.flush()
}
fn load(path:&Path,roots:&[PathBuf])->Option<Disk>{
    let mut file=BufReader::with_capacity(1<<20,fs::File::open(path).ok()?);
    let mut sig=[0;6]; file.read_exact(&mut sig).ok()?;
    if &sig!=b"TFDI02" {return None}
    let mut db=Disk::new(roots);
    let mut header=[0u8;36];
    for vi in 0..roots.len(){
        let mut b=[0u8;4];file.read_exact(&mut b).ok()?;
        let n=u32::from_le_bytes(b);
        if n==0||n>100_000_000{return None}
        for id in 1..n {
            file.read_exact(&mut header).ok()?;
            let u=|x:usize|u32::from_le_bytes(header[x..x+4].try_into().unwrap());
            let l=|x:usize|i64::from_le_bytes(header[x..x+8].try_into().unwrap());
            let (parent,len)=(u(0),u(32) as usize);
            if parent>=id||len>4096||len==0{return None}
            let mut b=vec![0;len];file.read_exact(&mut b).ok()?;
            let name=String::from_utf8(b).ok()?;
            if name.contains(['\\','/',':','\t','\r','\n'])||name=="."||name==".."{return None}
            db.add(vi,parent,Row{name,attrs:u(4),size:l(8) as u64,modified:l(16),created:l(24)});
        }
    }
    Some(db)
}
pub fn run(roots:Vec<PathBuf>,cache:Option<PathBuf>,live:Shared,state:Arc<State>){
    let (tx,rx)=mpsc::sync_channel(65536);
    for (vi,root) in roots.iter().cloned().enumerate(){
        let tx=tx.clone();let st=state.clone();
        thread::spawn(move||watch(vi,root,tx,st));
    }
    drop(tx);
    let source=if let Some(prev)=cache.as_ref().and_then(|p|load(p,&roots)){
        *live.write().unwrap()=prev;
        state.cached.store(true,Relaxed);
        Arc::new(RwLock::new(Disk::new(&roots)))
    }else{live.clone()};
    for (vi,root) in roots.iter().enumerate(){scan(&source,vi,root.clone(),0,&state);}
    if !Arc::ptr_eq(&live,&source){
        let mut old=live.write().unwrap();std::mem::swap(&mut *old,&mut *source.write().unwrap());
    }
    drop(source);
    if let Some(p)=cache {
        if let Err(err)=save(&p,&live.read().unwrap()){
            // stderr may be surfaced to callers. Never include filesystem paths.
            let _=writeln!(io::stderr(),"cache_save_failed kind={:?} os={}",
                err.kind(),err.raw_os_error().unwrap_or(0));
        }
    }
    state.ready.store(true,Relaxed);
    while let Ok(first)=rx.recv(){
        let mut changes=HashSet::from([first]);
        for pair in rx.try_iter().take(4096){changes.insert(pair);}
        let mut changes:Vec<_>=changes.into_iter().collect();
        changes.sort_unstable();
        for (vi,rel) in changes {
            let new=live.write().unwrap().change(vi,&rel,&roots[vi]);
            if let Some((path,id))=new{scan(&live,vi,path,id,&state)}
        }
    }
}
