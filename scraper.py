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

def frame(rows,cols):
    # Neutralize spreadsheet formula injection from untrusted notice text.
    return pd.DataFrame([{k:("'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v) for k,v in r.items()} for r in rows],columns=cols)

async def main():
    OUT.mkdir(exist_ok=True); sem=asyncio.Semaphore(3)
    async with httpx.AsyncClient(follow_redirects=True,timeout=30,headers={'User-Agent':'TenderTracker/2.0 (public procurement research)','Accept':'text/html,application/xhtml+xml'}) as client:
        results=await asyncio.gather(*(scan(client,s,sem) for s in SOURCES))
    all_rows=list({r['Internal Key']:r for rows,_ in results for r in rows}.values()); statuses=[s for _,s in results]
    active=[r for r in all_rows if r['Decision']=='consultancy' and r['Deadline Status'] in ('future','due today')]
    review=[r for r in all_rows if r['Decision'] in ('consultancy','transport-review') and r['Deadline Status']!='expired' and r not in active]
    try: outcome=sync(active)
    except Exception as e: outcome=f'Error: {type(e).__name__}: {e}'[:500]
    statuses.append({'Portal':'Google Sheets','Status':outcome})
    cols=HEADERS+EXTRA
    frame(active,HEADERS).to_csv(OUT/'active_tenders.csv',index=False,encoding='utf-8-sig')
    with pd.ExcelWriter(OUT/'tender_report.xlsx',engine='openpyxl') as writer:
        for name,rows,fields in [('Active Consultancy',active,cols),('Review Required',review,cols),('All Candidates',all_rows,cols),('Portal Status',statuses,['Portal','URL','Status','Method','Pages','Candidates','Relevant','Error'])]:
            frame(rows,fields).to_excel(writer,sheet_name=name,index=False)
            ws=writer.sheets[name]; ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width=min(65,max(15,len(str(col[0].value))+3))
    print(f'Active={len(active)}, review={len(review)}, candidates={len(all_rows)}; Sheets: {outcome}')
    if not any(s['Candidates'] for _,s in results): raise SystemExit('No portal candidates parsed; inspect diagnostic artifact.')
    if outcome.startswith('Error:'): raise SystemExit('Google Sheets sync failed; local report saved.')

if __name__=='__main__': asyncio.run(main())
