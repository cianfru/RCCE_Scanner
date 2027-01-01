import sys,json,ssl,time,urllib.request,pickle,statistics as st,datetime as dt
sys.path.insert(0,'backend')
from concurrent.futures import ThreadPoolExecutor,ProcessPoolExecutor
import market_history as mh
S=sys.argv[1]; ctx=ssl.create_default_context(); seed=json.load(open(mh.SEED_PATH))
def get(p):
    u='https://data-api.binance.vision/api/v3/klines?symbol=%s&interval=1d&limit=1000'%p
    for k in range(5):
        try:
            a=json.loads(urllib.request.urlopen(u,timeout=30,context=ctx).read())
            b=json.loads(urllib.request.urlopen(u+'&endTime=%d'%(a[0][0]-1),timeout=30,context=ctx).read()) if len(a)==1000 else []
            return p,[x[:6] for x in b+a]
        except urllib.error.HTTPError as e:
            if e.code==400: return p,[]
            time.sleep(3*k+2)
        except Exception: time.sleep(2)
    return p,[]
T=int(time.time()//86400)-1; last=seed['days'][-1][0]; days=list(range(last+1,T+1))
def one(a): p,k=a; return p,mh.day_rows(k,days,600,200)
if __name__=='__main__':
    with ThreadPoolExecutor(12) as ex: K=dict(ex.map(get,seed['pairs']))
    with ProcessPoolExecutor(4) as ex: R=dict(ex.map(one,K.items(),chunksize=3))
    rows=[mh.aggregate(d,{p:r[d] for p,r in R.items() if d in r}) for d in days]
    pickle.dump({'K':K,'R':R,'rows':seed['days']+[r for r in rows if r]},open(S+'/draw/d.pkl','wb'))
    iso=lambda d:str(dt.date(1970,1,1)+dt.timedelta(d))
    for r in rows[-32::3]: print(iso(r[0]),r[1],r[2],r[6],r[7])
