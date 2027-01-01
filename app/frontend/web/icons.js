const paths={home:'M 3 3h7v 7H3zM 14 3h7v 7h-7zM 3 14h7v 7H3zM 14 14h7v 7h-7z',
 search:'M 17 10.5a6.75 6.75 0 1 1-13.5 0 6.75 6.75 0 0 1 13.5 0M 15 15l6 6',
 file:'M 5 2h9l5 5v 15H5zM 14 2v 6h5M 8 12h8M 8 16h6',
 bookmark:'M 5 3h14v 18l-7-5-7 5z',
 review:'M 4 20v-7m 6 7V 4m 6 16V 9m 5 11H1',
 clock:'M 21 12a9 9 0 1 0-18 0 9 9 0 1 0 18 0M 12 7v 5l4 2',
 history:'M 3 4v 6h6M 3 10a9 9 0 1 1 1 7M 12 7v 5l4 2',
 arrow:'M 3 12h17m-7-7 7 7-7 7',
 right:'m 9 6 6 6-6 6',
 left:'m 15 6-6 6 6 6',
 down:'m 6 9 6 6 6-6',
 check:'m 4 12 5 5L20 6',
 plus:'M 5 12h14M 12 5v 14',
 close:'M 5 5l14 14M 19 5 5 19',
 menu:'M 3 6h18M 3 12h18M 3 18h18',
 chat:'M 3 3h18v 14H9l-6 5zM 7 8h10M 7 12h6',
 book:'M 12 6Q8 3 2 5v 15q6-2 10 0 4-2 10 0V 5q-6-2-10 1v 14',
 external:'M 14 4h6v 6m-1-5L9 15m 10-1v 6H4V 5h6',
 edit:'m 4 16 12-12 4 4L8 20H4zM 13 7l4 4',
 filter:'M 3 4h18l-7 9v 6l-4 2v-8z',
 calendar:'M 3 5h18v 16H3zM 3 10h18M 8 3v 4m 8-4v 4',
 star:'m 12 2 3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z',
 eye:'M 2 12Q12-3 22 12 12 27 2 12M 15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
 bell:'M 5 18h14l-1-4V 9A6 6 0 0 0 6 9v 5zM 10 21h4',
 info:'M 21 12a9 9 0 1 0-18 0 9 9 0 1 0 18 0M 12 11v 5m 0-9v 1'}
Object.assign(paths,{
 person:'M 16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M 4 21a8 7 0 0 1 16 0',
 trend:'M 3 18l6-7 4 4 8-10m-8 0h8v 8',
 sliders:'M 3 6h5m 4 0h9M 3 18h10m 4 0h4M 12 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0m 5 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
 quote:'M 4 15a8 8 0 0 1 6-9v 4q-3 1-3 3h3v 6H4zM 14 15a8 8 0 0 1 6-9v 4q-3 1-3 3h3v 6h-6z',
 branch:'M 5 4v 11m 3 3a3 3 0 1 1-6 0 3 3 0 1 1 6 0M 21 6a3 3 0 1 1-6 0 3 3 0 1 1 6 0M 18 9q0 9-10 9',
 scale:'M 12 3v 18m-4 0h8M 3 6h18M 5 6 2 14q3 4 6 0zm 14 0-3 8q3 4 6 0zM 2 14h6m 8 0h6',
 alert:'M 21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M 12 7v 5m 0 4v.2',
 bookmarkPlus:paths.bookmark+'M 9 10h6m-3-3v 6',
 bookmarkCheck:paths.bookmark+'M 9 10l2 2 4-4',
 bellOff:'M 3 3l18 18M 8.5 4.5A6 6 0 0 1 18 9v 5M 6 7v 7l-2 4h14m-8 3h4',
 undo:'M 8 4 3 9l5 5M 3 9h12a5 5 0 0 1 0 10h-4',
 chart:'M 3 3v 17h18M 7 14l4-5 4 3 6-7',
 download:'M 12 3v 12m-5-5 5 5 5-5M 4 15v 5h16v-5',
 chevron:paths.right
})
export function icon(name,size=18,className=''){
 const path=Object.hasOwn(paths,name)?paths[name]:paths.file
 const extra=className.replace(/[^\w -]/g,'').trim()
 return `<svg class="es-icon${extra?' '+extra:''}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${path}"/></svg>`
}
