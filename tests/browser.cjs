const {chromium}=require('playwright'),fs=require('fs'),child=require('child_process'),path=require('path'),assert=require('assert')
// 可选浏览器回归。仅在 macOS / Linux 运行，需 Chrome、Node.js 与 playwright。
// 只在全新临时工作区使用虚构样例，拒绝浏览器的站外请求，不读入在线服务密钥。
const os=require("os")
const inCourse = require.main !== module
const root=path.resolve(__dirname,inCourse?"../..":"..")
const entry=inCourse?['run.py','daily']:['run.py']
const dt=fs.mkdtempSync(path.join(os.tmpdir(),'eventscope-daily-'))
let server,browser,page,phase='init',errors=[],prompts=0
const log=(s)=>{phase=s;console.log(s)}
let entryLink
async function start(){
 const url=await new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(new Error('本机服务启动超时')),25000)
  server=child.spawn(process.env.ES_TEST_PYTHON||'python3',['-B','-S','-X','utf8',...entry,'--no-browser','--data-dir',dt],
     {detached:true,cwd:root,env:{PATH:process.env.PATH,HOME:dt,TMPDIR:dt}})
  let response=''
  server.on('error',err=>{clearTimeout(timer);reject(err)})
  server.on('exit',()=>{clearTimeout(timer);reject(new Error('本机服务提前退出'))})
  server.stdout.on('data',d=>{
    response+=d
    const m=response.match(/http:\/\/127\.0\.0\.1:\d+\/#session=[A-Za-z0-9_-]+/)
    if(m){clearTimeout(timer);resolve(m[0])}
  })
 })
 page=await browser.newPage({viewport:{width:1440,height:950}})
 page.setDefaultTimeout(10000)
 page.on('pageerror',e=>errors.push(e.name))
 page.on('dialog',d=>{if(d.message().startsWith('推进后'))return d.accept();prompts++;return d.dismiss()})
 const origin=new URL(url).origin
 await page.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort())
 entryLink=url
 await page.goto(url)
 const noToken=await page.evaluate(async()=> (await fetch('/state',{headers:{'X-EventScope':'desk'}})).status)
 assert.equal(noToken,403)
}
const loc=s=>page.locator(s), btn=name=>page.getByRole("button",{name,exact:true}).first(),click=name=>btn(name).click(),wait=s=>loc(s).first().waitFor(),nav=p=>loc('.es-nav [data-page="'+p+'"]').click()
const idle=()=>page.waitForFunction(()=>document.querySelector('#main:not([aria-busy=true]) #id-status'),null,{timeout:40000})
const get=path=>page.evaluate(async path=>(await fetch(path,{headers:{'X-EventScope':'desk','X-Session':sessionStorage.getItem('local-session')}})).json(),path)

const checkWidth=async()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1))
const added=async()=>{await page.waitForFunction(()=>document.querySelectorAll(".companies .id-item").length===2 && document.body.innerText.includes('立即检查'),null,{timeout:45000});await idle()}
async function stop(){
 if(page)await page.close()
 let done=new Promise(r=>server.on('exit',r))
 process.kill(-server.pid,"SIGINT");await done
}
async function monitor(symbols){
 await nav("monitor"); await wait("#monitor-add");await idle()
 await loc('#monitor-add input').fill(symbols);await click("添加公司");await added()
 const m=await get('/api/monitor')
 console.log('companies',m.companies.length,'rows',m.total,'status',m.status,'errors',m.errors.length)
 assert(m.total>0&&!m.errors.length)
}

// 用两个真实页面共享同一临时工作区。旧页写入失败后仍可复制原来的草稿。
async function openSecondTab(){
 const tab=await browser.newPage({viewport:{width:1440,height:950}})
 tab.setDefaultTimeout(10000)
 tab.on('dialog',d=>d.message().startsWith('推进后')?d.accept():d.dismiss())
 tab.on('pageerror',e=>errors.push(e.name))
 await tab.route('**/*',r=>new URL(r.request().url()).origin===new URL(entryLink).origin?r.continue():r.abort())
 await tab.goto(entryLink)
 await tab.locator('.id-issue').first().waitFor()
 await tab.locator('.es-nav [data-page=report]').click()
 await tab.locator('.id-grid > div .id-row').first().click()
 await tab.locator('#note-text').waitFor()
 return tab
}

// Populate only this suite's temporary offline database. The UI uses the real
// monitor API so a current-page filter cannot pass this test.
async function checkPaging(){
 const seed=String.raw`
import json, sqlite3, sys
from pathlib import Path
p=Path(sys.argv[1])/'monitor-history.sqlite3'
assert p.is_file()
db=sqlite3.connect(p)
with db:
    ident=db.execute("SELECT id FROM company ORDER BY id LIMIT 1").fetchone()[0]
    db.execute("DELETE FROM filing")
    for i in range(1,502):
        acc=f'0009900002-25-{i:06}'
        row=dict(accession=acc,form='8-K' if i==1 else '4',item_codes=['1.03'] if i==1 else [],
                 filing_date='2025-03-03',ticker="DEMO",issuer_name="Sample issuer")
        db.execute("INSERT INTO filing VALUES(?,?,?,?,?)",(ident,acc,1741020000+i,row["filing_date"],json.dumps(row)))
db.close()
`
 child.execFileSync(process.env.ES_TEST_PYTHON||'python3',['-B','-S','-X','utf8','-c',seed,dt],
    {cwd:root,env:{HOME:dt,TMPDIR:dt,PATH:process.env.PATH}})
 await nav('monitor');await wait('#monitor-pages');await idle()
 assert.equal(await loc('.id-issue').count(),50)
 assert((await loc('#monitor-pages').innerText()).includes('1 / 11'))
 await click('下一页'); await idle()
 assert((await loc('#monitor-pages').innerText()).includes('2 / 11'))
 await click('上一页'); await idle()
 await click('破产线索');await idle()
 assert.equal(await loc('.id-issue').count(),1)
 assert((await loc('.id-issue').first().innerText()).includes('0009900002-25-000001'))
 await click('全部');await idle()
 assert.equal(await loc('.id-issue').count(),50)
 assert.equal((await get('/state')).calls,0)
 await page.setViewportSize({width:390,height:844});await checkWidth()
 await page.setViewportSize({width:1440,height:950})
 log('501 份虚构申报、跨页标签筛选、翻页和窄屏检查通过')
}

// 只在本机拦截检索响应。事件发现按当前页筛选，与上述公司监控的全目录筛选分开验收。
async function checkDiscoveryLabels(){
 const url=new URL(entryLink).origin+'/api/user-agent/v1'
 const seen=[]
 const route=async r=>{
   const q=r.request().postDataJSON()
   if(q.action!=='search')return r.fallback()
   seen.push([q.page_size,q.cursor||''])
   const next=q.cursor==='sample-2'
   const items=Array.from({length:next?2:25},(_,i)=>({
     accession:'0009900002-25-'+String((next?26:1)+i).padStart(6,'0'),
     ticker:'DEMO',filing_date:'2025-03-03',issuer_name:'Example',form:'8-K',
     labels:i?[]:[next?'破产线索':'表决线索']
   }))
   return r.fulfill({json:{ok:true,screen:'filings',query:q,
     result:{status:'ok',data:{items},next_cursor:next?null:'sample-2'}}})
 }
 await page.route(url,route)
 try{
   await nav('discover');await btn('表决线索').waitFor();await idle()
   assert((await loc('main').innerText()).includes('仅筛选本页公告'))
   assert.equal(await btn('破产线索').count(),0)
   assert.equal(await loc('.id-issue').count(),25)
   await click('表决线索');await idle()
   assert.equal(await loc('.id-issue').count(),1)
   await click('下一页');await btn('破产线索').waitFor();await idle()
   assert.equal(await loc('.id-issue').count(),2)
   assert.equal(await btn('表决线索').count(),0)
   await click('破产线索');await idle()
   assert.equal(await loc('.id-issue').count(),1)
   assert((await loc('.id-issue').innerText()).includes('0009900002-25-000026'))
   assert.deepEqual(seen,[[25,''],[25,'sample-2']])
   assert.equal((await get('/state')).calls,0)
   log('事件发现仅筛选本页模拟申报，翻页后重新列出本页全部申报')
 }finally{await page.unroute(url,route)}
}

// 仅在浏览器里模拟本机服务返回的失败及额度。真实服务始终停留在离线示例。
async function checkUsageAfterFailure(){
 const current=await get('/state'), config=await get('/api/settings')
 const live={source:'sec',mode:'live',has_key:true,limit:3,action_limit:2,revision:'simulated-settings'}
 let calls=0, post=0, questions=[], stale=false, lost=false, processing=false
 const respond=(r,json,status=200)=>r.fulfill({status,json})
 const origin=new URL(entryLink).origin
 await page.route(origin+'/state',r=>respond(r,{...current,...live,calls}))
 await page.route(origin+'/api/settings',r=>{
   assert.equal(r.request().method(),'GET')
   if(lost)return r.abort()
   return respond(r,{...config,...live,calls,processing,revision:stale?'changed':live.revision})
 })
 await page.route(origin+'/api/probe',r=>{
   assert.equal(r.request().headers()['x-eventscope-confirm'],'yes')
   post++;calls++
   return respond(r,{ok:false,message:'模拟认证失败'},400)
 })
 page.removeAllListeners('dialog')
 page.on('dialog',d=>{questions.push(d.message());return questions.length===1?d.accept():d.dismiss()})
 await nav('settings'); await wait('#today-calls');await idle()
 assert.equal(await loc('#today-calls').innerText(),'0 / 3')
 await loc('input[name=limit]').fill('7')
 await click('测试连接'); await idle()
 assert((await loc('#id-status').innerText()).includes('认证失败'))
 assert.equal(await loc('#today-calls').innerText(),'1 / 3')
 assert.equal(await loc('input[name=limit]').inputValue(),'7')
 await click('测试连接');await idle()
 assert(questions[0].includes('已用 0 / 3')&&questions[1].includes('已用 1 / 3'))
 processing=true
 await click('测试连接');await idle()
 assert((await loc('#id-status').innerText()).includes('正在处理'));assert.equal(questions.length,2)
 processing=false
 calls=2
 await click('测试连接');await idle()
 assert(questions[2].includes('已用 2 / 3'))
 calls=3
 await click('测试连接');await idle()
 assert((await loc('#id-status').innerText()).includes('上限'))
 lost=true
 await click('测试连接');await idle()
 assert((await loc('#today-calls').innerText()).includes('待同步'))
 lost=false;stale=true
 await click('测试连接');await idle()
 assert((await loc('#id-status').innerText()).includes('刷新'))
 assert.equal(questions.length,3);assert.equal(post,1)
 log('模拟连接失败、用量同步、保留输入、取消重试、跨页额度、失联与过期配置通过')
}

;(async()=>{
 browser=await chromium.launch({channel:'chrome',headless:true,chromiumSandbox:true,args:['--disable-background-networking','--no-first-run']})
 await start()
 log('home')
 await wait(".id-issue");await idle();await checkWidth();
 await page.setViewportSize({width:390,height:844});await page.waitForTimeout(350);await checkWidth()
 await page.setViewportSize({width:1440,height:950})
 log('offline monitor')
 await monitor('ALTO,BIRK')
 await loc("#frequency").selectOption("15");await click("应用");await idle();assert.equal((await get("/api/monitor")).minutes,15)
 log('search')
 await loc('#global-search input').fill('ALTO'); await loc('#global-search input').press("Enter");await wait(".id-issue");await idle()
 await loc('.id-issue').filter({hasText:'ALTO'}).first().getByRole('button',{name:'查看公告'}).click()
 log('read and research')
 await btn('发起研究').waitFor();await idle();await click('发起研究')
 await btn('加入跟踪').waitFor();await idle();assert((await loc('body').innerText()).includes('签约，尚未交割')); const other=await openSecondTab()
 await other.locator('#note-text').fill('尚未提交的第二份草稿')
 await loc('#note-text').fill('主页面保存的结论');await click('保存结论');await idle()
 await other.getByRole('button',{name:'保存结论',exact:true}).click()
 await other.locator('#id-status').filter({hasText:'未保存'}).waitFor()
 assert.equal(await other.locator('#note-text').inputValue(),'尚未提交的第二份草稿')
 await page.reload();await wait('#note-text');await idle()
 assert.equal(await loc('#note-text').inputValue(),'主页面保存的结论')
 await click("加入跟踪")
 log('track')
 await btn('检查更新').waitFor();await idle();await click('下一披露日');await idle()
 const advanced=(await get('/state')).as_of
 await other.getByRole('button',{name:'下一披露日',exact:true}).click()
 await other.locator('#id-status').filter({hasText:'未推进'}).waitFor()
 assert.equal((await get('/state')).as_of,advanced)
 await other.close()
 log('两页同时操作不覆盖结论、不重复推进日期')
 await click('检查更新');await idle()
 if(!await btn('核对关联').count()){await loc('main .id-row').filter({hasText:/跟踪中/}).first().click();await idle()}
 log('follow-up')
 await click('核对关联');await click('确认关联并研究')
 await page.waitForFunction(async()=>{
   const head={'X-EventScope':'desk','X-Session':sessionStorage.getItem('local-session')}
   const state=await (await fetch('/state',{headers:head})).json()
   return state.records?.length===2
 })
 await idle()
 let state=await get('/state')
 console.log('reports:',state.records.length,'tracking:',state.tracking.length,'calls:',state.calls);assert.equal(state.records.length,2);assert.equal(state.calls,0)
 await nav('review');await idle();await checkWidth()
 await stop()
 page=null
 await start()
 await idle()
 const saved=await get('/state')
 assert.equal(saved.records.length,2);assert.equal(saved.calls,0)
 assert.equal((await get('/api/monitor')).companies.length,2)
 assert.equal((await get('/api/monitor')).minutes,15)
 assert.equal(prompts,0)
 await checkPaging()
 await checkDiscoveryLabels()
 await checkUsageAfterFailure()
 assert.deepEqual(errors,[])
 log('日常工作台离线浏览器检查通过')
})().catch(e=>{
 console.error(phase, e.name, e.message.split('\n')[0].replace(/#session=\S+/g,'[session]'))
 process.exitCode=1
}).finally(async()=>{
 if(server && server.pid && server.exitCode===null && server.signalCode===null)await stop()
 if(browser)await browser.close()
 fs.rmSync(dt,{recursive:true,force:true})
})
