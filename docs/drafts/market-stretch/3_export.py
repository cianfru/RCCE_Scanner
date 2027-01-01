import pickle,sys,json,numpy as np,datetime as dt
S=sys.argv[1]; D=pickle.load(open(S+'/draw/d.pkl','rb')); m=pickle.load(open(S+'/draw/m.pkl','rb')); n=lambda s:(dt.date.fromisoformat(s)-dt.date(1970,1,1)).days; iso=lambda d:str(dt.date(1970,1,1)+dt.timedelta(int(d)))
T0=m['T0']; rows=[r for r in D['rows'] if r[1]>=40]; t=np.array([r[0] for r in rows]); z=np.array([r[6] for r in rows])
d=1 if z[20]>z[0] else -1; e=z[0]; g=[]
for v in z:
    if d>0:
        e=max(e,v)
        if e-v>=.75: d,e=-1,v
    else:
        e=min(e,v)
        if v-e>=.75: d,e=1,v
    g.append(d)
g=np.array(g); st=np.where(z>=0,np.where(g>0,0,1),np.where(g<0,2,3))
A=n('2024-01-01'); B=n('2026-12-31'); W=300; i0=A-T0; i1=B-T0; M=m['M'][:,i0:i1+1]; LP=m['LP'][:,i0-W:i1+1]; ok=t>=A
med=np.nanmedian(M,0); print('swarm median vs app: max',abs(med-z[ok]).max(),'mean',abs(med-z[ok]).mean())
# the typical coin's price change from the day an easing or fading starts to the day the score is back at 0
def chg(a,b):
    a-=T0;b-=T0; x=m['LP'][:,b]-m['LP'][:,a]; x=x[~np.isnan(m['M'][:,a])&~np.isnan(x)]; return (np.exp(np.median(x))-1)*100 if len(x)>=20 else None
for s,nm in((1,'easing'),(-1,'fading')):
    out=[]
    for i in range(1,len(z)):
        if g[i]==s and g[i-1]==-s and z[i]*s<0 and t[i]>=n('2022-06-01'):
            q=next((q for q in range(i+1,len(z)) if z[q]*s>=0),None)
            out.append((iso(t[i]),None if q is None else int(q-i),None if q is None else round(chg(t[i],t[q]),1),round(chg(t[i],min(t[i]+30,B)),1),round(chg(t[i],min(t[i]+60,B)),1)))
    print(nm,out)
I=lambda a:[None if np.isnan(v) else int(round(v)) for v in a]
co=[]
for k,c in enumerate(m['co']):
    zz=I(M[k]*10)
    if not any(v is not None for v in zz): continue
    lp=I(LP[k]*200); f=next(j for j,v in enumerate(lp) if v is not None); 
    for j in range(f,len(lp)):
        if lp[j] is None: lp[j]=lp[j-1]
    co.append([c,next(j for j,v in enumerate(zz) if v is not None),[('' if v is None else v) for v in zz[next(j for j,v in enumerate(zz) if v is not None):]],f,lp[f],[lp[j]-lp[j-1] for j in range(f+1,len(lp))]])
with open(S+'/page/coins.json','w') as f: f.write('[\n'+',\n'.join('["%s",%d,"%s",%d,%d,"%s"]'%(c[0],c[1],','.join(map(str,c[2])),c[3],c[4],','.join(map(str,c[5]))) for c in co)+'\n]')
ix=m['ix'][i0-W:i1+1]
json.dump(dict(from_=A,z=[int(round(v*100)) for v in z[ok]],stage=''.join(map(str,st[ok])),ix=[int(round((v-ix[0])*1000)) for v in ix],up=I(m['up'][i0:i1+1]*100),below=I(m['bl'][i0:i1+1]*100)),open(S+'/page/market.json','w'),separators=(',',':'))
import os; print(len(co),os.path.getsize(S+'/page/coins.json'),os.path.getsize(S+'/page/market.json'),'stage since',[iso(t[i]) for i in range(1,len(st)) if st[i]!=st[i-1]][-6:])
