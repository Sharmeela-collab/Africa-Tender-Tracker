"""Africa + South Asia + multilateral tender tracker. Public listings only."""
import asyncio, csv, hashlib, json, os, re
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import httpx
from bs4 import BeautifulSoup
from dateutil.parser import parse
import pandas as pd
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

OUT = Path('output')
TODAY = datetime.now(ZoneInfo('Asia/Kolkata')).date()
HEADERS = ['Date Found','Country / Region','Organisation / Portal','Tender ID','Tender Title','Tender Category','Summary of Tender','Pre-bid Meeting Date','Bid Submission Date','Portal Link']
EXTRA = ['Internal Key','Decision','Matched Keywords','Deadline Status','Source Page']
SOURCES = [
 ('African Union Commission','Pan-Africa','https://au.int/en/bids'),
 ('TradeMark Africa','East & Horn of Africa','https://trademarkafrica.com/procurement/'),
 ('Kenya Urban Roads Authority (KURA)','Kenya','https://kura.go.ke/cat_doc/tender-notice/'),
 ('Kenya National Highways Authority (KeNHA)','Kenya','https://kenha.co.ke/tenders/'),
 ('African Development Bank (AfDB)','Multilateral / Africa','https://www.afdb.org/en/projects-and-operations/procurement'),
 ('UNGM','International','https://www.ungm.org/Public/Notice'),
 ('Asian Development Bank (ADB)','Asia-Pacific','https://www.adb.org/projects/tenders'),
 ('GIZ International Services','Global','https://ausschreibungen.giz.de/buyer/ausschreibungen.html'),
 ('Mauritius e-Procurement','Mauritius','https://eproc.publicprocurement.govmu.org'),
 ('Nepal PPMO','Nepal','https://bolpatra.gov.np/egp/'),
 ('Bhutan e-GP','Bhutan','https://www.egp.gov.bt'),
 ('Sri Lanka PROMISE','Sri Lanka','https://promise.lk'),
 ('ADB Consulting Services','Asia-Pacific','https://www.adb.org/projects/consulting-services'),
 ('World Bank','International','https://projects.worldbank.org/en/projects-operations/opportunities'),
]
TRANSPORT = r'roads?|highways?|expressways?|pavements?|bridges?|flyovers?|viaducts?|interchanges?|tunnels?|transit|brt|buses?|bus|transport(?:ation)?|mobility|rail(?:ways?)?|metro|trains?|locomotives?|ports?|harbou?rs?|maritime|jett(?:y|ies)|airports?|runways?|aviation|traffic|logistics|freight|corridors?|parking|electric vehicles?|e-bus(?:es)?|charging infrastructure|transport routier|mobilité|routes?|ferroviaire|verkehr|mobilität'
CONSULT = r'consult(?:ancy|ants?|ing)|advis(?:ory|ers?|ors?)|feasibility|technical assistance|capacity building|institutional|ppp|public.private partnership|dpr|detailed project report|stud(?:y|ies)|assessment|supervision|design services|engineering services|transaction advisory|master plan|strategy|policy|survey|expression of interest|reoi|audit|étude|assistance technique|beratung|machbarkeitsstudie'
WORKS = r'construction|rehabilitation|resurfacing|civil works|road works|maintenance works|supply|purchase|delivery|procurement of goods'
DATE = re.compile(r'\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{4}|\d{1,2}[\s-]+[A-Za-z]{3,9}\s*-?\s*\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})\b')
CLOSE = r'(?:submission deadline|bid submission date|closing date|closing time|deadline|due date|last date|date limite|frist)'
TITLE = r'tender title|bid title|description|subject|notice title|name of work|assignment|procurement title|tender name|title|^notice$'
REF = r'bid number|tender (?:id|no\.?|number|reference)|reference(?: no\.?| number)?|notice id|bid ref'

def clean(s): return re.sub(r'\s+', ' ', ILLEGAL_CHARACTERS_RE.sub('', str(s or ''))).strip()
def txt(el): return clean(el.get_text(' ', strip=True)) if el else ''
def matches(pattern, s): return sorted(set(re.findall(r'\b(?:'+pattern+r')\b',s,re.I)))
def date_value(s):
    hits=DATE.findall(s or '')
    if not hits: return ''
    try:
        d=hits[-1]; return parse(d,dayfirst=not bool(re.match(r'^\d{4}-',d)),yearfirst=bool(re.match(r'^\d{4}-',d))).date().isoformat()
    except (ValueError,OverflowError): return ''
def labelled(s, pattern):
    m=re.search(pattern+r'\s*[:–-]?\s*(?:[A-Za-z]+\s+)?('+DATE.pattern+r')',s,re.I)
    return date_value(m.group(1)) if m else ''
def link_of(el,base):
    for a in el.select('a[href]') if el else []:
        u=urljoin(base,a['href']); p=urlsplit(u)
        if p.scheme in ('https','http') and not a['href'].startswith('#'): return u
    return ''
def field(cells,headers,pattern):
    return next((cells[i] for i,h in enumerate(headers) if i<len(cells) and re.search(pattern,h,re.I)),None)
def record(org,region,page,title,summary,link='',ref='',deadline='',prebid='',category=''):
    title=clean(title); summary=clean(summary)
    if len(title)<12: return None
    t=matches(TRANSPORT,title+' '+summary); c=matches(CONSULT,title+' '+summary)
    # Strong advisory evidence overrides works words in descriptions of consulting assignments.
    decision='not-transport' if not t else ('consultancy' if c else ('works/goods' if matches(WORKS,title) else 'transport-review'))
    if re.search(r'\b(contract award|award notice|cancelled|canceled)\b',title+' '+category,re.I): decision='award/cancelled'
    if not deadline: state='unknown'
    else: state='expired' if deadline<TODAY.isoformat() else ('due today' if deadline==TODAY.isoformat() else 'future')
    if not category: category=decision
    key=hashlib.sha256((org+'|'+(ref or title.casefold())).encode()).hexdigest()[:24]
    return dict(zip(HEADERS+EXTRA,[TODAY.isoformat(),region,org,ref,title,category,summary[:1500],prebid,deadline,link or page,key,decision,', '.join(t+c),state,page]))

def extract(html,org,region,page):
    soup=BeautifulSoup(html,'html.parser'); rows=[]
    for table in soup.select('table'):
        headers=[]
        for tr in table.select('tr'):
            cells=tr.find_all(['th','td'],recursive=False)
            if not cells: continue
            labels=[txt(c) for c in cells]
            if tr.find('th') or (not headers and any(re.search(TITLE,h,re.I) for h in labels) and any(re.search(CLOSE+'|'+REF,h,re.I) for h in labels)):
                headers=labels; continue
            title_el=field(cells,headers,TITLE)
            if not title_el: continue
            title=txt(title_el); full=txt(tr)
            deadline=date_value(txt(field(cells,headers,CLOSE))) or labelled(full,CLOSE)
            r=record(org,txt(field(cells,headers,r'^country')) or region,page,title,full,link_of(title_el,page) or link_of(tr,page),txt(field(cells,headers,REF)),deadline,labelled(full,r'pre.bid meeting(?: date)?'),txt(field(cells,headers,r'bid type|notice type|procurement type')))
            if r: rows.append(r)
    # Public notice cards and actual title links, not arbitrary layout divs.
    for el in soup.select('.views-row, article, .tender-item, .procurement-item, .search-result, .notice-item, .tender-card'):
        if el.find('table'): continue
        a=el.select_one('h2 a[href], h3 a[href], h4 a[href], a.title[href], a[href*="/tender/"], a[href*="/notice/"], a[href*="/bid/"]')
        if not a: continue
        full=txt(el); title=txt(a)
        if not (matches(TRANSPORT,title) or re.search(r'tender|procurement|expression of interest|consultancy|deadline|bid',full,re.I)): continue
        r=record(org,region,page,title,full,urljoin(page,a['href']),deadline=labelled(full,CLOSE),prebid=labelled(full,r'pre.bid meeting(?: date)?'))
        if r: rows.append(r)
    # Avoid duplicates from overlapping selectors.
    unique={}
    for r in rows:
        k=r['Tender Title'].casefold()
        if k not in unique or (r['Tender ID'] and not unique[k]['Tender ID']): unique[k]=r
    nxt=soup.select_one('a[rel="next"], .pager-next a, .pager__item--next a, a.next.page-numbers, li.next a')
    return list(unique.values()), urljoin(page,nxt['href']) if nxt and nxt.get('href') else ''

async def fetch(client,url):
    for attempt in range(3):
        try:
            r=await client.get(url)
            if r.status_code in (429,502,503,504) and attempt<2:
                await asyncio.sleep(min(15,int(r.headers.get('Retry-After','2'))) if r.headers.get('Retry-After','2').isdigit() else 3); continue
            r.raise_for_status(); return r.text,str(r.url)
        except (httpx.TimeoutException,httpx.TransportError):
            if attempt==2: raise
            await asyncio.sleep(2**attempt)

async def browser_html(url):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True)
        try:
            page=await browser.new_page(); response=await page.goto(url,wait_until='domcontentloaded',timeout=35000)
            if response and response.status>=400: raise RuntimeError(f'Browser HTTP {response.status}')
            try: await page.wait_for_selector('table td, .views-row, article, .notice-item',timeout=12000)
            except Exception: pass
            return await page.content(),page.url
        finally: await browser.close()

def blocked(html):
    s=BeautifulSoup(html,'html.parser'); title=txt(s.title).lower()
    return bool(re.search(r'access denied|just a moment|verify you are human|request blocked|attention required',title))

async def scan(client,source,sem):
    org,region,url=source; found=[]; seen=set(); error=''; method='http'; pages=0; status='no candidates / parser review'
    async with sem:
        try:
            while url and url not in seen and pages<int(os.getenv('MAX_PAGES','5')):
                seen.add(url); html,actual=await fetch(client,url)
                if blocked(html): raise RuntimeError('Access challenge; manual review required')
                rows,nxt=extract(html,org,region,actual)
                if not rows and pages==0 and os.getenv('USE_BROWSER','1')=='1':
                    method='http + browser'; html,actual=await browser_html(url)
                    if blocked(html): raise RuntimeError('Access challenge; manual review required')
                    rows,nxt=extract(html,org,region,actual)
                slug=re.sub(r'[^a-z0-9]+','_',org.lower()).strip('_')
                (OUT/f'debug_{slug}_{pages+1}.html').write_text(html,encoding='utf-8')
                found.extend(rows); pages+=1
                url=nxt if nxt and urlsplit(nxt).netloc==urlsplit(actual).netloc else ''
                if not rows: break
                await asyncio.sleep(0.7)
            status='parsed' if found else 'no candidates / parser review'
            if url and pages>=int(os.getenv('MAX_PAGES','5')): status='parsed / page limit reached'
        except Exception as exc:
            status='partial / error' if found else 'error / manual review'; error=f'{type(exc).__name__}: {exc}'[:500]
    print(f'[{org}] {status}; {len(found)} candidates; {error}',flush=True)
    return found,{'Portal':org,'URL':source[2],'Status':status,'Method':method,'Pages':pages,'Candidates':len(found),'Relevant':sum(r['Decision']=='consultancy' for r in found),'Error':error}

def sync(rows):
    if not os.getenv('GCP_CREDENTIALS'): return 'Not configured'
    import gspread
    from google.oauth2.service_account import Credentials
    creds=Credentials.from_service_account_info(json.loads(os.environ['GCP_CREDENTIALS']),scopes=['https://www.googleapis.com/auth/spreadsheets','https://www.googleapis.com/auth/drive'])
    gc=gspread.authorize(creds); book=gc.open_by_key(os.environ['SHEET_ID']) if os.getenv('SHEET_ID') else gc.open('Tender Tracker')
    name=os.getenv('WORKSHEET_NAME','Africa')
    try: sh=book.worksheet(name)
    except gspread.WorksheetNotFound: sh=book.add_worksheet(title=name,rows=1000,cols=20)
    old=sh.get_all_values(); existing={}
    if old and old[0][:10]!=HEADERS: raise ValueError('Existing sheet headings differ; no changes made')
    if not old: sh.append_row(HEADERS,value_input_option='RAW')
    for i,row in enumerate(old[1:],2):
        if len(row)>=10: existing[(row[2],row[3] or clean(row[4]).casefold())]= (i,row)
    updates=[]; additions=[]
    for r in rows:
        k=(r[HEADERS[2]],r[HEADERS[3]] or r[HEADERS[4]].casefold()); values=[r[h] for h in HEADERS]
        if k in existing:
            i,prev=existing[k]; values[0]=prev[0] or values[0]; updates.append({'range':f'A{i}:J{i}','values':[values]})
        else: additions.append(values)
    if updates: sh.batch_update(updates,value_input_option='RAW')
    if additions: sh.append_rows(additions,value_input_option='RAW')
    return f'{len(additions)} appended; {len(updates)} updated'

def excel_safe(value):
    if not isinstance(value, str):
        return value
    value = ILLEGAL_CHARACTERS_RE.sub('', value)
    # Neutralize spreadsheet formula injection from untrusted notice text.
    if value.lstrip().startswith(('=', '+', '-', '@')):
        value = "'" + value
    return value[:32767]

def frame(rows,cols):
    return pd.DataFrame([{k:excel_safe(v) for k,v in r.items()} for r in rows],columns=cols)

async def main():
    print('Africa Tender Tracker V2.1 — Excel character fix', flush=True)
    OUT.mkdir(exist_ok=True); sem=asyncio.Semaphore(3)
    async with httpx.AsyncClient(follow_redirects=True,timeout=30,headers={'User-Agent':'TenderTracker/2.0 (public procurement research)','Accept':'text/html,application/xhtml+xml'}) as client:
        results=await asyncio.gather(*(scan(client,s,sem) for s in SOURCES))
    all_rows=list({r['Internal Key']:r for rows,_ in results for r in rows}.values()); statuses=[s for _,s in results]
    active=[r for r in all_rows if r['Decision']=='consultancy' and r['Deadline Status'] in ('future','due today')]
    review=[r for r in all_rows if r['Decision'] in ('consultancy','transport-review') and r['Deadline Status']!='expired' and r not in active]
    statuses.append({'Portal':'Google Sheets','Status':'Pending'})
    cols=HEADERS+EXTRA
    frame(active,HEADERS).to_csv(OUT/'active_tenders.csv',index=False,encoding='utf-8-sig')
    with pd.ExcelWriter(OUT/'tender_report.xlsx',engine='openpyxl') as writer:
        for name,rows,fields in [('Active Consultancy',active,cols),('Review Required',review,cols),('All Candidates',all_rows,cols),('Portal Status',statuses,['Portal','URL','Status','Method','Pages','Candidates','Relevant','Error'])]:
            frame(rows,fields).to_excel(writer,sheet_name=name,index=False)
            ws=writer.sheets[name]; ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width=min(65,max(15,len(str(col[0].value))+3))
    try: outcome=sync(active)
    except Exception as e: outcome=f'Error: {type(e).__name__}: {e}'[:500]
    statuses[-1]['Status']=outcome
    with pd.ExcelWriter(OUT/'tender_report.xlsx',engine='openpyxl',mode='a',if_sheet_exists='replace') as writer:
        frame(statuses,['Portal','URL','Status','Method','Pages','Candidates','Relevant','Error']).to_excel(writer,sheet_name='Portal Status',index=False)
        ws=writer.sheets['Portal Status']; ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width=min(65,max(15,len(str(col[0].value))+3))
    print(f'Active={len(active)}, review={len(review)}, candidates={len(all_rows)}; Sheets: {outcome}')
    if not any(s['Candidates'] for _,s in results): raise SystemExit('No portal candidates parsed; inspect diagnostic artifact.')
    if outcome.startswith('Error:'): raise SystemExit('Google Sheets sync failed; local report saved.')

if __name__=='__main__': asyncio.run(main())
