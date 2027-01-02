"""Independent ENJ early-warning research; no orders."""
import time, json, sqlite3, logging, math
import numpy as np
import base as c

def assess(rows):
    if len(rows)<20 or rows[-1][0]-rows[0][0]<900:return None
    t,f=rows[-1]; mid=f['mid']
    def window(n):return [x for ts,x in rows if ts>=t-n]
    def mom(n):
        old=[(ts,x) for ts,x in rows if ts<=t-n]
        if not old or t-n-old[-1][0]>20:return None
        return mid/old[-1][1]['mid']-1
    recent=window(60); prior=[x for ts,x in rows if t-360<=ts<t-60]
    if len(recent)<5 or len(prior)<20:return None
    m1,m3,m5,m15=[mom(n) for n in (60,180,300,900)]
    if any(v is None for v in (m1,m3,m5,m15)):return None
    if any('trade_value60' not in x for x in recent+prior):return None
    avg=lambda xs,k:float(np.mean([x[k] for x in xs]))
    imb=avg(recent,'imb10'); oldimb=avg(prior,'imb10')
    v=avg(recent,'trade_value60'); baseline=avg(prior,'trade_value60')
    ratio=v/max(baseline,1); bid=avg(recent,'bid_depth')/max(avg(prior,'bid_depth'),1)-1; ask=avg(recent,'ask_depth')/max(avg(prior,'ask_depth'),1)-1
    tests=[(imb>.15,20,'Alış dengesi güçlü'),(imb-oldimb>.12,15,'Alış dengesi iyileşiyor'),(bid>.08,10,'Alış derinliği artıyor'),(ask<-.08,10,'Satış derinliği azalıyor'),(ratio>=2 and v>=1000,20,'İşlem hacmi hızlanıyor'),(m1>0 and m3>.002 and m5>0,15,'Momentum güçleniyor'),(m15<.02 and m15>-.015,10,'Erken hareket bölgesi')]
    score=sum(w for ok,w,_ in tests if ok); reasons=[s for ok,w,s in tests if ok]
    eligible=score>=75 and imb>0 and ratio>=1.5 and v>=1000 and 0<m3<.02 and m15<.02 and f['spread']<=.008
    return dict(score=score,eligible=bool(eligible),mid=mid,spread=f['spread'],imb=imb,ratio=ratio,m1=m1,m3=m3,m5=m5,m15=m15,bid=bid,ask=ask,reasons=reasons)

def tick():
    now=int(time.time()); slot=now//30*30
    with sqlite3.connect(c.ROOT/'micro.sqlite',timeout=10) as db:
        raw=db.execute('select t,payload from snapshots where t>=? order by t',(now-3700,)).fetchall()
    if not raw or now-raw[-1][0]>20:return
    rows=[(t,json.loads(p)) for t,p in raw]; a=assess(rows)
    if a is None:return
    message=None
    with sqlite3.connect(c.ROOT/'burst134.sqlite',timeout=20) as db:
        db.execute('create table if not exists samples(t integer primary key, price real, score integer, payload text, alert integer, outcome text)')
        if db.execute('select 1 from samples where t=?',(slot,)).fetchone():return
        for t,price in db.execute('select t,price from samples where outcome is null and t<=?',(now-3600,)).fetchall():
            path=[x['mid'] for ts,x in rows if t<ts<=t+3600]
            times=[ts for ts,x in rows if t<ts<=t+3600]
            valid=len(times)>1 and times[0]-t<=20 and t+3600-times[-1]<=20 and max(np.diff(times))<=30
            result={'peak':max(path)/price-1,'dip':min(path)/price-1} if valid else {'missing':True}
            db.execute('update samples set outcome=? where t=?',(json.dumps(result),t))
        last=db.execute('select max(t) from samples where alert=1').fetchone()[0]
        prev=db.execute('select payload from samples order by t desc limit 1').fetchone()
        confirmed=prev and json.loads(prev[0])['eligible'] and db.execute('select max(t) from samples').fetchone()[0]>=slot-60
        alert=int(bool(a['eligible'] and confirmed and (last is None or slot-last>=1800)))
        db.execute('insert into samples values (?,?,?,?,?,null)',(slot,a['mid'],a['score'],json.dumps(a),alert))
        if alert:
            p=a['mid']; message=f'🚀 ENJ | BÜYÜK MUM ADAYI\nFiyat: {p:.4f} TL\nGüç: {a["score"]}/100 (deneysel)\n+%5: {p*1.05:.4f} | +%10: {p*1.10:.4f}\nİzleme: 60 dk\n'+ '\n'.join('• '+s for s in a['reasons'][:3])
    if message:c.notify(message)

def run():
    while True:
        try:tick()
        except Exception:logging.exception('Burst134')
        time.sleep(10)
