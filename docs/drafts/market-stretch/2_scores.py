import sys,pickle,json,datetime as dt,numpy as np
sys.path.insert(0,'backend')
from engines.rcce_engine import _calc_zscore_hybrid,_linreg
S=sys.argv[1]+'/draw/'; D=pickle.load(open(S+'d.pkl','rb')); n=lambda s:(dt.date.fromisoformat(s)-dt.date(1970,1,1)).days; iso=lambda d:str(dt.date(1970,1,1)+dt.timedelta(int(d)))
T0,T1=n('2022-01-01'),n('2026-12-31'); N=T1-T0+1
P={};Z={};G={};SL={}; chk=[]
for p,k in D['K'].items():
    if len(k)<200: continue
    a=np.array([[float(x) for x in r] for r in k]); t=(a[:,0]//864e5).astype(int); c=a[:,4]
    if (np.diff(t)>5).any(): j=np.flatnonzero(np.diff(t)>5)[-1]+1; t,c=t[j:],c[j:]
    if len(c)<200: continue
    L=np.log(c); z=_calc_zscore_hybrid(c,200,300); g=L-_linreg(L,300)
    # slope of the 300-day line, a day
    X=np.arange(300)-149.5; sl=np.full(len(c),np.nan)
    if len(c)>=300: sl[299:]=np.convolve(L,X[::-1],'valid')/(X@X)
    f=lambda v:(lambda o:(o.__setitem__(t[(t>=T0)&(t<=T1)]-T0,v[(t>=T0)&(t<=T1)]),o)[1])(np.full(N,np.nan))
    z=np.where(np.arange(len(c))>=199,z,np.nan); q=p[:-4]; P[q],Z[q],G[q],SL[q]=f(L),f(z),f(g),f(sl)
    for d,r in D['R'][p].items():
        if T0<=d<=T1 and not np.isnan(Z[q][d-T0]): chk.append(abs(Z[q][d-T0]-r[1]))
print('coins',len(Z),'engine z diff max',max(chk),'median',np.median(chk))
co=sorted(Z); M=np.array([Z[c] for c in co]); cnt=(~np.isnan(M)).sum(0); med=np.nanmedian(M,0)
mz={r[0]:r[6] for r in D['rows']}; d=np.array([med[i]-mz[T0+i] for i in range(N) if T0+i in mz]); print('median z vs app: max diff',abs(d).max(),'mean',abs(d).mean(),'coins first/last',cnt[0],cnt[-1])
# average coin: mean daily log return of coins with history, extremes cut at the 5th and 95th percentile
LP=np.array([P[c] for c in co]); R=np.diff(LP,axis=1); R[np.isnan(M[:,1:])]=np.nan; lo,hi=np.nanquantile(R,[.05,.95],axis=0); ix=np.concatenate([[0],np.cumsum(np.nanmean(np.clip(R,lo,hi),0))])
iz=_calc_zscore_hybrid(np.exp(ix),200,300); v=np.arange(N)>=500; print('index z vs median z corr',np.corrcoef(iz[v],med[v])[0,1],'last',iz[-1],med[-1])
ig=ix-_linreg(ix,300); up=np.nanmean(np.where(np.isnan(np.array([SL[c] for c in co])),np.nan,np.array([SL[c] for c in co])>0),0); bl=np.nanmean(np.where(np.isnan(np.array([G[c] for c in co])),np.nan,np.array([G[c] for c in co])<0),0)
for s in('2023-10-01','2024-03-15','2024-08-05','2024-12-05','2025-04-08','2025-07-20','2025-12-16','2026-05-10','2026-09-30','2026-12-04','2026-12-31'):
    i=n(s)-T0; m=M[:,i]; print(s,'med %.2f q25 %.2f q75 %.2f'%(med[i],*np.nanquantile(m,[.25,.75])),'avg gap %.0f%%'%(100*(np.exp(ig[i])-1)),'lines up %.0f%% below %.0f%%'%(100*up[i],100*bl[i]),'idx %.1f'%(100*np.exp(ix[i])))
pickle.dump(dict(co=co,LP=LP,M=M,med=med,ix=ix,up=up,bl=bl,T0=T0,N=N),open(S+'m.pkl','wb'))
# stages: above/below 0 and higher/lower than 30 days ago
for w in(14,30):
    st=np.array([(0 if med[i]>=0 else 2)+(0 if med[i]>=med[i-w] else 1) for i in range(w,N)]); print(w,'switches',(np.diff(st)!=0).sum(),'share',np.bincount(st)/len(st),'last',st[-5:])
