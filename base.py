import os,time,json,logging
from pathlib import Path
import requests,numpy as np,pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor,HistGradientBoostingClassifier
logging.basicConfig(level=logging.INFO)
ROOT=Path(os.getenv('DATA_DIR','./data')); ROOT.mkdir(parents=True,exist_ok=True)
FEE=float(os.getenv('FEE','0.002')); DAYS=int(os.getenv('HISTORY_DAYS','180'))
TOKEN=(os.getenv('BOT_TOKEN') or os.getenv('TELEGRAM_BOT_TOKEN') or '').strip()
import re
CHAT_IDS=list(dict.fromkeys(re.findall(r'-?\d+', os.getenv('CHAT_IDS') or os.getenv('TELEGRAM_CHAT_ID') or '')))

def notify(s):
    logging.info(s)
    if not TOKEN or not CHAT_IDS:
        logging.warning('Telegram configuration missing: BOT_TOKEN / CHAT_IDS')
        return
    for chat in CHAT_IDS:
        try:
            r=requests.post(f'https://api.telegram.org/bot{TOKEN}/sendMessage',json={'chat_id':chat,'text':s},timeout=15)
            if r.ok and r.json().get('ok'):
                logging.info('Telegram send OK')
            else:
                logging.warning('Telegram send failed: HTTP %s',r.status_code)
        except (requests.RequestException, ValueError):
            logging.warning('Telegram connection or response error')

def candles(symbol):
    end=int(time.time()); start=end-DAYS*86400; rows=[]
    for a in range(start,end,7*86400):
        r=requests.get('https://graph-api.btcturk.com/v1/klines/history',params={'symbol':symbol,'resolution':'60','from':a,'to':min(a+7*86400,end)},timeout=25); r.raise_for_status(); d=r.json()
        if d.get('s')=='no_data': continue
        if d.get('s')!='ok': raise ValueError(str(d)[:200])
        rows.extend(zip(d['t'],d['o'],d['h'],d['l'],d['c'],d['v']))
        time.sleep(.15)
    x=pd.DataFrame(rows,columns=['t','o','h','l','c','v']).drop_duplicates('t').sort_values('t').set_index('t').astype(float)
    return x[x.index+3600<=end]

def features(e,b):
    x=pd.DataFrame(index=e.index); c=e.c
    for n in (1,2,3,6,12,24,48):
        x[f'ret{n}']=c.pct_change(n); x[f'btc{n}']=b.c.pct_change(n).reindex(x.index); x[f'rs{n}']=x[f'ret{n}']-x[f'btc{n}']
        x[f'vol{n}']=e.v/e.v.rolling(max(n,3)).mean(); x[f'range{n}']=(e.h.rolling(n).max()-e.l.rolling(n).min())/c
    x['body']=(c-e.o)/e.o; x['upper']=(e.h-e[['o','c']].max(axis=1))/c; x['lower']=(e[['o','c']].min(axis=1)-e.l)/c
    x['hour']=pd.to_datetime(x.index,unit='s',utc=True).hour
    return x.replace([np.inf,-np.inf],np.nan)

def targets(e):
    o=e.o.shift(-1); valid=pd.Series(e.index,index=e.index).shift(-1)-e.index==3600
    y=pd.DataFrame({'open':o/e.c-1,'close':e.c.shift(-1)/e.c-1,'high':e.h.shift(-1)/e.c-1,'low':e.l.shift(-1)/e.c-1,'green':(e.c.shift(-1)>o).astype(float)})
    for n in (1,3,5,10): y[f'p{n}']=(e.h.shift(-1)/e.c-1>=n/100).astype(float)
    return y.where(valid,axis=0)

def fit_predict(x,y,z):
    out={}
    for k in y:
        if k=='green' or k.startswith('p'):
            if y[k].nunique()<2: out[k]=np.full(len(z),y[k].mean()); continue
            m=HistGradientBoostingClassifier(max_iter=100,max_leaf_nodes=15,l2_regularization=2,random_state=42).fit(x,y[k]); out[k]=m.predict_proba(z)[:,1]
        else:
            m=HistGradientBoostingRegressor(max_iter=100,max_leaf_nodes=15,l2_regularization=2,random_state=42).fit(x,y[k]); out[k]=m.predict(z)
    return pd.DataFrame(out,index=z.index)

def backtest(e,p):
    result={}
    for mode in ('dynamic','fixed5'):
        equity=1.; trades=0; wins=0; peak=1.; dd=0.; entry=None
        for t,r in p.iterrows():
            if t+3600 not in e.index: continue
            bar=e.loc[t+3600]; price=bar.o
            if entry is not None and mode=='dynamic' and (r.green<.45 or r.close<0):
                gain=price/entry*(1-FEE)**2; equity*=gain; trades+=1; wins+=gain>1; entry=None
            if entry is None and r.green>=.65 and r.p3>=.5 and r.close>2*FEE and r.low>-.03: entry=price
            if entry is not None and mode=='fixed5' and bar.h>=entry*1.05:
                gain=1.05*(1-FEE)**2; equity*=gain; trades+=1; wins+=gain>1; entry=None
            mark=equity if entry is None else equity*bar.c/entry*(1-FEE)**2
            peak=max(peak,mark); dd=max(dd,1-mark/peak)
        result[mode]={'net_pct':round((mark-1)*100,2),'closed':trades,'wins':wins,'drawdown_pct':round(dd*100,2),'open':entry is not None}
    return result

def run():
    e=candles('ENJTRY'); b=candles('BTCTRY'); x=features(e,b); y=targets(e); idx=y.dropna().index.intersection(x.index[48:]); xtrain=x.loc[idx]; ytrain=y.loc[idx]
    if len(idx)<1000: raise ValueError('Yetersiz geçmiş veri')
    cut=int(len(idx)*.75); pred=[]
    for i in range(cut,len(idx),168): pred.append(fit_predict(xtrain.iloc[:i-1],ytrain.iloc[:i-1],xtrain.iloc[i:i+168]))
    p=pd.concat(pred); actual=y.loc[p.index]; report={'direction_accuracy':float(((p.green>=.5)==actual.green).mean()),'baseline_green':float(actual.green.mean()),'mae_pct':{k:float((p[k]-actual[k]).abs().mean()*100) for k in ('open','close','high','low')},'brier':{k:float(((p[k]-actual[k])**2).mean()) for k in ('green','p1','p3','p5','p10')},'strategies':backtest(e,p)}
    (ROOT/'backtest.json').write_text(json.dumps(report,indent=2)); p.to_csv(ROOT/'backtest_predictions.csv')
    latest=x.iloc[[-1]]; r=fit_predict(xtrain,ytrain,latest).iloc[0]; t=int(latest.index[0]); c=float(e.c.iloc[-1]); record={'t':t,'reference':c,**r.to_dict()}; path=ROOT/'forecasts.jsonl'
    with path.open('a') as f: f.write(json.dumps(record)+'\n')
    notify(f"ENJ | Saatlik tahmin (deneme)\nReferans: {c:.4f} TL\nYeşil: %{r.green*100:.0f}\n+1/3/5/10: %{r.p1*100:.0f} / %{r.p3*100:.0f} / %{r.p5*100:.0f} / %{r.p10*100:.0f}\nAçılış: {c*(1+r.open):.4f} | Kapanış: {c*(1+r.close):.4f}\nTepe: {c*(1+r.high):.4f} | Dip: {c*(1+r.low):.4f}\nGeçmiş test: {json.dumps(report['strategies'])}")

if __name__=='__main__':
    while True:
        try: run()
        except Exception: logging.exception('Motor hatası')
        time.sleep(max(30,3600-time.time()%3600+20))
