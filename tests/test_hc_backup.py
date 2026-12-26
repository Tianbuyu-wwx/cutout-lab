"""Regression harness for cutout-lab. Uses only generated records and temporary icons."""
import sys,json,zipfile,tempfile,struct,zlib,hashlib
import unittest
from unittest.mock import patch
from pathlib import Path
import importlib.util

# Also runs as a standalone script in the two-file test container.
_module = Path(__file__).resolve().parents[1] / "src" / "dataset.py"
_spec = importlib.util.spec_from_file_location("cutout_backup_subject", _module)
dataset = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dataset)

def png(i):
    def chunk(k,v):
        return struct.pack('>I',len(v))+k+v+struct.pack('>I',zlib.crc32(k+v)&0xffffffff)
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\0'+i.to_bytes(3,'big')))+chunk(b'IEND',b'')

def audit(size,baseline):
    with tempfile.TemporaryDirectory() as td, patch.multiple(
        dataset, DATA=Path(td), HIST=Path(td)/'_history'
    ):
        root=Path(td)
        rows=[]
        originals={}
        primary=set()
        for n in range(size):
            main=f'主图-{n}.png'
            detail=f'证据-{n}.png'
            primary.add(main)
            pages=[{'图标':main},{'图标':detail},{'图标':detail},{'图标':''},{'图标':'无文件.png'},None]
            pages.extend([{'图标':main},'孤立字符串',{'图标':123}])
            rows.append({'id':str(n),'名称':f'样本 {n}','图标':main,'证据页':pages})
            for icon in [main,detail]:
                originals[icon]=png(len(originals)+1)
                (root/icon).write_bytes(originals[icon])
        rows.extend([{'图标':'','证据页':None},{'图标':'','证据页':{}}, {'名称':'无图记录'}])
        (root/'无关.png').write_bytes(png(99))
        (root/'corrections.json').write_text('{}',encoding='utf8')
        dataset.save(rows,[],backup_first=False)
        raw=(root/'_raw.json').read_bytes()
        name=dataset.backup()
        for icon in originals:(root/icon).write_bytes(png(9999))
        with zipfile.ZipFile(dataset.HIST/name) as z:
            assert z.testzip() is None
            assert z.read('_raw.json')==raw
            assert z.read('corrections.json')==b'{}'
            assert len(z.namelist())==len(set(z.namelist()))
            present={x for x in z.namelist() if x.endswith('.png')}
            expected=primary if baseline else set(originals)
            assert present==expected, (len(present),len(expected))
            assert all(z.read(x)==originals[x] for x in present)
            print(json.dumps(dict(rows=size,wanted=len(originals),saved=len(present),missing=len(originals)-len(present),unchanged=True)))


def batch_isolation():
    with tempfile.TemporaryDirectory() as td, patch.multiple(
        dataset, DATA=Path(td), HIST=Path(td)/'_history'
    ):
        root=Path(td)
        token=hashlib.sha256(b'batch-isolation').hexdigest()[:32]
        dataset.save([],[],backup_first=False,import_id=token)
        (root/'corrections.json').write_bytes(b'{"source":"generic"}')
        batch=b'{"source":"current-batch"}'
        (root/f'corrections-{token}.json').write_bytes(batch)
        name=dataset.backup()
        with zipfile.ZipFile(dataset.HIST/name) as z:
            assert z.testzip() is None
            assert z.read('corrections.json')==batch
            assert f'corrections-{token}.json' not in z.namelist()
        print('batch-isolation=ok')


def retention_test():
    import os
    import time
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as td, patch.multiple(
        dataset, DATA=Path(td), HIST=Path(td)/'_history'
    ):
        root=Path(td)
        dataset.save([],[],backup_first=False)
        raw=(root/'_raw.json').read_bytes()
        stamp='20251224_154321'
        now=time.time()
        dataset.HIST.mkdir(parents=True,exist_ok=True)
        unrelated=dataset.HIST/'_raw_notes.json'
        unrelated.write_bytes(b'{}')
        oldest=None
        with patch.object(dataset.time,'strftime',return_value=stamp), \
             patch.object(dataset,'uuid4',return_value=SimpleNamespace(hex='0'*32)):
            for i in range(1,dataset.KEEP+1):
                path=dataset.HIST/f'_raw_{stamp}_{i:08x}.zip'
                zipfile.ZipFile(path,'w').close()
                os.utime(path,(now-10*i,now-10*i))
                if i==dataset.KEEP:
                    oldest=path
            name=dataset.backup()
            new_path=dataset.HIST/name
            assert new_path.name==f'_raw_{stamp}_00000000.zip'
            assert new_path.exists()
            with zipfile.ZipFile(new_path) as z:
                assert z.testzip() is None
                assert z.read('_raw.json')==raw
            assert unrelated.read_bytes()==b'{}'
            assert len(list(dataset.HIST.glob('_raw_*.zip')))==dataset.KEEP
            assert not oldest.exists()
            for i in range(1,dataset.KEEP):
                assert (dataset.HIST/f'_raw_{stamp}_{i:08x}.zip').exists()
        print('retention=ok')


class BackupRegressionTests(unittest.TestCase):
    def test_icons(self):
        for size in (1, 24, 128):
            with self.subTest(size=size):
                audit(size, False)

    def test_batch_isolation(self):
        batch_isolation()

    def test_retention(self):
        retention_test()


if __name__=='__main__':
    if len(sys.argv) == 1:
        unittest.main()
    for size in [1,24,128]:audit(size,sys.argv[1]=='baseline')
    if sys.argv[1]=='fixed':
        batch_isolation()
        retention_test()
