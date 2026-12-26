"""DNA V1: public BTCTurk candles, forward validation, daily Telegram report."""
import os,time,sqlite3,json,itertools,logging,datetime as dt
import requests
import numpy as np
from zoneinfo import ZoneInfo
BASE='https://api.btcturk.com'; TZ=ZoneInfo('Europe/Istanbul')
DB=os.getenv('DNA_DB','/data/dna.sqlite'); TOKEN=os.getenv('TELEGRAM_BOT_TOKEN') or os.getenv('BOT_TOKEN'); CHAT=os.getenv('TELEGRAM_CHAT_ID') or os.getenv('CHAT_ID')
H=(15,60,180); COST=float(os.getenv('ROUND_TRIP_COST_PCT','0.6')); HOUR=int(os.getenv('REPORT_HOUR','21'))
logging.basicConfig(level=logging.INFO); S=requests.Session()
os.makedirs(os.path.dirname(DB) or '.',exist_ok=True)
c=sqlite3.connect(DB); c.execute('create table if not exists bars (coin text,t integer,o real,h real,l real,p real,v real,primary key(coin,t))'); c.execute('create table if not exists meta (k text primary key,v text)'); c.commit()
def get(url,params=None):
 for i in range(3):
  try:
   r=S.get(url,params=params,timeout=25); r.raise_for_status(); return r.json()
  except Exception:
   if i==2: raise
   time.sleep(2**i)
def meta(k,default=None):
 r=c.execute('select v from meta where k=?',(k,)).fetchone(); return json.loads(r[0]) if r else default
def put(k,v):
 c.execute('insert or replace into meta values (?,?)',(k,json.dumps(v))); c.commit()
def collect():
 pairs=get(BASE+'/api/v2/server/exchangeinfo')['data']['symbols']; coins=[x['name'] for x in pairs if x.get('denominator')=='TRY' and x.get('numerator') not in {'USDT','USDC','DAI','TUSD','FDUSD','USDP','EURT','TRY'} and x.get('status','TRADING')=='TRADING']; end=int(time.time())//60*60
 for coin in coins:
  try:
   last=c.execute('select max(t) from bars where coin=?',(coin,)).fetchone()[0]; start=max(end-8*86400,(last-120 if last else end-8*86400))
   # Chunk requests to avoid candle response limits.
   while start<end:
    stop=min(start+12*3600,end); d=get('https://graph-api.btcturk.com/v1/klines/history',{'symbol':coin,'resolution':'1','from':start,'to':stop});
    if d.get('s')=='ok':
     c.executemany('insert or replace into bars values (?,?,?,?,?,?,?)',[(coin,int(t),float(o),float(h),float(l),float(p),float(v)) for t,o,h,l,p,v in zip(*(d[k] for k in ('t','o','h','l','c','v'))) if int(t)<end]); c.commit()
    elif d.get('s')!='no_data': raise ValueError(str(d)[:200])
    start=stop; time.sleep(.15)
  except Exception: logging.exception('Veri: %s',coin)
 c.execute('delete from bars where t<?',(end-35*86400,)); c.commit(); return coins
NAMES=['Mom 1dk %','Mom 3dk %','Mom 5dk %','Mom 10dk %','Mom 30dk %','Mom 60dk %','Hacim 5/60 kat','Yeşil mum /5','Mom ivmesi %','BTC fark 10dk %','Piyasa fark 10dk %','Dipten dönüş 15dk %','Sıkışma 30dk %']
def dataset(coins,start,end):
 # Only contiguous closed candles; entry at next candle open, exit at fixed target or horizon close.
 ts=np.arange(start-3600,end+60,60); series={}
 for coin in coins:
  a=np.full((len(ts),5),np.nan)
  for t,*vals in c.execute('select t,o,h,l,p,v from bars where coin=? and t between ? and ?',(coin,int(ts[0]),int(ts[-1]))):
   if (t-ts[0])%60==0:a[(t-ts[0])//60]=vals
  series[coin]=a
 def ret(a,k):
  z=np.full(len(a),np.nan); z[k:]=(a[k:,3]/a[:-k,3]-1)*100; return z
 if not series:return {}
 market=np.nanmedian(np.array([ret(a,10) for a in series.values()]),axis=0); btc=ret(series['BTCTRY'],10) if 'BTCTRY' in series else np.full(len(ts),np.nan)
 out={h:[] for h in H}
 for coin,a in series.items():
  if coin=='BTCTRY':continue
  r=[ret(a,k) for k in (1,3,5,10,30,60)]
  for i in range(60,len(ts)-1):
   if not np.isfinite(a[i-60:i+1]).all() or a[i,3]<=0:continue
   v=a[i-59:i+1,4].mean(); f=[x[i] for x in r]+[a[i-4:i+1,4].mean()/v if v>0 else 0,int(sum(a[i-4:i+1,3]>a[i-4:i+1,0])),r[1][i]-r[1][i-3],r[3][i]-btc[i],r[3][i]-market[i],(a[i,3]/min(a[i-14:i+1,2])-1)*100,(max(a[i-29:i+1,1])/min(a[i-29:i+1,2])-1)*100]
   if not np.isfinite(f).all():continue
   for h in H:
    if i+h>=len(ts) or not np.isfinite(a[i+1:i+h+1]).all():continue
    entry=a[i+1,0]; future=a[i+1:i+h+1]; peak=(max(future[:,1])/entry-1)*100; dip=(min(future[:,2])/entry-1)*100; target=5+COST; hit=peak>=target; net=5 if hit else (future[-1,3]/entry-1)*100-COST
    out[h].append((int(ts[i]),coin,f,peak,dip,net,hit))
 return out
def evaluate(rows,rule):
 if not rows:return [],0,0,0
 # One position per coin per horizon; no repeated overlapping signals.
 last={}; selected=[]; horizon=rule['h']
 for row in sorted(rows,key=lambda r:r[0]):
  t,coin,f,*_=row
  if t<last.get(coin,0):continue
  if all((f[j]>=v if op=='≥' else f[j]<=v) for j,op,v in rule['terms']):selected.append(row);last[coin]=t+horizon*60
 return selected,len(selected),float(np.mean([r[6] for r in selected])) if selected else 0,float(np.mean([r[5] for r in selected])) if selected else 0
def discover(rows,h):
 if len(rows)<100:return None
 # Chronological split; thresholds learned only on first segment.
 times=sorted(set(r[0] for r in rows)); split=times[int(len(times)*.65)]; train=[r for r in rows if r[0]+h*60<split]; valid=[r for r in rows if r[0]>=split];
 if not train or not valid:return None
 X=np.array([r[2] for r in train]); y=np.array([r[6] for r in train]); net=np.array([r[5] for r in train]); singles=[]
 for j in range(X.shape[1]):
  for q in (.2,.5,.8,.9,.95):
   v=round(float(np.quantile(X[:,j],q)),3)
   for op in ('≥','≤'):
    m=X[:,j]>=v if op=='≥' else X[:,j]<=v
    if m.sum()>=40:singles.append((float(net[m].mean()),(j,op,v),m))
 singles.sort(key=lambda x:x[0],reverse=True); pool=singles[:18]; candidates=[]
 for k in (1,2,3):
  for combo in itertools.combinations(pool,k):
   terms=[x[1] for x in combo]
   if len({x[0] for x in terms})!=k:continue
   m=np.logical_and.reduce([x[2] for x in combo]); n=m.sum()
   if n>=40:candidates.append((float(net[m].mean()),terms))
 candidates.sort(key=lambda x:x[0],reverse=True); best=None
 for _,terms in candidates[:15]:
  rule={'h':h,'terms':terms}; _,n,p,ev=evaluate(valid,rule)
  if n>=10 and ev>0 and (best is None or ev>best[0]):best=(ev,rule)
 return best[1] if best else None
def fmt(rule):return ' + '.join(f'{NAMES[j]} {op} {v:g}' for j,op,v in rule['terms'])
def report(coins,end):
 start=end-86400; data=dataset(coins,start-6*86400,end); old=meta('rules',{}); new={}; lines=['🧬 DNA V1 | 24 SAAT','Net hedef +%5 | maliyet varsayımı %'+str(COST)]
 for h in H:
  rows=data.get(h,[]); today=[r for r in rows if r[0]>=start and r[0]+h*60<=end]; train=[r for r in rows if r[0]+h*60<start]; winners={}
  for r in today:
   if r[1] not in winners or r[3]>winners[r[1]][3]:winners[r[1]]=r
  top=sorted(winners.values(),key=lambda r:r[3],reverse=True)[:5]; lines.append(f'\n{h} dk | '+(' / '.join(f'{r[1][:-3]} +%{r[3]:.1f}' for r in top) or 'Veri yetersiz'))
  rule=old.get(str(h));
  if rule and rule.get('frozen',end)<=start:
   picks,n,p,ev=evaluate(today,rule); caught=sum(any(s[1]==w[1] and s[6] and abs(s[0]-w[0])<=h*60 for s in picks) for w in top); lines.append(f'Önceden dondurulan: {fmt(rule)}\nİlk 5: {caught}/{len(top)} | +5: %{p*100:.0f} | n={n} | net ort. %{ev:+.2f}')
  else:lines.append('İleri test: henüz tam gün yok.')
  candidate=discover(train,h)
  if candidate:
   candidate['frozen']=end; new[str(h)]=candidate; lines.append('Yeni aday: '+fmt(candidate))
  elif rule:new[str(h)]=rule; lines.append('Yeni güvenilir aday yok.')
  else:lines.append('Formül için veri/kanıt yetersiz.')
 lines.append(f'\nVeri: {len(coins)} parite listelendi | zirveler teorik, emir yok.')
 return '\n'.join(lines),new
def send(msg):
 if not TOKEN or not CHAT:raise RuntimeError('Telegram değişkenleri eksik')
 r=S.post(f'https://api.telegram.org/bot{TOKEN}/sendMessage',json={'chat_id':CHAT,'text':msg},timeout=25);r.raise_for_status();
 if not r.json().get('ok'):raise RuntimeError('Telegram gönderimi başarısız')
def main():
 while True:
  try:
   coins=collect(); now=dt.datetime.now(TZ); boundary=now.replace(hour=HOUR,minute=0,second=0,microsecond=0); day=boundary.date().isoformat()
   if now>=boundary and meta('last_report')!=day:
    msg,rules=report(coins,int(boundary.timestamp()));send(msg);put('rules',rules);put('last_report',day)
  except Exception:logging.exception('DNA döngüsü')
  time.sleep(60)
if __name__=='__main__':main()

