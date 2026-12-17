//! Private line protocol over anonymous pipes. Never open a listening port.
mod index;
use index::{Disk, State};
use ev_index::parallel::{default_threads, workers_for, SortVal};
use ev_query::{Node,Field,Candidate};
use std::cmp::Ordering;
use std::collections::BinaryHeap;
use std::io::{self,BufRead,BufWriter,Write};
use std::path::PathBuf;
use std::sync::{Arc,Mutex,RwLock,atomic::{AtomicBool,AtomicUsize,Ordering::Relaxed}};
use std::thread;
use std::time::Duration;

#[derive(Eq,PartialEq)]
struct Key(SortVal,usize,usize,bool);
impl PartialOrd for Key{
    fn partial_cmp(&self,b:&Self)->Option<Ordering>{Some(self.cmp(b))}
}
impl Ord for Key{
    fn cmp(&self,b:&Self)->Ordering{
        self.3.cmp(&b.3).then_with(||if self.3{b.0.cmp(&self.0)}else{self.0.cmp(&b.0)})
            .then(self.1.cmp(&b.1)).then(self.2.cmp(&b.2))
    }
}
fn valid(node:&Node)->bool{
    match node {
        Node::Not(n)=>valid(n),
        Node::And(v)|Node::Or(v)=>v.iter().all(valid),
        Node::Field(Field::Regex|Field::DupeSize|Field::DupeDateModified|Field::Child|Field::ChildCount|Field::Attributes|Field::DateAccessed|Field::Case|Field::Diacritics,_)=>false,
        _=>true,
    }
}
struct Request<'a>{
    start:i64,end:i64,zone:i64,order:&'a str,desc:bool,matlab:bool,
    node:Node,path:bool,take:usize,
}
type Hits=(usize,Vec<Key>);
#[derive(Default)]
struct Activity{busy:AtomicBool,processed:AtomicUsize}
fn shard(db:&Disk,r:&Request,vi:usize,lo:usize,hi:usize,progress:&AtomicUsize)->Hits{
    let vol=&db.store.volumes[vi];
    let mut total=0;
    let mut heap=BinaryHeap::new();
    let mut path=String::new();
    let mut parent=u32::MAX;
    let mut prefix=0;
    let mut depth=0;
    let mut pending=0usize;
    for i in lo..hi{
        pending+=1;
        if pending>=4096{progress.fetch_add(pending,Relaxed);pending=0;}
        let e=&vol.entries[i];
        if e.is_ghost()||e.mtime<r.start||e.mtime>=r.end{continue}
        if r.path {
            if parent!=e.parent{
                parent=e.parent;
                path=vol.full_path(parent);
                path.push('\\');prefix=path.len();
                depth=path.bytes().filter(|c|*c==b'\\').count() as u32;
            }
            path.truncate(prefix);
            path.push_str(&e.name);
        }
        let c=Candidate{name:&e.name,path:&path,parent_name:&vol.entries[e.parent as usize].name,
            size:e.size,mtime:e.mtime.saturating_add(r.zone),ctime:e.ctime.saturating_add(r.zone),
            is_dir:e.is_dir(),depth,attrs:e.attrs};
        if !ev_query::matches(&r.node,&c)|| (r.matlab && !db.projects.contains(&(vi,e.parent))) {continue}
        total+=1;
        let key=Key(match r.order{
            "name"=>SortVal::Text(e.name.to_lowercase()),
            "size"=>SortVal::Num(e.size),
            "path"=>SortVal::Text(path.to_lowercase()),
            _=>SortVal::Time(e.mtime),
        },vi,i,r.desc);
        if heap.len()<r.take{heap.push(key)}
        else if key < *heap.peek().unwrap(){*heap.peek_mut().unwrap()=key}
    }
    if pending>0{progress.fetch_add(pending,Relaxed);}
    (total,heap.into_vec())
}
fn query(db:&Disk,line:&str,activity:&Activity)->Result<Hits,String>{
    if line=="s"{return Ok((0,vec![]))}
    let a:Vec<_>=line.splitn(10,'\t').collect();
    if a.len()!=10||a[0]!="q" {return Err("无效请求".into())}
    let number=|i:usize|a[i].parse::<i64>().map_err(|_|"无效范围");
    let offset=number(1)?.clamp(0,50000) as usize;
    let take=offset+number(2)?.clamp(1,4096) as usize;
    let text=a[9].trim();
    if text.len()>2048||text.matches(['!','(']).count()>64{return Err("表达式过长".into())}
    let node=if text.is_empty(){Node::And(vec![])}else{ev_query::parse(text).map_err(|_|"请检查搜索语法或括号")?};
    if !valid(&node){return Err("全磁盘暂不支持这个查询字段".into())}
    let r=&Request{start:number(5)?,end:number(6)?,zone:number(7)?,order:a[3],desc:a[4]=="1",matlab:a[8]=="matlab",
        path:ev_query::needs_path(&node)||a[3]=="path",node,take};
    let mut total=0;
    let mut top=Vec::new();
    for (vi,v) in db.store.volumes.iter().enumerate(){
        let n=v.entries.len();
        let jobs=workers_for(n,default_threads().min(12)).max(1).min((100000/take).max(1));
        let step=n.div_ceil(jobs);
        thread::scope(|scope|{
            let mut handles=vec![];
            for lo in (1..n).step_by(step){
                handles.push(scope.spawn(move||shard(db,r,vi,lo,(lo+step).min(n),&activity.processed)));
            }
            for h in handles{
                let (number,mut items)=h.join().unwrap();total+=number;top.append(&mut items);
            }
        });
        if top.len()>take {top.select_nth_unstable(take);top.truncate(take);}
    }
    top.sort_unstable();
    Ok((total,top.into_iter().skip(offset).collect()))
}
fn main()->io::Result<()>{
    let mut args=std::env::args_os().skip(1);
    let cache=args.next().filter(|s|s!="-").map(PathBuf::from);
    let roots:Vec<_>=args.map(PathBuf::from).collect();
    if roots.is_empty(){return Ok(())}
    let live=Arc::new(RwLock::new(Disk::new(&roots)));
    let state=Arc::new(State::default());
    let (data,status)=(live.clone(),state.clone());
    thread::spawn(move||index::run(roots,cache,data,status));
    let activity=Arc::new(Activity::default());
    let out=Arc::new(Mutex::new(BufWriter::new(io::stdout())));
    {
        let out=out.clone();let activation=activity.clone();let watched=state.clone();
        thread::spawn(move||loop{
            thread::sleep(Duration::from_secs(1));
            if !activation.busy.load(Relaxed){continue}
            let progress=activation.processed.load(Relaxed);
            let indexing=watched.progress.load(Relaxed);
            let Ok(mut sink)=out.lock() else {continue};
            if !activation.busy.load(Relaxed){continue}
            let _=writeln!(sink,"P\t{}\t{}",progress,indexing);
            let _=sink.flush();
        });
    }
    let mut input=io::stdin().lock();
    let mut line=String::new();
    loop{
        line.clear();
        if input.read_line(&mut line)?==0{break}
        let request=line.trim_end_matches(['\r','\n']).to_string();
        activity.busy.store(true,Relaxed);
        activity.processed.store(0,Relaxed);
        let db=live.read().unwrap();
        let result=query(&db,&request,&activity);
        let mut sink=out.lock().unwrap();
        activity.busy.store(false,Relaxed);
        match result{
            Err(e)=>writeln!(sink,"ERR\t{}",e)?,
            Ok((total,hits))=>{
                writeln!(sink,"OK\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}",
                    db.count,db.skipped,db.generation,state.ready.load(Relaxed) as u8,state.watching.load(Relaxed),
                    state.lost.load(Relaxed) as u8,state.cached.load(Relaxed) as u8,state.progress.load(Relaxed),total,hits.len())?;
                for Key(_,vi,i,_) in hits{
                    let v=&db.store.volumes[vi];let e=&v.entries[i];
                    writeln!(sink,"{}\t{}\t{}\t{}",v.full_path(i as u32),e.size,e.mtime,e.is_dir() as u8)?;
                }
            }
        }
        sink.flush()?;
        drop(sink);
        drop(db);
    }
    Ok(())
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn query_reports_processed_entries(){
        let mut db=Disk::new(&[PathBuf::from("C:\\")]);
        for i in 0..200_000{
            db.store.volumes[0].push(0,&format!("f{i}"),0,1,1,1);
        }
        let activity=Activity::default();
        let result=query(&db,"q\t0\t10\tname\t0\t0\t9999999999\t0\t0\t",&activity);
        assert!(result.is_ok());
        assert!(activity.processed.load(Relaxed)>0);
    }
}
