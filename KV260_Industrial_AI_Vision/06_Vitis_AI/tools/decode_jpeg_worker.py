"""给本机另一 Python 提供有长度前缀的只读 JPEG 解码服务。只收标准输入，不启动网络监听。"""
import io
import json
import struct
import sys
from PIL import Image, features


def read_exact(n):
    blob = sys.stdin.buffer.read(n)
    if len(blob) != n:
        raise ValueError('JPEG 帧截断')
    return blob


def main():
    if not features.check_feature('libjpeg_turbo'):
        raise RuntimeError('请显式选择链接 libjpeg-turbo 的 Pillow 解释器')
    stamp = dict(pillow=Image.__version__, libjpeg_turbo=features.version_feature('libjpeg_turbo'),
                 python=sys.version.split()[0])
    out = sys.stdout.buffer
    out.write(json.dumps(stamp).encode('ascii')+b'\n')
    n, = struct.unpack('<I',read_exact(4))
    if not 1<=n<=8:
        raise ValueError('每批 1 到 8 张')
    for _ in range(n):
        length, = struct.unpack('<I',read_exact(4))
        if not 1<=length<=8*1024*1024:
            raise ValueError('JPEG 字节数超限')
        with Image.open(io.BytesIO(read_exact(length)),formats=['JPEG']) as im:
            width, height = im.size
            if not (1<=width<=2048 and 1<=height<=2048):
                raise ValueError('仅接受当前公开图像实验的分辨率')
            # 与板端 IMREAD_IGNORE_ORIENTATION 一致，不做 EXIF 旋转或 ICC 转换。
            out.write(struct.pack('<II',width,height))
            out.write(im.convert('RGB').tobytes())
    if sys.stdin.buffer.read(1):
        raise ValueError('输入含尾随数据')


if __name__ == '__main__':
    main()
