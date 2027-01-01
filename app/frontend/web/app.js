import { mountDesk } from './desk.js'
import { icon } from './icons.js'

if (location.hash.startsWith('#session=')) {
  sessionStorage.setItem('local-session',location.hash.slice(9))
  history.replaceState(null,'',location.pathname)
}
const app = document.querySelector('#app')
const esc = x => String(x ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;')
  .replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;")
const menu = {home:['工作台','home'],discover:['事件发现','search'],monitor:['公司监控','bell'],
  report:['研究中心','book'],watch:['我的跟踪','bookmark'],review:['示例行情复盘','chart'],settings:['设置','sliders']}
const logo = `<svg width="30" height="30" viewBox="0 0 30 30" aria-hidden="true">
  <rect x="1" y="1" width="28" height="28" rx="8" fill="#3569ef"/>
  <path d="M7 18l6-7 4 4 6-7M7 23h16" fill="none" stroke="white" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="23" cy="8" r="2.5" fill="#77e4cc"/></svg>EventScope`
let timer, view
function toast(text) {
  const notice=document.querySelector('#notice')
  notice.textContent=text
  clearTimeout(timer)
  timer=setTimeout(()=>notice.textContent='',3600)
}
const close = () => document.querySelector('dialog[open]')?.close()
function drawer(title,html) {
  close()
  const panel=document.createElement('dialog'), focus=document.activeElement
  panel.className='es-sheet'
  panel.setAttribute('aria-label',title)
  panel.innerHTML=`<header class="es-between"><h2>${esc(title)}</h2><button aria-label="关闭">${icon('close',22)}</button></header>
    <div class="es-sheet-body">${html}</div>`
  document.body.append(panel)
  panel.querySelector('button').onclick=()=>panel.close()
  panel.addEventListener('close',()=>{panel.remove();if(focus?.isConnected)focus.focus({preventScroll:true})})
  panel.onclick=ev=>{if(ev.target===panel&&ev.clientX<panel.getBoundingClientRect().left)panel.close()}
  panel.showModal()
  return panel.lastElementChild
}
function remember(){
  history.replaceState(view,'','#'+view.page)
}
function go(page,options={}) {
  if(!Object.hasOwn(menu,page))return
  const next={page,mode:'research',...options}
  history.pushState(next,'','#'+page)
  return paint()
}
async function paint() {
  close()
  const page=Object.hasOwn(menu,location.hash.slice(1))?location.hash.slice(1):'home'
  view=history.state?.page===page?{...history.state,mode:'research'}:{page,mode:'research'}
  document.title=menu[page][0]+' · EventScope'
  const nav=Object.entries(menu).map(([key,[name,id]])=>
    `<button data-page="${key}" ${key===page?'aria-current="page"':''}>${icon(id,18)}${name}</button>`).join('')
  app.innerHTML=`<aside class="rail"><button class="brand" data-page="home">${logo}</button>
    <nav class="es-nav" aria-label="主要导航">${nav}</nav>
    <div class="rail-note">${icon('info',15)} 仅供研究参考</div></aside>
    <div class="shell"><header class="mast">
      <button class="brand" data-page="home">${logo}</button>
      <form id="global-search" role="search">${icon('search',17)}
        <input name="company" type="search" maxlength="100" placeholder="搜索公司、股票代码或 CIK" aria-label="快速搜索" required>
        <button aria-label="搜索">${icon('arrow',17)}</button></form>
      <button id="source" data-page="settings">数据源</button>
      <button class="prefs" aria-label="关注偏好" title="关注偏好" data-settings>${icon('person',17)}</button>
    </header>
    <main class="id-desk" id="main"><div class="es-wait">正在读取工作区…</div></main></div>`
  for(const link of app.querySelectorAll('[data-page]'))link.onclick=()=>go(link.dataset.page)
  const active=app.querySelector('[aria-current]')
  if(active)active.parentNode.scrollLeft=Math.max(0,active.offsetLeft-82)
  app.querySelector('#global-search').onsubmit=ev=>{
    ev.preventDefault()
    go('discover',{lookup:{company:ev.target.elements.company.value.trim()}})
  }
  const root=app.querySelector('#main')
  window.scrollTo(0,0)
  remember()
  await mountDesk(root,{view,esc,icon,go,drawer,close,toast},remember)
}
window.addEventListener('popstate',paint)
paint()
