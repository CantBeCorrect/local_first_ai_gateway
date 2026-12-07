"""Exercise the actual Linux verifier using disposable keys and signed fixture assets."""
import importlib.util
import pathlib
import tempfile
import subprocess
import hashlib
import unittest

spec = importlib.util.spec_from_file_location('verifier', pathlib.Path(__file__).resolve().parents[2]/'deploy/systemd/verify-release.py')
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)

class Signatures(unittest.TestCase):
    def test_signed_and_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp)
            def key(name):
                k, c = p/(name+'.pem'), p/(name+'.cer')
                subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(k),'-out',str(c),'-outform','DER','-subj','/CN=Disposable test','-days','1'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                return k,c
            k,c = key('correct'); _,wrong = key('wrong')
            repo, tag = 'CantBeCorrect/local_first_ai_gateway','v1.3.0'
            for name in v.ASSETS: (p/name).write_bytes(name.encode())
            manifest = p/'release-manifest.txt'; signature=p/'release-manifest.sig'
            original = ('\n'.join(['local-first-ai-gateway-release-v1','repository='+repo,'version='+tag,'commit='+'a'*40]+[hashlib.sha256((p/name).read_bytes()).hexdigest()+'  '+name for name in v.ASSETS])+'\n').encode('ascii')
            manifest.write_bytes(original)
            def sign(): subprocess.run(['openssl','dgst','-sha256','-sign',str(k),'-out',str(signature),str(manifest)],check=True)
            sign()
            for asset in v.ASSETS: v.verify(p,c,repo,tag,asset)
            asset=v.ASSETS[0]
            for cert,repository,version in [(wrong,repo,tag),(p/'missing.cer',repo,tag),(c,'other/repo',tag),(c,repo,'v1.3.1')]:
                with self.assertRaises((ValueError,subprocess.CalledProcessError)): v.verify(p,cert,repository,version,asset)
            (p/asset).write_bytes(b'tampered')
            with self.assertRaises(ValueError): v.verify(p,c,repo,tag,asset)
            (p/asset).write_bytes(asset.encode())
            manifest.write_bytes(original.replace(b'commit=',b'commit=x'))
            with self.assertRaises(subprocess.CalledProcessError): v.verify(p,c,repo,tag,asset)
            sign()
            with self.assertRaises(ValueError): v.verify(p,c,repo,tag,asset)
            manifest.write_bytes(original); sign(); signature.unlink()
            with self.assertRaises(ValueError): v.verify(p,c,repo,tag,asset)

if __name__ == '__main__': unittest.main()
