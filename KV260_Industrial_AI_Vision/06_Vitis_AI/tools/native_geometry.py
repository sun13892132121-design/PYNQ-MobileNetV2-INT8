"""仅核查冻结 ZIP 中 1760 个原始载荷。导出无路径、无像素的尺寸表。"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import zipfile
from check_runner_ext import direct_reference, require, REPORT

GEOMETRY=REPORT/'native_geometry.json'


def bmp(blob):
    """在 CRC 已核实的字节上检查 BMP 文件头，返回真实图像大小。"""
    require(54<=len(blob)<=2*1024**2 and blob[:2]==b'BM','非预期图片格式')
    size,_,offset=struct.unpack_from('<III',blob,2)
    dib,w,h,planes,bits,compression=struct.unpack_from('<IiiHHI',blob,14)
    require(dib==40 and w>0 and h!=0 and planes==1 and bits==8 and compression==0,
            '需未压缩的 8 位 BMP')
    stride=((w+3)//4)*4
    require(54<=offset<=len(blob) and size==offset+abs(h)*stride==len(blob),'像素行长度')
    return [w,abs(h),size]


def data_fingerprint(rows):
    return hashlib.sha256(('\n'.join(x['path'] for x in rows)+'\n').encode('utf8')).hexdigest()


def collect(archive,replay,rows):
    h=hashlib.sha256()
    with archive.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):
            h.update(b)
        require(h.hexdigest()==replay['test_zip_sha256'],'测试 ZIP 与冻结摘要不同')
        f.seek(0)
        with zipfile.ZipFile(f) as z:
            names=z.namelist()
            require(len(names)==len(set(names))==len(rows)+1 and
                    set(names)=={'test.csv'}|{r['path'] for r in rows},'ZIP 清单')
            sizes=[]
            for r in rows:
                info=z.getinfo(r['path'])
                require(info.compress_type==zipfile.ZIP_STORED and 54<=info.file_size<=2*1024**2,'ZIP 成员类型')
                sizes.append(bmp(z.read(info)))
    return dict(zip_sha256=h.hexdigest(),ordered_paths_sha256=data_fingerprint(rows),
                fields=['width','height','payload_bytes'],geometry=sizes)


def save(data):
    raw=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode('utf8')+b'\n'
    if GEOMETRY.exists():
        require(GEOMETRY.read_bytes()==raw,'原尺寸记录不同，禁止覆盖')
    else:
        GEOMETRY.write_bytes(raw)
    print('8-bit BMP',len(data['geometry']),hashlib.sha256(raw).hexdigest())


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--zip',type=Path,required=True)
    source=p.parse_args().zip
    _,replay,rows,_,_=direct_reference()
    save(collect(source,replay,rows))
