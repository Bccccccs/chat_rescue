"""Private, bounded attachment bundles and account-relative file transactions.

Never opens documents, launches media viewers, transcodes, or uploads payloads.
The adapter accepts only positively matched resources and portable DAT layouts.
"""
import ctypes as C
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import struct
import zlib
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo

CAPABILITY = 'mac-attachments-v1'
TYPES = {3, 43, (6 << 32) | 49}
MAX_FILE = 256 * 1024 * 1024
MAX_TOTAL = 2 * 1024 * 1024 * 1024
WINDOWS_MAX_TOTAL = 8 * 1024 * 1024 * 1024
DAT1, DAT2 = b'\x07\x08V1\x08\x07', b'\x07\x08V2\x08\x07'


def filename(name):
    if (not isinstance(name, str) or not name or name in ('.', '..')
            or len(name.encode('utf-8')) > 240 or any(ord(c) < 32 for c in name)
            or any(c in name for c in '/\\:\x00<>"|?*') or name.endswith((' ', '.'))
            or re.fullmatch(r'(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', name.split('.')[0])):
        raise ValueError('附件文件名不安全')
    return name


def validate_path(relative):
    if not isinstance(relative, str) or str(PurePosixPath(relative)) != relative:
        raise ValueError('附件路径无效')
    p = PurePosixPath(relative)
    if p.is_absolute() or any(x in ('.', '..') for x in p.parts):
        raise ValueError('附件路径越界')
    parts = p.parts
    if (len(parts) == 6 and parts[:2] == ('msg','attach')
            and re.fullmatch('[0-9a-f]{32}', parts[2]) and parts[4] == 'Img'):
        month, name = parts[3], parts[5]
    elif len(parts) == 4 and parts[:2] in (('msg','video'), ('msg','file')):
        month, name = parts[2], parts[3]
    else:
        raise ValueError('附件路径不在允许的微信媒体目录内')
    if not re.fullmatch(r'[0-9]{4}-(0[1-9]|1[0-2])', month):
        raise ValueError('附件月份无效')
    filename(name)
    return relative


def path_at(root, relative):
    validate_path(relative)
    p = Path(root)
    if p.is_symlink() or p.is_junction():
        raise ValueError('附件根目录不能是符号链接')
    for part in PurePosixPath(relative).parts:
        p = p / part
        if p.is_symlink() or p.is_junction():
            raise ValueError('附件文件或父目录不能是符号链接')
    if p.exists() and not p.is_file():
        raise ValueError('附件目的地不是普通文件')
    return p


def file_hash(root, relative):
    from .workflow import digest
    p = path_at(root, relative)
    return digest(p) if p.exists() else None


def check_state(root, expected):
    if len(expected) < 512:
        return all(file_hash(root, rel) == h for rel, h in expected.items())
    # PR #2: parallelize the final pass over large albums, bounding pending work.
    from concurrent.futures import ThreadPoolExecutor
    from functools import partial
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = pool.map(partial(file_hash, root), expected, buffersize=8)
        return all(actual == wanted for actual, wanted in zip(values, expected.values()))


def _check_file_limit(size):
    if size > MAX_FILE:
        raise ValueError(f'附件超过单文件 {MAX_FILE // (1024 * 1024)} MiB 限制')


def read_file(root, relative):
    p = path_at(root, relative)
    size = p.stat().st_size if p.is_file() else 0
    if not size:
        from .media_containers import MediaEvidenceError
        raise MediaEvidenceError('source-file-missing','媒体文件不存在或尚无本地内容')
    _check_file_limit(size)
    from .workflow import digest
    before = digest(p)
    with p.open('rb') as f:
        # Detect growth without reserving MAX_FILE bytes for every small file.
        raw = f.read(size + 1)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != before or digest(p) != before:
        raise ValueError('读取附件期间文件改变')
    return raw, before


def aes(data, key, encrypt):
    """Use the OpenSSL provider already linked by the bundled SQLCipher library."""
    if not isinstance(data, bytes) or not isinstance(key, bytes) or len(key) != 16 or len(data) > MAX_FILE:
        raise ValueError('DAT加密参数无效')
    if os.name == 'nt':
        from .windows_crypto import aes_ecb
        return aes_ecb(data, key, encrypt)
    from .vendor.sqlcipher_probe import library
    lib = library()
    specs = {
        'EVP_CIPHER_CTX_new': (C.c_void_p, []),
        'EVP_CIPHER_CTX_free': (None, [C.c_void_p]),
        'EVP_aes_128_ecb': (C.c_void_p, []),
        'EVP_CipherInit_ex': (C.c_int, [C.c_void_p,C.c_void_p,C.c_void_p,C.c_void_p,C.c_void_p,C.c_int]),
        'EVP_CipherUpdate': (C.c_int, [C.c_void_p,C.c_void_p,C.POINTER(C.c_int),C.c_void_p,C.c_int]),
        'EVP_CipherFinal_ex': (C.c_int, [C.c_void_p,C.c_void_p,C.POINTER(C.c_int)]),
    }
    try:
        for name,(restype,argtypes) in specs.items():
            fn = getattr(lib,name);fn.restype=restype;fn.argtypes=argtypes
    except AttributeError:
        raise ValueError('打包加密库没有图片DAT所需AES接口') from None
    if len(key) != 16 or len(data) > MAX_FILE:
        raise ValueError('DAT加密参数无效')
    ctx = lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise ValueError('无法创建DAT加密上下文')
    try:
        out=C.create_string_buffer(len(data)+32);n=C.c_int();tail=C.c_int()
        if (lib.EVP_CipherInit_ex(ctx,lib.EVP_aes_128_ecb(),None,key,None,int(encrypt)) != 1
                or lib.EVP_CipherUpdate(ctx,out,C.byref(n),data,len(data)) != 1
                or lib.EVP_CipherFinal_ex(ctx,C.byref(out,n.value),C.byref(tail)) != 1):
            raise ValueError('DAT密钥或填充校验失败')
        return out.raw[:n.value+tail.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def image_format(raw):
    if raw.startswith((b'II*\0',b'MM\0*')):
        from .media_containers import tiff_check
        tiff_check(raw);return 'tiff'
    if raw.startswith(b'\0\0\0\x0cJXL '):
        from .media_containers import jxl_check
        jxl_check(raw);return 'jxl'
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        pos=8;seen=[]
        while pos+12<=len(raw):
            n=struct.unpack('>I',raw[pos:pos+4])[0]
            if n>len(raw)-pos-12:break
            tag=raw[pos+4:pos+8];body=raw[pos+8:pos+8+n]
            crc=struct.unpack('>I',raw[pos+8+n:pos+12+n])[0]
            if zlib.crc32(tag+body)&0xffffffff!=crc:break
            seen.append(tag);pos+=12+n
            if tag==b'IEND':
                if pos==len(raw) and seen[0]==b'IHDR':return 'png'
                break
    elif raw.startswith(b'\xff\xd8\xff') and raw.endswith(b'\xff\xd9'):
        return 'jpeg'
    elif raw.startswith((b'GIF87a',b'GIF89a')) and raw.endswith(b';') and len(raw)>13:
        return 'gif'
    elif raw.startswith(b'RIFF') and raw[8:12]==b'WEBP' and len(raw)>=20 and struct.unpack('<I',raw[4:8])[0]+8==len(raw):
        return 'webp'
    elif raw.startswith(b'BM') and len(raw)>=54:
        # Explicit Windows BITMAPINFOHEADER / BI_RGB, 24 or 32 bits only.
        size,r1,r2,offset=struct.unpack_from('<IHHI',raw,2)
        header,width,height,planes,bits,compression,pixels=struct.unpack_from('<IiiHHII',raw,14)
        if size!=len(raw) or r1 or r2 or offset<14+header or offset>len(raw) or width<=0 or not height or planes!=1:
            raise ValueError('BMP 头、长度或像素偏移损坏')
        if header!=40 or bits not in (24,32) or compression!=0:
            from .media_containers import UnsupportedMediaFormat
            raise UnsupportedMediaFormat('BMP 编码布局尚未适配')
        stride=((width*bits+31)//32)*4
        if (size==len(raw) and r1==r2==0 and header==40 and width>0 and height!=0
                and planes==1 and bits in (24,32) and compression==0 and offset==54
                and pixels in (0,stride*abs(height)) and offset+stride*abs(height)==len(raw)):
            return 'bmp'
    elif raw.startswith(b'wxgf') and len(raw)>16:
        return 'wxgf'
    elif len(raw)>=24 and raw[4:8]==b'ftyp':
        size=struct.unpack_from('>I',raw)[0]
        brands={raw[8:12],*(raw[p:p+4] for p in range(16,min(size,len(raw)),4))}
        if 16<=size<=len(raw) and size%4==0:
            pos=size
            while pos+8<=len(raw):
                length=struct.unpack_from('>I',raw,pos)[0]
                if length<8 or length>len(raw)-pos:break
                pos+=length
            if pos==len(raw) and pos>size:
                if brands & {b'heic',b'heix',b'hevc',b'hevx',b'mif1',b'msf1',b'avif',b'avis'}:return 'heif'
                from .media_containers import UnsupportedMediaFormat
                raise UnsupportedMediaFormat('图片容器品牌尚未适配')
    raise ValueError('图片容器不完整或格式尚未适配')


def dat_parts(raw):
    if len(raw)<15 or raw[:6] not in (DAT1,DAT2):
        raise ValueError('DAT版本尚未适配')
    a,x=struct.unpack('<II',raw[6:14]);n=(a+16-a%16) if a else 0
    if a>MAX_FILE or x>MAX_FILE or 15+n+x>len(raw):
        raise ValueError('DAT长度无效')
    return a,x,n


def decode_dat(raw, key, xor):
    a,x,n=dat_parts(raw)
    head=aes(raw[15:15+n],key,False) if n else b''
    if len(head)!=a:raise ValueError('DAT解密长度不一致')
    tail=raw[15+n:]
    return head+(tail[:-x] if x else tail)+(bytes(b^xor for b in tail[-x:]) if x else b'')


def encode_dat(raw, header, key, xor):
    if not isinstance(header,bytes) or len(header)!=15:raise ValueError('DAT容器描述无效')
    a,x=struct.unpack('<II',header[6:14])
    if len(header)!=15 or header[:6] not in (DAT1,DAT2) or a+x>len(raw):
        raise ValueError('DAT容器描述无效')
    head=aes(raw[:a],key,True) if a else b''
    rest=raw[a:]
    return header+head+(rest[:-x] if x else rest)+(bytes(b^xor for b in rest[-x:]) if x else b'')


class Images:
    def __init__(self, root, owner):
        self.root=Path(root);self.owner=owner;self.dependencies={};self._verified=None;self._v1=None;self._xor=None

    def candidates(self):
        app_data=self.root.parent.parent/'app_data'
        codes=set()
        for sub in ('net/kvcomm','ilink/kvcomm'):
            folder=app_data/sub
            if folder.is_symlink():raise ValueError('图片密钥元数据目录不能使用符号链接')
            for p in folder.glob('key_*_*.statistic'):
                match=re.fullmatch(r'key_([0-9]+)_.*\.statistic',p.name)
                if match and not p.is_symlink():codes.add(int(match[1]))
        for code in sorted(codes):
            for own in dict.fromkeys((self.owner,self.root.name)):
                yield hashlib.md5((str(code)+own).encode()).hexdigest()[:16].encode(),code&255

    def decode(self, raw):
        if raw[:6] in (DAT1,DAT2):
            from .media_containers import UnsupportedMediaFormat, MediaEvidenceError
            a,x,n=dat_parts(raw)
            if a==0 and x==0:
                body=raw[15:];image_format(body)
                return body,{'format':'dat-v1' if raw[:6]==DAT1 else 'dat-v2','header':raw[:15].hex()}
            candidates=list(self.candidates()) if raw[:6]==DAT2 else [(b'cfcd208495d565ef',v) for v in range(256) if x] or [(b'cfcd208495d565ef',0)]
            if not candidates:
                raise MediaEvidenceError('image-key-metadata-missing','本账号缺少图片 DAT V2 密钥元数据；不能用数据库密钥代替图片密钥')
            matches={};unsupported=set()
            for key,xor in candidates:
                try:
                    body=decode_dat(raw,key,xor);kind=image_format(body)
                    if raw[:6]==DAT1 and x and kind in ('wxgf','heif','bmp','tiff','jxl'):
                        continue  # No complete checksum can disambiguate the V1 tail.
                    matches[body]=(key,xor)
                except UnsupportedMediaFormat:
                    unsupported.add(body)
                except ValueError:continue
            if not matches and len(unsupported)==1:
                raise UnsupportedMediaFormat('图片 DAT 已识别解密后的容器，但编码布局尚未适配')
            if len(matches)!=1 or unsupported:
                raise MediaEvidenceError('image-decryption-unverified','图片 DAT 解密结果无法唯一验证；可能为密钥参数不匹配或载荷不可读，未恢复图片本体')
            body=next(iter(matches))
            return body, {'format':'dat-v1' if raw[:6]==DAT1 else 'dat-v2','header':raw[:15].hex()}
        known_plain = raw.startswith((b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff', b'GIF87a', b'GIF89a', b'RIFF', b'BM', b'wxgf',b'II*\0',b'MM\0*',b'\0\0\0\x0cJXL ')) or raw[4:8] == b'ftyp'
        try:
            image_format(raw);return raw,{'format':'plain'}
        except ValueError:
            if known_plain: raise
        variants={}
        signatures = [(0,magic) for magic in (b'\xff\xd8\xff',b'\x89PNG\r\n\x1a\n',b'GIF87a',b'GIF89a',b'RIFF',b'BM',b'wxgf',b'II*\0',b'MM\0*',b'\0\0\0\x0cJXL ')] + [(4,b'ftyp')]
        for offset,magic in signatures:
            if len(raw)<offset+len(magic):continue
            xor=raw[offset]^magic[0]
            if bytes(b^xor for b in raw[offset:offset+len(magic)])!=magic:continue
            body=bytes(b^xor for b in raw)
            try:image_format(body);variants[body]=xor
            except ValueError:continue
        if len(variants)!=1:
            from .media_containers import UnsupportedMediaFormat
            raise UnsupportedMediaFormat('旧XOR图片格式未适配')
        body=next(iter(variants));return body,{'format':'xor','xor':variants[body]}

    def verified_xor(self):
        if self._xor is not None:return self._xor
        for p in sorted((self.root/'msg/attach').glob('*/*/Img/*.dat'))[:32]:
            if not 0<p.stat().st_size<=MAX_FILE:continue
            relative=p.relative_to(self.root).as_posix()
            raw,h=read_file(self.root,relative)
            if raw[:6] in (DAT1,DAT2):continue
            try:_,encoding=self.decode(raw)
            except ValueError:continue
            if encoding['format']=='xor':
                self.dependencies[relative]=h;self._xor=encoding['xor'];return self._xor
        from .media_containers import MediaEvidenceError
        raise MediaEvidenceError('image-target-evidence-missing','目标账号没有可核验的旧XOR图片样本，不能复制源账号加密参数')

    def verified_key(self):
        if self._verified:return self._verified
        keys=list(self.candidates())
        from .media_containers import MediaEvidenceError
        if not keys:raise MediaEvidenceError('image-target-evidence-missing','目标账号缺少图片DAT V2密钥元数据')
        count=0
        for p in sorted((self.root/'msg/attach').glob('*/*/Img/*.dat')):
            if count>=32:break
            relative=p.relative_to(self.root).as_posix()
            count+=1
            if p.stat().st_size==0 or p.stat().st_size>MAX_FILE:continue
            raw,h=read_file(self.root,relative)
            if raw[:6]!=DAT2 or dat_parts(raw)[0]==0:continue
            for key,xor in keys:
                try:image_format(decode_dat(raw,key,xor))
                except ValueError:continue
                self.dependencies[relative]=h;self._verified=(key,xor);return self._verified
        raise MediaEvidenceError('image-target-evidence-missing','目标账号没有可核验的DAT V2图片样本，不能猜测重加密密钥')

    def verified_v1(self):
        if self._v1:return self._v1
        count=0
        for p in sorted((self.root/'msg/attach').glob('*/*/Img/*.dat')):
            if count>=32:break
            relative=p.relative_to(self.root).as_posix();count+=1
            if p.stat().st_size==0 or p.stat().st_size>MAX_FILE:continue
            raw,h=read_file(self.root,relative)
            if raw[:6]!=DAT1 or dat_parts(raw)[1]==0:continue
            matches={}
            for xor in range(256):
                try:
                    body=decode_dat(raw,b'cfcd208495d565ef',xor);kind=image_format(body)
                    if kind not in ('wxgf','heif','bmp','tiff','jxl'):matches[body]=xor
                except ValueError:continue
            if len(matches)==1:
                self.dependencies[relative]=h
                self._v1=(b'cfcd208495d565ef',next(iter(matches.values())))
                return self._v1
        from .media_containers import MediaEvidenceError
        raise MediaEvidenceError('image-target-evidence-missing','目标账号没有可核验的DAT V1尾部样本，不能猜测XOR密钥')

    def encode(self, body, encoding):
        image_format(body)
        kind=encoding.get('format')
        if kind=='plain':return body
        if kind=='xor':
            xor=encoding.get('xor')
            if type(xor) is not int or not 0<=xor<=255:raise ValueError('XOR描述无效')
            xor=self.verified_xor()
            return bytes(b^xor for b in body)
        if kind not in ('dat-v1','dat-v2'):raise ValueError('图片加密描述未适配')
        try:header=bytes.fromhex(encoding['header'])
        except (ValueError,TypeError):raise ValueError('DAT头无效') from None
        if len(header)!=15 or header[:6]!=(DAT1 if kind=='dat-v1' else DAT2):raise ValueError('DAT头版本冲突')
        if kind=='dat-v2':
            key,xor=self.verified_key() if any(struct.unpack('<II',header[6:14])) else (None,0)
        else:
            key,xor=self.verified_v1() if struct.unpack('<II',header[6:14])[1] else (b'cfcd208495d565ef',0)
        raw=encode_dat(body,header,key,xor)
        if decode_dat(raw,key,xor)!=body:raise ValueError('图片重新加密读回失败')
        return raw


def month(row):
    return datetime.fromtimestamp(row['create_time'],ZoneInfo('Asia/Shanghai')).strftime('%Y-%m')


def destination(kind, peer, mon, name):
    filename(name)
    if kind==3:
        base='msg/attach/'+hashlib.md5(peer.encode()).hexdigest()+'/'+mon+'/Img/'
        # A safe, resource-bound cache name is independent of its container.
        # Unknown contents are classified/skipped after bytes are inspected.
        if not re.fullmatch(r'[0-9a-fA-F]{32}(?:_[a-zA-Z0-9]+)?\.[a-zA-Z0-9]{1,10}',name):
            raise ValueError('图片缓存文件名未适配')
    else:base=('msg/video/' if kind==43 else 'msg/file/')+mon+'/'
    return validate_path(base+name)


class UnavailableFileMetadata(ValueError):
    """No supported file declaration. Never catch path, size or integrity errors."""


def xml_file(row):
    value=row['message_content']
    raw=value.encode() if isinstance(value,str) else value
    if not isinstance(raw,bytes):raise UnavailableFileMetadata('附件消息没有可读取的XML')
    if raw.startswith(b'\x28\xb5\x2f\xfd'):
        from compression import zstd
        decoder=zstd.ZstdDecompressor()
        raw=decoder.decompress(raw,max_length=10*1024*1024+1)
        if not decoder.eof or decoder.unused_data:raise ValueError('附件压缩XML过大或帧结构未适配')
    if len(raw)>10*1024*1024 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise ValueError('附件XML过大或含不允许的实体')
    try:doc=ET.fromstring(raw[raw.index(b'<'):].rstrip(b'\0'))
    except (ValueError,ET.ParseError,LookupError):raise UnavailableFileMetadata('附件XML结构未适配') from None
    apps=list(doc.iter('appmsg'))
    if not apps:raise UnavailableFileMetadata('未找到文件附件说明')
    if len(apps)!=1 or len(apps[0].findall('appattach'))>1:
        raise ValueError('文件附件存在多份说明，无法唯一对应')
    app=apps[0]
    if app.findtext('type')!='6':raise ValueError('不是受支持的文件附件')
    title=app.findtext('title')
    name=filename(title) if title else None
    try:size=int(app.findtext('appattach/totallen') or '0')
    except ValueError:raise ValueError('文件附件长度无效') from None
    md5=(app.findtext('appattach/md5') or app.findtext('md5') or '').lower()
    _check_file_limit(size)
    if size<0 or (md5 and not re.fullmatch('[0-9a-f]{32}',md5)):
        raise ValueError('文件附件长度或MD5无效')
    if not name:raise UnavailableFileMetadata('文件附件缺少文件名')
    if not size or not md5:
        raise UnavailableFileMetadata('文件附件缺少大小或MD5，不能只凭名字猜测')
    return name,size,md5


def resources_for(root, peer, message):
    from .workflow import connect
    row=message['fields'];resources=[]
    with connect(Path(root)/'message/message_resource.db') as c:
        rows=c.execute('SELECT i.*,ch.user_name AS chat_user,s.user_name AS sender_user FROM MessageResourceInfo i LEFT JOIN ChatName2Id ch ON ch.rowid=i.chat_id LEFT JOIN SenderName2Id s ON s.rowid=i.sender_id WHERE i.message_svr_id=?',(row['server_id'],)).fetchall()
        for raw in rows:
            info=dict(raw)
            if info.pop('chat_user')!=peer or info.pop('sender_user')!=message['sender']:
                continue
            if info['message_local_id']!=row['local_id'] or info['message_create_time']!=row['create_time'] or info['message_local_type']!=row['local_type']:
                raise ValueError('附件资源本地关联冲突')
            resources.append({'info':info,'details':[dict(d) for d in c.execute('SELECT * FROM MessageResourceDetail WHERE message_id=? ORDER BY resource_id',(info['message_id'],))]})
    if len(resources)>1:raise ValueError('附件资源多行，不能猜测选择')
    return resources


def _resource_token(resource, windows):
    tokens = re.findall(rb'(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])',
                        resource['info']['packed_info'] or b'')
    unique = {token.lower() if windows else token for token in tokens}
    if len(unique) != 1:
        raise ValueError('图片/视频资源名尚未适配')
    return unique.pop().decode('ascii')


def _directory_index(folder):
    """Cache names only for a few recent months during a single Windows export."""
    by_token = {}
    if folder.is_dir():
        for path in folder.iterdir():
            token = path.name[:32].lower()
            if re.fullmatch('[0-9a-f]{32}', token):
                by_token.setdefault(token, []).append(path)
    return by_token


def _cache_order(path):
    # Prefer a main file over a thumbnail and a bare token over a variant.
    # This order is used only when *all* matching contents are byte-identical.
    return (path.stem.lower().endswith('_t'), len(path.stem), path.name)


def locate(root, peer, message, resources, *, directory_index=None, dependencies=None):
    row=message['fields'];kind=row['local_type'];mon=month(row)
    if kind not in (3,43):
        name,size,md5=xml_file(row);relative=destination(kind,peer,mon,name)
        p=path_at(root,relative)
        if not p.is_file():return []
        raw,h=read_file(root,relative)
        if len(raw)!=size or hashlib.md5(raw).hexdigest()!=md5:raise ValueError('文件附件内容MD5或大小不符')
        return [(relative,raw,h,None)]
    if not resources:
        from .media_containers import MediaEvidenceError
        raise MediaEvidenceError('source-resource-missing','图片/视频缺少本地会话资源关联')
    if len(resources)!=1:raise ValueError('图片/视频会话资源关联冲突')
    windows = directory_index is not None
    resource = resources[0]
    token = _resource_token(resource, windows)
    relative = destination(kind, peer, mon, token + ('.dat' if kind == 3 else '.mp4'))
    folder = Path(root) / PurePosixPath(relative).parent
    if windows:
        # Validate every parent before listing; recheck paths, sizes and hashes
        # when reading, even if another message used this directory already.
        path_at(root, relative)
        paths = sorted(directory_index(folder).get(token, ()), key=_cache_order)
        if len({path.name.lower() for path in paths}) != len(paths):
            raise ValueError('附件存在 Windows 大小写路径冲突')
    else:
        if folder.is_symlink():raise ValueError('附件目录是符号链接')
        paths = sorted(folder.glob(token+'*'))
    found={}
    for detail in resource['details']:
        if detail['data_index']!='0':raise ValueError('附件data_index尚未适配')
        if detail['status']!=1 or not detail['size']:continue
        match = None
        for p in paths:
            if p.is_file() and p.stat().st_size==detail['size']:
                relative=p.relative_to(root).as_posix();destination(kind,peer,mon,p.name)
                raw,h=read_file(root,relative)
                if windows and dependencies.setdefault(relative, h) != h:
                    raise ValueError('读取附件期间文件改变')
                if match is None:
                    match = (relative, raw, h, detail['type'])
                elif not windows or match[1] != raw:
                    raise ValueError('附件资源大小匹配多义，不能猜测文件')
        if match is None:return []  # Declared downloaded resources must actually exist.
        found[match[0]]=match
    return list(found.values())


def primary(kind, files, *, windows=False):
    if kind==3:
        stems = (PurePosixPath(f[0]).stem for f in files)
        return any(not (stem.lower() if windows else stem).endswith('_t') for stem in stems)
    if kind==43:
        import platform
        from .media_containers import VIDEO_SUFFIXES
        suffixes = VIDEO_SUFFIXES if platform.system() == 'Windows' else ('.mp4',)
        return any(PurePosixPath(f[0]).suffix.lower() in suffixes for f in files)
    return bool(files)


_COVER_FORMATS = {'.gif': 'gif', '.bmp': 'bmp', '.heif': 'heif', '.heic': 'heif',
                  '.avif': 'heif', '.tif': 'tiff', '.tiff': 'tiff', '.jxl': 'jxl'}


def check_video(raw, name, *, windows=False):
    import platform
    from .media_containers import VIDEO_SUFFIXES, video_format, UnsupportedMediaFormat
    suffix = PurePosixPath(name).suffix.lower()
    if platform.system() == 'Windows':
        if suffix in VIDEO_SUFFIXES:
            detected = video_format(raw, prefer_major=windows)
            expected = {'.mp4':'mp4', '.m4v':'mp4', '.mov':'mov', '.avi':'avi',
                        '.mkv':'mkv', '.webm':'webm', '.3gp':'3gp', '.3g2':'3g2'}[suffix]
            if detected != expected:
                raise UnsupportedMediaFormat('视频扩展名与容器不符')
        elif suffix in ('.jpg','.jpeg','.png','.webp'):
            image_format(raw)
        elif windows and suffix in _COVER_FORMATS:
            if image_format(raw) != _COVER_FORMATS[suffix]:
                raise UnsupportedMediaFormat('视频封面扩展名与容器不符')
        else:
            raise UnsupportedMediaFormat('视频资源附属文件格式未适配')
    elif suffix == '.mp4' and (len(raw)<16 or raw[4:8]!=b'ftyp'):
        raise ValueError('视频容器未适配')


def collect(plain, asset_root, owner, peer, messages, output, allow_missing=False, *, skip_unsupported=False,skip_unavailable=False,skip_unsupported_state=False, source_resources=None):
    from .workflow import digest
    if Path(output).resolve().is_relative_to(Path(asset_root).resolve()):
        raise ValueError('附件bundle必须位于微信账号目录之外')
    context=Images(asset_root,owner);entries=[];originals={};total=0
    directory_index = lru_cache(maxsize=4)(_directory_index) if skip_unsupported else None
    limit = WINDOWS_MAX_TOTAL if skip_unsupported else MAX_TOTAL
    payload_number = 0
    for message in messages:
        row=message['fields'];kind=row['local_type']
        if kind not in TYPES:continue
        entry={'server_id':row['server_id'],'kind':kind,'month':month(row),'files':[]}
        if row['status']!=3 or row['upload_status']!=0:
            if not skip_unsupported_state:raise ValueError('附件消息状态尚未适配')
            entry['skip_reason']='source-state-unsupported';entries.append(entry);continue
        from .media_containers import UnsupportedMediaFormat, MediaEvidenceError
        try:
            resources=(resources_for(plain,peer,message) if source_resources is None
                       else source_resources.get(row['server_id'], []))
            if len(resources)>1:raise ValueError('附件资源多行，不能猜测选择')
            files=locate(Path(asset_root),peer,message,resources,
                         directory_index=directory_index, dependencies=originals)
        except UnavailableFileMetadata:
            if not skip_unsupported or kind != ((6<<32)|49):raise
            entry['skip_reason']='file-metadata-unavailable';entries.append(entry);continue
        except MediaEvidenceError as error:
            if not skip_unavailable:raise
            entry['skip_reason']=error.reason;entries.append(entry);continue
        if (skip_unsupported and kind==43 and files and not primary(kind,files)
                and any(PurePosixPath(f[0]).suffix.lower() not in ('.jpg','.jpeg','.png','.webp',*_COVER_FORMATS) for f in files)):
            entry['skip_reason']='unsupported-format'
            originals.update({relative:h for relative,raw,h,t in files})
            entries.append(entry);continue
        if not primary(kind,files,windows=skip_unsupported):
            if skip_unavailable:
                entry['skip_reason']='source-media-missing'
                originals.update({relative:h for relative,raw,h,t in files})
                entries.append(entry);continue
            if not allow_missing:raise ValueError('图片原内容、视频或文件附件未完整下载；不能只恢复缩略图')
            files=[]
        decoded=[]
        from .media_containers import UnsupportedMediaFormat
        try:
            for relative,raw,h,resource_type in files:
                body,encoding=context.decode(raw) if kind==3 else (raw,{'format':'plain'})
                if kind==43:check_video(raw, relative, windows=skip_unsupported)
                decoded.append((relative,raw,h,resource_type,body,encoding))
        except UnsupportedMediaFormat:
            if not skip_unsupported or kind not in (3,43):raise
            entry['skip_reason']='unsupported-format'
            originals.update({relative:h for relative,raw,h,t in files})
            entries.append(entry);continue
        except MediaEvidenceError as error:
            if not skip_unavailable:raise
            entry['skip_reason']=error.reason
            originals.update({relative:h for relative,raw,h,t in files})
            entries.append(entry);continue
        for relative,raw,h,resource_type,body,encoding in decoded:
            total+=len(body)
            if total > limit:
                raise ValueError(f'附件包总体积超过 {limit // (1024 ** 3)} GiB 限制')
            payload_number += 1
            name = f'attachments/{payload_number:06d}.bin'
            p=Path(output)/name;p.parent.mkdir(mode=0o700,exist_ok=True)
            with p.open('xb') as f:f.write(body)
            p.chmod(0o600)
            entry['files'].append({'name':PurePosixPath(relative).name,'resource_type':resource_type,
                'encoding':encoding,'size':len(body),'stored_size':len(raw),'sha256':digest(p),'payload':name})
            originals[relative]=h
        entries.append(entry)
    if not check_state(asset_root,originals):raise ValueError('打包期间源附件改变')
    return entries,originals


def payload_size(entries):
    return sum(item['size'] for entry in entries for item in entry['files'])


def _read_payload(bundle, item):
    """Validate the exact bytes again whenever a verified entry is reopened."""
    payload = item['payload']
    size = item['size']
    if (not isinstance(payload, str) or not re.fullmatch(r'attachments/[0-9]{6}\.bin', payload)
            or type(size) is not int or not 0 < size <= MAX_FILE):
        raise ValueError('附件清单路径或大小无效')
    path = Path(bundle) / payload
    if (any(x.is_symlink() or x.is_junction() for x in (Path(bundle), path.parent, path))
            or not path.is_file() or path.stat().st_size != size):
        raise ValueError('附件文件大小或符号链接无效')
    with path.open('rb') as stream:
        body = stream.read(size + 1)
    if len(body) != size or hashlib.sha256(body).hexdigest() != item['sha256']:
        raise ValueError('附件文件哈希校验失败')
    return body


def read_entries(bundle,data, *, keep_payload=True):
    """Validate every file. Planning keeps only metadata until each message is used."""
    from .media import WINDOWS_LARGE_ATTACHMENTS, windows_options
    rows={m['fields']['server_id']:m['fields'] for m in data['messages'] if m['fields']['local_type'] in TYPES}
    windows = data.get('version') == 5
    limit = MAX_TOTAL
    if windows and WINDOWS_LARGE_ATTACHMENTS in data.get('capabilities', []):
        if not windows_options(data)['include_attachments']:
            raise ValueError('大附件包缺少 Windows 附件能力')
        limit = WINDOWS_MAX_TOTAL
    by_server_id = {}
    for resource in data.get('resources', []):
        sid = resource['info']['message_svr_id']
        if sid in rows:
            by_server_id.setdefault(sid, []).append(resource)
    found={};used=set();total=0
    for entry in data.get('attachments',[]):
        if not isinstance(entry.get('files'),list):raise ValueError('附件文件清单必须为列表')
        sid=entry['server_id']
        if sid in found or sid not in rows or entry['kind']!=rows[sid]['local_type'] or entry['month']!=month(rows[sid]):
            raise ValueError('附件清单与消息不一一对应')
        from .media import WINDOWS_SKIP_STATES
        unknown_state=rows[sid]['status']!=3 or rows[sid]['upload_status']!=0
        state_skip=(data.get('version')==5 and WINDOWS_SKIP_STATES in data.get('capabilities',[])
                    and entry.get('skip_reason')=='source-state-unsupported' and entry['files']==[])
        if unknown_state!=state_skip:raise ValueError('附件消息状态或跳过状态证据不匹配')
        files=[];names=set()
        if 'skip_reason' in entry:
            from .media import WINDOWS_SKIP_FORMATS,WINDOWS_SKIP_UNAVAILABLE
            reason=entry['skip_reason']
            unavailable={'source-file-missing','source-resource-missing','source-media-missing',
                         'image-key-metadata-missing','image-decryption-unverified'}
            valid = state_skip or (reason=='unsupported-format' and entry['kind'] in (3,43)
                     and WINDOWS_SKIP_FORMATS in data.get('capabilities',[])) or (
                     reason in unavailable and WINDOWS_SKIP_UNAVAILABLE in data.get('capabilities',[]) and (
                         not reason.startswith('image-') or entry['kind']==3))
            if reason=='file-metadata-unavailable' and entry['kind']==((6<<32)|49) and not entry['files']:
                from .media import WINDOWS_FILE_METADATA
                try:
                    xml_file(rows[sid])
                except UnavailableFileMetadata:
                    valid = WINDOWS_FILE_METADATA in data.get('capabilities',[])
            if (not valid or entry['files'] or data.get('version')!=5):
                raise ValueError('附件跳过原因或能力无效')
        for item in entry['files']:
            name=filename(item['name']);destination(entry['kind'],data['peer'],entry['month'],name)
            payload=item['payload'];size=item['size']
            if (not isinstance(payload,str) or not re.fullmatch(r'attachments/[0-9]{6}\.bin',payload)
                    or payload in used or name in names or type(size) is not int or not 0<size<=MAX_FILE
                    or type(item['stored_size']) is not int or not 0<item['stored_size']<=MAX_FILE):
                raise ValueError('附件清单路径、大小或重复条目无效')
            used.add(payload);names.add(name);total+=size
            if total > limit:
                raise ValueError(f'附件包总体积超过 {limit // (1024 ** 3)} GiB 限制')
            body = _read_payload(bundle, item)
            if entry['kind']==3:image_format(body)
            elif item['encoding']!={'format':'plain'}:raise ValueError('视频/文件不允许图片加密描述')
            if entry['kind']==43:check_video(body, name, windows=windows)
            if entry['kind'] not in (3,43):
                title,length,md5=xml_file(rows[sid])
                if name!=title or size!=length or hashlib.md5(body).hexdigest()!=md5:
                    raise ValueError('文件附件与消息MD5/大小不符')
            else:
                resources=by_server_id.get(sid, ())
                if len(resources)!=1:raise ValueError('附件清单缺少唯一资源')
                token = _resource_token(resources[0], windows)
                if not (name.lower() if windows else name).startswith(token):raise ValueError('附件缓存文件名与资源令牌不符')
                details=[d for d in resources[0]['details'] if d['type']==item['resource_type'] and d['size']==item['stored_size'] and d['status']==1 and d['data_index']=='0']
                if len(details)!=1:raise ValueError('附件清单尺寸或资源关联不符')
            files.append((item, body if keep_payload else None))
            del body
        if files and not primary(entry['kind'],[(i['name'],) for i,b in files],windows=windows):raise ValueError('附件清单只有缩略图')
        found[sid]=(entry,files)
    if set(found)!=set(rows):raise ValueError('附件清单与消息不一一对应')
    return found


def prepare(bundle,data,target_plain,target_assets,target_owner,output, *, hits_by_id=None):
    from .workflow import message_hits, table_for, digest
    if Path(output).resolve().is_relative_to(Path(target_assets).resolve()):
        raise ValueError('附件候选必须位于微信账号目录之外')
    entries=read_entries(bundle,data,keep_payload=False);context=Images(target_assets,target_owner)
    peer_table = table_for(data['owner'])
    if hits_by_id is None and entries:
        hits_by_id = message_hits(target_plain, entries)
    windows = data.get('version') == 5
    directory_index = lru_cache(maxsize=4)(_directory_index) if windows else None
    watched={};candidates={};counts={'image_added':0,'image_repaired':0,'video_added':0,'video_repaired':0,'file_added':0,'file_repaired':0,'attachments_skipped':0,'image_unsupported':0,'video_unsupported':0,
        'image_source_unavailable':0,'video_source_unavailable':0,'file_source_unavailable':0,
        'image_key_unavailable':0,'image_target_unavailable':0,'attachment_state_skipped':0,'file_metadata_unavailable':0,
        **{kind+'_'+side+'_state_unsupported':0 for kind in ('image','video','file') for side in ('source','target')}}
    state_counts={}
    if windows:
        counts['attachments_payload_bytes'] = payload_size(data.get('attachments', []))
    def count_state(kind,side,row):
        name='image' if kind==3 else 'video' if kind==43 else 'file'
        counts[name+'_'+side+'_state_unsupported']+=1;counts['attachment_state_skipped']+=1;counts['attachments_skipped']+=1
        status=row['status'] if type(row['status']) is int else 'non-integer'
        upload=row['upload_status'] if type(row['upload_status']) is int else 'non-integer'
        key=(side,kind,status,upload);state_counts[key]=state_counts.get(key,0)+1
    for message in data['messages']:
        row=message['fields'];sid=row['server_id'];kind=row['local_type']
        if sid not in entries:continue
        entry,files=entries[sid];peer=data['owner']
        if entry.get('skip_reason')=='source-state-unsupported':
            count_state(kind,'source',row);continue
        if entry.get('skip_reason')=='file-metadata-unavailable':
            counts['file_metadata_unavailable']+=1
            counts['attachments_skipped']+=1
            continue
        if entry.get('skip_reason')=='unsupported-format':
            counts['image_unsupported' if kind==3 else 'video_unsupported']+=1
            counts['attachments_skipped']+=1
            continue
        if entry.get('skip_reason'):
            key='image_key_unavailable' if entry['skip_reason'].startswith('image-') else (
                ('image' if kind==3 else 'video' if kind==43 else 'file')+'_source_unavailable')
            counts[key]+=1;counts['attachments_skipped']+=1;continue
        # The caller has already looked up all selected IDs in every shard.
        # A matching ID in another conversation is not evidence of this file.
        found = [hit[2] for hit in hits_by_id.get(sid, ()) if hit[1] == peer_table]
        if len(found) > 1:
            raise ValueError('附件消息跨分片匹配多义')
        existing = found[0] if found else None
        if existing and (existing['status']!=3 or existing['upload_status']!=0):
            from .media import WINDOWS_SKIP_STATES
            if data.get('version')!=5 or WINDOWS_SKIP_STATES not in data.get('capabilities',[]):raise ValueError('目标附件消息状态尚未适配')
            count_state(kind,'target',existing);continue
        if not files:
            if not existing:raise ValueError('源附件缺失且目标没有完整对应消息')
            target_message={'sender':message['sender'],'fields':dict(existing)}
            target_resources=resources_for(target_plain,peer,target_message)
            local=locate(Path(target_assets),peer,target_message,target_resources,
                         directory_index=directory_index, dependencies=watched)
            if not primary(kind,local,windows=windows):raise ValueError('双方附件原内容均缺失，不能生成完整计划')
            for rel,raw,h,t in local:
                if kind==3:context.decode(raw)
                watched[rel]=h
            counts['attachments_skipped']+=1;continue
        changed=False;pending={}
        from .media_containers import MediaEvidenceError, UnsupportedMediaFormat
        try:
            for item, _ in files:
                body = _read_payload(bundle, item)
                rel=destination(kind,peer,entry['month'],item['name']);path=path_at(target_assets,rel)
                before=file_hash(target_assets,rel);watched[rel]=before
                if path.exists() and path.stat().st_size:
                    raw,h=read_file(target_assets,rel)
                    prior=context.decode(raw)[0] if kind==3 else raw
                    if prior!=body:raise ValueError('attachment content collision：目标已有不同非空文件')
                    continue
                raw=context.encode(body,item['encoding']) if kind==3 else body
                if len(raw)!=item['stored_size']:raise ValueError('附件重加密尺寸与资源关联不一致')
                if kind not in (3,43):
                    name,size,md5=xml_file(row)
                    if name!=item['name'] or size!=len(raw) or hashlib.md5(raw).hexdigest()!=md5:
                        raise ValueError('文件附件清单与原消息MD5不符')
                if rel in pending and pending[rel]!=raw:raise ValueError('附件同一消息路径冲突')
                pending[rel]=raw
        except (MediaEvidenceError, UnsupportedMediaFormat):
            from .media import WINDOWS_SKIP_UNAVAILABLE
            if kind!=3 or data.get('version')!=5 or WINDOWS_SKIP_UNAVAILABLE not in data.get('capabilities',[]):raise
            counts['image_target_unavailable']+=1;counts['attachments_skipped']+=1;continue
        for rel,raw in pending.items():
            p=Path(output)/'attachment-candidates'/rel;p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            if rel in candidates:
                if digest(p)!=hashlib.sha256(raw).hexdigest():raise ValueError('attachment filename collision：同一路径对应不同内容')
            else:
                with p.open('xb') as f:f.write(raw)
                p.chmod(0o600)
                candidates[rel]=digest(p)
            changed=True
        key='image' if kind==3 else 'video' if kind==43 else 'file'
        if changed:counts[key+('_repaired' if existing else '_added')]+=1
        else:counts['attachments_skipped']+=1
    watched.update(context.dependencies)
    if not check_state(target_assets,watched):raise ValueError('准备期间目标附件改变')
    counts['attachment_state_skip_details']=[{'side':side,'kind':kind,'status':status,'upload_status':upload,'count':count}
         for (side,kind,status,upload),count in state_counts.items()]
    return {'originals':watched,'candidates':candidates},counts


def resolve_root(plain, explicit=None):
    report=Path(plain)/'export-report.json'
    value=None
    if explicit is None:
        value=json.loads(report.read_text())
        explicit=value.get('attachment_root')
    if not explicit or not Path(explicit).is_absolute():raise ValueError('缺少已绑定的账号附件根目录，请重新以附件模式导出')
    root=Path(explicit).resolve(strict=True)
    if value is not None and root.name!=value.get('account_directory'):
        raise ValueError('附件根目录与导出账号绑定不一致')
    return root


def validate_plan(plan):
    asset=plan.get('assets')
    if not isinstance(asset,dict) or set(asset)!={'originals','candidates'}:
        raise ValueError('附件计划结构无效')
    if not set(asset['candidates'])<=set(asset['originals']):raise ValueError('附件候选缺少原件状态')
    peer=plan.get('report',{}).get('attachment_peer')
    if not isinstance(peer,str) or not peer or '@' in peer or peer==plan.get('target_owner'):
        raise ValueError('附件计划缺少明确的单聊身份')
    for rel in asset['candidates']:
        parts=PurePosixPath(rel).parts
        if parts[:2]==('msg','attach') and (len(parts)!=6 or parts[2]!=hashlib.md5(peer.encode()).hexdigest()):
            raise ValueError('图片候选目录与目标会话不一致')
    for mapping in (asset['originals'],asset['candidates']):
        if os.name=='nt' and len({rel.casefold() for rel in mapping})!=len(mapping):
            raise ValueError('附件计划存在 Windows 大小写路径冲突')
        for rel,h in mapping.items():
            validate_path(rel)
            if h is not None and (not isinstance(h,str) or not re.fullmatch('[0-9a-f]{64}',h)):
                raise ValueError('附件计划哈希无效')
    if any(h is None for h in asset['candidates'].values()):raise ValueError('附件候选哈希缺失')
    return asset


def preflight(plan,directory):
    from .workflow import digest
    asset=validate_plan(plan);root=Path(plan['target_root']).parent
    if not check_state(root,asset['originals']):raise ValueError('附件在预览后改变，拒绝应用')
    for rel,h in asset['candidates'].items():
        if digest(path_at(Path(directory)/'attachment-candidates',rel))!=h:
            raise ValueError('附件候选改变，拒绝应用')
    return asset


def merge_resource(c, resource, peer, sender, local_id):
    """Preserve existing IDs/other caches; repair only matched download entries."""
    from .workflow import _insert
    info=resource['info'];sid=info['message_svr_id']
    rows=c.execute('SELECT r.* FROM MessageResourceInfo r JOIN ChatName2Id ch ON ch.rowid=r.chat_id WHERE ch.user_name=? AND r.message_svr_id=?',(peer,sid)).fetchall()
    if not rows:return None
    changes=0
    if len(rows)!=1:raise ValueError('attachment resource identity collision')
    old=dict(rows[0]);expected=dict(info)
    expected.update(message_id=old['message_id'],chat_id=old['chat_id'],sender_id=old['sender_id'],message_local_id=local_id)
    actor=c.execute('SELECT user_name FROM SenderName2Id WHERE rowid=?',(old['sender_id'],)).fetchone()
    if old!=expected or not actor or actor[0]!=sender:raise ValueError('attachment resource metadata collision')
    target={}
    for d in c.execute('SELECT * FROM MessageResourceDetail WHERE message_id=?',(old['message_id'],)):
        d=dict(d);key=(d['type'],d['data_index'])
        if key in target:raise ValueError('attachment resource detail collision')
        target[key]=d
    seen=set()
    for source in resource['details']:
        key=(source['type'],source['data_index'])
        if key in seen:raise ValueError('attachment resource detail collision')
        seen.add(key);prior=target.get(key)
        if prior:
            if prior['packed_info']!=source['packed_info']:raise ValueError('attachment resource detail metadata collision')
            if source['status']==1 and source['size']>0 and (prior['status']!=1 or prior['size']!=source['size']):
                if prior['status']==1 and prior['size'] not in (0,source['size']):raise ValueError('attachment resource size collision')
                c.execute('UPDATE MessageResourceDetail SET size=?,status=1 WHERE resource_id=?',(source['size'],prior['resource_id']));changes+=1
        else:
            d=dict(source);d.pop('resource_id');d['message_id']=old['message_id'];_insert(c,'MessageResourceDetail',d);changes+=1
    return changes


class Transaction:
    def __init__(self,plan,directory):
        self.plan=plan;self.directory=Path(directory);self.root=Path(plan['target_root']).parent
        self.asset=preflight(plan,directory);self.stages={};self.replaced=[];self.created=[]

    def stage(self):
        import shutil
        from .workflow import digest
        from .operations import sync_directory
        for rel,h in self.asset['originals'].items():
            if h is not None:
                dest=path_at(self.directory/'original-assets',rel);dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                shutil.copy2(path_at(self.root,rel),dest);dest.chmod(0o600)
                with dest.open('rb+') as f:os.fsync(f.fileno())
                sync_directory(dest.parent)
                if digest(dest)!=h:raise ValueError('附件原件备份改变')
        for rel,h in self.asset['candidates'].items():
            live=path_at(self.root,rel);missing=[];parent=live.parent
            while not parent.exists():missing.append(parent);parent=parent.parent
            for folder in reversed(missing):
                folder.mkdir(mode=0o700);self.created.append(folder);sync_directory(folder.parent)
            live=path_at(self.root,rel)
            stage=live.parent/('.chat-rescue-stage-'+hashlib.sha256(rel.encode()).hexdigest()[:24])
            with stage.open('xb') as f, path_at(self.directory/'attachment-candidates',rel).open('rb') as src:
                self.stages[rel]=stage;shutil.copyfileobj(src,f);f.flush();os.fsync(f.fileno())
            stage.chmod(0o600)
            if digest(stage)!=h:raise ValueError('附件暂存哈希不符')
        self.check()

    def check(self):
        if not check_state(self.root,self.asset['originals']):raise ValueError('附件在应用前改变')

    def apply(self):
        from .operations import journal,sync_directory
        for rel,stage in self.stages.items():
            self.check_one(rel)
            journal(self.directory,{'state':'replace_intent','attachment':rel})
            self.replaced.append(rel);os.replace(stage,path_at(self.root,rel))
            sync_directory(path_at(self.root,rel).parent)
            journal(self.directory,{'state':'replace_done','attachment':rel})

    def check_one(self,rel):
        if file_hash(self.root,rel)!=self.asset['originals'][rel]:raise ValueError('附件在写入前改变')

    def rollback(self):
        import shutil
        from .operations import sync_directory
        errors=[]
        for rel in reversed(self.replaced):
            try:
                live=path_at(self.root,rel);backup=path_at(self.directory/'original-assets',rel)
                if self.asset['originals'][rel] is None:live.unlink(missing_ok=True)
                else:
                    temp=live.parent/('.chat-rescue-repair-'+hashlib.sha256(rel.encode()).hexdigest()[:24])
                    shutil.copy2(backup,temp);os.replace(temp,live)
                sync_directory(live.parent)
            except (OSError,ValueError):errors.append('account/'+rel)
        return errors

    def cleanup(self):
        for stage in self.stages.values():stage.unlink(missing_ok=True)
        for folder in reversed(self.created):
            try:folder.rmdir()
            except OSError:pass


def sync_preflight(manifest, output):
    if manifest.get('version')!=3 and not (manifest.get('version')==5 and 'original_assets' in manifest):return
    if set(manifest.get('original_assets',{}))!={'A','B'}:raise ValueError('双向附件快照缺失')
    for slot,account in manifest['accounts'].items():
        expected=manifest['original_assets'][slot]
        for rel in expected:validate_path(rel)
        if not check_state(Path(account['root']).parent,expected):raise ValueError('账号'+slot+'附件在预览后改变；双方均未应用')
        if manifest['directions'][slot]['plan']:
            directory=Path(output)/(slot+'-plan')
            plan=json.loads((directory/'plan.json').read_text())
            asset=preflight(plan,directory)
            if any(rel not in expected or expected[rel]!=h for rel,h in asset['originals'].items()):
                raise ValueError('协调清单与附件原件依赖不一致')
            if any(expected.get(rel,'missing')!=h for rel,h in plan['assets']['originals'].items()):
                raise ValueError('单向附件与双向快照不一致')


class UndoTransaction:
    def __init__(self,output,manifest,result,backup):
        self.output=Path(output);self.manifest=manifest;self.result=result;self.backup=Path(backup)
        self.tasks=[];self.stages={};self.changed=[]
        for slot,account in manifest['accounts'].items():
            expected=manifest['original_assets'][slot];after=result['accounts'][slot].get('assets_after')
            if not isinstance(after,dict) or set(after)!=set(expected):raise ValueError('撤回附件回执不完整')
            root=Path(account['root']).parent
            for rel in after:validate_path(rel)
            if not check_state(root,after):raise ValueError('附件已产生新变化，拒绝撤回以保护文件')
            if result['accounts'][slot]['state']!='applied':continue
            directory=self.output/(slot+'-plan');plan=json.loads((directory/'plan.json').read_text())
            asset=validate_plan(plan)
            if plan['target_root']!=account['root'] or plan['target_owner']!=account['owner']:
                raise ValueError('撤回附件账号绑定不一致')
            for rel in asset['candidates']:
                if asset['originals'][rel]!=expected.get(rel,'missing'):raise ValueError('撤回附件原件状态不一致')
                h=asset['originals'][rel]
                if h is not None and file_hash(directory/'original-assets',rel)!=h:
                    raise ValueError('撤回附件原件改变')
                self.tasks.append((slot,root,rel,h,directory))

    def stage(self):
        import shutil
        from .workflow import digest
        for slot,root,rel,h,directory in self.tasks:
            live=path_at(root,rel);backup=path_at(self.backup/slot/'_assets',rel)
            backup.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            shutil.copy2(live,backup);backup.chmod(0o600)
            with backup.open('rb+') as f:os.fsync(f.fileno())
            from .operations import sync_directory
            sync_directory(backup.parent)
            if digest(backup)!=self.result['accounts'][slot]['assets_after'][rel]:raise ValueError('撤回前附件备份改变')
            if h is not None:
                stage=live.parent/('.chat-rescue-undo-'+hashlib.sha256(rel.encode()).hexdigest()[:24])
                with stage.open('xb') as f, path_at(directory/'original-assets',rel).open('rb') as src:
                    self.stages[(slot,rel)]=stage;shutil.copyfileobj(src,f);f.flush();os.fsync(f.fileno())
                stage.chmod(0o600)
                if digest(stage)!=h:raise ValueError('撤回附件暂存校验失败')

    def check(self):
        for slot,account in self.manifest['accounts'].items():
            if not check_state(Path(account['root']).parent,self.result['accounts'][slot]['assets_after']):
                raise ValueError('撤回前附件发生变化')

    def apply(self):
        from .operations import journal,sync_directory
        for slot,root,rel,h,directory in self.tasks:
            live=path_at(root,rel);journal(self.backup,{'state':'undo_intent','slot':slot,'attachment':rel})
            self.changed.append((slot,root,rel))
            if h is None:live.unlink(missing_ok=True)
            else:os.replace(self.stages[(slot,rel)],live)
            sync_directory(live.parent);journal(self.backup,{'state':'undo_done','slot':slot,'attachment':rel})

    def rollback(self):
        import shutil
        from .operations import sync_directory
        errors=[]
        for slot,root,rel in reversed(self.changed):
            try:
                live=path_at(root,rel);stage=live.parent/('.chat-rescue-undo-repair-'+hashlib.sha256(rel.encode()).hexdigest()[:24])
                shutil.copy2(path_at(self.backup/slot/'_assets',rel),stage);os.replace(stage,live);sync_directory(live.parent)
            except (OSError,ValueError):errors.append(slot+'/account/'+rel)
        return errors

    def cleanup(self):
        for stage in self.stages.values():stage.unlink(missing_ok=True)
