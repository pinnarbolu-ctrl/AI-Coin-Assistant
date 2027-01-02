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
        rows=db.execute('select t,payload from snapshots where t>=? order by t',(time.time()-900,)).fetchall()
    if not rows or time.time()-rows[-1][0]>30:return None
    a=pd.DataFrame([{'t':t,**json.loads(p)} for t,p in rows]); last=a.iloc[-1]; out={'mid':float(last.mid),'imb':float(a.imb10.tail(20).mean()),'spread':float(last.spread),'bid':float(last.bid_depth),'ask':float(last.ask_depth)}
    for n in (1,3,5,15):
        old=a[a.t<=last.t-n*60+5]; out[f'mom{n}']=float(last.mid/old.iloc[-1].mid-1) if len(old) else None
    out['count']=last.get('trade_count60',None); out['breadth']=last.get('breadth',None)
    return out

def run():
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
        # Keep live book evidence separate from unvalidated model probabilities.
        action=[]
        if m and m['spread']<.01:
            ask=m['mid']*(1+m['spread']/2); bid=m['mid']*(1-m['spread']/2)
            buy=r['green']>=.55 and ref*(1+r['close'])/ask-1>2*c.FEE+.002 and m['imb']>.1 and (m['mom3'] or 0)>0
            for mode,entry,eq,n,w in db.execute('select * from paper').fetchall():
                sell=entry is not None and ((mode=='fixed5' and bid>=entry*1.05) or (mode=='dynamic' and (r['green']<.45 or m['imb']<-.2)))
                if sell:
                    gain=bid/entry*(1-c.FEE)**2; eq*=gain;n+=1;w+=int(gain>1);entry=None;action.append(f'{mode}: SANAL SAT {bid:.4f}')
                elif entry is None and buy:entry=ask;action.append(f'{mode}: SANAL AL {ask:.4f}')
                db.execute('update paper set entry=?,equity=?,trades=?,wins=? where mode=?',(entry,eq,n,w,mode))
        r['micro']=m; db.execute('insert into forecasts values (?,?,?,?,null)',(t,time.time(),ref,json.dumps(r)))
        done=db.execute('select t,ref,pred,actual from forecasts where actual is not null order by t desc').fetchall(); lines=[]
        if done:
            ts,rr,pp,aa=done[0]; pp=json.loads(pp); aa=json.loads(aa); lines=[f'Önceki {stamp(ts)}: '+('Yön doğru' if aa['correct'] else 'Yön yanlış'),f'Gerçek tepe/dip/kapanış: {aa["high"]:.4f} / {aa["low"]:.4f} / {aa["close"]:.4f}', 'Fiyat hatası (tepe/dip/kapanış): '+ ' / '.join(f'%{abs(rr*(1+pp[k])/aa[k]-1)*100:.2f}' for k in ('high','low','close')),f'Yön başarısı: {sum(json.loads(z[3])["correct"] for z in done)}/{len(done)}']
        else:lines=['Henüz tamamlanan V13.1 tahmini yok.']
        probs=' / '.join(f'%{r[k]*100:.1f}' if r[k]>=.001 else '<%0.1' for k in ('p1','p3','p5','p10'))
        msg=[f'🧠 ENJ | {stamp(t)}–{stamp(t+3600)[-5:]}',f'Referans (son kapanış): {ref:.4f} TL',f'Yeşil %{r["green"]*100:.1f}',f'+1/3/5/10: {probs}']+[f'{label}: {ref*(1+r[k]):.4f} TL ({r[k]*100:+.2f}%)' for k,label in [('open','Açılış'),('high','Tepe'),('low','Dip'),('close','Kapanış')]]
        if m:msg += [f'Canlı emir dengesi (ilk 10): {m["imb"]:+.2f} | Spread %{m["spread"]*100:.2f}',f'Alış/satış derinliği: {m["bid"]:.0f}/{m["ask"]:.0f} TL',f'İşlem/60sn: {m["count"]}', 'Momentum 1/3/5/15dk: '+' / '.join('—' if m[f'mom{n}'] is None else f'{m[f"mom{n}"]*100:+.2f}%' for n in (1,3,5,15))]
        else:msg+=['Canlı emir verisi hazır değil.']
        msg+=['',*lines,'',*(action or ['Sanal işlem: BEKLE'])]
        for mode,entry,eq,n,w in db.execute('select * from paper'):
            msg.append(f'{mode}: {n} kapanan / {w} kârlı | Net gerçekleşen %{(eq-1)*100:+.2f}'+(f' | Açık {entry:.4f}' if entry else ''))
        db.commit(); c.notify('\n'.join(msg))
