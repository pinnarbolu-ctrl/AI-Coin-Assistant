import time,json,sqlite3,logging,math
import numpy as np
import pandas as pd
import base as c
from datetime import datetime,timezone,timedelta
TZ=timezone(timedelta(hours=3))
DB=c.ROOT/'evaluation.sqlite'
def stamp(t): return datetime.fromtimestamp(t,TZ).strftime('%d.%m %H:%M')
def micro():
    with sqlite3.connect(c.ROOT/'micro.sqlite',timeout=30) as db:
        rows=db.execute('select t,payload from snapshots where t>=? order by t',(time.time()-1800,)).fetchall()
    if not rows or time.time()-rows[-1][0]>30:return None
    a=pd.DataFrame([{'t':t,**json.loads(p)} for t,p in rows]); last=a.iloc[-1]; out={'mid':float(last.mid),'imb':float(a.imb10.tail(20).mean()),'spread':float(last.spread),'bid':float(last.bid_depth),'ask':float(last.ask_depth)}
    for n in (1,3,5,15):
        old=a[a.t<=last.t-n*60]; out[f'mom{n}']=float(last.mid/old.iloc[-1].mid-1) if len(old) and last.t-n*60-old.iloc[-1].t<=30 else None
    out['bid_change']=float(a.bid_depth.iloc[-1]/a.bid_depth.iloc[0]-1) if a.bid_depth.iloc[0]>0 else 0; out['ask_change']=float(a.ask_depth.iloc[-1]/a.ask_depth.iloc[0]-1) if a.ask_depth.iloc[0]>0 else 0; out['count']=last.get('trade_count60',None); out['breadth']=last.get('breadth',None)
    return out

def hourly():
    now_hour=int(time.time()//3600)*3600
    if DB.exists():
        with sqlite3.connect(DB) as check:
            if check.execute("select 1 from sqlite_master where name='forecasts'").fetchone() and check.execute('select 1 from forecasts where t=?',(now_hour,)).fetchone(): return
    e=c.candles('ENJTRY'); b=c.candles('BTCTRY'); x=c.features(e,b); y=c.targets(e); idx=y.dropna().index.intersection(x.index[72:]); t=int(e.index[-1])+3600
    if len(idx)<1000 or not 0<=time.time()-t<3600: raise ValueError('Geçmiş veri yetersiz veya mum güncel değil')
    with sqlite3.connect(DB) as db:
        db.execute('create table if not exists forecasts(t integer primary key, created real, ref real, pred text, actual text)')
        db.execute('create table if not exists paper(mode text primary key, entry real, equity real, trades integer, wins integer)')
        for mode in ('dynamic','fixed5'): db.execute('insert or ignore into paper values (?,null,1,0,0)',(mode,))
        for ts,ref,p in db.execute('select t,ref,pred from forecasts where actual is null').fetchall():
            if ts not in e.index: continue
            bar=e.loc[ts]; r=json.loads(p); a={'green':int(bar.c>bar.o),'high':float(bar.h),'low':float(bar.l),'close':float(bar.c),'open':float(bar.o),'correct':int((r['green']>=.5)==(bar.c>bar.o))}
            db.execute('update forecasts set actual=? where t=?',(json.dumps(a),ts))
        if db.execute('select 1 from forecasts where t=?',(t,)).fetchone():return
        r=c.fit_predict(x.loc[idx],y.loc[idx],x.iloc[[-1]]).iloc[0].to_dict(); ref=float(e.c.iloc[-1]); r={k:float(v) for k,v in r.items()}; r['high']=max(r['high'],r['open'],r['close']); r['low']=min(r['low'],r['open'],r['close']); r['p3']=min(r['p1'],r['p3']); r['p5']=min(r['p3'],r['p5']); r['p10']=min(r['p5'],r['p10'])
        try:m=micro()
        except Exception:logging.exception('Micro');m=None
        action=[]
        r['micro']=m; r['flow_score']=flow(m); r['combined_score']=combine(r['green'],m); db.execute('insert into forecasts values (?,?,?,?,null)',(t,time.time(),ref,json.dumps(r)))
        done=db.execute('select t,ref,pred,actual from forecasts where actual is not null order by t desc').fetchall(); lines=[]
        if done:
            ts,rr,pp,aa=done[0]; pp=json.loads(pp); aa=json.loads(aa); lines=[f'Önceki {stamp(ts)}: '+('Yön doğru' if aa['correct'] else 'Yön yanlış'),f'Gerçek tepe/dip/kapanış: {aa["high"]:.4f} / {aa["low"]:.4f} / {aa["close"]:.4f}', 'Fiyat hatası (tepe/dip/kapanış): '+ ' / '.join(f'%{abs(rr*(1+pp[k])/aa[k]-1)*100:.2f}' for k in ('high','low','close')),f'Yön başarısı: {sum(json.loads(z[3])["correct"] for z in done)}/{len(done)}']
        else:lines=['Henüz tamamlanan V13.2 tahmini yok.']
        def prob(k):
            return f'%{r[k]*100:.1f}' if r[k]>=.001 else '<%0,1'
        pressure = ('Güçlü satış' if m['imb']<=-.35 else 'Satış' if m['imb']<-.1 else 'Güçlü alış' if m['imb']>=.35 else 'Alış' if m['imb']>.1 else 'Dengeli') if m else 'Veri bekleniyor'
        msg=[f'🧠 ENJ | {stamp(t)}–{stamp(t+3600)[-5:]}',f'Fiyat (son kapanış): {ref:.4f} TL',f'🟢 Yeşil %{r["green"]*100:.0f} | 🔴 Kırmızı %{(1-r["green"])*100:.0f}', '', 'Tahmini mum:']
        msg += [f'{label}: {ref*(1+r[k]):.4f} ({r[k]*100:+.2f}%)' for k,label in [('high','Tepe'),('low','Dip'),('close','Kapanış')]]
        msg += ['', 'Yükseliş ihtimali: '+ ' | '.join(f'+%{n}: {prob(k)}' for n,k in [(1,'p1'),(3,'p3'),(5,'p5')]),f'Emir baskısı: {pressure}']
        positions=db.execute('select mode,entry from paper where entry is not null').fetchall()
        msg.append('Sanal durum: '+ ('Açık pozisyon' if positions else '🟡 BEKLE'))
        if done:
            wins=sum(json.loads(z[3])['correct'] for z in done)
            msg += [f'Önceki tahmin: '+('Yön doğru ✓' if aa['correct'] else 'Yön yanlış ✗'),f'Toplam başarı: {wins}/{len(done)} (%{100*wins/len(done):.0f})']
        else: msg.append('Başarı: Henüz tamamlanan tahmin yok')
        logging.info('V13.2 hourly details: %s | paper=%s',json.dumps(r),db.execute('select * from paper').fetchall())
        db.commit(); c.notify('\n'.join(msg))

def flow(m):
    if not m:return None
    # Directional heuristic, not a calibrated probability.
    return float(np.clip(.5+.35*m['imb']+4*(m['mom3'] or 0)+.08*np.tanh(m['bid_change']-m['ask_change']),0,1))

def combine(p,m):
    return .65*p+.35*flow(m) if m else p

def run():
    # Check live exits before any potentially slow historical API calls.
    if DB.exists():
        try: live()
        except Exception: logging.exception('Live evaluation')
    hourly()

def live():
    m=micro()
    if not m:return
    now=time.time(); slot=int(now//180)*180; hour=int(now//3600)*3600
    messages=[]
    with sqlite3.connect(DB,timeout=30) as db:
        db.execute('create table if not exists updates132(t integer primary key, hour integer, mid real, candle real, flow real, combined real, actual integer)')
        row=db.execute('select pred,ref from forecasts where t=?',(hour,)).fetchone()
        if not row:return
        r=json.loads(row[0]); ref=row[1]; score=combine(r['green'],m); fs=flow(m)
        fresh=db.execute('insert or ignore into updates132 values (?,?,?,?,?,?,null)',(slot,hour,m['mid'],r['green'],fs,score)).rowcount
        # All three scores evaluated against the same eventual candle direction.
        for h,a in db.execute('select t,actual from forecasts where actual is not null'):
            db.execute('update updates132 set actual=? where hour=? and actual is null',(json.loads(a)['green'],h))
        ask=m['mid']*(1+m['spread']/2); bid=m['mid']*(1-m['spread']/2)
        buy=fresh and m['spread']<.01 and score>=.60 and fs>=.55 and m['mom3'] is not None and m['mom3']>0 and ref*(1+r['close'])/ask-1>2*c.FEE+.002
        for mode,entry,eq,n,w in db.execute('select * from paper').fetchall():
            sell=entry is not None and ((mode=='fixed5' and bid>=entry*1.05) or (mode=='dynamic' and (score<.45 or m['imb']<-.2)))
            if sell:
                gain=bid/entry*(1-c.FEE)**2; eq*=gain;n+=1;w+=int(gain>1);entry=None;messages.append(f'{mode}: SANAL SAT {bid:.4f} | Net %{(gain-1)*100:+.2f}')
            elif entry is None and buy:
                entry=ask;messages.append(f'{mode}: SANAL AL {ask:.4f}')
            db.execute('update paper set entry=?,equity=?,trades=?,wins=? where mode=?',(entry,eq,n,w,mode))
        if fresh:
            logging.info('V13.2 update candle=%.3f flow_score=%.3f combined_score=%.3f',r['green'],fs,score)
        db.commit()
    if messages:c.notify('ENJ | SANAL İŞLEM\n'+ '\n'.join(messages))
