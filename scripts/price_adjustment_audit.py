#!/usr/bin/env python3
"""Isolated price-basis diagnostic; never modifies production or the cache."""
import argparse
import json
import math
from datetime import datetime, timezone, timedelta
from statistics import mean
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TZ = timezone(timedelta(hours=8))


def positive(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def parse_chart(payload):
    """Preserve Yahoo quote OHLCV and adjclose, aligned by session, fail closed."""
    result = (payload.get('chart') or {}).get('result') or []
    if not result:
        raise ValueError('Yahoo chart unavailable')
    r = result[0]
    indicators = r.get('indicators') or {}
    q = (indicators.get('quote') or [{}])[0]
    a = (indicators.get('adjclose') or [{}])[0].get('adjclose') or []
    rows = []
    for i, stamp in enumerate(r.get('timestamp') or []):
        try:
            o, h, l, c, v = [q[k][i] for k in ('open', 'high', 'low', 'close', 'volume')]
            adj = a[i]
        except (KeyError, IndexError, TypeError):
            raise ValueError('Missing aligned quote/adjusted close') from None
        if not all(positive(x) for x in (o, h, l, c, adj)) or not l <= min(o,c) <= max(o,c) <= h:
            raise ValueError('Invalid price or adjustment factor')
        if not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            raise ValueError('Invalid volume')
        day = datetime.fromtimestamp(stamp, TZ).date().isoformat()
        rows.append((day, o, h, l, c, v, adj/c))
    if len(rows) < 2 or any(x[0] >= y[0] for x,y in zip(rows, rows[1:])):
        raise ValueError('Insufficient or unordered daily data')
    return rows, r.get('events') or {}


def views(rows, as_of):
    """Anchor adjusted OHLC to the chosen signal day's quote close; no future rows."""
    selected = [r for r in rows if r[0] <= as_of]
    if not selected or selected[-1][0] != as_of:
        raise ValueError('Anchor date missing')
    anchor = selected[-1][6]
    raw, adjusted = [], []
    for d,o,h,l,c,v,f in selected:
        if not positive(f) or not positive(anchor):
            raise ValueError('Invalid factor')
        k = f/anchor
        raw.append([d,o,h,l,c,v])
        adjusted.append([d,o*k,h*k,l*k,c*k,v])
    return raw, adjusted


def audit(rows, events):
    changes = []
    for i in range(1,len(rows)):
        before, today = rows[i-1], rows[i]
        if abs(today[6]/before[6]-1) < 0.001:
            continue
        raw, adjusted = views(rows,today[0])
        def metrics(b):
            close = b[-1][4]
            return {'close_change_pct': round(100*(close/b[-2][4]-1),4),
                    'ma20_distance_pct': round(100*(close/mean(x[4] for x in b[-20:])-1),4) if len(b)>=20 else None}
        changes.append({'date':today[0], 'factor_change_pct':round(100*(today[6]/before[6]-1),4),
                        'quote':metrics(raw),'adjusted':metrics(adjusted)})
    return {'rows':len(rows), 'first':rows[0][0], 'last':rows[-1][0],
            'factor_changes':changes, 'reported_events':events,
            'limitations':'Yahoo quote OHLC may already be split-adjusted; verify against official historical prices. Factor changes are diagnostics, not certified corporate actions. No trade or return simulation.'}


def self_test():
    rows=[('2026-06-01',99,101,98,100,1000,.92),('2026-06-02',92,93,91,92,2000,1),('2026-06-03',93,95,92,94,3000,1)]
    raw, adj=views(rows,'2026-06-02')
    assert raw[0][4]==100 and abs(adj[0][4]-92)<1e-9
    assert adj[0][5]==1000 and adj[0][2]>=adj[0][4]>=adj[0][3]
    assert adj[-1][1:]==raw[-1][1:] and len(adj)==2
    assert views(rows[:2],'2026-06-02')==views(rows,'2026-06-02')
    assert audit(rows,{})['factor_changes'][0]['quote']['close_change_pct']==-8
    assert audit(rows,{})['factor_changes'][0]['adjusted']['close_change_pct']==0
    # A later action changing all earlier factors by the same ratio must not change an earlier anchored signal.
    revised=[tuple(list(r[:6])+[r[6]*.8]) for r in rows]
    assert all(abs(x-y)<1e-9 for a,b in zip(views(rows,'2026-06-02')[1],views(revised,'2026-06-02')[1]) for x,y in zip(a[1:],b[1:]))
    for bad in ([],[('2026-06-02',92,93,91,92,2000,0)]):
        try: views(bad,'2026-06-02')
        except ValueError: pass
        else: raise AssertionError('missing or invalid factor accepted')
    stamp=int(datetime(2026,6,1,13,tzinfo=TZ).timestamp())
    payload={'chart':{'result':[{'timestamp':[stamp,stamp+86400], 'indicators':{'quote':[{'open':[99,92],'high':[101,93],'low':[98,91],'close':[100,92],'volume':[1000,2000]}], 'adjclose':[{'adjclose':[92,92]}]}}]}}
    parsed,_=parse_chart(payload)
    assert parsed==rows[:2]
    payload['chart']['result'][0]['indicators']['adjclose'][0]['adjclose']=[92]
    try: parse_chart(payload)
    except ValueError: pass
    else: raise AssertionError('partial adjusted series accepted')
    print('price adjustment self-test passed')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('symbols',nargs='*',help='Yahoo symbols, e.g. 2330.TW 3491.TWO')
    p.add_argument('--self-test',action='store_true')
    args=p.parse_args()
    if args.self_test: self_test()
    if not args.symbols and not args.self_test: p.error('provide symbols or --self-test')
    reports={}
    for symbol in args.symbols:
        try:
            query=urlencode({'range':'1y','interval':'1d','events':'div,splits','includeAdjustedClose':'true'})
            req=Request(f'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{query}',headers={'User-Agent':'Mozilla/5.0'})
            with urlopen(req,timeout=20) as response: payload=json.load(response)
            reports[symbol]=audit(*parse_chart(payload))
        except Exception as exc:
            reports[symbol]={'error':str(exc)}
    if reports: print(json.dumps(reports,ensure_ascii=False,indent=2))
    return int(any('error' in r for r in reports.values()))


if __name__=='__main__':
    raise SystemExit(main())
