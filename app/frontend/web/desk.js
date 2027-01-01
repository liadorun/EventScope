import { pricing } from './pricing.js'
import { reportBody, filingBody } from './reader.js'

const titles = {home:'工作台',monitor:'公司监控',settings:'设置', discover:'事件发现', report:'研究中心', watch:'我的跟踪', review:'示例行情复盘'}
const billable = new Set(['chat','confirm','research','question','compare','attach','resume','annotate','retry_inquiry'])
const labels = {research:'发起研究',track:'跟踪该事件',preference:'保存关注偏好',feedback:'提交反馈',
  question:'补充研究',watch_question:'持续关注',sync:'核对更新',compare:'核对关联',annotate:'按偏好解读'}
const scopes = {profile:'长期偏好',session:'当前会话',event:'当前事件'}
const operations = {add:'添加',remove:'移除',clear:'清空',undo:'撤回上次变更'}
const date = x => (x || '').slice(0,10)

export async function mountDesk(root, ui, remember) {
  const {esc:e, icon, view:v, drawer, close, toast} = ui
  let monitor, settings, refreshTimer, monitorError='', pageFilter=''
  const $ = s => root.querySelector(s)
  let state, detail, results, working=false, message='', handlers=[], selection={}
  const active = () => root.isConnected && v.mode === 'research'
  const recent = () => [...state.records].reverse()
  const day = () => date(state.as_of)
  const historical = () => state.source === 'history'
  const research = () => state.mode!=='browse' && state.account.research_ready
  const act = (action, values={},options) => request('/api/user-agent/v1',{action,...values},options)
  const open = (page, focusId=null) => ui.go(page,{focusId})
  const row = (label, sub, fn, code='file') => `<button class="id-row" data-job="${bind(fn)}">${icon(code)}
    <span><b>${e(label)}</b><small>${e(sub)}</small></span>${icon('right',16)}</button>`
  const bind = fn => handlers.push(fn)-1
  const button = (label,fn,primary=false,ic='') => `<button type="button" class="btn${primary?' primary':''}"
    data-job="${bind(fn)}">${ic?icon(ic,16):''}${e(label)}</button>`
  const empty = text => `<p class="id-empty">${e(text)}</p>`
  const section = (title, body, right='') => `<section class="panel id-section">
    <header class="es-between"><h2>${e(title)}</h2>${right}</header>${body}</section>`
  const actions = (...items) => `<div class="es-buttons">${items.join('')}</div>`
  const action = (name, params) => async () => show(await act(name,params),name==='research'?params:{})
  const parent = r => r.origin==='supplement'?'补充文件研究':r.parent_id?'个人补查':'主报告'
  const titleOf = r => r.title.replace(/ · \d{4}-\d{2}-\d{2}$/, '')
  const recordRow = r => row(titleOf(r),recordInfo(r),()=>open('report',r.report_id),'book')
  function recordInfo(r) {
    const info=[parent(r),date(r.as_of),r.accession]
    if(r.has_body===false)info.push('未形成完整正文')
    const related=detail?.personal_research?.filter(x=>x.parent_id===r.report_id)
    if(related?.length){
      info.push(related.length+' 条补查')
      if(related.some(x=>x.status==='awaiting_confirmation'))info.push('有补查待确认')
      if(related.some(x=>x.status==='pending'))info.push('有补查待重试')
      if(related.some(x=>x.status==='unavailable'))info.push('有补查待核对')
    }
    return info.join(' · ')
  }
  const eventRow = item => row(item.company || item.name,
    eventInfo(item),()=>open('watch',item.event_id),'bookmark')
  function eventInfo(item) {
    const info=[item.periods+' 期',item.tracking?'跟踪中':'未跟踪',item.candidates+' 条待核对']
    if(item.pending)info.push('研究待继续')
    if(item.source_notices)info.push(item.source_notices+' 条更正通知')
    return info.join(' · ')
  }

  function showCalls(calls) {
    if (!active()) return
    state.calls=calls
    if(settings)settings.calls=calls
    if($('#id-usage'))$('#id-usage').textContent=usage()
    if($('#today-calls'))$('#today-calls').textContent=countLabel(state)
  }
  function countLabel(info) {
    return info.calls==null?'次数待同步，请刷新核对':info.calls+' / '+info.limit
  }
  async function refreshUsage() {
    try {
      const current=await request('/api/settings')
      if(!active() || current.revision!==state.revision ||
         (settings && current.revision!==settings.revision) || current.mode!=='live')
        throw Error('配置已变化，请刷新后重新确认。')
      if(!Number.isSafeInteger(current.calls)||current.calls<0)
        throw Error('调用次数暂不可用，请刷新核对。')
      state.processing=!!current.processing
      showCalls(current.calls)
    } catch (err) {
      showCalls(null)
      throw err
    }
  }

  async function request(path, payload, {requiresModel=true}={}) {
    const headers={'X-Workspace':'research','X-EventScope':'desk','X-Session':sessionStorage.getItem('local-session')||'', 'X-Revision':state?.revision||''}
    if (payload) headers['Content-Type']='application/json'
    if(state?.mode==='browse' && requiresModel && billable.has(payload?.action))
      throw Error('仅查阅模式下无法使用模型。请在设置中启用模型研究并填写密钥。')
    const paid=requiresModel && (path==='/api/probe'||(state?.mode==='live' && billable.has(payload?.action)))
    if (paid) {
      // 同一天的其他窗口也可能已经使用额度。不能用旧配置或过期次数请求确认。
      await refreshUsage()
      if (state.processing) throw Error('另一项操作正在处理，暂不发起新请求。请稍后刷新。')
      if (state.calls>=state.limit) throw Error('已到今日调用上限，未发送请求。')
      const note=['attach','resume'].includes(payload.action)?'新增一期会补查持续关注问题。补录可能重写后续主稿，补查须另行确认。':
        payload.action==='annotate'?'将提交已确认的偏好和当前报告。':''
      const prompt=path==='/api/probe'?`将向 ${destination(settings)} 发送密钥和测试请求，可能产生费用，计入一次调用。`:`本次将向 ${state.destination} 的 ${state.model} 提交所需公告、所选附件和相关问题或研究上下文。可能产生费用。单次操作上限 ${state.action_limit} 次调用，包含重试。`
      if (!confirm(`${prompt}${note}已用 ${state.calls} / ${state.limit} 次，是否继续？`))
        throw Error('已取消此次请求。')
      headers['X-EventScope-Confirm']='yes'
    }
    try {
      return await exchange(path,payload,headers)
    } finally {
      if (paid && active()) {
        // 失败、超时与重试同样占用次数。更新计数时不要清除输入或覆盖原始错误。
        try { await refreshUsage() } catch { showCalls(null) }
      }
    }
  }

  async function exchange(path,payload,headers) {
    let response
    try {
      response=await fetch(path,{method:payload?'POST':'GET',headers,cache:'no-store',
        body:payload?JSON.stringify(payload):undefined})
    } catch {throw Error('本机服务没有响应。请检查启动窗口，并先查看研究记录再决定是否重试。')}
    const out=await response.json()
    if (response.ok && out.screen==='poll' && out.result) return out
    if (!response.ok || out.ok===false || out.result?.status==='error')
      throw Error(out.error?.message || out.error || out.message || out.result?.error?.message || '操作未完成，请检查条件及已保存记录。')
    return out
  }

  async function run(job) {
    if (working || !active()) return
    working=true
    root.setAttribute('aria-busy','true')
    if ($('#id-status')) $('#id-status').textContent='正在处理，请稍候…'
    try {
      await job()
      if (active() && $('#id-status')) $('#id-status').textContent=message
    } catch (err) {
      if (!active()) return
      if (!state || !$('#id-status')) {
        root.innerHTML=`<div class="panel es-empty"><p>${e(err.message)}</p><button class="btn">重新载入工作区</button></div>`
        $('button').onclick=()=>location.reload()
      } else {
        $('#id-status').textContent=err.message
        $('#id-status').scrollIntoView({block:'nearest'})
        toast(err.message)
      }
    } finally {
      working=false
      root.removeAttribute('aria-busy')
    }
  }

  async function syncState() {
    const next = await request('/state')
    if (!active()) return false
    state=next
    const source=document.querySelector('#source')
    source.classList.toggle('online',!historical())
    source.innerHTML=`${historical()?'离线示例':'在线 SEC'}<span class="until"> · ${e(day())} ET</span>${icon('down',14)}`
    if(v.day && v.day!==day() && v.lookup?.end===v.day)v.lookup.end=day()
    v.day=day()
    return true
  }
  function query(params={}) {
    const filter = v.lookup || {}
    const data = historical()
      ? {start_date:'2020-01-01',end_date:day(),page_size:25}
      : {period:'last_3_days',page_size:25}
    if (v.page==='discover' && filter.start && filter.end) {
      delete data.period
      data.start_date=filter.start
      data.end_date=filter.end
    }
    if (filter.company) data.company=filter.company
    if (filter.form) data.forms=[filter.form]
    return {...data,...params}
  }
  async function search(params={}) {
    const q=query(params)
    if(q.ciks)delete q.company
    results=await act('search',q)
    pageFilter=''
    detail=null
    if(active()) render()
  }
  async function show(out, requested={}) {
    if (!active()) return
    const screen=out.screen
    if (screen==='confirm') {
      const p=out.proposal
      const op=operations[p.op]||''
      const label=p.action==='preference'?op+(scopes[p.scope]||'偏好'):
        p.action==='watch_question'?op+'持续关注问题':labels[p.action]||p.action
      const event=p.event_id?(detail?.event?.name||state.tracking.find(x=>x.event_id===p.event_id)?.name):''
      const text=[event,p.text,p.accession,p.research_question,out.inquiry_notice,out.explanation].filter(Boolean).join('\n')
      if(!confirm(`请确认操作 · ${label}\n${text}`)) {
        await act('cancel',{proposal_id:out.proposal_id})
        message='已取消，未保存更改。'
        return
      }
      return show(await act('confirm',{proposal_id:out.proposal_id},{requiresModel:out.requires_model!==false}),p.action==='research'?p:{})
    }
    if (screen==='report') return open('report',out.record.report_id)
    if (screen==='event') {
      if(out.warning)toast(out.warning)
      return open('watch',out.event.event_id)
    }
    if (screen==='filing') { detail=out; render(); window.scrollTo(0,0); return }
    if (screen==='decision') {toast('已保存');return open('report',out.record.report_id)}
    if (screen==='tracking') return open('watch')
    if (screen==='records') return open('report')
    if (screen==='profile') return preferences(out)
    if (screen==='annotation') {
      drawer('按偏好解读',`<section class="es-block"><p>${e(out.text||'请先在「关注偏好」中添加一条偏好。')}</p>
        <p class="muted">个人附注只用于对照当前报告，不改动原文和研究结论。${state.simulated?'离线模式只展示固定回复。':''}</p></section>`)
      return
    }
    if (screen==='watch_list') return watchQuestions(out)
    if (screen==='choose_files') return chooseFiles({...requested,...out})
    if (screen==='choose_event') return chooseEvent(out,requested)
    if (screen==='association') {
      return association(out,selection.event_id)
    }
    if (screen==='filings'||screen==='company') {
      results=out; detail=null; render(); return
    }
    message=out.message || out.warning || (screen==='saved'?(out.changed===false?'内容未变。':'已保存。'):'操作已完成。')
    if(await syncState()) {
      if(detail?.screen==='event')detail=await act('event',{event_id:detail.event.event_id})
      render();toast(message)
    }
  }
  function chooseEvent(out,requested) {
    // Keep the original file selection intact when the user resolves an ambiguous event.
    const {accession,document_ids,auto_documents,include_primary,refresh,research_question,research_focus}={...requested,...out}
    const options={accession,document_ids,auto_documents,include_primary,refresh,research_question,research_focus}
    const pending=out.confirmed===false
    const canSeparate=pending && accession && research()
    const box=drawer('选择关联事件',`<p>${e(out.message||'这份公告已用于多个事件。请选择对应的研究记录。')}</p>
      ${out.items.map((x,i)=>{
        const seed=state.records.find(r=>r.event_id===x.event_id && r.accession===x.start)
        const info=[seed?'起始日 '+date(seed.as_of):x.start,eventInfo(x)].filter(Boolean).join(' · ')
        return `<button class="id-row" data-choice="${i}"><span><b>${e(x.name)}</b><small>${e(info)}</small></span>${icon('right')}</button>`
      }).join('')}
      ${canSeparate?`<section class="es-block"><h3>单独研究这份公告</h3>
         <p class="muted">另建研究记录，保留原事件中的待核对公告。确认关联前，原时间线不会改变。</p>
         <button type="button" class="btn primary" data-separate>单独研究</button></section>`:''}`)
    for(const b of box.querySelectorAll('[data-choice]'))b.onclick=()=>{
      const id=out.items[+b.dataset.choice].event_id
      close()
      if(pending||!accession||!research())return open('watch',id)
      run(action('research',{...options,event_id:id}))
    }
    if(canSeparate)box.querySelector('[data-separate]').onclick=()=>{
      close()
      run(action('research',{...options,separate_event:true}))
    }
  }
  async function advance(payload) {
    if(!confirm('推进后，互动研究的资料时点不能回退。此操作不会自动生成报告，是否继续？')) return
    const lastDay=day()
    await request('/api/clock',{...payload,expected_as_of:state.as_of})
    if(!await syncState())return
    if(v.lookup?.end===lastDay)v.lookup.end=day()
    message='已推进到 '+day()+'。点击「检查更新」可查找新的候选公告。'
    if(v.page==='watch'&&v.focusId) detail=await act('event',{event_id:v.focusId})
    if(v.page==='review') return readPrices()
    if(v.page==='monitor')return updateMonitor({action:'poll'})
    if(['discover','home'].includes(v.page)) return search()
    render()
  }
  async function poll() {
    const report=await act('poll')
    if(!await syncState())return
    const {checked,added,failed,partial,status}=report.result
    message=['ok','partial'].includes(status)?`已检查 ${checked} 个事件，新增 ${added} 条候选公告或更正通知。`:''
    if(report.message)message+=report.message
    else if(status!=='ok')message+=`部分目录未完整取得（${partial} 项不完整，${failed} 项失败）。请稍后重试。`
    if (v.page==='watch'&&v.focusId)detail=await act('event',{event_id:v.focusId})
    render();toast(message)
  }
  function usage(){return state.mode==='live'?'模型调用 '+countLabel(state):'在线模型已关闭'}
  function headline() {
    const mode=historical()?'虚构公告 · 固定模拟回复':state.mode==='live'?'在线研究':'只读查询'
    const sample=historical() && !['settings','monitor'].includes(v.page)
    return `<header class="id-heading"><div><h1>${titles[v.page]}</h1><span class="badge">${mode}</span></div>
      <div>${sample?`<form id="id-clock"><input aria-label="资料截止日期" name="date" type="date" value="${e(day())}" min="${e(day())}" required>
      <button class="btn">推进至所选日期</button></form>${state.can_advance?button('下一披露日',()=>advance({next:true}),false,'right'):''}`:''}
      ${v.page!=='settings'?button('研究助手',assistant,false,'chat'):''}</div></header>
      ${state.processing?'<p class="id-hint" id="pending-work">另一项操作进行中。这里显示上次保存的研究记录，监控目录和调用次数仍可查阅。完成后请刷新。</p>':''}
      <div role="status" id="id-status">${e(message)}</div>`
  }
  function metrics() {
    const counts=[
      ['monitor','监控公司',monitor?.companies.length??'—','bell'],
      ['report','研究记录',state.records.length,'book'],
      ['watch','跟踪事件',state.tracking.length,'bookmark'],
      ['watch','待核对公告',state.tracking.reduce((n,x)=>n+(x.candidates||0),0),'file']]
    return `<div class="panel stats">${counts.map(([page,name,n,code])=>
      `<button data-job="${bind(()=>open(page))}"><i>${icon(code,19)}</i><span>${name}<b>${n}</b></span></button>`).join('')}</div>`
  }
  function clues(f){
    if(!f.labels?.length)return ''
    return `<details class="clues"><summary>${f.labels.map(x=>`<span>${e(x)}</span>`).join('')}</summary>
      <small>${e(f.reasons?.join(' · ')||'请查看原始公告核实。')}</small></details>`
  }
  function browseNotice(){
    if(state.mode!=='browse')return ''
    return `<div class="id-hint"><span>已保存的报告和答复仍可查看。要继续研究、追问或核对关联，请在设置中选择「在线 SEC」和「启用模型研究」，填写 API 密钥后保存。</span>
      ${button('前往设置',()=>open('settings'),false,'sliders')}</div>`
  }
  function indexOnly(f){
    // Market-wide results can lack a document name until the index is fetched.
    return !historical() && (/^(?:FORM\s*)?(?:[345]|144)(?:\/A)?$/i.test(String(f.form||'').trim()) ||
      /\.xml(?:[?#]|$)/i.test(f.primary_document||''))
  }
  function secIndex(f){
    if(historical())return ''
    try{
      const url=new URL(f.index_url)
      if(url.origin==='https://www.sec.gov'&&!url.username&&!url.password&&url.pathname.startsWith('/Archives/'))
        return `<a href="${e(url.href)}" class="btn" target="_blank" rel="noopener noreferrer">SEC 原文${icon('external',15)}</a>`
    }catch{/* Keep the filing number visible when the index URL is missing. */}
    return ''
  }
  function xmlLink(f){
    return secIndex(f)||'<small class="muted">暂无索引链接，请按申报号核对。</small>'
  }
  function issue(f){
    const xml=indexOnly(f)
    const noDetail=!historical() && /^8-K(\/A)?$/i.test(f.form||'') &&
      !f.item_codes?.length && !f.primary_document?.trim() && !f.primary_description?.trim()
    return `<div class="id-issue"><div><b>${e(f.ticker||f.form)}</b><small>${e(f.filing_date)}</small></div>
      <div><b>${e(f.issuer_name||f.display_name||f.primary_document)}</b>
        <small>${e(f.form)}　${e(f.accession)}</small>${clues(f)}
        ${noDetail?'<small>目录缺少事项编号、主件描述及文件名，请打开原文核实。</small>':''}
        ${xml?'<small>XML 申报仅支持在 SEC 查阅，暂不支持生成研究报告。</small>':''}</div>
      ${xml?xmlLink(f):button('查看公告',action('filing',{accession:f.accession}),false,'file')}</div>`
  }
  function list() {
    const lookup=v.lookup||{}
    const today=day()
    const from=historical()?'2020-01-01':new Date(Date.parse(today)-2*86400000).toISOString().slice(0,10)
    const dates=v.page==='discover'?`<div class="id-dates"><span>申报日期</span>
      <input aria-label="申报开始日期" name="start" type="date" value="${e(lookup.start||from)}" max="${today}" required>
      <span>至</span><input aria-label="申报结束日期" name="end" type="date" value="${e(lookup.end||today)}" max="${today}" required></div>`:''
    const form=`<form id="id-search">${dates}<input type="search" name="company" aria-label="公司或股票代码" maxlength="100"
      placeholder="公司、股票代码或 CIK" value="${e(lookup.company)}"><select name="form" aria-label="申报类型">
      ${['','8-K','10-K','10-Q','S-4','DEFA14A','4','4/A'].map(x=>`<option value="${x}" ${x===lookup.form?'selected':''}>${x||'全部表单'}</option>`).join('')}</select>
      <button class="btn primary">${icon('search',16)}检索</button></form>`
    const title=v.page==='home'?'最新公告':'公告检索'
    const welcome=historical()&&v.page==='home'&&!state.records.length?
      `<div class="id-hint"><span>首次使用可以打开 Alto Systems 的虚构公告，按「发起研究」体验完整流程。查阅真实公告只需设置 SEC 联系邮箱。</span>
      ${button('接入 SEC',()=>open('settings'),false,'arrow')}</div>`:'' 
    const refresh=button('刷新',async()=>{
      if(v.page==='home'){
        try{monitor=await request('/api/monitor');monitorError=''}catch(err){monitorError=err.message}
      }
      return search()
    },false,'history')
    if (!results) return section(title,welcome+form+empty('请点击检索读取公告。'),refresh)
    const {result:r,screen,query:q} = results
    const sourceItems=r.data.items||[]
    const labels=v.page==='discover'?[...new Set(sourceItems.flatMap(f=>f.labels||[]))]:[]
    const choose=label=>()=>{pageFilter=label;render()}
    const pills=labels.length?`<div class="es-buttons">${['',...labels].map(label=>
      button(label||'全部线索',choose(label),label===pageFilter)).join('')}</div>
      <small class="muted">仅筛选本页公告。点击线索标签查看匹配原因，具体事项请核对原文。</small>`:''
    const items=pageFilter?sourceItems.filter(f=>f.labels?.includes(pageFilter)):sourceItems
    const preview=v.page==='home' && screen==='filings' && items.length>8
    let html=(preview?items.slice(0,8):items).map(f=>screen==='company'?
      row(f.name,f.ticker+' · '+f.cik,()=>search({ciks:[f.cik]})):
      issue(f)).join('')
    if(preview) html+=actions(button('前往事件发现',()=>ui.go('discover',{lookup:v.lookup}),false,'right'))
    if(!items.length)html=empty('当前时点与筛选条件下没有可用结果。可尝试清空公司名称或调整日期。')
    const next=screen==='company'?results.next_company_cursor:r.next_cursor
    if(next&&!preview)html+=actions(button('下一页',()=>search({...q,[screen==='company'?'company_cursor':'cursor']:next})))
    const note=screen==='company'?'请选择对应公司':historical()?'已披露的本地样本':'SEC 申报目录'
    return section(title,welcome+form+pills+`<p class="muted id-meta">${note} · ${preview?'最近 8 条':'本页 '+items.length+' 条'}</p>`+html+
      (r.status==='partial'?empty((r.warnings||[]).join(' ' )||'目录仅部分可用'): ''),refresh)
  }
  function filing() {
    const data=detail.result.data, f=data.filing
    selection={accession:f.accession}
    const back=button('返回目录',()=>{detail=null;render();window.scrollTo(0,0)},false,'left')
    const issuer=f.cik||f.ticker||f.ciks?.[0]
    const sourceLink=secIndex(f)
    const follow=issuer?button('监控公司',async()=>{
      const data=await request('/api/monitor',{action:'add',symbols:issuer})
      monitor=data
      toast(data.message||'已更新监控公司。')
    },false,'bell'):''
    const readable=(data.documents||[]).filter(d=>d.availability!=='unavailable' &&
      /\.(?:html?|txt)$/i.test(d.filename) && d.filename!==f.accession+'.txt')
    const activeId=data.contents?.[0]?.document_id
    const isExhibit=activeId && activeId!==f.accession+'/'+f.primary_document
    const other=readable.filter(d=>d.document_id!==activeId)
    const files=other.length&&!indexOnly(f)?`<div class="es-buttons free-files">
       <small class="muted">切换原件 · 不调用模型</small>
       ${other.map(d=>button((d.doc_type||'附件')+' · '+d.filename,
         action('filing',{accession:f.accession,document_ids:[d.document_id]}))).join('')}</div>`:''
    const start=button(isExhibit?'仅研究当前附件':'发起研究',
      action('research',{accession:f.accession,...(isExhibit?{document_ids:[activeId],include_primary:false}:{auto_documents:true})}),true,'branch')
    const select=research()&&!indexOnly(f)&&readable.length
      ?button('选择研究文件',()=>chooseFiles({...data,documents:readable,accession:f.accession})):''
    return section(f.issuer_name||f.ticker,`<div class="id-byline">${e(f.form)}　${e(f.filing_date)}　${e(f.accession)}</div>`+
      actions(back,research()&&!indexOnly(f)&&data.contents?.length?start:'',select,follow,sourceLink)+
      (indexOnly(f)?empty('XML 申报暂不支持生成研究报告，请按申报号在 SEC 查阅。'):browseNotice()+files+filingBody(detail,e)))
  }
  function sourceButton({id,index}) {
    // Follow the version pinned to this report, never a newly fetched filing.
    const record=detail.materials?.[id]?.report_id
    const label=(id===detail.record.accession?'本期':id)+' · 第 '+index+' 段'
    if(!record)return `<span class="muted">${e(label)}</span>`
    return `<button class="link" data-job="${bind(async()=>{
      const source=record===detail.record.report_id?detail:await act('report',{report_id:record})
      if(!active())return
      const part=source.source_map?.[index]
      const raw=source.document?.passages?.[index]
      drawer('公告原文 · 第 '+index+' 段',`<section class="es-block"><p class="muted">${e(id)}　${e(date(source.record.as_of))} ET</p>
        ${part?`<p>${e(part.filename)} · 原件第 ${e(part.index)} 段</p>`:''}
        <p lang="en">${e(raw||'此版本未提供这一段，请核对申报编号和段号。')}</p></section>`)
    })}">${e(label)}</button>`
  }
  async function retryInquiry(item){
    const out=await act('retry_inquiry',{report_id:item.parent_id,inquiry_id:item.inquiry_id})
    if(!active())return
    if(out.screen!=='report'||out.record.report_id!==detail?.record?.report_id)return show(out)
    if(!await syncState())return
    detail=out
    const updated=out.personal_research?.find(x=>x.inquiry_id===item.inquiry_id)
    message=updated?.status==='saved'?'补查已完成，答复已保存在原稿下方。':updated?.message||'请核对下方的补查状态。'
    render()
    $('.id-follow')?.scrollIntoView({block:'nearest'})
    toast(message)
  }
  function editionNotice() {
    if(detail.historical_edition)return alertEdition('历史版本。此处的补查只依据当时的材料，请从跟踪时间线查看当前版本。')
    const earlier=detail.previous_editions||[]
    if(!earlier.length)return ''
    return alertEdition('本期已按调整后的材料重新研究。旧版补查仅适用于当时的材料，未转作本期答复。')+
      actions(...earlier.map((x,i)=>button('查看旧稿及补查 · '+(i+1)+'（'+x.materials_count+' 份申报）',
        ()=>open('report',x.report_id),false,'book')))
  }
  const alertEdition = text => `<p class="id-warning">${e(text)}</p>`
  function followUps(items=[]) {
    if(!items.length)return ''
    const types={direct:'本期追问',initial:'发起研究时提问',watch:'持续关注'}
    return `<section class="id-follow"><h3>本期补查 · ${items.length} 条</h3>${items.map(x=>{
      const pending=x.status==='pending'
      const deferred=x.status==='awaiting_confirmation'
      const view=x.report_id?button(pending?'查看未完成稿':'查看补查稿',()=>open('report',x.report_id),false,'book'):''
      const retry=research()&&(pending||deferred)&&x.inquiry_id?
        button(deferred?'按本期材料补查':'重试补查',()=>retryInquiry(x)):''
      return `<article class="id-candidate"><b>${e(types[x.origin]||'个人补查')} · ${deferred?'待确认':pending?'待处理':x.status==='saved'?'已保存':'待核对'}</b>
        <p class="id-body">${e(x.text)}</p>${x.message?`<p class="id-warning">${e(x.message)}</p>`:''}
        ${!pending&&x.answer?`<details><summary>展开补查答复</summary><p class="id-body">${e(x.answer)}</p></details>`:''}
        ${actions(view,retry)}</article>`
    }).join('')}</section>`
  }
  function report() {
    const r=detail.record, event=detail.event, id=r.report_id
    selection={report_id:id,event_id:event.event_id,accession:r.accession}
    const track={event_id:event.event_id,from_start:true}
    // A first subscription may start from a supplement. Resuming keeps the saved timeline.
    const canStart=r.has_body && r.accession===event.start && ['single','supplement'].includes(r.origin) &&
      detail.report.delivery?.status!=='partial' && detail.visible_sources?.length===1
    if(event.started===false && !event.tracking && canStart)track.report_id=id
    const controls=actions(button('全部报告',()=>open('report'),false,'left'),
      event.tracking?button('查看跟踪',()=>open('watch',event.event_id),true,'bookmarkCheck'):
      r.origin==='question'||(!event.started&&!canStart)?'':button(event.started?'恢复跟踪':'加入跟踪',action('track',track),true,'bookmarkPlus'),
      r.parent_id?button('查看原报告',()=>open('report',r.parent_id)):'',
      research()?button('按偏好解读',action('annotate',{report_id:id})):'',
      event.tracking&&research()?button('持续关注问题',action('watch_list',{event_id:event.event_id})):'')
    return section(titleOf(r),controls+browseNotice()+editionNotice()+reportBody(detail,e,sourceButton)+followUps(detail.personal_research)+
      (research()&&r.origin!=='question'?`<form id="id-question" class="id-text"><label for="ask-text">向本期报告追问</label>
       <textarea id="ask-text" name="text" rows="2" maxlength="500" required placeholder="补查仅使用本期及此前的可见资料"></textarea>
       <button class="btn primary">提交追问</button></form>`:'')+
      `<form id="id-notes" class="id-text"><label for="note-text">个人结论</label>
      <textarea id="note-text" name="text" data-revision="${e(r.conclusion_revision)}" maxlength="2000" rows="2">${e(r.conclusion)}</textarea>
      <button class="btn">保存结论</button></form>`)
  }
  async function compare(eventId, accession, files) {
    const out=await act('compare',{event_id:eventId,accessions:[accession],files,auto_documents:!files,bind_confirmation:true})
    if(!active())return
    return association(out,eventId,accession)
  }
  function association(out,eventId,accession){
    const choice=out.file_choices?.find(x=>!accession||x.accession===accession)
    if(choice)return chooseFiles({...choice,event_id:eventId,action:'compare'})
    const advice=out.items?.find(x=>!accession||x.accession===accession)
    if(!advice)throw Error(out.warnings?.join(' ')||'缺少关联判定，请先核对材料。')
    confirmLink(eventId,advice)
  }
  function confirmLink(eventId,advice) {
    const {accession,comparison_id}=advice
    if(!comparison_id)throw Error('候选公告已变化，请刷新后重新核对关联。')
    const relation={related:'有关联',unrelated:'无关联',uncertain:'不确定'}
    const box=drawer('核对关联',`<section class="es-block"><h3>${e(relation[advice.relation]||advice.relation)}</h3>
       <p>${e(advice.reason)}</p>
       <h3>起始公告</h3><p>${e(advice.seed_source?.accession)}</p>${advice.seed_evidence?`<p>${e(advice.seed_evidence)}</p>`:''}
       <h3>候选公告</h3><p>${e(accession)}</p>${advice.candidate_evidence?`<p>${e(advice.candidate_evidence)}</p>`:''}
       <p>${e((advice.selected_document_ids||[]).join('\n'))}</p>
       ${advice.caveat?`<p class="id-warning">${e(advice.caveat)}</p>`:''}
       ${(advice.missing_documents||[]).map(x=>`<p class="id-warning">未读到原件 · ${e(x)}</p>`).join('')}
       <p class="muted">${e((advice.warnings||[]).join(' '))}</p><p class="muted">请核对原文。只有确认后，这份公告才会纳入跟踪时间线。</p>
       <div class="es-buttons"><button class="btn primary">确认关联并研究</button><button class="btn">暂不处理</button></div></section>`)
    box.querySelector('.primary').onclick=()=>{close();run(action('attach',{event_id:eventId,accessions:[accession],expected_comparison:comparison_id}))}
    box.querySelector('.btn:last-child').onclick=close
  }
  function timeline() {
    const event=detail.event, id=event.event_id
    selection={event_id:id}
    const controls=actions(button('全部跟踪',()=>open('watch'),false,'left'),
      event.tracking?button('检查更新',poll,true,'history'):button('恢复跟踪',action('track',{event_id:id,from_start:true}),true),
      event.tracking&&research()?button('持续关注问题',action('watch_list',{event_id:id})):'',
      event.tracking?button('停止跟踪',async()=>{
        if(confirm('停止跟踪后将保留已有报告和个人结论，是否继续？'))
          await show(await act('decision',{report_id:event.latest_report_id,decision:'stop'}))
      }):'')
    function separate(f){
      const saved=state.records.find(r=>r.origin==='single'&&r.event_id!==id&&r.accession===f.accession)
      if(saved)return button('查看单独研究',()=>open('report',saved.report_id))
      if(!research()||indexOnly(f))return ''
      return button('单独研究',action('research',{accession:f.accession,auto_documents:true,separate_event:true}))
    }
    const candidates=detail.candidates.map(f=>`<article class="id-candidate">
      <b>${e(f.filing_date)}　${e(f.form)}</b><small>${e(f.accession)}</small>
      ${f.directory_missing_since?'<p class="id-warning">最近一次完整目录未列出这份申报。请再次检查更新或排除候选，暂不能据此认定申报已撤回。</p>':''}
      ${actions(f.directory_missing_since?'':actions(
        indexOnly(f)?xmlLink(f):button('查看原文',async()=>{const filing=await act('filing',{accession:f.accession})
          if(active())drawer('候选公告',filingBody(filing,e))}),
        research()&&!indexOnly(f)?button('核对关联',()=>compare(id,f.accession),true):'',separate(f)),
        button('排除',async()=>{if(confirm('确认排除此公告？'))await action('dismiss',{event_id:id,accessions:[f.accession]})()}))}</article>`).join('')
    const warning=detail.warning?`<p class="id-warning">${e(detail.warning)}</p>`:''
    const resume=event.pending?`<p class="muted">待完成申报　${e(detail.incomplete.join('、'))}</p>`+
      actions(event.tracking&&research()?button('继续未完成研究',action('resume',{event_id:id}),true):'',
       button('取消未完成批次',async()=>{
         if(confirm('取消剩余任务？已保存的研究记录会保留，当前时间线保持不变。'))
           await action('cancel_batch',{event_id:id})()
       })):''
    const updates=detail.updates
    const gap=updates && (!['empty','ok'].includes(updates.status)||updates.coverage?.gaps?.length)
      ?`<div class="id-warning">${e(updates.status==='error'?'目录检查失败':'目录覆盖不完整')}。
        ${e(updates.error?.message || updates.warnings?.join(' ') || '请稍后重试。')} 已保存的记录仍可查看。</div>`:''
    const absent=updates?.coverage?.unlisted_reports||[]
    const historyWarning=absent.length?`<p class="id-warning">最近一次完整目录未列出 ${e(absent.join('、'))}。已保存的研究仍采用当时的原件，不能据此认定申报已撤回。</p>`:''
    const notices=(detail.source_notices||[]).map(n=>`<p class="id-warning">更正通知 · ${e(n.accession)}　${e(date(n.observed_at))} ET。请核对新版原件，旧报告沿用原先材料。</p>`).join('')
    const waiting=(detail.personal_research||[]).filter(x=>x.status==='awaiting_confirmation').length
    const revised=detail.timeline.some(r=>['backfill','revised_context'].includes(r.origin))
    const change=revised?alertEdition('时间线已按披露日期重新整理。旧版答复留在原稿，可从对应的新版报告查看。'+
      (waiting?'还有 '+waiting+' 条补查待确认，请打开相应报告后按需发起。':'')):''
    const watches=detail.watch_questions||[]
    const watch=watches.length?`<h3>持续关注 · ${watches.length} 项</h3>${watches.map(x=>`<p>${e(x.text)}</p>`).join('')}`:''
    return section(event.name,controls+browseNotice()+warning+resume+gap+historyWarning+notices+change+watch+`<h3>待核对公告 · ${detail.candidates.length}</h3>`+
      (candidates||empty('暂无待核对公告。日期推进后可检查更新。'))+
      `<h3>事件时间线 · ${detail.timeline.length} 期</h3>`+detail.timeline.map(recordRow).join(''))
  }
  function sidebar() {
    const saved=recent().slice(0,4).map(recordRow).join('')||empty('打开公告并发起研究后，报告将保存在这里。')
    const follow=state.tracking.map(eventRow).join('')||empty('可从报告页加入跟踪，再按披露日检查新公告。')
    const news=monitor?.items?.slice(0,3)||[]
    const feed=v.page==='home'?section('监控动态',
      news.map(f=>indexOnly(f)?issue(f):row(f.issuer_name||f.ticker,[f.form,f.filing_date,...(f.labels||[])].join(' · '),
        action('filing',{accession:f.accession}))).join('')||empty(monitorError||(!monitor?.companies.length?'添加关注公司，集中查看新申报。':'暂无新申报。')),
      button('管理',()=>open('monitor'))):''
    return `<aside>${feed}${v.page==='watch'?'':section('我的跟踪',follow,state.tracking.length?button('检查更新',poll):'')}
      ${v.page==='report'?'':section('最近研究',saved,button('全部',()=>open('report')))}
      ${section('研究偏好',`<p class="muted">${historical()?'离线示例仅供体验研究流程。切换至在线 SEC 后可检索真实申报。':'事件线索来自规则筛选，请结合申报原文核实。'}</p>
        <div class="es-buttons"><span class="muted" id="id-usage">${usage()}</span>${button('数据源设置',()=>open('settings'))}</div>`,button('关注偏好',profileView))}</aside>`
  }
  async function readPrices() {
    if(!historical())return render()
    const symbol='ALTO'
    const q=new URLSearchParams({symbol,start:'2020-01-01',end:day()})
    detail=await request('/api/prices?'+q)
    if(active())render()
  }
  function content() {
    if(detail?.screen==='filing')return filing()
    if(results && !['home','discover'].includes(v.page))return list()
    if(v.page==='monitor')return monitorView()
    if(v.page==='settings')return settingsView()
    if(v.page==='review')return section('ALTO · 示例行情',
      historical()?'<p class="muted">虚构标的的示例价格，虚线对应已披露的示例公告。</p>'+pricing(detail,e):
      empty('在线工作区不提供实时行情。请切换至离线示例查看 ALTO 复盘。')+actions(button('设置',()=>open('settings'))))
    if(v.page==='report')return detail?report():browseNotice()+section('研究记录',recent().map(recordRow).join('')||
      empty('暂无报告。可从事件发现页检索公告。'),button('发现事件',()=>open('discover'),true))
    if(v.page==='watch')return detail?timeline():browseNotice()+section('跟踪中的事件',state.tracking.map(eventRow).join('')||
      empty('暂无跟踪。可从报告页加入跟踪。'),state.tracking.length?button('检查更新',poll):button('查看研究',()=>open('report')))
    return list()
  }
  function render() {
    if(!active())return
    // Preserve unfinished text while an unrelated action refreshes this same report.
    const symbols=$('#monitor-add input')?.value
    const draftCompany=$('#id-search input[name=company]')?.value
    const draftForm=$('#id-search select')?.value
    const drafts=selection.report_id && selection.report_id===detail?.record?.report_id
      ?Array.from(root.querySelectorAll('.id-text textarea')).filter(x=>x.value!==x.defaultValue)
        .map(x=>[x.id,x.value,x.dataset.revision]):[]
    handlers=[];selection={}
    const wide=!detail && ['settings','monitor'].includes(v.page)
    root.innerHTML=headline()+(v.page==='home'&&!detail?metrics():'')+
      `<div class="${wide?'wide':'id-grid'}"><div>${content()}</div>${wide?'':sidebar()}</div>`
    // Keep the original revision with the draft, even if a later refresh
    // received a newer saved note for this same report.
    for(const [id,text,revision] of drafts){
      const el=$('#'+id)
      if(!el)continue
      el.value=text
      if(revision!=null)el.dataset.revision=revision
    }
    const form=(id,fn)=>{
      const el=$('#'+id)
      if(el)el.onsubmit=ev=>{ev.preventDefault();const data=Object.fromEntries(new FormData(el));run(()=>fn(data))}
    }
    form('id-search',q=>{
      if(q.start && q.end && q.start>q.end) throw Error('开始日期不能晚于结束日期。')
      v.lookup={company:q.company.trim(),form:q.form,start:q.start,end:q.end}
      return search()
    })
    form('id-clock',q=>advance({as_of:q.date}))
    bindControls(form)
    if(v.page==='home'&&$('#id-search')&&draftCompany!=null){
      $('#id-search input[name=company]').value=draftCompany
      $('#id-search select').value=draftForm
    }
    if(symbols&&$('#monitor-add input'))$('#monitor-add input').value=symbols
    if(['monitor','home'].includes(v.page))schedule()
    form('id-question',q=>action('question',{report_id:selection.report_id,text:q.text.trim()})())
    form('id-notes',q=>action('decision',{report_id:selection.report_id,conclusion:q.text.trim(),
      expected_conclusion_revision:Number($('#note-text').dataset.revision)})())
    remember()
  }
  function when(value) {
    const d=new Date(value)
    return value&&Number.isFinite(d.getTime())?d.toLocaleString('zh-CN',{hour12:false}):'—'
  }
  function monitorPath(page=monitor?.page||1,label=monitor?.label||''){
    return page===1&&!label?'/api/monitor':'/api/monitor?'+new URLSearchParams({page:String(page),label})
  }
  function schedule(){
    clearTimeout(refreshTimer)
    if(!active() || !['home','monitor'].includes(v.page) || detail || (!monitor?.busy && !monitor?.minutes))return
    refreshTimer=setTimeout(async()=>{
      if(!active()||detail)return
      if(working||root.contains(document.activeElement)&&document.activeElement.matches('input,select,textarea'))return schedule()
      try {
        const path=monitorPath()
        const next=await request(path)
        if(active()&&!working&&!detail&&path===monitorPath()){
          const changed=JSON.stringify(monitor)!==JSON.stringify(next)
          monitor=next
          if(changed)render()
        }
      }catch(err){
        if(active()&&$('#id-status'))$('#id-status').textContent=err.message
      }
      schedule()
    },monitor.busy?1800:30000)
  }
  async function updateMonitor(payload,page=monitor?.page||1,label=monitor?.label||''){
    clearTimeout(refreshTimer)
    try{
      const changed=payload?await request('/api/monitor',payload):null
      if(payload?.action==='add'||payload?.action==='poll')page=1
      if(payload?.action==='add')label=''
      const path=monitorPath(page,label)
      monitor=changed&&path==='/api/monitor'?changed:await request(path)
      if(!active())return
      if(payload?.action==='add'&&$('#monitor-add'))$('#monitor-add').reset()
      message=changed?.message&&!monitor.busy?changed.message:''
      render()
      if(changed?.message)toast(changed.message)
    }finally{schedule()}
  }
  function monitorView(){
    const companies=monitor.companies||[],items=monitor.items||[]
    const {page=1,pages=1,label:filter='',matched=items.length}=monitor
    const labels=[...new Set([...(monitor.labels||items.flatMap(x=>x.labels||[])),filter].filter(Boolean))]
    const goPage=target=>async()=>{
      await updateMonitor(null,target,filter)
      $('#monitor-pages')?.scrollIntoView({block:'start'})
    }
    const pager=pages>1?actions(page>1?button('上一页',goPage(page-1)):'',
      `<span class="muted">第 ${page} / ${pages} 页</span>`,
      page<pages?button('下一页',goPage(page+1)):''):''

    const status=monitor.busy?'正在检查…':({idle:'尚未检查',ok:'已检查',partial:'部分更新',error:'检查失败'})[monitor.status]||'待更新'
    const add=`<form id="monitor-add">
      <input type="text" name="symbols" aria-label="股票代码或 CIK" placeholder="${historical()?'ALTO, BIRK':'AAPL, MSFT'}" required maxlength="1000">
      <button class="btn primary">${icon('plus',15)}添加公司</button></form>
      <p class="muted id-meta">${historical()?'离线示例支持 ALTO、BIRK。':'输入股票代码或 10 位 CIK。'}可用空格或逗号分隔。</p>
      <div class="companies">${companies.map(c=>`<div class="id-item"><p><b>${e(c.ticker||c.cik)}</b><small>${e(c.name)}</small></p>
        ${button('移除',async()=>{if(confirm('确认从监控列表移除 '+(c.ticker||c.name)+'？'))await updateMonitor({action:'remove',ciks:[c.cik]})})}</div>`).join('')
        ||empty('添加公司后，工作台会显示近期申报。')}</div>`
    const interval=`<form id="monitor-interval"><label for="frequency">检查频率</label>
      <select name="minutes" id="frequency">${[0,15,30,60].map(n=>`<option value="${n}" ${monitor.minutes===n?'selected':''}>${n?'每 '+n+' 分钟':'仅手动'}</option>`).join('')}</select>
      <button class="btn">应用</button></form>
      <p class="muted id-meta">运行本地服务时检查公告目录，不会自动调用模型。</p>
      <dl class="times">${[['上次检查',monitor.last_check],['上次成功',monitor.last_success],['下次检查',monitor.next_check]].map(([name,t])=>
        `<dt>${name}</dt><dd>${e(when(t))}</dd>`).join('')}</dl>`
    const filterMenu=`<div class="es-buttons">${['',...labels].map(label=>button(label||'全部',()=>updateMonitor(null,1,label),label===filter)).join('')}</div>`
    const scope=monitor.busy?'当前列表':monitor.errors?.length?'包含此前缓存，当前列表':historical()?'截至示例日期':'上次检查近 30 日'
    const report=`<p class="muted">${status}${monitor.busy?'':' · 本轮新增 '+e(monitor.added||0)+' 条'} · ${scope}共 ${e(monitor.total??items.length)} 条</p>
      <div id="monitor-pages"><p class="muted">从全部可见申报中筛选 · ${filter?e(filter)+' '+matched+' 条':'每页最多 '+(monitor.page_size||50)+' 条'}</p>${pager}</div>
      ${(monitor.errors||[]).map(x=>`<p class="id-warning">${e(x)}</p>`).join('')}
      ${labels.some(x=>x.endsWith('待核'))?'<p class="muted">“待核”仅提示查阅原文，目录尚不能确定事件类型。点击标签可查看依据。</p>':''}
      ${labels.length?filterMenu:''}
      ${items.map(issue).join('')||empty(monitor.busy?'正在检查最新申报…':filter?'当前筛选暂无结果，可切换到全部。':'暂时没有可展示的公告。')}${pager}`
    return `<div class="id-grid"><div>${section('监控公告',report,
      companies.length&&!monitor.busy?button('立即检查',()=>updateMonitor({action:'poll'}),false,'history'):button('刷新',()=>updateMonitor(),false,'history'))}</div>
      <aside>${section('关注公司 · '+companies.length,add)}${section('自动检查',interval)}</aside></div>`
  }
  const presets={deepseek:['DeepSeek','deepseek-flash','https://api.deepseek.com'],
    openai:['OpenAI','gpt-4.1-mini','https://api.openai.com/v1'],custom:['自定义兼容接口','','']}
  function destination(config){
    try{return new URL(presets[config.provider]?.[2]||config.base_url).origin}
    catch{return '请填写接口地址'}
  }
  function settingsView(){
    const x=settings
    const options=(items,current)=>items.map(([key,label])=>
      `<option value="${key}" ${current===key?'selected':''}>${label}</option>`).join('')
    const source=`<div class="source-options">
      <label><input type="radio" name="source" value="history" ${x.source==='history'?'checked':''}><span><b>离线示例</b>虚构公司与公告，模型固定回复</span></label>
      <label><input type="radio" name="source" value="sec" ${x.source==='sec'?'checked':''}><span><b>在线 SEC</b>检索真实申报并监控公司动态</span></label>
      </div>
      <div class="settings-fields" id="online">
        <label>SEC 联系邮箱<input name="contact" type="email" autocomplete="email" placeholder="name@example.com" value="${e(x.contact)}"></label>
        <label>研究模式<select name="mode">${options([['browse','仅查阅公告'],['live','启用模型研究']],x.mode)}</select></label>
        <p class="muted">查询 SEC 时，服务会在请求中附上联系邮箱。仅查阅公告无需模型密钥。</p>
      </div>`
    const model=`<div class="settings-fields">
      <label>模型服务商<select name="provider">${options(Object.entries(presets).map(([k,a])=>[k,a[0]]),x.provider)}</select></label>
      <label>模型名称<input name="model" autocomplete="off" value="${e(x.model||presets[x.provider]?.[1])}"></label>
      <label id="custom-url">兼容接口地址<input type="url" name="base_url" placeholder="https://example.com/v1" value="${e(x.provider==='custom'?x.base_url:'')}"></label>
      <p class="muted">密钥接收地址　<strong id="receiver"></strong></p>
      <label class="full">API 密钥<input name="key" autocomplete="new-password" type="password"
        placeholder="${x.has_key?'已设置，服务商、地址和模型不变时可留空':'在此输入密钥'}"></label>
      <label>每日调用上限<input name="limit" type="number" min="1" value="${e(x.limit||100)}"></label>
      <label>单次操作调用上限<input name="action_limit" type="number" min="1" value="${e(x.action_limit||20)}"></label>
      <p class="muted">密钥仅在当前服务进程中使用。每次研究前会请求确认。操作上限按请求次数计算，含失败与重试，不是金额上限。研究会发送必要的公告、问题和相关历史记录。</p>
    </div>`
    const info=`<dl class="times"><dt>当前数据源</dt><dd>${historical()?'离线示例':'在线 SEC'}</dd>
      <dt>已配置密钥</dt><dd>${x.has_key?'是':'否'}</dd>
      <dt>今日调用次数</dt><dd id="today-calls">${e(countLabel(x))}</dd></dl>
      ${x.mode==='live'&&x.has_key?`<p class="muted">连接测试将使用已保存的配置，向 ${e(destination(x))} 发送密钥和一次测试请求。</p>
      ${actions(button('测试连接',probe,false,'branch'))}`:''}
      ${actions(button('返回工作台',()=>open('home'),false,'arrow'))}`
    return `<div class="id-grid"><form id="config" autocomplete="off">
      ${section('数据源',source)}
      <div id="model-settings">${section('模型设置',model)}</div>
      ${x.has_key?'<label class="clear-key"><input name="clear_key" type="checkbox"> 同时清除已保存的密钥</label>':''}
      <button class="btn primary" type="submit">保存设置</button>
      </form><aside>${section('已保存配置',info)}
        ${section('关注偏好',actions(button('管理关注偏好',profileView,false,'sliders')))}</aside></div>`
  }
  async function probe(){
    const response=await request('/api/probe',{})
    if(!active())return
    message=response.message||'连接测试成功。'
    toast(message)
  }
  function bindControls(form){
    form('monitor-add',q=>updateMonitor({action:'add',symbols:q.symbols.trim()}))
    form('monitor-interval',q=>updateMonitor({action:'interval',minutes:Number(q.minutes)}))
    const config=$('#config')
    if(!config)return
    const f=config.elements
    const toggle=()=>{
      const online=f.source.value==='sec',live=online&&f.mode.value==='live'
      $('#online').hidden=!online
      $('#model-settings').hidden=!live
      $('#custom-url').hidden=f.provider.value!=='custom'
      f.contact.required=online
      f.contact.disabled=!online
      f.model.required=live
      f.base_url.disabled=!live||f.provider.value!=='custom'
      f.base_url.required=!f.base_url.disabled
      const changed=f.provider.value!==settings.provider||f.model.value.trim()!==settings.model||
        (f.provider.value==='custom' && f.base_url.value.trim()!==settings.base_url)
      f.key.required=live&&(!settings.has_key||changed)
      if(live) f.key.placeholder=f.key.required?'请为此地址和模型填写密钥':'本次会话已设置，留空继续使用'
      for(const input of [f.limit,f.action_limit]){input.disabled=!live;input.required=live}
      $('#receiver').textContent=destination({provider:f.provider.value,base_url:f.base_url.value})
    }
    f.provider.onchange=()=>{
      f.model.value=f.provider.value===settings.provider?settings.model:presets[f.provider.value][1]
      f.key.value=''
      toggle()
    }
    f.base_url.oninput=()=>{f.key.value=''}
    f.model.oninput=()=>{f.key.value=''}
    config.oninput=toggle
    config.onchange=toggle
    toggle()
    form('config',async q=>{
      const online=q.source==='sec',live=online&&q.mode==='live'
      const payload={source:q.source,mode:online?q.mode:'fixture',contact:online?q.contact.trim():settings.contact,
        provider:live?q.provider:settings.provider,model:live?q.model.trim():settings.model,
        base_url:live?q.base_url?.trim()||'':settings.base_url,
        limit:live?Number(q.limit):settings.limit,action_limit:live?Number(q.action_limit):settings.action_limit,
        key:live?q.key.trim():'',clear_key:!!q.clear_key}
      if(payload.provider!=='custom')payload.base_url=''
      if(payload.clear_key&&live)throw Error('请先选择仅查阅公告或离线示例，再清除密钥。')
      if(payload.clear_key&&!confirm('确认清除已保存的模型密钥？'))return
      if(payload.key&&!confirm('请核对模型密钥的接收地址：'+destination(payload)+'。确认保存？'))return
      await request('/api/settings',payload)
      f.key.value=''
      if(!await syncState())return
      settings=await request('/api/settings')
      if(!active())return
      message='设置已保存。'
      render();toast(message)
    })
  }
  function profileView(){
    return action('profile',{event_id:selection.event_id})()
  }
  function preferences(out) {
    const visible=Object.keys(scopes).filter(key=>key!=='event'||selection.event_id)
    const rows=visible.flatMap(scope=>(out[scope]||[]).map(x=>({...x,scope})))
    const box=drawer('关注偏好',`<div class="es-block">
      <h3>已确认的偏好</h3>
      ${rows.map((x,i)=>`<div class="id-item"><p><small>${scopes[x.scope]}</small>${e(x.text)}</p><button class="btn" data-remove="${i}">移除偏好</button></div>`).join('')||'<p>当前未设偏好。</p>'}
      <p class="muted">长期偏好保存在本机工作区。当前会话偏好在服务重启后失效。打开报告或事件后，还可为该事件单独设置偏好。</p>
      <p class="muted">在报告中选择「按偏好解读」可查看个人附注，主报告不会随偏好改变。${state.simulated?'离线模拟使用固定回复。':state.mode==='browse'?'当前只读模式未启用解读。':''}</p>
      <textarea maxlength="500" rows="3" aria-label="关注内容"></textarea>
      <div class="es-buttons"><select aria-label="偏好范围">${visible.map(key=>`<option value="${key}">${scopes[key]}</option>`).join('')}</select>
      <button class="btn primary">预览偏好</button></div></div>`)
    function edit(scope,fields){
      const event_id=scope==='event'?selection.event_id:undefined
      close();run(action('preference',{scope,event_id,...fields}))
    }
    for(const btn of box.querySelectorAll('[data-remove]'))btn.onclick=()=>{
      const item=rows[+btn.dataset.remove]
      edit(item.scope,{op:'remove',item_id:item.item_id})
    }
    box.querySelector('.primary').onclick=()=>{
      const text=box.querySelector('textarea').value.trim(),scope=box.querySelector('select').value
      if(!text)return box.querySelector('textarea').focus()
      edit(scope,{op:'add',text})
    }
  }
  function watchQuestions(out){
    const items=out.items||[]
    const box=drawer('持续关注问题',`<section class="es-block">
      <h3>${e(detail?.event?.name||'当前事件')}</h3>
      <p class="muted">确认研究后续新公告时合并补查。补录或调整材料后，请在对应报告中单独确认补查。停止关注会保留已有答复。
      ${state.simulated?'离线模拟只验证补查流程。':'补查可能额外消耗模型额度。'}</p>
      ${items.map((x,i)=>`<div class="id-item"><p>${e(x.text)}</p><button class="btn" data-remove="${i}">停止关注</button></div>`).join('')||'<p>尚未登记问题。</p>'}
      <textarea maxlength="500" rows="3" aria-label="持续关注内容" placeholder="下一期需要核实什么？"></textarea>
      <button class="btn primary">预览关注问题</button></section>`)
    function edit(fields){
      close();run(action('watch_question',{event_id:out.event_id,...fields}))
    }
    for(const btn of box.querySelectorAll('[data-remove]'))btn.onclick=()=>{
      edit({op:'remove',watch_id:items[+btn.dataset.remove].watch_id})
    }
    box.querySelector('.primary').onclick=()=>{
      const text=box.querySelector('textarea').value.trim()
      if(!text)return box.querySelector('textarea').focus()
      edit({op:'add',text})
    }
  }
  function chooseFiles(out) {
    const docs=(out.documents||[]).filter(d=>!d.filename||/\.(?:html?|txt)$/i.test(d.filename)&&d.filename!==out.accession+'.txt')
    const isCompare=['compare','attach'].includes(out.action)
    const box=drawer('选择研究文件',`<div class="es-block"><p>${e(out.accession)}　仅使用勾选的原件，主文也需单独勾选。</p>
      ${out.message?`<p class="id-warning">${e(out.message)}</p>`:''}${docs.map((d,i)=>
      `<p><label><input type="checkbox" value="${i}" ${d.availability==='unavailable'?'disabled':''}> ${e(d.filename||d.document_id)}</label></p>`).join('')}
      <p role="status"></p><button class="btn primary">${isCompare?'使用所选原件核对关联':'使用所选原件研究'}</button></div>`)
    box.querySelector('button').onclick=()=>{
      const document_ids=[...box.querySelectorAll(':checked')].map(el=>docs[+el.value].document_id)
      if(!document_ids.length){box.querySelector('[role=status]').textContent='请至少选择一份可用原件。';return}
      const accession=out.accession||selection.accession
      const {event_id,research_question,research_focus,separate_event}=out
      close()
      if(isCompare)return run(()=>compare(event_id,accession,{[accession]:{document_ids}}))
      run(action('research',{accession,document_ids,event_id,research_question,research_focus,separate_event}))
    }
  }
  function assistant(){
    const box=drawer('研究助手',`<section class="es-block"><h3>${state.mode==='live'?'向研究助手提问':'当前运行模式'}</h3>
      <p>${state.simulated?'离线模拟使用固定回复。可以在报告页验证补查流程，或检索公告、查看原文。':
      state.mode==='live'?'基于当前选中的申报、报告或事件。需要执行的研究及写入操作会先请你确认。':'只读模式支持查询公告和原文。'}</p>
      ${state.mode==='live'?'<textarea rows="3" maxlength="500" aria-label="问题"></textarea><button class="btn primary">发送</button>':
      '<button class="btn primary">检索公告</button> <button class="btn">我的报告</button>'}</section>`)
    box.querySelector('.primary').onclick=()=>{
      if(state.mode!=='live'){close();return open('discover')}
      const text=box.querySelector('textarea').value.trim()
      if(!text)return
      close();run(action('chat',{text,...selection}))
    }
    if(state.mode!=='live')box.querySelector('.btn:last-child').onclick=()=>{close();open('report')}
  }
  root.onclick=ev=>{
    const target=ev.target.closest('button[data-job]')
    if(target)run(handlers[+target.dataset.job])
  }
  document.querySelector('[data-settings]').onclick=()=>run(profileView)
  await run(async()=>{
    if(!await syncState())return
    if(v.page==='settings'){
      settings=await request('/api/settings')
      return render()
    }
    if(v.page==='monitor')return updateMonitor()
    if(v.page==='review')return readPrices()
    if(v.page==='watch'&&v.focusId)detail=await act('event',{event_id:v.focusId})
    if(v.page==='report'&&v.focusId)detail=await act('report',{report_id:v.focusId})
    if(['home','discover'].includes(v.page)){
      if(v.page==='home'){
        try{monitor=await request('/api/monitor')}catch(err){monitorError=err.message}
      }
      render()
      if($('#id-status'))$('#id-status').textContent='正在读取公告目录…'
      return search()
    }
    render()
  })
}
