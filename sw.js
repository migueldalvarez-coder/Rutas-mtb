/* Rutas MTB · funciona sin conexión con lo último que hayas abierto */
const V='rmtb-v3',SHELL=['./','index.html','manifest.json','icon-192.png','icon-512.png','icon-maskable-512.png','apple-touch-icon.png','qr.png'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(V).then(c=>c.addAll(SHELL)).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>x!==V&&x!=='rmtb-tiles').map(x=>caches.delete(x)))).then(()=>self.clients.claim()))});
const TILE=/tile\.opentopomap|tile\.openstreetmap|arcgisonline|ign\.es\/wmts|tile-cyclosm|waymarkedtrails/;
const LIB=/cdnjs\.cloudflare|unpkg\.com|fonts\.(googleapis|gstatic)/;
async function trimTiles(c){const k=await c.keys();if(k.length>3000)for(const r of k.slice(0,k.length-3000))await c.delete(r)}
self.addEventListener('fetch',e=>{
  const u=e.request.url;if(e.request.method!=='GET')return;
  if(TILE.test(u)&&e.request.mode==='no-cors'){e.respondWith(caches.open('rmtb-tiles').then(async c=>{const hit=await c.match(e.request);const net=fetch(e.request).then(r=>{if(r&&(r.ok||r.type==='opaque')){c.put(e.request,r.clone());trimTiles(c)}return r}).catch(()=>hit);return hit||net}));return}
  if(LIB.test(u)){e.respondWith(caches.open(V).then(async c=>(await c.match(e.request))||fetch(e.request).then(r=>{if(r.ok||r.type==='opaque')c.put(e.request,r.clone());return r})));return}
  if(new URL(u).origin===location.origin){e.respondWith(fetch(e.request).then(r=>{if(r.ok){const cl=r.clone();caches.open(V).then(c=>c.put(e.request,cl))}return r}).catch(()=>caches.match(e.request,{ignoreSearch:true})));return}
});
