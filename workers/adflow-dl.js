const NAME=/^[A-Za-z0-9._-]{1,120}$/;
export default{async fetch(r,e){
const u=new URL(r.url),p=decodeURIComponent(u.pathname.slice(1));
if(p==="healthz")return new Response("ok");
if(!NAME.test(p))return new Response("not found",{status:404});
if(r.method==="PUT"){
let allow={};try{allow=JSON.parse(e.ALLOW||"{}")}catch(x){}
const size=Number(allow[p]||0),len=Number(r.headers.get("content-length")||0);
if(!size||len!==size)return new Response("not allowed",{status:403});
const had=await e.FILES.list({prefix:p});
if(had.keys.some(k=>k.name===p))return new Response("exists",{status:409});
const b=await r.arrayBuffer();
if(b.byteLength!==size)return new Response("bad size",{status:400});
await e.FILES.put(p,b,{metadata:{size:size,at:Date.now()}});
return new Response("ok "+size);}
if(r.method!=="GET"&&r.method!=="HEAD")return new Response("method",{status:405});
const o=await e.FILES.getWithMetadata(p,{type:"stream"});
if(!o.value)return new Response("not found",{status:404});
const h={"content-type":"application/octet-stream","content-disposition":"attachment; filename=\""+p+"\"","cache-control":"public, max-age=300","access-control-allow-origin":"*"};
if(o.metadata&&o.metadata.size)h["content-length"]=String(o.metadata.size);
if(r.method==="HEAD"){o.value.cancel();return new Response(null,{headers:h})}
return new Response(o.value,{headers:h});}};
