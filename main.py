"""Standalone BTCTurk research bot. Standard library only; no trading endpoints."""
import os,time,json,math,sqlite3,statistics,traceback,urllib.request,urllib.parse
from collections import defaultdict,deque
API='https://api.btcturk.com/api/v2/'
TOKEN=os.getenv('BOT_TOKEN') or os.getenv('TELEGRAM_BOT_TOKEN','')
IDS=[x.strip() for x in (os.getenv('CHAT_IDS') or os.getenv('TELEGRAM_CHAT_IDS') or os.getenv('CHAT_ID') or os.getenv('TELEGRAM_CHAT_ID','')).split(',') if x.strip()]
PATH=os.getenv('DB_PATH',os.path.join(os.getenv('RAILWAY_VOLUME_MOUNT_PATH','.'),'beyin_v30.sqlite3'))
WINDOWS=(3600,10800,21600,43200,86400)
STABLE={'USDT','USDC','DAI','TUSD','FDUSD','USDP','EUR','EURT','USD','PYUSD','USDE'}
RULES={'S49 trend adayı':lambda f:f['d180']>=.31 and f['d300']>=.5 and f['rel3600']>=1 and f['pulse']>=2,
       'V12 teyit adayı':lambda f:f['d180']>=.15 and f['d300']>=.5 and f['rel3600']>=.5,
       'Sessiz birikim':lambda f:f['quiet'] and f['d300']>=.15 and f['pulse']>=1.5,
       'U dönüşü':lambda f:f['u'] and f['d300']>=.15}
def num(x):
    try:
        v=float(x);return v if math.isfinite(v) else 0.
    except (ValueError,TypeError):return 0.
def pct(a,b):return 100*(a/b-1) if b>0 else 0.
def get(url,params=None):
    if params:url+='?'+urllib.parse.urlencode(params)
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Top10Research/1.0'}),timeout=8) as r:return json.load(r)
def data(endpoint,params=None):
    r=get(API+endpoint,params)
    if not isinstance(r,dict) or r.get('success') is False or 'data' not in r:raise ValueError('API invalid: '+endpoint)
    return r['data']
def send(msg):
    if not TOKEN or not IDS: print(msg,flush=True);return False
    ok=False
    for cid in IDS:
        try:
            r=get('https://api.telegram.org/bot'+TOKEN+'/sendMessage',{'chat_id':cid,'text':msg[:3900]});ok=ok or bool(r.get('ok'))
        except Exception as e:print('Telegram:',type(e).__name__,flush=True)
    return ok
class Bot:
    def __init__(self,path=PATH):
        self.db=sqlite3.connect(path);self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS samples(t INTEGER,s TEXT,p REAL,v REAL,PRIMARY KEY(s,t));CREATE TABLE IF NOT EXISTS obs(t INTEGER,s TEXT,p REAL,f TEXT,rules TEXT,PRIMARY KEY(s,t));CREATE TABLE IF NOT EXISTS signals(t INTEGER,s TEXT,p REAL,rule TEXT,peak REAL DEFAULT 0,dip REAL DEFAULT 0,first TEXT DEFAULT '',sent INTEGER DEFAULT 0,PRIMARY KEY(s,t));CREATE TABLE IF NOT EXISTS ranks(t INTEGER,w INTEGER,s TEXT,gain REAL,PRIMARY KEY(t,w,s));CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v INTEGER);''')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS decisions(t INTEGER,s TEXT,p REAL,rule TEXT,status TEXT,detail TEXT,PRIMARY KEY(t,s,rule)); CREATE TABLE IF NOT EXISTS watch(s TEXT PRIMARY KEY,t INTEGER,p REAL,rule TEXT,next INTEGER); CREATE TABLE IF NOT EXISTS trials(t INTEGER,s TEXT,rule TEXT,p REAL,peak REAL DEFAULT 0,dip REAL DEFAULT 0,first TEXT DEFAULT '',PRIMARY KEY(t,s,rule));''')
        self.h=defaultdict(lambda:deque(maxlen=9000));self.last={};self.pending={};self.tick=0
        now=int(time.time())
        if not self.db.execute("SELECT 1 FROM meta WHERE k='report_v33'").fetchone():self.mark('report_v33',now);self.db.commit()
        for t,s,p,v in self.db.execute('SELECT t,s,p,v FROM samples WHERE t>=? ORDER BY t',(now-90000,)):self.h[s].append((t,p,v))
        for s,t in self.db.execute('SELECT s,max(t) FROM signals WHERE sent=1 GROUP BY s'):self.last[s]=t
    def due(self,k,t,interval):
        r=self.db.execute('SELECT v FROM meta WHERE k=?',(k,)).fetchone();return not r or t-r[0]>=interval
    def mark(self,k,t):self.db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',(k,t))
    def change(self,s,t,w):
        h=self.h[s];target=t-w
        for ts,p,v in reversed(h):
            if ts<=target:return pct(h[-1][1],p) if target-ts<=max(20,w*.03) else None
        return None
    def features(self,s,t):
        h=self.h[s];f={}
        for w in (10,20,180,300,3600):
            x=self.change(s,t,w);f['d'+str(w)]=x
        if any(f['d'+str(w)] is None for w in (10,20)):return None
        b=self.change('BTCTRY',t,3600);b20=self.change('BTCTRY',t,20)
        if b20 is None:return None
        f['rel3600']=f['d3600']-b if b is not None and f['d3600'] is not None else None;f['rel20']=f['d20']-b20
        recent=[x for x in h if x[0]>=t-900];base=recent[:-2]
        rates=[(y[2]-x[2])/(y[0]-x[0]) for x,y in zip(base,base[1:]) if y[0]>x[0] and y[2]>x[2]]
        f['pulse']=max(0,(recent[-1][2]-recent[-3][2])/(recent[-1][0]-recent[-3][0]))/statistics.median(rates) if len(rates)>=5 and len(recent)>=3 and recent[-1][0]>recent[-3][0] else 0
        # Closed hourly candles reconstructed from ticker samples, not exchange OHLC.
        buckets=defaultdict(list)
        for ts,p,v in h:
            if t-12*3600<=ts<t//3600*3600:buckets[ts//3600].append((ts,p))
        keys=sorted(buckets);candles=[]
        for k in keys:
            a=buckets[k]
            if a[-1][0]-a[0][0]>=3500:candles.append((k,a[0][1],a[-1][1]))
        greens=0
        for k,o,c in reversed(candles):
            if k!=t//3600-1-greens or not .03<=pct(c,o)<=1.2:break
            greens+=1
        f['quiet']=False;f['u']=False
        if 2<=greens<=4 and len(candles)>=greens+3:
            prev=candles[-greens-3:-greens];cl=[x[2] for x in prev];f['quiet']=pct(max(cl),min(cl))<=2;f['u']=pct(cl[-1],cl[0])<=-1 and candles[-1][2]>cl[-1]
        f['breakout']=len(base)>=25 and base[-1][0]-base[0][0]>=300 and pct(max(x[1] for x in base),min(x[1] for x in base))<=4 and pct(h[-1][1],max(x[1] for x in base))>=.15
        return f
    def flow(self,s):
        self.flow_reason=None
        book=data('orderbook',{'pairSymbol':s,'limit':10});b=book['bids'][:10];a=book['asks'][:10]
        def level(x):
            return (num(x.get('price',x.get('P'))),num(x.get('amount',x.get('A')))) if isinstance(x,dict) else (num(x[0]),num(x[1]))
        b=[level(x) for x in b];a=[level(x) for x in a]
        if not a or not b or min(a[0]+b[0])<=0:self.flow_reason="geçersiz emir defteri";return None
        av=sum(p*q for p,q in a);bv=sum(p*q for p,q in b)
        if av<=0 or a[0][0]<b[0][0]:self.flow_reason="geçersiz derinlik/spread";return None
        trades=data('trades',{'pairSymbol':s,'last':50});now=time.time();rows=[]
        for x in trades:
            ts=num(x.get('date'));ts=ts/1000 if ts>1e11 else ts;p=num(x.get('price'));q=num(x.get('amount'))
            if now-20<=ts<=now+2 and p>0 and q>0:rows.append((ts,p,q))
        rows.sort();buy=sell=0;prev=None;direction=0;halves=[0.,0.];known=total=0.
        for ts,p,q in rows:
            total+=p*q
            if prev is None:direction=1 if p>=(a[0][0]+b[0][0])/2 else -1
            if direction or prev is not None:
                if prev is not None and p!=prev:direction=1 if p>prev else -1
                if direction:
                    known+=p*q;halves[int(ts>=now-10)]+=direction*p*q
                    if direction>0:buy+=p*q
                    else:sell+=p*q
            prev=p
        if len(rows)<5 or buy+sell<=0 or total<=0:
            self.flow_reason=f"20sn işlem={len(rows)}/5; API işlem={len(trades)}; yönlü tutar={buy+sell:.2f} TL";return None
        return {'buyer':buy/(buy+sell),'depth':bv/av,'spread':pct(a[0][0],b[0][0]),'net':buy-sell,'coverage':known/total,'continuity':min(halves)>0,'pullback':pct(rows[-1][1],max(x[1] for x in rows)),'last':rows[-1][1]}
    def record(self,t,s,p,rule,status,detail):
        self.db.execute('INSERT OR REPLACE INTO decisions VALUES(?,?,?,?,?,?)',(t,s,p,rule,status,json.dumps(detail,ensure_ascii=False)))
    def checks(self,r,f,p):
        if not f:return {'veri': [getattr(self,'flow_reason',None),'geçerli işlem akışı',False]}
        buyer,depth,spread=(.85,1.4,.25) if 'ani elit' in r else (.65,1.2,.30)
        return {k:[v,req,bool(ok)] for k,v,req,ok in (
            ('alıcı',f['buyer'],buyer,f['buyer']>=buyer),('derinlik',f['depth'],depth,f['depth']>=depth),
            ('spread',f['spread'],spread,0<=f['spread']<=spread),('net alış',f['net'],0,f['net']>0),
            ('kapsama',f['coverage'],.8,f['coverage']>=.8),('süreklilik',f['continuity'],True,f['continuity']),
            ('geri çekilme',f['pullback'],-.30,f['pullback']>=-.30),('fiyat farkı',abs(pct(f['last'],p)),.30,abs(pct(f['last'],p))<=.30))}
    def confirm(self,r,f,p):
        return all(x[2] for x in self.checks(r,f,p).values())
    def technical(self,r,f,g):
        if not f or not -.5<=g<=2:return False
        try:return RULES[r](f) and f['d20']>=0 and f['d10']>=0
        except (TypeError,KeyError):return False
    def alert(self,t,s,p,rule,flow):
        self.db.execute('INSERT INTO signals(t,s,p,rule) VALUES(?,?,?,?)',(t,s,p,rule));self.db.commit()
        info=(f'Tahmini alıcı: %{flow["buyer"]*100:.1f} | Derinlik: {flow["depth"]:.2f}x' if flow else 'İşlem akışı teyitsiz; teknik fırsat, giriş garantisi yok.')
        sent=send(f'🟢 BEYİN V33 — {s[:-3]}\n{rule}\nFiyat: {p:g} TL\n{info}\nDeneysel, emir yok.')
        self.db.execute('UPDATE signals SET sent=? WHERE s=? AND t=?',(int(sent),s,t))
        if sent:self.last[s]=t
        return sent
    def scan(self,t,rows):
        prices={}
        for x in rows:
            s=str(x.get('pair',''));p=num(x.get('last'));v=num(x.get('volume'))
            if not s.endswith('TRY') or s[:-3] in STABLE or p<=0:continue
            prices[s]=p;self.h[s].append((t,p,v));self.db.execute('INSERT OR REPLACE INTO samples VALUES(?,?,?,?)',(t,s,p,v))
        if not prices:raise ValueError('No valid ticker prices')
        for ts,s,p,peak,dip,first in self.db.execute('SELECT t,s,p,peak,dip,first FROM signals WHERE t>=?',(t-86400,)).fetchall():
            if s not in prices:continue
            g=pct(prices[s],p);new=first or ('win' if g>=5 else 'loss' if g<=-2.5 else '')
            self.db.execute('UPDATE signals SET peak=?,dip=?,first=? WHERE s=? AND t=?',(max(peak,g),min(dip,g),new,s,ts))
        for ts,s,r,price,peak,dip,first in self.db.execute('SELECT t,s,rule,p,peak,dip,first FROM trials WHERE t>=?',(t-10800,)).fetchall():
            if s in prices:
                g=pct(prices[s],price);first=first or ('win' if g>=5 else 'loss' if g<=-2.5 else '')
                self.db.execute('UPDATE trials SET peak=?,dip=?,first=? WHERE t=? AND s=? AND rule=?',(max(peak,g),min(dip,g),first,ts,s,r))
        fs={s:f for s in prices if s!='BTCTRY' and (f:=self.features(s,t)) is not None}
        market=statistics.median([f['d20'] for f in fs.values()]) if fs else 0
        candidates=[]
        for s,f in fs.items():
            f['market20']=f['d20']-market;rules=[]
            for k,fn in RULES.items():
                try:
                    if fn(f):rules.append(k)
                except TypeError:pass # missing warm-up data
            if f['d10']>=.20 and f['d20']>=.30 and min(f['rel20'],f['market20'])>=.25 and f['pulse']>=4:rules.append('V11 ani elit adayı')
            if f['breakout'] and .35<=f['d20']<=3 and f['d10']>=.12 and min(f['rel20'],f['market20'])>=.25 and f['pulse']>=3:rules.append('V11 erken kırılım adayı')
            if self.due('obs:'+s,t,60):
                self.db.execute('INSERT OR REPLACE INTO obs VALUES(?,?,?,?,?)',(t,s,prices[s],json.dumps(f),json.dumps(rules,ensure_ascii=False)));self.mark('obs:'+s,t)
                for r in rules:
                    if self.due('trial:'+s+':'+r,t,3600):
                        self.db.execute('INSERT INTO trials(t,s,rule,p) VALUES(?,?,?,?)',(t,s,r,prices[s]));self.mark('trial:'+s+':'+r,t)
            if rules and t-self.last.get(s,0)<3600:
                self.record(t,s,prices[s],' + '.join(rules),'cooldown',{'remaining':3600-(t-self.last[s])})
            if rules and t-self.last.get(s,0)>=3600:
                if not self.db.execute('SELECT 1 FROM watch WHERE s=?',(s,)).fetchone():
                    self.db.execute('INSERT INTO watch VALUES(?,?,?,?,?)',(s,t,prices[s],' + '.join(rules),t))
                    self.record(t,s,prices[s],' + '.join(rules)+' [ilk]','candidate',{'features':f})
        for s,ts,price,r,nxt in self.db.execute('SELECT s,t,p,rule,next FROM watch ORDER BY next,t').fetchall():
            if s not in prices:continue
            g=pct(prices[s],price)
            if t-ts>330 or g>2 or g< -1:
                self.record(t,s,prices[s],r,'expired' if t-ts>330 else 'price_limit',{'change':g,'age':t-ts});self.db.execute('DELETE FROM watch WHERE s=?',(s,));continue
            if nxt<=t:candidates.append((s,ts,price,r))
        remaining=[]
        for s,ts,price,r in candidates:
            passed=[k for k in r.split(' + ') if not k.startswith('V11') and self.technical(k,fs.get(s),pct(prices[s],price))]
            if passed:
                sent=self.alert(t,s,prices[s],' + '.join(passed),None)
                self.record(t,s,prices[s],r,'technical_sent' if sent else 'telegram_failed',{'rules':passed})
                self.db.execute('DELETE FROM watch WHERE s=?',(s,))
            else:remaining.append((s,ts,price,r))
        candidates=remaining
        for s,ts,price,r in candidates[4:]:
            self.record(t,s,prices[s],r,"quota",{"position":candidates.index((s,ts,price,r))+1,"limit":4})
        for s,ts,price,r in candidates[:4]:
            error=None;self.flow_reason=None
            try:flow=self.flow(s)
            except Exception as e:
                print('Flow error',s,type(e).__name__,flush=True);flow=None;error=type(e).__name__;self.flow_reason=error
            passed=[k for k in r.split(' + ') if (self.confirm(k,flow,prices[s]) if k.startswith('V11') else self.technical(k,fs.get(s),g=pct(prices[s],price)))]
            detail={'flow':flow,'error':error,'checks':{k:self.checks(k,flow,prices[s]) for k in r.split(' + ')}}
            self.record(t,s,prices[s],r,'confirmed' if passed else 'api_error' if error else 'missing_flow' if not flow else 'flow_wait',detail)
            if passed:
                sent=self.alert(t,s,prices[s],' + '.join(passed),flow)
                if not sent:self.record(t,s,prices[s],r,'telegram_failed',detail)
                self.db.execute('DELETE FROM watch WHERE s=?',(s,))
            else:
                next_t=next((ts+x for x in (30,60,180,300) if ts+x>t),ts+331)
                self.db.execute('UPDATE watch SET next=? WHERE s=?',(next_t,s))
        if self.due('rank',t,300):
            for w in WINDOWS:
                ranked=sorted([(g,s) for s in prices if s!='BTCTRY' and (g:=self.change(s,t,w)) is not None and g>0],reverse=True)[:10]
                self.db.executemany('INSERT OR REPLACE INTO ranks VALUES(?,?,?,?)',[(t,w,s,g) for g,s in ranked])
            self.mark('rank',t)
        if self.due('report_v33',t,86400):
            if self.report(t):self.mark('report_v33',t)
        if self.due('cleanup',t,3600):
            self.db.execute('DELETE FROM samples WHERE t<?',(t-8*86400,));self.db.execute('DELETE FROM obs WHERE t<?',(t-8*86400,));self.db.execute('DELETE FROM ranks WHERE t<?',(t-8*86400,));self.db.execute('DELETE FROM decisions WHERE t<?',(t-8*86400,));self.db.execute('DELETE FROM trials WHERE t<?',(t-8*86400,));self.mark('cleanup',t)
        self.db.commit()
    def report(self,t):
        start=t-86400
        n=self.db.execute('SELECT count(*) FROM signals WHERE sent=1 AND t>=?',(start,)).fetchone()[0]
        done=self.db.execute('SELECT first FROM signals WHERE sent=1 AND t BETWEEN ? AND ?',(start-86400,start)).fetchall()
        lines=['🧠 V33 — günlük özet',f'24sa bildirim: {n}',f'24sa süresi dolan: {len(done)} | temiz +5: {sum(x[0]=="win" for x in done)} | önce -2.5: {sum(x[0]=="loss" for x in done)}']
        for w in WINDOWS:
            rt=self.db.execute('SELECT max(t) FROM ranks WHERE w=?',(w,)).fetchone()[0]
            if rt is None:continue
            ranks=self.db.execute('SELECT s,gain FROM ranks WHERE t=? AND w=? ORDER BY gain DESC',(rt,w)).fetchall()
            missed=[(sym,g) for sym,g in ranks if not self.db.execute('SELECT 1 FROM signals WHERE s=? AND sent=1 AND t BETWEEN ? AND ?',(sym,rt-w,rt)).fetchone()]
            lines.append(f'{w//3600}sa ilk 10: {len(ranks)-len(missed)}/{len(ranks)}'+(' | kaçan: '+', '.join(f'{sym[:-3]} +%{g:.1f}' for sym,g in missed[:2]) if missed else ''))
        counts=self.db.execute("SELECT status,count(DISTINCT s) FROM decisions WHERE t>=? AND status IN ('missing_flow','api_error','quota','flow_wait','price_limit','expired','telegram_failed') GROUP BY status ORDER BY count(DISTINCT s) DESC",(start,)).fetchall()
        labels={'missing_flow':'işlem akışı eksik','api_error':'API hatası','quota':'kota','flow_wait':'alış teyidi yetersiz','price_limit':'fiyat sınırı','expired':'süre doldu','telegram_failed':'Telegram hatası'}
        lines.append('Sorunlar (coin sayısı, örtüşebilir): '+(', '.join(f'{labels[k]} {v}' for k,v in counts[:3]) or 'kayıt yok'))
        lines.append('Öneri: '+('işlem akışı kayıtlarını incele' if any(k in ('missing_flow','api_error') for k,v in counts) else 'kazanan ve kaçan adayları karşılaştır'))
        return send('\n'.join(lines))

def main():
    bot=Bot();send('🧠 V33 bağımsız beyin başladı. Emir kapalı. Ani yollar kısa ısınma; uzun yollar yeterli geçmiş bekler.')
    while True:
        start=time.monotonic()
        try:bot.scan(int(time.time()),data('ticker'))
        except Exception:traceback.print_exc();bot.db.rollback()
        time.sleep(max(1,10-(time.monotonic()-start)))
if __name__=='__main__':main()
