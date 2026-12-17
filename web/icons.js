'use strict';
const marks={
 sidebar:'<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16M5.7 8h.5M5.7 11h.5"/>',
 files:'<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/>',
 clock:'<circle cx="12" cy="12" r="9"/><path d="M12 6.5V12l3.8 2.3"/>',
 history:'<path d="M3.5 11a8.6 8.6 0 1 1 2.6 7.3M3.5 5.7V11H9M12 7v5l3.4 2.3"/>',
 picture:'<rect x="2.8" y="4" width="18.4" height="16" rx="3.2"/><circle cx="8.4" cy="9.3" r="1.6"/><path d="m4 18 5.5-5 3 2.7 4.3-5 4.2 4.8"/>',
 code:'<path d="m7.5 6.5-5.4 5.6 5.4 5.4m9-11 5.4 5.6-5.4 5.4M14 4l-4 16"/>',
 data:'<ellipse cx="12" cy="6" rx="8" ry="3.3"/><path d="M4 6v12c0 4.2 16 4.2 16 0V6M4 12c0 4.1 16 4.1 16 0"/>',
 docs:'<path d="M13.5 2.5H7A2.5 2.5 0 0 0 4.5 5v14A2.5 2.5 0 0 0 7 21.5h10a2.5 2.5 0 0 0 2.5-2.5V8.5zM13 3v4a2 2 0 0 0 2 2h4M8 13h7M8 16.5h5"/>',
 snap:'<path d="m2 7.2 10-5 10 5-10 5.1zM2 12l10 5 10-5M2 16.8l10 5 10-5"/>',
 folder:'<path d="M2.5 7.5v-1A2.5 2.5 0 0 1 5 4h4l3 3h7a2.5 2.5 0 0 1 2.5 2.5V18a2.5 2.5 0 0 1-2.5 2.5H5A2.5 2.5 0 0 1 2.5 18zM3 10h18"/>',
 chevrons:'<path d="m8 9 4-4 4 4m-8 6 4 4 4-4"/>',
 plus:'<path d="M12 4v16M4 12h16"/>',minimize:'<path d="M4 12h16"/>',max:'<rect x="5" y="5" width="14" height="14" rx="1"/>',
 close:'<path d="m5 5 14 14M5 19 19 5"/>', clear:'<circle cx="12" cy="12" r="9" fill="currentColor"/><path stroke="white" d="m9 9 6 6m0-6-6 6"/>',
 search:'<circle cx="10.5" cy="10.5" r="7.3"/><path d="m16 16 5 5"/>',
 scan:'<path d="M3 8V5a2 2 0 0 1 2-2h3m8 0h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3"/><circle cx="12" cy="12" r="4.5"/><path d="m15.5 15.5 5.7 5.7"/>',
 sliders:'<path d="M3 7h3m5 0h10M3 17h10m5 0h3"/><circle cx="8.5" cy="7" r="2.5"/><circle cx="15.5" cy="17" r="2.5"/>',
 down:'<path d="m6 9 6 6 6-6"/>',up:'<path d="m6 15 6-6 6 6"/>',right:'<path d="m9 6 6 6-6 6"/>',left:'<path d="m15 6-6 6 6 6"/>',
 refresh:'<path d="M20 10a8.2 8.2 0 1 0-.6 6M20 4.5V10h-5.5"/>',
 check:'<path d="m4.7 12.5 4.7 4.8L20 6.7"/>',verified:'<circle cx="12" cy="12" r="9" fill="currentColor" stroke="none"/><path d="m8 12 2.7 2.7L16 9.3" stroke="white" stroke-width="2.1"/>',
 expand:'<path d="M4 10V4h6M14 4h6v6m0 4v6h-6m-4 0H4v-6"/>',
 copy:'<rect x="8" y="8" width="12.5" height="13" rx="2.6"/><path d="M16 5.5A2.5 2.5 0 0 0 13.5 3H6A2.5 2.5 0 0 0 3.5 5.5V14A2.5 2.5 0 0 0 6 16.5"/>',
 run:'<circle cx="12" cy="12" r="9.4"/><path d="m10 8.5 5.5 3.5-5.5 3.5z" fill="currentColor" stroke-width="1.2"/>',
 restore:'<path d="M3 11a9 9 0 1 1 2.6 7.4M3 5.6V11h5.3M12 7v9m-3.2-3 3.2 3.2 3.2-3.2"/>',
 archive:'<rect x="2.3" y="3.2" width="19.4" height="5" rx="1.7"/><path d="M4 8v10a2.5 2.5 0 0 0 2.5 2.5h11A2.5 2.5 0 0 0 20 18V8m-10.8 4.5h5.6"/>',
 warning:'<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 3v.4"/>',
 help:'<circle cx="12" cy="12" r="9"/><path d="M9.5 9.2c0-3.4 5.4-3.2 5.4.2 0 1.8-2.9 2-2.9 4M12 16.7v.2"/>',
 info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-7.5v.4"/>',
 edit:'<path d="M4 20h4l11-11a2.5 2.5 0 0 0-3.5-3.5L4.5 16.5zM13 7l4 4"/>',
 trash:'<path d="M4 7h16M9 7V4.5h6V7m-8 0 .9 12a2 2 0 0 0 2 1.8h4.2a2 2 0 0 0 2-1.8L18 7M10 11v5m4-5v5"/>'
};
function icon(key){return '<svg class="symbol" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">'+marks[key]+'</svg>'}
const folderArt='<div class="folderArt"><div></div></div>';
function fileArt(type){
 const image=type==='images';
 const color=({code:'#4089fa',data:'#25b476',docs:'#ee8364'})[type]||'#8897ac';
 const badge=type==='code'?'<path d="m16 23-4 4 4 4m8-8 4 4-4 4m-3-9-2 10" fill="none" stroke="white" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>':type==='data'?'<path d="M12 21h16v12H12zM12 25h16m-16 4h16m-10-8v12" fill="none" stroke="white" stroke-width="1.35"/>':'<path d="M12 23h16m-16 4h16m-16 4h10" stroke="white" stroke-width="1.8" stroke-linecap="round"/>';
 return '<svg class="art" viewBox="0 0 40 46" aria-hidden="true">'+
 (image?'<rect x="2" y="5" width="36" height="36" rx="6" fill="white" stroke="#d2d9e1"/><rect x="5" y="8" width="30" height="30" rx="3.3" fill="#92d4ff"/><circle cx="26.7" cy="15" r="3.3" fill="#fff3aa"/><path d="M5 31 17 17 35 34v1q0 3-3 3H8q-3 0-3-3z" fill="#388cf0"/><path d="M5 34 13 25l5 4 9-8 8 8v6q0 3-3 3H8q-3 0-3-3Z" fill="#38beae"/><path d="M5 33 13 25l16 13H8q-3 0-3-3Z" fill="#208dbe"/>':
 '<path d="M10 2h14l11 11v26q0 5-5 5H10q-5 0-5-5V7q0-5 5-5Z" fill="'+color+'"/><path d="M24 2v8q0 3 3 3h8Z" fill="white" opacity=".63"/><path d="M25 12.5 35 21v-8Z" opacity=".08"/>'+badge)+'</svg>'
}
