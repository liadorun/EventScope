// Never interpret a filing or model response as HTML.
function paragraphs(rows,e) {
  return `<div class="id-scroll">${Object.entries(rows||{}).map(([n,text])=>
    `<p><span>${e(n)}</span> ${e(text)}</p>`).join('')}</div>`
}
export function filingBody(response,e) {
  const result=response.result, d=result.data
  const alerts=[...new Set([...(result.warnings||[]),...(d.missing_documents||[]).map(x=>'缺少原件 · '+x)])]
  return `<div class="id-raw">
    ${alerts.map(a=>`<p class="muted">${e(a)}</p>`).join('')}
    ${(d.contents||[]).map(item=>`<h3>${e(item.document_id.split('/').pop())} · ${Object.keys(item.passages).length} 段</h3>
     ${paragraphs(item.passages,e)}`).join('')||'<p>当前没有可读原文。</p>'}</div>`
}

const reviewStatus = {
  partial:'本期尚未形成完整研究稿', unreviewed:'独立核查未完成', disputed:'存在未决分歧',
  unclassified:'部分审稿意见尚未归纳', updated:'作者已回应审稿意见', delivered:'已收到独立审稿意见',
  unavailable:'协作详情暂不可用'
}
const gapReasons = {
  budget:'额度不足', transport:'模型请求未完成', format:'回复格式异常', library_unavailable:'案例库不可用',
  missing_body:'缺少正文', invalid_body:'正文无效', invalid_report:'缺少有效报告', no_passages:'未取得原文',
  dispatch_defaults:'未取得有效分工表，已按岗位默认任务继续',
  incomplete_dispatch:'分工未完整返回', missing_disposition:'协调意见不完整', no_final_note:'缺少终稿协调意见',
  unverified_ack_or_quote:'回执或引文未通过核验', unreadable_review:'无法解析审稿意见',
  missing_opinion:'未取得核查意见', unconfirmed_intake:'作者未确认收件', incomplete_receipt:'作者初次回应不完整',
  unresolved_receipt:'仍有意见未获完整回应', not_integrated:'补查未整合', offline_only:'只进行了离线检查'
}
const stages = {
  decide:'分工', read:'读取', select:'选段', inspect:'核查', query:'检索', case:'案例学习', compare:'比较',
  reflect:'复盘', tracking:'跟踪', research:'撰稿', draft:'初稿', review:'审稿', revise:'修订', coordinate:'协调',
  intake:'收件', follow_up:'补查', advice:'咨询'
}

export function reportBody(response,e,sourceButton) {
  const {report,record,reading,audit,document:doc,question,visible_sources:sources}=response
  // Only two typographic markers. Escape the complete payload first, never embed links or raw HTML.
  const lines=x=>x?`<p class="id-body">${e(x)
    .replace(/^#{1,5} +(.+)$/gm,'<strong class="subhead">$1</strong>')
    .replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>')}</p>`:'' 
  const alert=x=>x?`<p class="id-warning">${e(x)}</p>`:''
  const list=items=>Array.isArray(items)?items.filter(Boolean):[]
  // The public delivery retains source IDs, while the audit adds step and gap details.
  // If the server rejected malformed review data, keep the readable report alone.
  const delivery=report.delivery?.status==='unavailable'?report.delivery:{...audit?.review,...report.delivery}
  const {status,exchanges,differences,unclassified}=delivery
  const refs=items=>list(items).filter(x=>sources.includes(x.id)&&Number.isInteger(x.index)&&x.index>=0)
  const links=items=>refs(items).length?`<div class="id-refs">${refs(items).map(sourceButton).join('')}</div>`:''
  const review=list(exchanges).map(x=>{
    const replies=list(x.responses).length?list(x.responses):list([x.response])
    const unanswered=!replies.length?'未找到对应的作者回应。':''
    return `<article><b>审稿意见 ${e(x.issue)}</b>${lines(x.claim)}${lines(x.reason||x.text)}${links(x.sources)}
      ${replies.map(y=>`<b>作者回应 · ${e(y.position)}</b>${lines(y.reason||y.text)}${links(y.sources)}`).join('')}
      ${alert(unanswered)}</article>`
  }).join('')
  const unresolved=[...list(differences).map(x=>['未决分歧',x]),...list(unclassified).map(x=>['待归纳意见',x])]
    .map(([label,x])=>`<article class="id-warning"><b>${label} ${e(x.issue)}</b>
      ${lines(typeof x==='string'?x:x.claim||x.reason||x.text)}${lines(x.impact)}${links(x.sources)}</article>`).join('')
  const outstanding=list(delivery.unmatched_differences).map(x=>alert('尚未关联的分歧　'+x)).join('')+
    list(delivery.unmatched_responses).map(x=>alert('尚未关联的作者回应　'+[x.position,x.reason||x.text].filter(Boolean).join(' · '))).join('')
  const stage=(audit?.steps||[]).map((x,i)=>`<div class="id-step"><span>${i+1}</span><div>
    <b>${e(x.role)}</b> · ${e(x.title)}${x.status==='failed'?' · 未完成':''}
    <p class="muted">${e(x.task)}</p></div></div>`).join('')
  // The existence of an opinion is separate from the local, literal check.
  // A historical record with no verification field is not evidence of a match.
  const issue='unverified_ack_or_quote'
  const rawGaps=list(audit?.gaps).filter(Boolean)
  const hasReview=['updated','delivered','disputed','unclassified'].includes(status)
  const evidence=delivery.review_evidence
  const checks=list(delivery.checks).filter(x=>x && typeof x==='object')
  const passed=x=>x.verdict==='matched'&&Number.isInteger(x.paragraph)&&x.paragraph>=0&&
    Number.isInteger(x.words)&&x.words>=8&&x.words<=18&&typeof x.quote==='string'&&x.quote.trim()
  const matched=evidence==='matched'&&checks.length>0&&checks.every(passed)&&!rawGaps.some(g=>g.reason===issue)
  // On an old report, prefer the actual replies over an optimistic coordinator summary.
  const pendingReply=rawGaps.some(g=>g.reason==='unresolved_receipt')||
    list(exchanges).some(x=>!list(x.responses).length&&!x.response)
  const reviewed=['updated','delivered'].includes(status)&&matched&&!pendingReply
  const headline=pendingReply&&['updated','delivered','unclassified'].includes(status)?
    '仍有审稿意见未获完整回应':reviewStatus[status]||'核查状态未知'
  const quotes=!hasReview?'':checks.map((x,i)=>{
    const n=x.paragraph
    const hasIndex=Number.isInteger(n)&&n>=0
    const where=hasIndex&&doc?.passages?.[n]?sourceButton({id:record.accession,index:n}):
      hasIndex?'第 '+n+' 段（未能定位）':'段号无效'
    const reason=passed(x)?'逐字匹配':({
      length:'请引用连续的 8 至 18 个英文单词', paragraph:'段号无效或该段未读入',
      empty:'没有提供引句', mismatch:'引句与指定段落不符'
    })[x.verdict]||'缺少核验依据'
    const words=Number.isInteger(x.words)?' · '+x.words+' 词':''
    const quote=typeof x.quote==='string'&&x.quote?'<blockquote lang="en">'+e(x.quote)+'</blockquote>':''
    return '<article><b>审稿引句 '+(i+1)+'</b>　'+where+
      '<p class="'+(passed(x)?'muted':'id-warning')+'">'+e(reason+words)+'</p>'+quote+'</article>'
  }).join('')
  const chineseDemo=record.mode==='fixture'&&evidence==='missing'&&
    doc?.passages?.[0]?.startsWith('虚构公告 · ')&&delivery.caveat==='缺少可核对的原文引句。请回到公告核实。'
  const evidenceNote=!hasReview?'':chineseDemo?
    '<p class="muted">本例使用虚构中文公告，未核验英文引句。可在审稿意见下打开本期原文。</p>':matched
    ? '<p class="muted">审稿任务回执与所引原文已逐字核对。仍需结合上下文判断结论。</p>'
    : alert(evidence==='missing'?'审稿依据不完整，尚未完成核验。':
        evidence==='mismatch'?'审稿回执或引句未通过核验。':'没有完整的引文核验记录，请对照公告核实。')
  const gaps=[...new Set(rawGaps.filter(g=>!hasReview||g.reason!==issue).map(x=>{
    const step=x.step||x.job||x.role
    return (stages[step]||step||'本期任务')+' · '+(gapReasons[x.reason]||x.reason||'未完成')
  }))]
  const recap=report.recap||audit?.recap
  const current=refs(report.sources).filter(x=>x.id===record.accession && doc?.passages?.[x.index])
  return `<div class="id-document"><p class="id-byline">${e(record.accession)} · ${e(record.as_of.slice(0,10))} ET · 可见 ${sources.length} 份申报</p>
    ${question?`<h3>个人补查</h3>${lines(question)}`:''}
    ${question&&(status==='partial'||record.has_body===false)?alert('补查尚未形成完整正文。请点击「查看原报告」，在「本期补查」中重试。'):''}
    <h3>${record.mode==='fixture'?'模拟报告':'研究报告'}</h3>
    <p class="id-review-status ${reviewed?'muted':'id-warning'}">${e(headline)}${record.mode==='fixture'?'（模拟）':''}</p>
    ${evidenceNote}
    ${delivery.revised?alert('核查针对初稿，最新修订尚未经完整复审。'):''}
    ${chineseDemo?'':alert(delivery.caveat)}${gaps.length?alert('工作缺口与重试记录　'+gaps.join('。')):''}
    ${lines(report.body || report.summary || '没有可用正文。')}${links(report.sources)}
    ${(response.warnings||[]).map(x=>`<p class="muted">${e(x)}</p>`).join('')}
    ${recap?.summary?`<h3>跟踪复盘</h3>${lines(recap.summary)}${links(recap.sources)}`:''}
    ${unresolved}${outstanding}
    ${[['risks','风险'],['missing','待补材料'],['next_checks','后续核对']].map(([key,label])=>
      list(report[key]).length?lines(label+'　'+report[key].join('、')):'').join('')}
    <details open><summary>协作与审稿 · ${audit?.steps?.length||0} 步</summary>
    ${quotes}
    ${delivery.review_reason?'<b>核查说明</b>'+lines(delivery.review_reason):''}
    ${review||(!reviewed||outstanding?'':'<p class="muted">未列出需作者回应的疑点。</p>')}
    ${list(delivery.author_notes).map(x=>x.note?lines('作者补充　'+x.note):'').join('')}
    ${delivery.note?'<b>协调意见</b>'+lines(delivery.note):''}
    ${list(delivery.unverified).map(x=>alert('待核实　'+x)).join('')}
    ${stage?`<details><summary>查看角色分工</summary>${stage}</details>`:''}</details>
    <details><summary>公告依据${reading?` · 已读 ${e(reading.opened)} / ${e(reading.loaded)} 段`:' · 阅读范围待核'}</summary>
    ${current.map(x=>`<blockquote>第 ${e(x.index)} 段　${e(doc.passages[x.index])}</blockquote>`).join('')}
    ${!refs(report.sources).length?alert('正文未提供可自动定位的段号，请对照原文核实。'):''}
    <p class="muted">本报告使用的申报</p>${lines(sources.join('\n'))}
    ${paragraphs(doc?.passages,e)}</details></div>`
}
