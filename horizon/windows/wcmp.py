"""Compares the blocks and biomes of two saved worlds: wcmp.py WORLD WORLD"""
import sys,struct,zlib,glob,os
import numpy as np
class N:
    def __init__(s,b): s.b=b; s.p=0
    def u(s,f,n): v=struct.unpack_from(f,s.b,s.p)[0]; s.p+=n; return v
    def st(s): n=s.u('>H',2); v=s.b[s.p:s.p+n]; s.p+=n; return v
    def val(s,t):
        if t in(1,2,3,4,5,6): f,n={1:('>b',1),2:('>h',2),3:('>i',4),4:('>q',8),5:('>f',4),6:('>d',8)}[t]; return s.u(f,n)
        if t in(7,11,12): n=s.u('>i',4)*{7:1,11:4,12:8}[t]; v=bytes(s.b[s.p:s.p+n]); s.p+=n; return v
        if t==8: return s.st()
        if t==9: k=s.b[s.p]; s.p+=1; n=s.u('>i',4); return [s.val(k) for _ in range(n)]
        d={}
        while True:
            k=s.b[s.p]; s.p+=1
            if k==0: return d
            q=s.st(); d[q]=s.val(k)
def world(d):
    out={}
    for f in glob.glob(d+'/**/region/*.mca',recursive=True):
        b=open(f,'rb').read(); rx,rz=map(int,os.path.basename(f).split('.')[1:3])
        for i in range(1024):
            o=int.from_bytes(b[i*4:i*4+3],'big')*4096
            if o:
                n=int.from_bytes(b[o:o+4],'big'); assert b[o+4]==2; x=N(zlib.decompress(b[o+5:o+4+n])); x.p=1; x.st(); c=x.val(10)
                out[os.path.dirname(f)[len(d):],rx*32+i%32,rz*32+i//32]=c
    return out
a,b=world(sys.argv[1]),world(sys.argv[2])
print('chunks',len(a),len(b),'only in one',len(a.keys()^b.keys()))
S=lambda c:[(s.get(b'Y'),s.get(b'block_states'),s.get(b'biomes')) for s in c.get(b'sections',[])]
print('blocks or biomes differ:',sum(S(a[k])!=S(b[k]) for k in a.keys()&b.keys()),' with sections:',sum(bool(S(c)) for c in a.values()))
