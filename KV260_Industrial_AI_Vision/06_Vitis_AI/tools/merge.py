"""为无网络 QEMU 的 ext4 根创建 Linux tar。分层校验，处理 OCI whiteout，保留原始链接。"""
import tarfile,gzip,pathlib,os,json,posixpath,hashlib,time,shutil,collections,sys
from contextlib import ExitStack
cache=pathlib.Path(os.environ["VAI_CACHE"]).resolve()
src=cache/"oci"
tmp=cache/"untar"
vm=cache/"vm"
tmp.mkdir(exist_ok=True);vm.mkdir(exist_ok=True)
ts=time.monotonic()
def log(*args):
    print(round(time.monotonic()-ts,1),*args,flush=True)
def digest_file(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(4<<20),b''):h.update(b)
    return h.hexdigest()
def unpack():
    meta=json.loads((src/'config.json').read_bytes())
    expected=json.loads((src/'manifest.json').read_bytes())
    if digest_file(src/'manifest.json')!='f55bd069ffd56c6358cae29df19e6085f2bcf8ea5e045744aa412fd72db521ed':raise ValueError('manifest changed')
    if 'sha256:'+digest_file(src/'config.json')!=expected['config']['digest']:raise ValueError('config changed')
    paths=[]
    for idx,diff in enumerate(meta['rootfs']['diff_ids']):
        srcfile=src/('layer%02d.tar.gz'%idx)
        target=tmp/('layer%02d.tar'%idx)
        paths.append(target)
        if target.exists() and 'sha256:'+digest_file(target)==diff:
            log('verified',target.name,target.stat().st_size)
            continue
        if 'sha256:'+digest_file(srcfile)!=expected['layers'][idx]['digest']:raise ValueError('compressed hash failed '+str(idx))
        h=hashlib.sha256()
        with gzip.open(srcfile,'rb') as inf, target.open('wb') as out:
            for b in iter(lambda:inf.read(2<<20),b''):
                h.update(b);out.write(b)
        if 'sha256:'+h.hexdigest()!=diff:raise ValueError('uncompressed hash failed '+str(idx))
        log('ok',target.name,target.stat().st_size)
    return paths
def safe(path):
    if path.startswith('/') or '..' in path.split('/') or '\0' in path:raise ValueError('unsafe archive member')
    path=posixpath.normpath(path)
    return path
def table(paths):
    merged={}
    for i,file in enumerate(paths):
        pending={};remove=set();opaque=set()
        with tarfile.open(file,'r:') as t:
            for m in t:
                t.members.clear()
                n=safe(m.name)
                if n=='.':continue
                d,p=posixpath.split(n)
                if p=='.wh..wh..opq':opaque.add(d+'/');continue
                if p.startswith('.wh.'):remove.add(posixpath.join(d,p[4:]));continue
                if not (m.isdir() or m.isreg() or m.islnk() or m.issym()):raise ValueError((n,m.type))
                link=safe(m.linkname) if m.islnk() else m.linkname
                pending[n]=(i,m.offset_data,m.type,m.size,m.mode,m.uid,m.gid,int(m.mtime),link)
        if not all('/' in k or k for k in remove):raise ValueError('empty whiteout')
        if remove or opaque:
            prefixes=tuple(sorted(opaque|{n+'/' for n in remove}))
            merged={k:v for k,v in merged.items() if k not in remove and not k.startswith(prefixes)}
        merged.update(pending)
        log('index',file.name,len(pending),'whiteouts',len(remove),len(opaque),'total',len(merged))
    for n,(i,offset,ty,size,mode,uid,gid,mtime,link) in merged.items():
        p=posixpath.dirname(n)
        while p:
            if p in merged and merged[p][2]!=tarfile.DIRTYPE:raise ValueError(('parent not dir',p,n))
            p=posixpath.dirname(p)
        if ty==tarfile.LNKTYPE and (link not in merged or merged[link][2] not in (tarfile.REGTYPE,tarfile.AREGTYPE)):
            raise ValueError(('ambiguous hard link',n,link))
    return merged
def combine(paths):
    m=table(paths)
    log('types',collections.Counter(v[2] for v in m.values()),'bytes',sum(v[3] for v in m.values()))
    target=vm/'root.tar'
    with ExitStack() as stack:
        streams=[stack.enter_context(p.open('rb',buffering=2<<20)) for p in paths]
        o=stack.enter_context(tarfile.open(target,mode='w:',format=tarfile.GNU_FORMAT,copybufsize=1<<20))
        def order(n):
            i,offset,ty=m[n][:3]
            return ((0 if ty==tarfile.DIRTYPE else 3 if ty==tarfile.SYMTYPE else 2 if ty==tarfile.LNKTYPE else 1),
                    i,offset)
        for count,n in enumerate(sorted(m,key=order)):
            i,offset,ty,size,mode,uid,gid,mtime,link=m[n]
            ti=tarfile.TarInfo(n)
            ti.type=ty;ti.size=size;ti.mode=mode;ti.uid=uid;ti.gid=gid;ti.mtime=mtime;ti.linkname=link
            if ti.isreg():
                f=streams[i];f.seek(offset);o.addfile(ti,f)
            else:o.addfile(ti)
            if count%20000==0:log('progress',count,'bytes',o.offset)
    log('final',target.name,target.stat().st_size)
    (vm/'root.tar.sha256').write_text(digest_file(target)+'  root.tar\n',encoding='ascii')
    log('ready')
if __name__=="__main__":
    files=unpack()
    if '--unpack-only' not in sys.argv:combine(files)

