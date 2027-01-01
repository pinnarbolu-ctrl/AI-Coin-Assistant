import time, json, sqlite3, logging, threading, os
import numpy as np
import pandas as pd
import requests
import base as core
DB=core.ROOT/'micro.sqlite'
API='https://api.btcturk.com/api/v2'

def get(url,params=None):
    r=requests.get(url,params=params,timeout=8); r.raise_for_status(); return r.json()

def collect():
    db=sqlite3.connect(DB,timeout=30); db.execute('create table if not exists snapshots(t integer primary key, payload text)'); db.commit()
    previous=None; seen=set(); trades=[]; global_data={}; last_global=0; last_health=0
    while True:
        start=time.time()
        try:
            book=get(API+'/orderbook',{'pairSymbol':'ENJTRY','limit':100})['data']; bids=np.asarray(book['bids'],float); asks=np.asarray(book['asks'],float)
            mid=(bids[0,0]+asks[0,0])/2; f={'mid':mid,'spread':(asks[0,0]-bids[0,0])/mid}
            for n in (5,10,25):
                b=(bids[:n,0]*bids[:n,1]).sum(); a=(asks[:n,0]*asks[:n,1]).sum(); f[f'imb{n}']=(b-a)/max(b+a,1e-12)
            for name,side in [('bid',bids),('ask',asks)]:
                f[name+'_wall']=float(np.max(side[:,1])/max(np.median(side[:,1]),1e-12)); f[name+'_depth']=float((side[:,0]*side[:,1]).sum())
                if previous is not None:
                    old=previous[name]; new=dict(side.tolist()); common=old.keys() & new.keys(); f[name+'_change']=sum((new[k]-old[k])*k for k in common)/max(sum(k*v for k,v in old.items()),1e-12)
            previous={'bid':dict(bids.tolist()),'ask':dict(asks.tolist())}
            try:
                rows=get(API+'/trades',{'pairSymbol':'ENJTRY','last':50})['data']
                for r in rows:
                    key=r.get('tid',r.get('id',r.get('tradeId')))
                    if key is None or key in seen: continue
                    seen.add(key); ts=float(r['date']); ts=ts/1000 if ts>1e11 else ts
                    side=str(r.get('side','')).lower(); trades.append((ts,float(r['price'])*float(r['amount']),side))
                trades=[r for r in trades if r[0]>=start-900]
                if len(seen)>100000: seen={r.get('tid',r.get('id',r.get('tradeId'))) for r in rows}
                for n in (60,180,300,900):
                    subset=[r for r in trades if r[0]>=start-n]; f[f'trade_value{n}']=sum(r[1] for r in subset); f[f'trade_count{n}']=len(subset)
                    # Side semantics must be verified before treating it as aggressor flow.
            except Exception: logging.warning('Trade feed unavailable',exc_info=True)
            if start-last_global>=60:
                last_global=start; global_data={}
                try:
                    rows=get(API+'/ticker')['data']; changes=[float(r['dailyPercent']) for r in rows if str(r.get('pair','')).endswith('TRY') and r.get('pair') not in ('USDTTRY','USDCTRY')]; global_data['breadth']=float(np.mean(np.array(changes)>0)); global_data['market_median']=float(np.median(changes))
                except Exception: logging.warning('Market feed unavailable')
            if start-last_health>=60:
                logging.info('BTCTURK ENJ book OK | bids=%s asks=%s mid=%.6f | trades_60s=%s | market=%s',len(bids),len(asks),mid,f.get('trade_count60','UNAVAILABLE'), 'OK' if 'breadth' in global_data else 'UNAVAILABLE')
                last_health=start
            f.update(global_data); db.execute('insert or replace into snapshots values (?,?)',(int(start),json.dumps(f))); db.commit()
        except Exception: logging.exception('Collector error')
        time.sleep(max(1,3-(time.time()-start)))

def features(e,b):
    x=original(e,b); c=e.c; delta=c.diff(); up=delta.clip(lower=0).ewm(alpha=1/14,adjust=False).mean(); down=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False).mean(); x['rsi']=100*up/(up+down); x['macd']=(c.ewm(span=12).mean()-c.ewm(span=26).mean())/c
    tr=pd.concat([e.h-e.l,(e.h-c.shift()).abs(),(e.l-c.shift()).abs()],axis=1).max(axis=1); atr=tr.ewm(alpha=1/14).mean(); x['atr']=atr/c
    u=e.h.diff(); d=-e.l.diff(); plus=u.where((u>d)&(u>0),0).ewm(alpha=1/14).mean()/atr; minus=d.where((d>u)&(d>0),0).ewm(alpha=1/14).mean()/atr; x['adx']=((plus-minus).abs()/(plus+minus)).ewm(alpha=1/14).mean()*100
    for n in (12,24,72): x[f'support{n}']=c/e.l.rolling(n).min()-1; x[f'resistance{n}']=e.h.rolling(n).max()/c-1
    try:
        with sqlite3.connect(DB,timeout=30) as db: rows=db.execute('select t,payload from snapshots order by t').fetchall()
        if rows:
            m=pd.DataFrame([{'t':t,**json.loads(p)} for t,p in rows]).set_index('t').sort_index(); m.index=pd.to_datetime(m.index,unit='s',utc=True); minute=m.resample('1min').last()
            for n in (1,3,5,15): minute[f'mom{n}']=minute.mid.pct_change(n,fill_method=None)
            h=minute.resample('1h').last(); h.index=h.index.astype('int64')//10**9; coverage=minute.mid.resample('1h').count(); h.loc[coverage.values<45,:]=np.nan
            if h.mid.notna().sum()>=720: x=x.join(h.drop(columns=['mid']).add_prefix('micro_'))
    except Exception: logging.exception('Micro feature join')
    return x.replace([np.inf,-np.inf],np.nan)

original=core.features; core.features=features
if __name__=='__main__':
    threading.Thread(target=collect,daemon=True).start()
    core.notify('🟢 V13 ENJ PRO başlatıldı | BTCTürk ENJ/TRY | Tahmin ve veri toplama modu; gerçek emir yok.')
    while True:
        try: core.run()
        except Exception: logging.exception('Forecast error')
        time.sleep(max(30,3600-time.time()%3600+20))
